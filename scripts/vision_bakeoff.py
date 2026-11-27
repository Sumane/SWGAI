"""
Depth model bake-off on captured first-person frames (27 Nov 2026, docs/VISION_NAV_PLAN.md).
Offline: run it between bot runs, never during one (the 3060 is shared; AGENTS.md rule 9).

    python scripts/vision_bakeoff.py data/vision/captures/<walk...> data/vision/captures/<bump...>
    python scripts/vision_bakeoff.py <folders...> --backends da2_rel_ground da2_metric_indoor_s
    python scripts/vision_bakeoff.py <folders...> --points coronet

Needs data/vision/camera.json (scripts/vision_calibrate.py spin + walk) and `pip install transformers`.
Models download from Hugging Face on first use (Small ~100 MB, Base ~400 MB, Depth Pro ~2 GB).

For every backend it measures, with no hand labels:
  floor     Calibrated geometry says how far the floor is at every row below the horizon. Per frame:
            the median ratio model/geometry (scale; 1.00 = metric-correct), how steady that ratio
            is across frames (a steady wrong scale is one constant to fix; a wandering one is not),
            and the share of floor pixels within 10% once the frame's scale is fixed (shape).
            da2_rel_ground is fitted on that floor, so its floor numbers are ~perfect by
            construction: judge it on contact and the map.
  approach  THE 1:1 TEST (Marc, 27 Nov: 1 m in game = 1 m in the map). Any capture that walks
            straight into something and stops (`bump`, or a walk that ends stuck), a HUD position per
            frame. The distance to the obstacle in the path (from depth, floor scale divided out)
            must shrink metre for metre with the HUD distance still to go: slope 1.00 = true scale.
  contact   That distance at the stopped frame (how far the eye stops from the obstacle).
  walls     --contact X Z (places the character was physically stopped) and the nav DB's blocked
            marks near the walks: share of them with a vision wall within 1.5 m.
  map       All posed frames (walk / bump) fused into the occupancy grid, drawn from above with the
            nav DB's contact marks (green clear, red blocked, orange suspect) and --points. Walls
            should sit on the red marks and doorways should be white.
  speed     ms per frame at --width, and peak GPU memory.
Writes data/vision/bakeoff/<time>/report.md plus <backend>_map.png and <backend>_depth_<n>.png.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import _bootstrap  # noqa: F401
import cv2
import numpy as np

from jedai.config import settings
from jedai.navigation.occupancy import OccupancyGrid, render_topdown
from jedai.perception.camera import Camera, to_world
from jedai.perception.metric_depth import BACKENDS, MetricDepth, ground_band

POINTS = {   # handoff 25 Nov: player-known places (waypoints / world_points / walked), not planner output
    "coronet": [(-95, -4710, "terminal"), (-51, -4674, "N door"), (-47, -4718, "S opening"),
                (-118, -4693, "partition")],
}


def load_capture(folder: Path):
    recs = [json.loads(ln) for ln in open(folder / "frames.jsonl") if ln.strip()]
    for r in recs:
        r["_path"] = folder / r["file"]
    # a walk that ends stuck against something (the last positions stop changing) is an approach
    # with a known contact point, just like a bump capture
    posed = [r for r in recs if r.get("pos")]
    if len(posed) >= 4 and not any(r.get("contact") for r in recs):
        last = posed[-1]["pos"]
        k = len(posed) - 1
        while k > 0 and math.hypot(posed[k - 1]["pos"][0] - last[0], posed[k - 1]["pos"][1] - last[1]) < 0.5:
            k -= 1
        moved = math.hypot(posed[0]["pos"][0] - last[0], posed[0]["pos"][1] - last[1])
        # only steps long enough to always show on the whole-metre HUD count: 0.4 s steps often
        # read 0 m in open ground (27 Nov: a false "wall" in the middle of the plaza)
        step_secs = float(posed[-1].get("walk_secs") or 0)
        if len(posed) - k >= 2 and moved >= 3.0 and step_secs >= 0.8:
            posed[k]["contact"] = True                     # first frame standing at the obstacle
    # heading for walk / bump frames: the straight line the walk took (first -> contact or last)
    if recs and recs[0].get("mode") in ("walk", "bump") and len(posed) >= 2:
        end = next((r for r in posed if r.get("contact")), posed[-1])
        a, b = posed[0]["pos"], end["pos"]
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        if d >= 3.0:
            for r in recs:
                r["_heading"] = ((b[0] - a[0]) / d, (b[1] - a[1]) / d)
    return recs


def obstacle_ahead(depth, cam, half_width=0.75):
    """Horizontal distance to the nearest obstacle in the character's path (a 1.5 m wide corridor
    straight ahead, 0.35-2.2 m above the floor), from the depth. Works at any camera pitch,
    unlike the image centre (which is floor 4 m ahead at the game's 22 deg pitch). None if
    nothing is in the way as far as the depth reaches."""
    r, up, fw, _, _ = cam.backproject(depth, step=2, max_range=40)
    sel = (np.abs(r) < half_width) & (up > 0.35) & (up < 2.2)
    if sel.sum() < 20:
        return None
    return float(np.percentile(fw[sel], 5))


def depth_png(frame, depth, path, max_m=20.0):
    d = np.clip(np.nan_to_num(depth, posinf=max_m), 0, max_m) / max_m
    dv = cv2.applyColorMap(((1 - d) * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    h = depth.shape[0]
    fr = cv2.resize(frame, (int(frame.shape[1] * h / frame.shape[0]), h))
    dv = cv2.resize(dv, (fr.shape[1], h))
    cv2.imwrite(str(path), np.hstack([fr, dv]))


def nav_marks(x0, z0, x1, z1):
    try:
        from jedai.navigation.grid_db import NavDatabase, cell_to_world_centre

        res = int(settings.planner.get("resolution_m", 2))
        db = NavDatabase(str(settings.path("nav_db")), resolution=res)
        cells = db.get_cells_in_region(settings.planet, x0, x1, z0, z1)
        return [(cell_to_world_centre(c["cx"], res), cell_to_world_centre(c["cz"], res), c["state"]) for c in cells]
    except Exception as e:  # noqa: BLE001
        print(f"  (no nav DB marks: {e})")
        return []


def run_backend(name, frames, cam_full, a, out: Path):
    md = MetricDepth(name, device=a.device, input_width=a.width, settings=settings)
    if not md.load():
        return {"backend": name, "error": md.error}
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
    except Exception:  # noqa: BLE001
        torch = None
    ratios, shapes, contact, ms, focal = [], [], [], [], []
    approach = {}                          # approach capture -> [(pos, obstacle ahead m, contact?)]
    first_error = None
    raw_points = []                        # (depth, cam, pos, heading) for the scale-corrected map
    for i, r in enumerate(frames):
        frame = cv2.imread(str(r["_path"]))
        depth = md.infer(frame, cam_full)
        if depth is None:
            print(f"  {name}: frame {r['file']} failed: {md.error}")
            first_error = first_error or md.error
            if md.error and "out of memory" in md.error.lower():
                break
            md.error = None
            continue
        if i > 0:                          # the first call includes warm-up
            ms.append(md.last_ms)
        if md.last_focal_px:
            focal.append(md.last_focal_px * cam_full.width / depth.shape[1])
        h, w = depth.shape
        cam = cam_full.resized(w, h)
        if i in (0, len(frames) // 2, len(frames) - 1):
            depth_png(frame, depth, out / f"{name}_depth_{i:03d}.png")
        # floor scale of this frame (model metres / true metres on the floor in front)
        rf = None
        vs, us = ground_band(cam, h, w)
        geo = cam.ground_depth(vs.astype(np.float64))
        pred = depth[vs, us].astype(np.float64)
        ok = np.isfinite(geo) & np.isfinite(pred) & (pred > 0) & (geo < 30)
        if ok.sum() > 100 and not r.get("contact"):
            rf = float(np.median(pred[ok] / geo[ok]))
            ratios.append(rf)
            shapes.append(float(np.mean(np.abs(pred[ok] / (rf * geo[ok]) - 1) < 0.10)))
        # obstacle in the path, with the floor scale divided out (that's what the map will use)
        k = 1.0 / (rf or (float(np.median(ratios)) if ratios else 1.0))
        ahead = obstacle_ahead(depth * k, cam)
        if r.get("_approach") and r.get("pos"):
            approach.setdefault(str(r["_path"].parent), []).append((r["pos"], ahead, bool(r.get("contact"))))
        if r.get("contact"):
            contact.append(ahead)
        if r.get("pos") and r.get("_heading"):
            raw_points.append((depth, cam, r["pos"], r["_heading"]))
    peak = None
    if torch is not None and torch.cuda.is_available():
        peak = torch.cuda.max_memory_allocated() / 2**30
    md.unload()

    scale = float(np.median(ratios)) if ratios else 1.0
    # 1:1 check (Marc, 27 Nov: 1 m in game must be 1 m in the map). Walking straight at a wall,
    # the depth straight ahead must shrink metre for metre with the HUD distance still to go:
    # fit  depth = slope * hud_distance_to_contact + gap;  slope 1.00 = true scale, gap = how
    # far the eye stops from the wall.
    xs, ys = [], []
    for seq in approach.values():
        end = [p for p, _, c in seq if c]
        if not end:
            continue
        ex, ez = end[0]
        for p, d, c in seq:
            to_go = math.hypot(p[0] - ex, p[1] - ez)
            if d is not None and d < 25 and (c or to_go > 0.5):
                xs.append(to_go)
                ys.append(d)
    detail = [{"capture": Path(cap).name, "pos": p, "obstacle_ahead_m": None if d is None else round(d, 2),
               "contact": c} for cap, seq in approach.items() for p, d, c in seq]
    (out / f"{name}_approach.json").write_text(json.dumps(detail, indent=1))
    slope = gap = None
    if len(xs) >= 4 and (max(xs) - min(xs)) >= 3.0:
        A = np.stack([np.array(xs), np.ones(len(xs))], 1)
        (slope, gap), *_ = np.linalg.lstsq(A, np.array(ys), rcond=None)
        slope, gap = float(slope), float(gap)
    maps = {}
    for tag, k in (("raw", 1.0), ("scaled", 1.0 / scale)):
        g = OccupancyGrid()
        for depth, cam, pos, head in raw_points:
            rr, up, fw, _, _ = cam.backproject(depth * k, step=4, max_range=a.map_range)
            wx, wz, up = to_world(rr, up, fw, pos, head)
            g.integrate(wx, wz, up, pos)
        maps[tag] = g
    res = {
        "backend": name, "frames": len(frames),
        "floor_scale": None if not ratios else round(scale, 3),
        "scale_spread": None if len(ratios) < 2 else round(float(np.median(np.abs(np.log(np.array(ratios) / scale)))), 3),
        "floor_shape_10pct": None if not shapes else round(float(np.mean(shapes)), 3),
        "contact_m": [None if c is None else round(c, 2) for c in contact],
        "first_error": first_error,
        "approach_slope": None if slope is None else round(slope, 3),
        "approach_gap_m": None if gap is None else round(gap, 2),
        "ms_per_frame": None if not ms else round(float(np.median(ms)), 1),
        "peak_gpu_gb": None if peak is None else round(peak, 2),
        "depth_pro_hfov": None if not focal else round(2 * math.degrees(math.atan(cam_full.width / 2 / float(np.median(focal)))), 1),
        "_maps": maps, "_poses": [p[2] for p in raw_points],
    }
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+")
    ap.add_argument("--backends", nargs="+", default=["da2_rel_ground", "da2_metric_indoor_s",
                                                      "da2_metric_outdoor_s"], choices=BACKENDS,
                    help="depth_pro needs ~3.5 GB free on the 3060: not with llama-server running")
    ap.add_argument("--width", type=int, default=640, help="frames shrunk to this before the model")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--points", choices=sorted(POINTS), help="known places to draw on the maps")
    ap.add_argument("--margin", type=float, default=15.0, help="metres round the walked area in the maps")
    ap.add_argument("--map-range", type=float, default=15.0, help="trust depth out to here in the maps")
    ap.add_argument("--contact", type=float, nargs=2, action="append", metavar=("X", "Z"), default=[],
                    help="a place the character was physically stopped (wall check); repeatable")
    a = ap.parse_args()

    cam_file = settings.path("data_dir") / "vision" / "camera.json"
    if not cam_file.exists():
        raise SystemExit("no data/vision/camera.json: run scripts/vision_calibrate.py spin, then walk")
    cam_d = json.loads(cam_file.read_text())
    for k in ("hfov_deg", "eye_height_m"):
        if k not in cam_d:
            raise SystemExit(f"camera.json has no {k}: finish the calibration (spin, then walk)")
    frames = []
    for f in a.folders:
        recs = load_capture(Path(f))
        if any(r.get("contact") for r in recs):
            for r in recs:
                r["_approach"] = True
        frames += recs
    if not frames:
        raise SystemExit("no frames")
    cam = Camera(int(frames[0]["w"]), int(frames[0]["h"]), float(cam_d["hfov_deg"]),
                 float(cam_d["eye_height_m"]), float(cam_d.get("horizon_frac", 0.5)))
    out = settings.path("data_dir") / "vision" / "bakeoff" / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    print(f"{len(frames)} frames, camera hfov {cam.hfov_deg:.1f} eye {cam.eye_height_m:.2f} m -> {out}")

    results = []
    for b in a.backends:
        print(f"[{b}]")
        r = run_backend(b, frames, cam, a, out)
        if r.get("error"):
            print(f"  skipped: {r['error']}")
        results.append(r)

    # maps: one picture per backend (raw | scale-corrected), same box for all
    poses = [p for r in results for p in r.get("_poses", [])]
    pts = POINTS.get(a.points, [])
    if poses:                              # only points near the captures (another city: none)
        pts = [p for p in pts if min(math.hypot(p[0] - q[0], p[1] - q[1]) for q in poses) < 200]
        xs = [p[0] for p in poses] + [p[0] for p in pts]
        zs = [p[1] for p in poses] + [p[1] for p in pts]
        x0, x1 = min(xs) - a.margin, max(xs) + a.margin
        z0, z1 = min(zs) - a.margin, max(zs) + a.margin
        marks = nav_marks(x0, z0, x1, z1)
        # walls check: places the character was physically stopped must be walls in vision
        stops = [(x, z) for x, z, st in marks if st == 2] + [tuple(c) for c in a.contact]
        stops = [p for p in stops if min(math.hypot(p[0] - q[0], p[1] - q[1]) for q in poses) < 12]
        from jedai.navigation.occupancy import OCC
        for r in results:
            if "_maps" not in r:
                continue
            g = r["_maps"]["scaled"]
            hit = 0
            for x, z in stops:
                l, _, _ = g.window(x - 1.5, z - 1.5, x + 1.5, z + 1.5)
                hit += int((g.classify(l) == OCC).any())
            r["walls"] = f"{hit}/{len(stops)}" if stops else "-"
        for r in results:
            if "_maps" not in r:
                continue
            pics = [render_topdown(r["_maps"][t], x0, z0, x1, z1, marks=marks, points=pts,
                                   path=r["_poses"]) for t in ("raw", "scaled")]
            cv2.imwrite(str(out / f"{r['backend']}_map.png"), np.hstack(pics))

    lines = [f"# Depth bake-off {time.strftime('%Y-%m-%d %H:%M')}", "",
             f"Captures: {', '.join(Path(f).name for f in a.folders)} ({len(frames)} frames)  ",
             f"Camera: hfov {cam.hfov_deg:.2f} deg, eye {cam.eye_height_m:.3f} m, horizon {cam.horizon_frac:.3f}, "
             f"model input {a.width} px wide", "",
             "| backend | approach slope (1.00 = 1:1) | gap m | walls seen | floor scale (1.00 = metric) | scale spread | floor shape (within 10%) | contact depth m | ms/frame | GPU GB | notes |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if r.get("error"):
            lines.append(f"| {r['backend']} | - | - | - | - | - | - | - | - | - | failed: {r['error'][:80]} |")
            continue
        note = "fitted on floor (scale ~1 by construction)" if r["backend"] == "da2_rel_ground" else ""
        if r.get("depth_pro_hfov"):
            note += f"its own FOV estimate {r['depth_pro_hfov']} deg"
        c = r["contact_m"]
        if r.get("first_error"):
            note += f" errors: {r['first_error'][:120]}"
        lines.append(f"| {r['backend']} | {r['approach_slope']} | {r['approach_gap_m']} | {r.get('walls', '-')} | {r['floor_scale']} | {r['scale_spread']} | {r['floor_shape_10pct']} | "
                     f"{', '.join('-' if x is None else str(x) for x in c) if c else '-'} | {r['ms_per_frame']} | {r['peak_gpu_gb']} | {note} |")
    lines += ["", "Maps: `<backend>_map.png`, left raw, right with the floor scale divided out. "
              "Black = wall, white = open, grey = unseen; squares = nav DB contact marks; blue = the walk.",
              "", "How to read it (docs/VISION_NAV_PLAN.md step 3): pick the backend whose scale-corrected "
              "map puts walls on the red contact marks and keeps the walked doorways white, with a steady "
              "scale (spread under ~0.1) and contact under ~1.5 m."]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n{out}")


if __name__ == "__main__":
    main()
