#!/usr/bin/env python3
"""
Check the visual heading on captures (28 Nov), no game needed.

    python scripts/vision_yaw_check.py <spin capture> [<walk/bump capture> ...]

Spin: sums the per-step turns and finds the loop closure (the frame back where it started),
then prints the yaw_scale that makes the sum match (put it in vision.yaw_scale).
Walk / bump: no turn keys are pressed, so the summed turn is the drift (should be a few deg).
Uses vision.hud_mask_boxes and the current vision.yaw_scale from the settings.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import _bootstrap  # noqa: F401
import cv2

from jedai.config import settings
from jedai.perception.camera import Camera
from jedai.perception.visual_yaw import VisualYaw


def main():
    vcfg = dict(settings.raw.get("vision", {}) or {})
    cam = Camera.load(settings.path("data_dir") / "vision" / "camera.json")
    scale = float(vcfg.get("yaw_scale", 1.0))
    for arg in sys.argv[1:]:
        folder = Path(arg).expanduser()
        recs = [json.loads(ln) for ln in open(folder / "frames.jsonl") if ln.strip()]
        mode = recs[0].get("mode") if recs else "?"
        vy = VisualYaw(cam, mask_boxes=[], yaw_scale=scale)    # captures are HUD-off
        feats = [vy._prep(cv2.imread(str(folder / r["file"]))) for r in recs]
        steps = [vy.yaw_between(feats[i], feats[i + 1]) for i in range(len(feats) - 1)]
        ok = [math.degrees(s) for s in steps if s is not None]
        print(f"\n{folder.name} ({mode}): {len(ok)}/{len(steps)} steps measured, "
              f"sum {sum(ok):.1f} deg (yaw_scale {scale})")
        if mode == "spin" and ok:
            best = None
            for k in range(5, len(feats)):
                y = vy.yaw_between(feats[0], feats[k])
                if y is None:
                    continue
                summed = sum(math.degrees(s) for s in steps[:k] if s is not None)
                true = 360.0 + math.degrees(y)
                if abs(summed - true) < 60 and (best is None or abs(math.degrees(y)) < abs(best[2])):
                    best = (k, summed, math.degrees(y), true)
            if best:
                k, summed, y, true = best
                print(f"  loop closure at frame {k}: summed {summed:.1f} deg, really {true:.1f} deg "
                      f"-> yaw_scale {scale * true / summed:.4f}")
            else:
                print("  no loop closure found (spin less than 360 deg?)")
        elif ok:
            print(f"  drift {sum(ok):+.1f} deg over {len(ok)} steps (no turn keys: should be within a few deg)")


if __name__ == "__main__":
    main()
