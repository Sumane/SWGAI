"""
Check the depth -> blocked/clear cells pipeline in game, before it goes near D*.

Stand somewhere with obvious walls and open ground ahead, then (controller
running, game focused within the countdown):

    python scripts/depth_check.py                 # first person, hide HUD (Shift+Ctrl+H), grab, HUD back
    python scripts/depth_check.py --repeat 10     # a shot every 2 s while you walk about
    python scripts/depth_check.py --image shot.png --no-keys   # an existing screenshot
    python scripts/depth_check.py --columns --no-keys          # third person, HUD on: the depth hints view

--columns checks what the bot actually uses while driving (perception/depth_columns.py): one ray
per direction, green up to where the ground stops, a red tick at the obstacle's foot with its
distance. If the distances are off, adjust depth_hints.cam_height_m (all distances scale with it)
and depth_hints.horizon_frac (where the horizon sits) in config/settings.yaml.

For each shot it saves data/depth_checks/<time>.png:  frame | depth | bird's-eye
cells (green clear, red blocked, grey unknown; you are the dot at the bottom,
each square 5 m), and prints the grid. If walls show up at the wrong distance,
adjust --fov (field of view) and --eye (eye height): those two set the scale.

Needs Depth Anything V2 Small: either the depth_anything_v2 package in tools/experiments/depth/
plus <models_dir>/depth_anything_v2_vits.pth, or `pip install transformers` (downloads
depth-anything/Depth-Anything-V2-Small-hf once). See jedai/perception/depth_model.py.
"""
import _bootstrap  # noqa: F401

import argparse
import sys
import time
from pathlib import Path

import cv2

from jedai.config import settings
from jedai.perception import depth_grid as dg

ROOT = Path(__file__).resolve().parent.parent


def load_model(device, input_size=518):
    from jedai.perception.depth_model import DepthModel

    cfg = dict(settings.raw.get("depth_hints", {}) or {})
    cfg.update(device=device, input_size=input_size)
    m = DepthModel.from_settings(settings, cfg)
    if not m.load():
        sys.exit(f"Depth model didn't load: {m.error}")
    return m


def render_columns(frame, rel, rays, cfg):
    """The frame with one line per ray from the bottom centre: green = clear, red tick = obstacle."""
    import math

    import numpy as np

    from jedai.perception import depth_columns as dc

    c = dc._cfg(cfg)
    out = frame.copy()
    h, w = out.shape[:2]
    f = (w / 2) / math.tan(math.radians(c["hfov_deg"]) / 2)
    vh = c["horizon_frac"] * h
    cv2.line(out, (0, int(vh)), (w, int(vh)), (255, 255, 0), 1)
    x0, y0, x1, y1 = c["player_mask"]
    cv2.rectangle(out, (int(x0 * w), int(y0 * h)), (int(x1 * w), int(y1 * h)), (128, 128, 128), 1)
    for r in rays:
        u = int(w / 2 + f * math.tan(math.radians(r.angle_deg)))
        def row(d):                      # image row of ground d metres away
            return int(vh + c["cam_height_m"] * f / max(d, 0.1))
        top = row(r.clear_m)
        cv2.line(out, (u, int(c["rows"][1] * h)), (u, top), (60, 200, 60), 2)
        if r.blocked_at_m is not None:
            cv2.line(out, (u - 12, top), (u + 12, top), (40, 40, 230), 3)
            cv2.putText(out, f"{r.blocked_at_m:.0f}", (u - 10, top - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (40, 40, 230), 1)
    dn = (rel - rel.min()) / max(float(rel.max() - rel.min()), 1e-6)
    dv = cv2.applyColorMap((dn * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    dv = cv2.resize(dv, (w, h))
    small = 640
    a = cv2.resize(out, (small, int(h * small / w)))
    b = cv2.resize(dv, (small, int(h * small / w)))
    return np.hstack([a, b])


HUD_KEYS = list(settings.raw.get("game", {}).get("hud_toggle_keys", ["shift", "ctrl", "h"]))


def grab_without_hud(keys, screen, settle):
    """Shift+Ctrl+H (HUD off), grab, Shift+Ctrl+H (HUD back). The bot needs the HUD for everything else."""
    keys.tap_multi(HUD_KEYS)
    time.sleep(settle)
    frame = screen.grab()
    keys.tap_multi(HUD_KEYS)
    time.sleep(settle)
    return frame


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fov", type=float, default=60.0, help="horizontal field of view, degrees")
    ap.add_argument("--eye", type=float, default=1.7, help="eye height above the ground, metres")
    ap.add_argument("--pitch", type=float, default=0.0, help="camera pitch, degrees (+ = looking down)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--image", help="process this screenshot instead of grabbing")
    ap.add_argument("--no-keys", action="store_true", help="don't zoom to first person or toggle the HUD")
    ap.add_argument("--zoom-secs", type=float, default=2.0, help="how long to hold NUMPAD+ to reach first person")
    ap.add_argument("--settle", type=float, default=0.15, help="wait after the HUD toggle before grabbing")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--columns", action="store_true",
                    help="third person, HUD on: show the depth-hint rays the bot drives with")
    a = ap.parse_args()
    if a.columns:
        a.no_keys = True                    # no zoom, no HUD toggle: exactly what the bot sees

    out = settings.path("data_dir") / "depth_checks"
    out.mkdir(parents=True, exist_ok=True)
    model = load_model(a.device)

    keys = screen = None
    if not a.image:
        from jedai.control.channel import CommandChannel
        from jedai.control.keys import KeyClient
        from jedai.perception.screen import Screen
        screen = Screen.from_settings(settings)
        if not a.no_keys:
            keys = KeyClient(CommandChannel(settings.path("command_file")))
            print("Switch to the game: starting in 4 s...")
            time.sleep(4)
            keys.tap("add", a.zoom_secs)            # NUMPAD+ held: zoom into first person

    for n in range(a.repeat):
        if a.image:
            frame = cv2.imread(a.image)
        elif keys:
            frame = grab_without_hud(keys, screen, a.settle)
        else:
            frame = screen.grab()
        t0 = time.time()
        rel = model.infer(frame)
        if rel is None:
            sys.exit(f"Depth failed: {model.error}")
        if a.columns:
            from jedai.perception.depth_columns import column_rays
            cfg = dict(settings.raw.get("depth_hints", {}) or {})
            rays = column_rays(rel, cfg)
            ms = (time.time() - t0) * 1000
            name = out / f"{time.strftime('%Y%m%d_%H%M%S')}_{n:02d}_columns.png"
            cv2.imwrite(str(name), render_columns(frame, rel, rays, cfg))
            print(f"\n{name}  ({ms:.0f} ms)  {len(rays)} rays")
            for r in rays:
                what = f"blocked at {r.blocked_at_m:5.1f} m" if r.blocked_at_m is not None else f"clear to {r.clear_m:5.1f} m"
                print(f"  {r.angle_deg:+6.1f} deg  {what}")
            if n + 1 < a.repeat:
                time.sleep(a.interval)
            continue
        h, w = rel.shape
        f, cx, cy = dg.intrinsics(w, h, a.fov)
        fit = dg.fit_ground_scale(rel, f, cy, a.eye, a.pitch)
        if fit is None:
            print("Couldn't find the ground in the bottom middle of the view (wall right in front?)")
            continue
        pts = dg.depth_to_points(rel, *fit, f, cx, cy, a.eye, a.pitch)
        grid, rows, cols = dg.occupancy(*pts)
        ms = (time.time() - t0) * 1000
        name = out / f"{time.strftime('%Y%m%d_%H%M%S')}_{n:02d}.png"
        cv2.imwrite(str(name), dg.render(frame, rel, grid, rows, cols))
        print(f"\n{name}  ({ms:.0f} ms)  scale a={fit[0]:.2f} b={fit[1]:.2f}")
        sym = {dg.UNKNOWN: ".", dg.CLEAR: "o", dg.BLOCKED: "#"}
        for i in range(grid.shape[0] - 1, -1, -1):
            print(f"{rows[i + 1]:4.0f}m  " + " ".join(sym[int(c)] for c in grid[i]))
        print("       " + " ".join("^" if j == grid.shape[1] // 2 else " " for j in range(grid.shape[1])))
        if n + 1 < a.repeat:
            time.sleep(a.interval)


if __name__ == "__main__":
    main()
