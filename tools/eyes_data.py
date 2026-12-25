#!/usr/bin/env python3
"""
What do his eyes see, with the right headings? (25 Dec) Runs the depth model over the saved scan pictures and writes
the 3D points of every frame, with the heading as it was believed then and as the radar in the picture shows it.
What can be learned from them is then worked out without the game or a GPU.

    python tools/eyes_data.py --since 2026-12-24_16 --out data/live/agent/eyes.npz

Needs the depth model, like a run. Changes nothing in the map. About 0.1 s a picture.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def main():
    import cv2
    import numpy as np

    from jedai.config import settings
    from jedai.navigation.vision_map import VisionMapper
    from jedai.perception.camera import hud_mask
    from jedai.perception.radar import RadarCompass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default="2026-12-24_16")
    ap.add_argument("--out", default="data/live/agent/eyes.npz")
    ap.add_argument("--step", type=int, default=8, help="every so many pixels of the depth picture")
    ap.add_argument("--range", type=float, default=16.0, help="points up to so many metres")
    ap.add_argument("--max-frames", type=int, default=4000)
    a = ap.parse_args()
    vm = VisionMapper.from_settings(settings, 1.0)
    vm.preload()
    radar = RadarCompass()
    pts, frames, why = [], [], {}
    for run in sorted(p for p in settings.path("debug_dir").iterdir() if p.is_dir() and p.name >= a.since):
        for d in sorted(run.glob("scan_*_frames")):
            if not (d / "scan.json").exists() or len(frames) >= a.max_frames:
                continue
            meta = json.loads((d / "scan.json").read_text())
            for f in meta["frames"]:
                img = cv2.imread(str(d / f["file"]))
                if img is None:
                    continue
                try:
                    depth = vm.depth.infer(img, vm.camera, mask_boxes=vm.boxes)
                except TypeError:
                    depth = vm.depth.infer(img, vm.camera)
                h = f["heading"]
                if isinstance(h, (list, tuple)):
                    h = math.degrees(math.atan2(h[0], h[1])) % 360.0
                b = radar.read(img)
                rec = [run.name, d.name, f["file"], *map(float, meta["pos"]), float("nan") if h is None else float(h),
                       float("nan") if b is None else float(b), 0, 0]
                if depth is None:
                    e = str(getattr(vm.depth, "error", None) or "no trusted floor")
                    why[e] = why.get(e, 0) + 1
                else:
                    depth = depth / vm.scale
                    hh, ww = depth.shape
                    r, up, fw, _, _ = vm.camera.resized(ww, hh).backproject(depth, step=a.step, mask=hud_mask(hh, ww, vm.boxes),
                                                                          max_range=a.range)
                    p = np.stack([np.ravel(r), np.ravel(up), np.ravel(fw)], 1)
                    p = p[np.isfinite(p).all(1) & (np.hypot(p[:, 0], p[:, 2]) <= a.range)]
                    rec[-2:] = [sum(len(q) for q in pts), len(p)]
                    pts.append(np.round(p * 100).astype(np.int16))
                frames.append(rec)
        print(f"{run.name}: {len(frames)} pictures so far", flush=True)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, points=np.concatenate(pts) if pts else np.zeros((0, 3), np.int16),
                        frames=np.array([json.dumps(r) for r in frames]))
    print(f"{len(frames)} pictures, {len(pts)} with depth, not used: {why}\nwrote {out} ({out.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
