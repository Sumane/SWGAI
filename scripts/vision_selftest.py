"""
One command that checks everything vision calibration needs, in order, and saves the evidence
in one folder for review (27 Nov 2026). Run it from wherever the character stands; indoors is fine.

    python scripts/vision_selftest.py            # checks + spin calibration
    python scripts/vision_selftest.py --walk     # also a straight walk (needs >= 10 m clear ahead)
    python scripts/vision_selftest.py --walk-only --face-deg -159   # turn first, then just the walk
    python scripts/vision_selftest.py --walk-only --auto-aim        # find the clearest way, then walk

Before: game in the world, controller running (`python scripts/go.py boot`), no go.py run active,
character on foot. Don't touch anything while it runs (about 2 minutes). F8 stops it.

Every check writes PASS / FAIL / WARN with numbers; a FAIL that makes later checks meaningless
stops the run, and the character is always left with the HUD on, in third person.
Output: data/vision/selftest/<time>/
  report.md, report.json         the results
  01_third_person.jpg            starting view (1280 wide)
  02_first_person_hud.jpg        after zooming in, HUD on
  03_first_person_nohud.jpg      HUD hidden (must show no HUD at all)
  04_hud_diff.png                what the HUD toggle changed, boxed (= vision.hud_mask_boxes)
  05_turn_right.jpg / 06_turn_left.jpg   before | after a short turn, with feature motion arrows
  07_spin_sheet.jpg              every spin frame, numbered
  the spin (and walk) captures go to data/vision/captures/ as usual, full size.
Does NOT write data/vision/camera.json: the results are reviewed first, then saved with
`python scripts/vision_selftest.py --save <selftest folder>`.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
import traceback
from pathlib import Path

import _bootstrap  # noqa: F401
import cv2
import numpy as np

from jedai.config import settings

H = settings.raw.get("harness", {}) or {}
HUD_KEYS = list(settings.raw.get("game", {}).get("hud_toggle_keys", ["shift", "ctrl", "h"]))
OUT_ROOT = settings.path("data_dir") / "vision" / "selftest"


class Stop(Exception):
    pass


class Report:
    def __init__(self, out: Path):
        self.out, self.items, self.t0 = out, [], time.time()

    def add(self, name, status, **data):
        self.items.append({"check": name, "status": status, "t": round(time.time() - self.t0, 1), **data})
        extra = ", ".join(f"{k}={v}" for k, v in data.items() if k != "note")
        print(f"[{status:4}] {name}: {extra}" + (f"  ({data['note']})" if data.get("note") else ""))
        self.write()

    def write(self):
        (self.out / "report.json").write_text(json.dumps(self.items, indent=2, default=str))
        lines = [f"# Vision self-test {self.out.name}", "", "| # | check | status | data |", "|---|---|---|---|"]
        for i, it in enumerate(self.items, 1):
            d = {k: v for k, v in it.items() if k not in ("check", "status", "t")}
            lines.append(f"| {i} | {it['check']} | **{it['status']}** | {json.dumps(d, default=str)[:400]} |")
        (self.out / "report.md").write_text("\n".join(lines) + "\n")


def small(img, w=1280):
    return cv2.resize(img, (w, int(img.shape[0] * w / img.shape[1])), interpolation=cv2.INTER_AREA)


def save(out, name, img):
    cv2.imwrite(str(out / name), small(img), [cv2.IMWRITE_JPEG_QUALITY, 85])


def gray_small(img, w=1280):
    return cv2.cvtColor(small(img, w), cv2.COLOR_BGR2GRAY)


def hud_boxes(on, off, min_area=0.0015):
    """Screen regions that change when the HUD is hidden -> [[x0, y0, x1, y1] fractions]."""
    a, b = gray_small(on, 640), gray_small(off, 640)
    d = (cv2.absdiff(a, b) > 25).astype(np.uint8)
    d = cv2.morphologyEx(d, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    d = cv2.dilate(d, np.ones((5, 5), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(d)
    h, w = d.shape
    boxes = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area >= min_area * w * h:
            boxes.append([round(float(x) / w, 3), round(float(y) / h, 3), round(float(x + bw) / w, 3), round(float(y + bh) / h, 3)])
    vis = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    vis[d > 0] = (0.5 * vis[d > 0] + [0, 0, 120]).astype(np.uint8)
    for x0, y0, x1, y1 in boxes:
        cv2.rectangle(vis, (int(x0 * w), int(y0 * h)), (int(x1 * w), int(y1 * h)), (0, 255, 255), 2)
    return boxes, float(d.mean()), vis


def motion(before, after, out_path):
    """Median horizontal feature shift (px at 1280 wide) between two frames, with a picture."""
    from vision_calibrate import features, match

    a, b = gray_small(before), gray_small(after)
    p1, p2 = match(features(a), features(b))
    pic = np.hstack([cv2.cvtColor(a, cv2.COLOR_GRAY2BGR), cv2.cvtColor(b, cv2.COLOR_GRAY2BGR)])
    if p1 is None:
        cv2.imwrite(str(out_path), small(pic, 1600))
        return None, 0
    for (x1, y1), (x2, y2) in list(zip(p1, p2))[::max(1, len(p1) // 60)]:
        cv2.arrowedLine(pic, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 0), 2, tipLength=0.3)
    cv2.imwrite(str(out_path), small(pic, 1600))
    return float(np.median(p2[:, 0] - p1[:, 0])), len(p1)


def sheet(folder: Path, out_path: Path, cols=6):
    recs = [json.loads(ln) for ln in open(folder / "frames.jsonl") if ln.strip()]
    tiles = []
    for r in recs:
        im = cv2.resize(cv2.imread(str(folder / r["file"])), (320, 180))
        cv2.putText(im, r["file"][:4], (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
        tiles.append(im)
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
    cv2.imwrite(str(out_path), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 80])


def run(a, rep: Report):
    from jedai.control.channel import CommandChannel
    from vision_capture import Rig

    # 1. nothing else driving the game
    out = subprocess.run(["pgrep", "-af", "scripts/go.py"], capture_output=True, text=True).stdout.strip()
    if out:
        rep.add("no other bot run", "FAIL", running=out[:200])
        raise Stop("a go.py run is active")
    rep.add("no other bot run", "PASS")

    # 2. controller answers
    ch = CommandChannel(settings.path("command_file"))
    ok = ch.write({"cmd": "RELEASE_ALL"}) and ch.wait_for_idle(3.0)
    rep.add("controller answers", "PASS" if ok else "FAIL",
            note=None if ok else "start it: python scripts/go.py boot")
    if not ok:
        raise Stop("controller")

    ns = argparse.Namespace(mode="spin", label="selftest", settle=0.3, stop_settle=0.5, stay_first_person=False)
    r = Rig(ns)
    a._rig = r

    # 3. the screen is the game, not black
    f0 = r.screen.grab()
    save(rep.out, "01_third_person.jpg", f0)
    mean = float(f0.mean())
    rep.add("screen grab", "PASS" if mean > 15 else "FAIL", size=f"{f0.shape[1]}x{f0.shape[0]}",
            mean_brightness=round(mean, 1), note=None if mean > 15 else "black frame: sandboxed session?")
    if mean <= 15:
        raise Stop("black screen")

    # 4. HUD position: three reads should agree (standing still)
    reads = [r.pos(tries=2) for _ in range(3)]
    good = [p for p in reads if p]
    spread = None if len(good) < 2 else max(math.hypot(p[0] - good[0][0], p[1] - good[0][1]) for p in good)
    st = "PASS" if len(good) == 3 and spread is not None and spread <= 1.0 else ("WARN" if good else "FAIL")
    rep.add("HUD position reads", st, reads=reads, spread_m=spread)
    start = good[0] if good else None

    # 5. first person
    r.first_person()
    f1 = r.screen.grab()
    save(rep.out, "02_first_person_hud.jpg", f1)
    _, frac_view, _ = hud_boxes(f0, f1)
    rep.add("first person zoom", "PASS" if frac_view > 0.2 else "WARN", view_changed_frac=round(frac_view, 3),
            note="view barely changed: still third person?" if frac_view <= 0.2 else "check 02 vs 01")

    # 6. HUD toggle: hidden, then back
    r.hud(False)
    f2 = r.screen.grab()
    save(rep.out, "03_first_person_nohud.jpg", f2)
    boxes, frac, vis = hud_boxes(f1, f2)
    cv2.imwrite(str(rep.out / "04_hud_diff.png"), vis)
    r.hud(True)
    back = r.pos(tries=3)
    st = "PASS" if boxes and 0.005 < frac < 0.5 and back else "FAIL"
    rep.add("HUD toggle", st, boxes=boxes, changed_frac=round(frac, 3), coords_after_toggle_back=back,
            note=None if st == "PASS" else "nothing changed (keys?) or the HUD didn't come back")
    if st == "FAIL":
        raise Stop("HUD toggle")

    if a.walk_only:
        import vision_calibrate as vc
        cam = vc.load_cam()
        if "hfov_deg" not in cam:
            raise Stop("--walk-only needs the spin FOV in camera.json")
        a._spin = {"hfov_deg": cam["hfov_deg"]}
        if a.face_deg:
            rate = float(cam.get("standing_turn_deg_s") or settings.nav.get("standing_turn_deg_s", 42))
            key = "RIGHT" if a.face_deg > 0 else "LEFT"
            r.keys.tap(key, abs(a.face_deg) / rate)
            time.sleep(0.8)
            rep.add("face", "PASS", turned=key, deg=a.face_deg, secs=round(abs(a.face_deg) / rate, 2))
        if a.auto_aim:
            rate = float(cam.get("standing_turn_deg_s") or settings.nav.get("standing_turn_deg_s", 42))
            aim(a, rep, r, rate)
        save(rep.out, "07_walk_start_view.jpg", r.screen.grab())
        walk_check(a, rep, r, start)
        return

    # 7. turn direction: RIGHT should move the scene left (feature dx < 0), LEFT the other way
    r.hud(False)
    turns = {}
    for key, name in (("RIGHT", "05_turn_right.jpg"), ("LEFT", "06_turn_left.jpg")):
        b = r.screen.grab()
        r.keys.tap(key, a.turn_secs)
        time.sleep(0.5)
        c = r.screen.grab()
        dx, n = motion(b, c, rep.out / name)
        turns[key] = (dx, n)
    rdx, ldx = turns["RIGHT"][0], turns["LEFT"][0]
    if rdx is None or ldx is None:
        st, note = "FAIL", "no feature matches across a short turn: blank wall in view?"
    elif rdx < -5 and ldx > 5:
        st, note = "PASS", "RIGHT turns right (scene moves left)"
    elif rdx > 5 and ldx < -5:
        st, note = "WARN", "RIGHT turns the view LEFT: check keys.RIGHT / right_turn_sign"
    else:
        st, note = "WARN", "turn too small to tell: raise --turn-secs"
    rep.add("turn direction", st, right_dx_px=rdx, left_dx_px=ldx, matches=[turns["RIGHT"][1], turns["LEFT"][1]],
            turn_secs=a.turn_secs, note=note)
    if rdx is None:
        raise Stop("turn")

    # 8. spin: enough frames to pass 360 at the observed turn speed (provisional 60 deg FOV guess)
    px_per_deg = 1280 / 60.0
    est_step = abs(rdx) / px_per_deg if rdx else 10.0
    est_step = max(3.0, min(est_step, 30.0))
    steps = int(math.ceil(a.spin_deg / est_step))
    r.n = 0                                  # the rig's own capture folder (…_spin_selftest)
    r.a.mode = "spin"
    for i in range(steps + 1):
        r.frame(start, i, turn_secs=a.turn_secs)
        if i < steps:
            r.keys.tap("RIGHT", a.turn_secs)
            time.sleep(0.5)
    r.log.flush()
    sheet(r.out, rep.out / "07_spin_sheet.jpg")
    r.hud(True)
    end = r.pos()
    moved = None if not (start and end) else round(math.hypot(end[0] - start[0], end[1] - start[1]), 2)
    rep.add("spin capture", "PASS" if (moved is None or moved < 1.5) else "WARN", folder=r.out.name,
            frames=steps + 1, est_step_deg=round(est_step, 1), moved_m=moved,
            note="the character moved during the spin (bumped by an NPC?)" if moved and moved >= 1.5 else None)

    # 9. FOV from the spin (no camera.json written)
    import vision_calibrate as vc
    try:
        res = vc.do_spin(r.out, save=False)
        hf = res["hfov_deg"]
        st = "PASS" if 40 <= hf <= 110 and res["step_deg_spread"] < 2.0 else "WARN"
        if res.get("gap_steps", 0) > 0.3 * res["loop_frame"]:
            st = "WARN"                                    # many blank-wall steps: rerun somewhere open
        rep.add("FOV from spin", st, **res)
        a._spin = res
    except Exception as e:  # noqa: BLE001
        rep.add("FOV from spin", "FAIL", error=f"{type(e).__name__}: {e}")
        a._spin = None
    if a.walk:
        walk_check(a, rep, r, start)

def aim(a, rep, r, rate, step_deg=30.0, probe_secs=0.8):
    """
    Find the clearest straight line from here by feel: at every 30 deg, a short forward probe;
    the HUD says how far it really got. Then face the best one. Moves the character a few metres.
    (A run into a wall goes nowhere, sliding along one goes a little: the open way goes furthest.)
    """
    probes = []
    n = int(round(360 / step_deg))
    for j in range(n):
        p0 = r.pos(tries=2)
        r.keys.tap("FORWARD", probe_secs)
        time.sleep(0.6)
        p1 = r.pos(tries=2)
        d = None if not (p0 and p1) else math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        probes.append({"deg": j * step_deg, "moved_m": None if d is None else round(d, 1),
                       "dir": None if not d else round(math.degrees(math.atan2(p1[0] - p0[0], p1[1] - p0[1])) % 360)})
        r.keys.tap("RIGHT", step_deg / rate)
        time.sleep(0.4)
    good = [p for p in probes if p["moved_m"] is not None]
    if not good:
        rep.add("auto aim", "FAIL", probes=probes, note="no HUD reads during the probes")
        return
    best = max(good, key=lambda p: p["moved_m"])
    turn = best["deg"] if best["deg"] <= 180 else best["deg"] - 360
    if turn:
        r.keys.tap("RIGHT" if turn > 0 else "LEFT", abs(turn) / rate)
        time.sleep(0.6)
    top = sorted(p["moved_m"] for p in good)[-1]
    rep.add("auto aim", "PASS" if top >= 2.0 else "WARN", best=best, probes=probes,
            note=None if top >= 2.0 else "no direction moved 2 m in a probe: boxed in?")


def walk_check(a, rep, r, start):
    import vision_calibrate as vc
    if not a._spin:
        rep.add("walk calibration", "SKIP", note="needs the spin FOV")
    else:
        r.n = 0
        r.out = settings.path("data_dir") / "vision" / "captures" / f"{time.strftime('%Y%m%d_%H%M%S')}_walk_selftest"
        r.out.mkdir(parents=True, exist_ok=True)
        r.log.close()
        r.log = open(r.out / "frames.jsonl", "a")
        r.a.mode = "walk"
        from vision_capture import run_walk
        run_walk(r, argparse.Namespace(steps=a.walk_steps, walk_secs=a.walk_secs))
        r.log.flush()
        sheet(r.out, rep.out / "08_walk_sheet.jpg")
        cam_backup = vc.load_cam()
        try:
            vc.CAM_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = dict(cam_backup, hfov_deg=a._spin["hfov_deg"])
            vc.CAM_FILE.write_text(json.dumps(tmp))           # do_walk reads the FOV from here
            res = vc.do_walk(r.out, save=False)
            st = "PASS" if 1.2 <= res["eye_height_m"] <= 2.2 and res["walk_residual"] < 0.10 else "WARN"
            rep.add("eye height from walk", st, **res)
            a._walk = res
        except Exception as e:  # noqa: BLE001
            rep.add("eye height from walk", "FAIL", error=f"{type(e).__name__}: {e}")
        finally:
            if cam_backup:
                vc.CAM_FILE.write_text(json.dumps(cam_backup, indent=2))
            elif vc.CAM_FILE.exists():
                vc.CAM_FILE.unlink()


def do_save(folder: Path):
    """Write the reviewed self-test results into data/vision/camera.json."""
    import vision_calibrate as vc

    items = json.loads((folder / "report.json").read_text())
    upd = {}
    for it in items:
        if it["check"] == "FOV from spin" and it["status"] in ("PASS", "WARN") and "hfov_deg" in it:
            upd.update({k: it[k] for k in ("hfov_deg", "width", "height", "spin_capture", "standing_turn_deg_s")})
        if it["check"] == "eye height from walk" and "eye_height_m" in it:
            upd.update({k: it[k] for k in ("eye_height_m", "horizon_frac", "walk_capture", "walk_residual")})
    if not upd:
        sys.exit("nothing to save in that report")
    vc.save_cam(upd)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--walk", action="store_true", help="also calibrate eye height (needs 10+ m clear ahead)")
    ap.add_argument("--walk-only", action="store_true",
                    help="skip the turn/spin checks; walk with the FOV already in camera.json")
    ap.add_argument("--face-deg", type=float, default=0.0,
                    help="--walk-only: first turn this many degrees on the spot (+ right, - left)")
    ap.add_argument("--auto-aim", action="store_true",
                    help="--walk-only: probe 12 directions with short forward steps, face the clearest")
    ap.add_argument("--walk-steps", type=int, default=8)
    ap.add_argument("--walk-secs", type=float, default=0.5)
    ap.add_argument("--turn-secs", type=float, default=0.3)
    ap.add_argument("--spin-deg", type=float, default=450.0)
    ap.add_argument("--save", metavar="SELFTEST_FOLDER", help="after review: write its results to camera.json")
    a = ap.parse_args()
    if a.save:
        do_save(Path(a.save))
        return
    out = OUT_ROOT / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    rep = Report(out)
    a._rig = None
    try:
        run(a, rep)
    except Stop as e:
        rep.add("stopped", "FAIL", why=str(e))
    except KeyboardInterrupt as e:
        rep.add("stopped", "FAIL", why=f"interrupted {e}")
    except Exception as e:  # noqa: BLE001 - always leave the game usable and the evidence saved
        rep.add("crashed", "FAIL", error=f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-1500:])
    finally:
        if a._rig is not None:
            try:
                a._rig.close()
            except Exception:  # noqa: BLE001
                pass
    fails = sum(1 for it in rep.items if it["status"] == "FAIL")
    print(f"\nSELFTEST {'OK' if not fails else f'{fails} FAIL'}: {out}")


if __name__ == "__main__":
    main()
