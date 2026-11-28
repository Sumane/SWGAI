"""
Calibrate the first-person game camera from captures (27 Nov 2026). Offline, no game, no model.

    python scripts/vision_calibrate.py spin data/vision/captures/<..._spin_...>
    python scripts/vision_calibrate.py walk data/vision/captures/<..._walk_...>
    python scripts/vision_calibrate.py show                       # what's saved

spin -> horizontal field of view (and the standing turn rate, deg/s). Matched features between
        consecutive frames give each step's yaw, but only for the right focal length do the steps
        add up to exactly 360 deg once the last frame is matched back to the first.
walk -> eye height and horizon row. Feature matches on the floor (the dominant plane: RANSAC
        homography) between frames a known HUD distance apart.
Run spin first; walk uses its FOV. Results merge into data/vision/camera.json, which the
bake-off and the vision map read.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import _bootstrap  # noqa: F401
import cv2
import numpy as np

from jedai.config import settings
from jedai.perception.camera import Camera, solve_hfov_from_spin, yaw_from_matches

class CalibError(Exception):
    """A calibration that can't produce a trustworthy number (the message says what to change)."""


CAM_FILE = settings.path("data_dir") / "vision" / "camera.json"
WORK_W = 1280                     # frames shrunk to this for matching


def load_frames(folder: Path):
    recs = [json.loads(ln) for ln in open(folder / "frames.jsonl") if ln.strip()]
    imgs = []
    for r in recs:
        im = cv2.imread(str(folder / r["file"]), cv2.IMREAD_GRAYSCALE)
        s = WORK_W / im.shape[1]
        imgs.append(cv2.resize(im, (WORK_W, int(round(im.shape[0] * s))), interpolation=cv2.INTER_AREA))
    return recs, imgs


_orb = None


def features(img, mask=None):
    global _orb
    if _orb is None:
        _orb = cv2.ORB_create(4000, fastThreshold=10)
    return _orb.detectAndCompute(img, mask)


def match(f1, f2, ransac_px=3.0):
    """Matched points (N x 2 each) that agree on one homography: a pure rotation (spin) or the
    floor plane (walk) is exactly a homography. Returns (p1, p2) or (None, None)."""
    (k1, d1), (k2, d2) = f1, f2
    if d1 is None or d2 is None or len(k1) < 20 or len(k2) < 20:
        return None, None
    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    good = []
    for m in bf.knnMatch(d1, d2, k=2):
        if len(m) == 2 and m[0].distance < 0.75 * m[1].distance:
            good.append(m[0])
    if len(good) < 20:
        return None, None
    p1 = np.float32([k1[m.queryIdx].pt for m in good])
    p2 = np.float32([k2[m.trainIdx].pt for m in good])
    _, inl = cv2.findHomography(p1, p2, cv2.RANSAC, ransac_px)
    if inl is None or inl.sum() < 15:
        return None, None
    inl = inl.ravel().astype(bool)
    return p1[inl], p2[inl]


def load_cam():
    return json.loads(CAM_FILE.read_text()) if CAM_FILE.exists() else {}


def save_cam(update: dict):
    d = load_cam()
    d.update(update)
    CAM_FILE.parent.mkdir(parents=True, exist_ok=True)
    CAM_FILE.write_text(json.dumps(d, indent=2))
    print(f"saved {CAM_FILE}: {json.dumps(d)}")


def do_spin(folder: Path, save: bool = True) -> dict:
    recs, imgs = load_frames(folder)
    h, w = imgs[0].shape
    feats = [features(im) for im in imgs]
    pairs, gaps = [], []
    for i in range(len(imgs) - 1):
        p1, p2 = match(feats[i], feats[i + 1])
        if p1 is None:
            pairs.append(None)                              # blank wall etc.: filled with a typical step
            gaps.append(i)
        else:
            pairs.append((p1[:, 0], p2[:, 0]))
    good = [p for p in pairs if p is not None]
    if len(good) < max(4, 0.6 * len(pairs)):
        raise CalibError(f"only {len(good)}/{len(pairs)} frame steps matched (blank walls in view?): "
                         "spin somewhere with more to see, or --turn-secs 0.2")
    # rough yaw at a guessed FOV, to know the direction and when the view has come round
    f60 = (w / 2) / math.tan(math.radians(60) / 2)
    raw = [None if p is None else math.degrees(yaw_from_matches(p[0], p[1], f60, w / 2)) for p in pairs]
    known = [x for x in raw if x is not None]
    direction = 1 if np.median(known) >= 0 else -1          # -1: the "RIGHT" key turned the view left
    if direction < 0:
        pairs = [None if p is None else (p[1], p[0]) for p in pairs]   # the solver wants positive turns
    typical = float(np.median(np.abs(known)))
    cum = np.cumsum([typical if x is None else abs(x) for x in raw])
    best = None
    for k in range(1, len(imgs)):
        if cum[k - 1] < 200:                                # nowhere near round yet
            continue
        p1, p2 = match(feats[k], feats[0])
        if p1 is not None and (best is None or len(p1) > best[1]):
            best = (k, len(p1), p1, p2)
    if best is None:
        raise CalibError("never came back round to the first frame: spin further (--spin-deg 450)")
    k, n, p1, p2 = best
    close_pair = (p1[:, 0], p2[:, 0]) if direction > 0 else (p2[:, 0], p1[:, 0])
    loop = pairs[:k] + [close_pair]
    gaps_in_loop = [g for g in gaps if g < k]
    hfov = solve_hfov_from_spin(loop, w)
    f = (w / 2) / math.tan(math.radians(hfov) / 2)
    steps = [math.degrees(yaw_from_matches(p[0], p[1], f, w / 2)) for p in pairs[:k] if p is not None]
    secs = float(recs[0].get("turn_secs") or 0) or None
    rate = (float(np.median(steps)) / secs) if secs else None
    print(f"loop closed at frame {k} ({n} matches back to frame 0); {len(gaps_in_loop)} of {k} steps had no "
          f"matches and count as typical steps{f' (frames {gaps_in_loop})' if gaps_in_loop else ''}")
    print(f"hfov = {hfov:.2f} deg   (vfov {2 * math.degrees(math.atan((h / 2) / f)):.1f} deg at {w}x{h})")
    print(f"yaw per step: median {np.median(steps):.2f} deg, spread {np.std(steps):.2f}"
          + (f"  -> standing turn rate {rate:.1f} deg/s (settings: navigation.standing_turn_deg_s)" if rate else ""))
    if direction < 0:
        print("NOTE: the spin turned the view LEFT although the RIGHT key was held")
    out = {"hfov_deg": round(hfov, 3), "width": recs[0]["w"], "height": recs[0]["h"],
           "spin_capture": folder.name, "standing_turn_deg_s": None if rate is None else round(rate, 2)}
    if save:
        save_cam(out)
    return dict(out, turn_direction="right" if direction > 0 else "LEFT (key inverted?)", loop_frame=k,
                loop_matches=n, gap_steps=len(gaps_in_loop), step_deg_median=round(float(np.median(steps)), 3),
                step_deg_spread=round(float(np.std(steps)), 3), frames=len(imgs))


def do_walk(folder: Path, save: bool = True) -> dict:
    cam_d = load_cam()
    if "hfov_deg" not in cam_d:
        raise CalibError("no FOV yet: run the spin calibration first")
    recs, imgs = load_frames(folder)
    # 28 Nov: at night the floor is near-black and ORB found nothing; local contrast fixes it
    clahe = cv2.createCLAHE(3.0, (8, 8))
    imgs = [clahe.apply(im) for im in imgs]
    h, w = imgs[0].shape
    cam = Camera(w, h, float(cam_d["hfov_deg"]))
    mask = np.zeros((h, w), np.uint8)
    mask[int(0.55 * h):int(0.97 * h), int(0.1 * w):int(0.9 * w)] = 255     # floor in front
    feats = [features(im, mask) for im in imgs]
    # unbroken runs of consecutive frame pairs with good floor matches
    runs, run_m, cur, cur_start, n_match = [], [], [], None, 0

    def close(i_end):
        nonlocal cur, cur_start
        if cur:
            a, b = recs[cur_start]["pos"], recs[i_end]["pos"]
            runs.append(cur)
            run_m.append(math.hypot(b[0] - a[0], b[1] - a[1]))
        cur, cur_start = [], None
    for i in range(len(imgs) - 1):
        good = recs[i]["pos"] and recs[i + 1]["pos"]
        p1, p2 = match(feats[i], feats[i + 1], ransac_px=2.0) if good else (None, None)
        if p1 is not None:
            ok = p2[:, 1] > p1[:, 1] + 1                     # walking forward: floor moves down
            p1, p2 = p1[ok], p2[ok]
        if p1 is None or len(p1) < 10:
            close(i)
            continue
        if cur_start is None:
            cur_start = i
        cur.append((p1[:, 1], p2[:, 1]))
        n_match += len(p1)
    close(len(imgs) - 1 if cur else 0)
    used = sum(len(r) for r in runs)
    if used < 3 or sum(run_m) < 6:
        raise CalibError(f"only {used} usable frame pairs ({sum(run_m):.1f} m): walk further on textured floor "
                 "(--steps 15, --walk-secs 0.8)")
    from jedai.perception.camera import solve_eye_height_chain
    eye, vh, res = solve_eye_height_chain(runs, run_m, cam.f, h)
    # Aliasing check (27 Nov): on a repeating floor (tiles) a step longer than about half a tile
    # matches the *next* tile, so the floor seems to move a fraction of the true step and the eye
    # height comes out several times too big (16.4 m from 6 m steps on the Coronet plaza). Every
    # pair aliases the same way, so the fit itself looks perfect: only plausibility catches it.
    if not (1.0 <= eye <= 2.5):
        raise CalibError(f"eye height {eye:.2f} m is not a person's: on a tiled floor that means the steps were "
                         "too long and the floor matched the next tile. Use short steps (--walk-secs 0.4, "
                         "about half a metre each) and more of them (--walk-steps 40)")
    print(f"{n_match} floor matches from {used} pairs in {len(runs)} run(s), {sum(run_m):.1f} m by HUD")
    print(f"eye height = {eye:.3f} m, horizon row = {vh:.1f}/{h} ({vh / h:.3f}), "
          f"pitch {math.degrees(math.atan((h / 2 - vh) / cam.f)):+.2f} deg, fit residual {res * 100:.1f}%")
    if res > 0.10:
        print("WARNING: matches disagree by over 10%: the floor isn't flat, or something moved")
    out = {"eye_height_m": round(eye, 4), "horizon_frac": round(vh / h, 4),
           "pitch_down_deg": round(math.degrees(math.atan((h / 2 - vh) / cam.f)), 2),
           "walk_capture": folder.name, "walk_residual": round(res, 4)}
    if save:
        save_cam(out)
    return dict(out, floor_matches=n_match, pairs=used, hud_metres=round(sum(run_m), 2))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["spin", "walk", "show"])
    ap.add_argument("folder", nargs="?")
    a = ap.parse_args()
    if a.what == "show":
        print(json.dumps(load_cam(), indent=2) if CAM_FILE.exists() else "no camera.json yet")
        return
    if not a.folder:
        sys.exit("give the capture folder")
    try:
        {"spin": do_spin, "walk": do_walk}[a.what](Path(a.folder))
    except CalibError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
