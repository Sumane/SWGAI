#!/usr/bin/env python3
"""
Hand-driven UI steps on the game's display, for screens the bot has no skill for
(24 Dec: character creation on the new local server). Single steps, or a whole sequence with `run`.

    python tools/ui_step.py shot
    python tools/ui_step.py click 640 360        # pixel in the last saved picture
    python tools/ui_step.py double 640 360
    python tools/ui_step.py key ENTER
    python tools/ui_step.py type "Some Name"
    python tools/ui_step.py text                 # just list the words on screen
    python tools/ui_step.py run "text:next" "wait:3" "text:artisan" "text:next"

`run` does a whole sequence in one go (Marc: script it, stepping by hand is too slow). Steps:
text:WORDS (find them on screen by OCR and click them), click:X,Y  double:X,Y  key:K  type:T
hold:KEY,SECONDS (e.g. hold:RIGHT,2: the bot's turn-right key. Real keys in lower case: hold:right,2 = the
arrow, hold:num3,2 = number pad 3)  combo:KEY,KEY (together, e.g. combo:CTRL,o)
wait:SECONDS. It stops at the first text that isn't found. Afterwards it prints every word on
screen with its picture position, so there is usually no need to open the picture. Each step
that worked is appended to data/live/ui_step/steps.txt: the recipe for a proper skill.

Every step saves a picture (1280 px wide) to data/live/ui_step/ and prints its path. Click
positions are pixels in THAT picture; they are scaled to the real screen here.
Keys go through the running key controller, so F8 still stops everything. Refuses to run
while a go.py / find_entrance.py run is active. Never use `type` for a password: logging in
is the boot skill's job.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401

WIDTH = 1280


def to_screen(x, y, screen_w):
    """Picture pixel -> screen pixel."""
    k = screen_w / WIDTH
    return int(round(x * k)), int(round(y * k))


def find_words(boxes, want):
    """Centre of the text box that best matches `want` (exact, then containing it), or None."""
    want = want.strip().lower()
    for test in (lambda t: t.strip(" .[]|") == want, lambda t: want in t):
        for t, b in boxes:
            if test(t.lower()):
                return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
    return None


def parse_step(step):
    """'click:640,360' -> ('click', (640, 360)). Raises ValueError on anything unknown."""
    kind, _, arg = step.partition(":")
    if not arg:
        raise ValueError(step)
    if kind in ("click", "double"):
        x, y = arg.split(",")
        return kind, (int(x), int(y))
    if kind == "combo":
        return kind, tuple(arg.split(","))
    if kind == "hold":
        k, secs = arg.rsplit(",", 1)
        if not 0 < float(secs) <= 10:
            raise ValueError(step)
        return kind, (k, float(secs))
    if kind == "wait":
        return kind, float(arg)
    if kind in ("text", "key", "type"):
        return kind, arg
    raise ValueError(step)


def running(name):
    """Does this repo's own scripts/<name> run? (25 Dec: the second character's bot is not in our way.)"""
    from jedai.procs import scripts
    return bool(scripts(name))


_reader = None


def read_words(img):
    """[(text, (x0, y0, x1, y1))] in screen pixels."""
    global _reader
    from jedai.harness.skills.datapad import ocr_boxes
    if _reader is None:
        import easyocr
        try:
            _reader = easyocr.Reader(["en"], gpu=True, verbose=False)
            return ocr_boxes(_reader, img)
        except Exception:                      # the 3060 is shared: fall back to the CPU
            _reader = easyocr.Reader(["en"], gpu=False, verbose=False)
    return ocr_boxes(_reader, img)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wait", type=float, default=1.5, help="seconds before the picture")
    sub = ap.add_subparsers(dest="do", required=True)
    sub.add_parser("shot")
    sub.add_parser("text")
    for name in ("click", "double"):
        p = sub.add_parser(name)
        p.add_argument("x", type=int)
        p.add_argument("y", type=int)
    sub.add_parser("key").add_argument("key")
    sub.add_parser("type").add_argument("text")
    sub.add_parser("run").add_argument("steps", nargs="+")
    a = ap.parse_args(argv)

    import cv2

    from jedai.config import REPO_ROOT, settings
    from jedai.control.channel import CommandChannel
    from jedai.control.keys import KeyClient, load_turn_keys
    from jedai.perception.screen import Screen

    screen = Screen.from_settings(settings)
    out = REPO_ROOT / "data" / "live" / "ui_step"
    out.mkdir(parents=True, exist_ok=True)
    try:
        steps = {"shot": lambda: [], "text": lambda: [],
                 "click": lambda: [("click", (a.x, a.y))], "double": lambda: [("double", (a.x, a.y))],
                 "key": lambda: [("key", a.key)], "type": lambda: [("type", a.text)],
                 "run": lambda: [parse_step(x) for x in a.steps]}[a.do]()
    except ValueError as e:
        sys.exit(f"bad step: {e}")
    failed = None
    if steps:
        if running("go.py") or running("find_entrance.py"):
            sys.exit("a bot run is active: one at a time")
        if not running("run_controller.py"):
            sys.exit("the key controller isn't running: start scripts/run_controller.py")
        keys = KeyClient(CommandChannel(settings.path("command_file")), turn_keys=load_turn_keys(settings))
        h, w = screen.grab().shape[:2]
        if any(k in ("click", "double") and not (0 <= v[0] < WIDTH and 0 <= v[1] < h * WIDTH / w)
               for k, v in steps):
            sys.exit(f"a click is outside the {WIDTH} px wide picture")
        for kind, v in steps:
            if kind == "text":
                at = find_words(read_words(screen.grab()), v)      # screen pixels
                if at is None:
                    failed = v
                    break
                keys.click(*at)
            elif kind in ("click", "double"):
                for _ in range(2 if kind == "double" else 1):
                    keys.click(*to_screen(*v, w))
            elif kind == "combo":
                keys.combo(*v)
            elif kind == "hold":
                keys.tap(*v)
            elif kind == "key":
                keys.press(v)
            elif kind == "type":
                keys.type_text(v)
            time.sleep(v if kind == "wait" else a.wait)
            with open(out / "steps.txt", "a") as f:
                f.write(f"{kind}:{','.join(map(str, v)) if isinstance(v, tuple) else v}\n")

    img = screen.grab()
    h, w = img.shape[:2]
    path = out / f"{time.strftime('%Y%m%d_%H%M%S')}_{a.do}.jpg"
    cv2.imwrite(str(path), cv2.resize(img, (WIDTH, round(h * WIDTH / w)), interpolation=cv2.INTER_AREA))
    print(path)
    from jedai.perception.mouse_mode import pointer_mode
    if pointer_mode(img) is False:
        print("NOTE: the client is in mouse-look mode (no pointer): clicks on icons do nothing. Tap key:ALT")
    if a.do in ("run", "text"):
        for t, b in read_words(img):
            print(f"{(b[0] + b[2]) * WIDTH // (2 * w):5d},{(b[1] + b[3]) * WIDTH // (2 * w):<5d} {t}")
    if failed is not None:
        sys.exit(f"STOPPED: '{failed}' is not on the screen; the steps after it were not done")


if __name__ == "__main__":
    main()
