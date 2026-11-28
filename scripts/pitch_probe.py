#!/usr/bin/env python3
"""
Find which key tilts the first-person camera up/down, and by how much (28 Nov, Marc: "we need to
get the tilt of the camera not looking at the ground"). The camera sits 22.5 deg down, so most of
every frame is floor and walls beyond ~8 m are a thin strip at the top.

    python scripts/pitch_probe.py                 # Numpad 5 reset, then Numpad 8 up / 2 down
    python scripts/pitch_probe.py --keys pageup pagedown --secs 0.2   # other keys

For each pair (A, B): frame, hold A, frame, hold B, frame. The vertical image shift between
frames (phase correlation, HUD masked) is the pitch change: atan(shift / focal length).
A pair that moves the view one way and back is a pitch control. Nothing else is touched.
Images go to data/vision/pitch_probe/<time>/ for review. Stand somewhere with texture ahead.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402,F401
import cv2  # noqa: E402
import numpy as np  # noqa: E402

PAIRS = [("num8", "num2")]          # SWG default: Numpad 8 pitch up, Numpad 2 down (Marc, 28 Nov)


def vshift(a, b, boxes):
    """Vertical shift (px, + = scene moved down = camera tilted up) from a to b."""
    from jedai.perception.camera import hud_mask
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float32)
    m = hud_mask(ga.shape[0], ga.shape[1], boxes).astype(np.float32)
    win = cv2.createHanningWindow(ga.shape[::-1], cv2.CV_32F) * m
    (dx, dy), resp = cv2.phaseCorrelate(ga * m, gb * m, win)
    return float(dy), float(dx), float(resp)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keys", nargs="*", help="pairs: up-key down-key [up-key down-key ...]")
    ap.add_argument("--secs", type=float, default=0.3)
    ap.add_argument("--no-zoom", action="store_true", help="already first person")
    a = ap.parse_args()
    pairs = PAIRS if not a.keys else list(zip(a.keys[0::2], a.keys[1::2]))

    from jedai.config import settings
    from jedai.navigation.runner import NavigationRunner
    from jedai.perception.camera import Camera
    r = NavigationRunner(settings)
    vcfg = dict(settings.raw.get("vision", {}) or {})
    boxes = vcfg.get("hud_mask_boxes") or []
    cam = Camera.load(settings.path("data_dir") / "vision" / "camera.json")
    out = settings.path("data_dir") / "vision" / "pitch_probe" / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    print("Switch to the game: starting in 5 s")
    time.sleep(5)
    if not a.no_zoom:
        r._vision_first_person(True)
    res = []
    try:
        # how far one second of each key tilts, and whether Numpad 5 (reset) gives a fixed start
        f0 = r.screen.grab()
        r.keys.tap("num5", 0.1)
        time.sleep(0.6)
        f1 = r.screen.grab()
        fpx = cam.resized(f0.shape[1], f0.shape[0]).f
        dy, dx, cf = vshift(f0, f1, boxes)
        res.append({"reset_num5_deg": round(math.degrees(math.atan2(dy, fpx)), 2), "conf": round(cf, 3)})
        cv2.imwrite(str(out / "reset_0.jpg"), cv2.resize(f0, (960, 540)))
        cv2.imwrite(str(out / "reset_1.jpg"), cv2.resize(f1, (960, 540)))
        print(f"numpad 5 (reset): view moved {res[-1]['reset_num5_deg']:+.2f} deg (+ = tilted up)")
        for up, down in pairs:
            if r.should_stop():
                break
            f0 = r.screen.grab()
            r.keys.tap(up, a.secs)
            time.sleep(0.4)
            f1 = r.screen.grab()
            r.keys.tap(down, a.secs)
            time.sleep(0.4)
            f2 = r.screen.grab()
            fpx = cam.resized(f0.shape[1], f0.shape[0]).f
            dy1, dx1, c1 = vshift(f0, f1, boxes)
            dy2, dx2, c2 = vshift(f1, f2, boxes)
            row = {"up": up, "down": down,
                   "up_deg": round(math.degrees(math.atan2(dy1, fpx)), 2), "up_dx_px": round(dx1, 1), "up_conf": round(c1, 3),
                   "down_deg": round(math.degrees(math.atan2(dy2, fpx)), 2), "down_dx_px": round(dx2, 1), "down_conf": round(c2, 3)}
            row["pitch_control"] = (abs(row["up_deg"]) > 1.0 and abs(row["down_deg"]) > 1.0
                                    and row["up_deg"] * row["down_deg"] < 0 and min(c1, c2) > 0.05)
            res.append(row)
            for i, f in enumerate((f0, f1, f2)):
                cv2.imwrite(str(out / f"{up}_{i}.jpg"), cv2.resize(f, (960, 540)))
            row["deg_per_s"] = round(abs(row["up_deg"]) / a.secs, 1) if a.secs else None
            print(f"{up:>7}/{down:<9} up {row['up_deg']:+6.2f} deg   down {row['down_deg']:+6.2f} deg"
                  f"   ~{row['deg_per_s']} deg/s   {'<- PITCH' if row['pitch_control'] else ''}")
    finally:
        (out / "report.json").write_text(json.dumps(res, indent=1))
        if not a.no_zoom:
            r._vision_first_person(False)
        r.shutdown()
    print(f"\nimages + report: {out}")


if __name__ == "__main__":
    main()
