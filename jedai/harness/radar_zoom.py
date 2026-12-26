"""
Zoom the radar, and take its picture at every range (25 Dec).

At the usual 512 m the radar shows 7.5 m per pixel (measured: 28 pairs of pictures from Coronet, matched against the HUD
position). The people and creatures are on it, and when he's inside a building so is a dark blue outline round him:
the walls of the place, as far as nine pixels can tell. Closer in that would be a floor plan, read off the screen like
everything else. These are the pictures to find out with:

    python scripts/go.py radar               # every range from here down to the closest, then back to 512 m
    python scripts/go.py radar --leave 64    # and leave it there

Clicking the radar's own + and - changes nothing in the game. Pictures: data/live/radar/<time>/<range>m.png (the
radar, as it is) and screen.jpg (once, the whole screen), info.json (where he stood, which way he faced).
"""
from __future__ import annotations

import json
import re
import time

from .skills.datapad import ocr_boxes

PLUS, MINUS = (156, 1287), (156, 1411)       # the two buttons, on a 2560x1440 screen
AREA = (0, 1255, 200, 1440)                  # the radar with its buttons and the coordinates under it
LABEL = (45, 1378, 130, 1402)                # "512 m"
RANGES = (16, 32, 64, 128, 256, 512, 1024, 2048)


def _cut(frame, box):
    k = frame.shape[0] / 1440.0
    x0, y0, x1, y1 = (int(round(v * k)) for v in box)
    return frame[y0:y1, x0:x1]


def read_range(ocr, frame):
    """The range written on the radar in metres, or None."""
    import cv2
    if ocr is None:
        return None
    c = _cut(frame, LABEL)
    if c.size == 0:
        return None
    big = cv2.resize(c, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC)
    green = cv2.subtract(big[..., 1], cv2.max(big[..., 0], big[..., 2]))     # the letters are bright green
    for img in (cv2.merge([cv2.convertScaleAbs(green, alpha=1.8)] * 3), big):
        for text, _box in ocr_boxes(ocr, img):
            m = re.search(r"\d{2,4}", text.replace("o", "0").replace("l", "1").replace("s", "5"))
            if m and int(m.group()) in RANGES:
                return int(m.group())
    return None


def _click(runner, frame, at, sleep, wait=1.0):
    k = frame.shape[0] / 1440.0
    runner.keys.click(int(at[0] * k), int(at[1] * k))
    sleep(wait)
    return runner.screen.grab()


def _ocr(runner):
    return getattr(getattr(runner.hud, "waypoint_reader", None), "ocr", None)


def zoom_to(runner, metres: int, sleep=time.sleep, say=print, tries: int = 12):
    """Click until the radar says `metres`. Returns the range it ends on (None = never read).

    A read that comes back None is the OCR missing the label, not the radar stuck (Claude, 26 Dec:
    the 06:40 run stopped on the first miss and left the radar at an unknown zoom, while a --wild
    walk reads its rings at the usual 512 m). So a miss keeps clicking, aiming by the last range we
    could read; only two reads of the same number (a button that does nothing) or nothing ever read
    stops it."""
    ocr, frame = _ocr(runner), runner.screen.grab()
    now = read_range(ocr, frame)
    still, last = 0, now                          # last: the range we could read, to aim by
    for _ in range(tries):
        if now == metres:
            break
        ref = now if now is not None else last
        if ref is None:
            break                                    # never read anything: clicking blind is worse
        frame = _click(runner, frame, PLUS if ref > metres else MINUS, sleep)
        new = read_range(ocr, frame)
        still = still + 1 if new is not None and new == now else 0
        last = last if new is None else new        # a miss keeps the aim we had
        now = new
        if still >= 2:
            say(f"[radar] it stays at {now} m")
            break
    return now


def look(runner, settings, leave: int = 512, folder=None, sleep=time.sleep, say=print) -> dict:
    import cv2
    folder = folder or (getattr(settings, "live_dir", None) or settings.path("data_dir") / "live") / "radar" / time.strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    ocr = _ocr(runner)
    runner.keys.release_all()
    frame = runner.screen.grab()
    facing = getattr(runner, "facing", None)
    info = {"position": runner.read_position(), "planet": settings.raw.get("game", {}).get("planet"),
            "facing": facing(frame) if facing else None, "ranges": []}
    cv2.imwrite(str(folder / "screen.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
    last, same, clicks = None, 0, 0
    for n in range(8):
        now = read_range(ocr, frame)
        name = f"{now}m" if now else f"unread_{n}"
        if now is not None and now == last:
            same += 1
            if same >= 2:                    # two clicks and no change: this is the closest it goes
                break
        else:
            same = 0
            cv2.imwrite(str(folder / f"{name}.png"), _cut(frame, AREA))
            info["ranges"].append(now)
            say(f"[radar] {name}")
        last = now if now is not None else last
        frame = _click(runner, frame, PLUS, sleep)
        clicks += 1
    if last is None:                         # never read: as many clicks back as there were in
        for _ in range(clicks):
            frame = _click(runner, frame, MINUS, sleep, wait=0.5)
    info["left_at"] = zoom_to(runner, leave, sleep, say)
    (folder / "info.json").write_text(json.dumps(info, indent=1))
    say(f"[radar] ranges {info['ranges']}, left at {info['left_at']} m; pictures in {folder}")
    return {**info, "folder": str(folder)}
