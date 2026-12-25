#!/usr/bin/env python3
"""
What does he read off the screen, and how long does it take? The pixel reader (perception/pixel_font.py, 25 Dec) beside
the models it replaces. Looks only: no key, no click.

    python tools/read_hud.py                     the game, 10 pictures
    python tools/read_hud.py --pictures 30 --save data/live/agent/font
    python tools/read_hud.py some/*.png          full-size pictures from disk

A line per picture: coordinates and rows by the pixels, "|", the same by the models, and the milliseconds of both.
Where they differ the pixels are nearly always right: look at the picture (--save keeps those).
"""
from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def main():
    import cv2

    from jedai.config import settings
    from jedai.perception.hud import HudReader
    from jedai.perception.pixel_font import PixelHud
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--pictures", type=int, default=10)
    ap.add_argument("--save", default="")
    a = ap.parse_args()
    hud, px = HudReader.from_settings(settings), PixelHud()
    if a.files:
        frames = ((f, cv2.imread(f)) for f in a.files)
    else:
        from jedai.perception.screen import Screen
        cap = Screen.from_settings(settings)

        def live():
            for i in range(a.pictures):
                t = time.perf_counter()
                f = cap.grab()
                yield f"{i:02d} (grab {(time.perf_counter() - t) * 1000:.0f} ms)", f
                time.sleep(0.3)
        frames = live()
    ms, differ, n = {"pixels": [], "models": []}, 0, 0
    for name, f in frames:
        if f is None:
            print(name, "not a picture")
            continue
        n += 1
        t0 = time.perf_counter()
        c, rows = px.coords(f), px.rows(f)
        t1 = time.perf_counter()
        c2, old = hud.coords.read_by_model(f), list(hud.waypoint_reader.waypoints_by_model(f))
        t2 = time.perf_counter()
        ms["pixels"].append((t1 - t0) * 1000)
        ms["models"].append((t2 - t1) * 1000)
        mine = [r.distance for r in rows]
        theirs = [w.distance for w in sorted(old, key=lambda w: w.center[1])]
        diff = c != c2 or mine != theirs
        differ += diff
        print(f"{name}: {c} {[(r.distance, None if r.deg is None else round(r.deg)) for r in rows]} | {c2} "
              f"{[(w.name, w.distance, w.arrow) for w in old]}  {ms['pixels'][-1]:.1f} / {ms['models'][-1]:.0f} ms"
              f"{'   <-- DIFFERENT' if diff else ''}")
        if diff and a.save:
            os.makedirs(a.save, exist_ok=True)
            cv2.imwrite(os.path.join(a.save, f"differ_{time.strftime('%H%M%S')}_{n:02d}.png"), f)
    if n:
        mid = {k: sorted(v)[len(v) // 2] for k, v in ms.items()}
        print(f"\n{n} pictures, {differ} read differently; middle time: pixels {mid['pixels']:.1f} ms, models {mid['models']:.0f} ms")


if __name__ == "__main__":
    main()
