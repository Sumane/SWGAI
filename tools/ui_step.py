#!/usr/bin/env python3
"""
One hand-driven UI step on the game's display, for screens the bot has no skill for
(24 Dec: character creation on the new local server). Look, do ONE thing, look again.

    python tools/ui_step.py shot
    python tools/ui_step.py click 640 360        # pixel in the last saved picture
    python tools/ui_step.py double 640 360
    python tools/ui_step.py key ENTER
    python tools/ui_step.py type "Some Name"

Every step saves a picture (1280 px wide) to data/live/ui_step/ and prints its path. Click
positions are pixels in THAT picture; they are scaled to the real screen here.
Keys go through the running key controller, so F8 still stops everything. Refuses to run
while a go.py / find_entrance.py run is active. Never use `type` for a password: logging in
is the boot skill's job.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401

WIDTH = 1280


def to_screen(x, y, screen_w):
    """Picture pixel -> screen pixel."""
    k = screen_w / WIDTH
    return int(round(x * k)), int(round(y * k))


def running(pattern):
    return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wait", type=float, default=1.5, help="seconds before the picture")
    sub = ap.add_subparsers(dest="do", required=True)
    sub.add_parser("shot")
    for name in ("click", "double"):
        p = sub.add_parser(name)
        p.add_argument("x", type=int)
        p.add_argument("y", type=int)
    sub.add_parser("key").add_argument("key")
    sub.add_parser("type").add_argument("text")
    a = ap.parse_args(argv)

    import cv2

    from jedai.config import REPO_ROOT, settings
    from jedai.control.channel import CommandChannel
    from jedai.control.keys import KeyClient
    from jedai.perception.screen import Screen

    screen = Screen.from_settings(settings)
    if a.do != "shot":
        if running(r"python[0-9.]* .*scripts/(go|find_entrance)\.py"):
            sys.exit("a bot run is active: one at a time")
        if not running("run_controller.py"):
            sys.exit("the key controller isn't running: start scripts/run_controller.py")
        keys = KeyClient(CommandChannel(settings.path("command_file")))
        if a.do in ("click", "double"):
            h, w = screen.grab().shape[:2]
            if not (0 <= a.x < WIDTH and 0 <= a.y < h * WIDTH / w):
                sys.exit(f"({a.x}, {a.y}) is outside the {WIDTH} px wide picture")
            for _ in range(2 if a.do == "double" else 1):
                keys.click(*to_screen(a.x, a.y, w))
        elif a.do == "key":
            keys.press(a.key)
        else:
            keys.type_text(a.text)
        time.sleep(a.wait)

    img = screen.grab()
    h, w = img.shape[:2]
    out = REPO_ROOT / "data" / "live" / "ui_step"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{time.strftime('%Y%m%d_%H%M%S')}_{a.do}.jpg"
    cv2.imwrite(str(path), cv2.resize(img, (WIDTH, round(h * WIDTH / w)), interpolation=cv2.INTER_AREA))
    print(path)


if __name__ == "__main__":
    main()
