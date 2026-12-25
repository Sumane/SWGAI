"""
A tour of the game's own windows: open each, take a picture, close it again (25 Dec).

Readers for the inventory, the character sheet and the skills need pictures of them, and there were none (CAPABILITIES P7:
"one recording each, then the reader"). Opening and closing a window changes nothing in the game. Used by
    python scripts/go.py tour
Pictures and texts: data/live/tour/<window>.jpg, .json.
"""
from __future__ import annotations

import json
import time

from .skills.converse import lines_of, new_texts
from .skills.datapad import ocr_boxes

# the client's own keys (SWG manual, "19. key commands"); the datapad's is Marc's setting and the same as the manual's
WINDOWS = {"inventory": ("CTRL", "i"), "character": ("CTRL", "c"), "skills": ("CTRL", "s")}


def tour(runner, settings, windows=None, folder=None, sleep=time.sleep, say=print) -> list[dict]:
    import cv2
    ocr = getattr(getattr(runner.hud, "waypoint_reader", None), "ocr", None)
    if ocr is None:
        say("[tour] no OCR")
        return []
    folder = folder or (getattr(settings, "live_dir", None) or settings.path("data_dir") / "live") / "tour"
    folder.mkdir(parents=True, exist_ok=True)
    region = settings.raw.get("harness", {}).get("screen_regions", {}).get("chat")
    keys, out = runner.keys, []
    keys.release_all()

    def look():
        frame = runner.screen.grab()
        h, w = frame.shape[:2]
        chat = [region[0] * w, region[1] * h, region[2] * w, region[3] * h] if region else None
        return frame, ocr_boxes(ocr, frame), chat

    for name in windows or WINDOWS:
        frame, before, chat = look()
        keys.combo(*WINDOWS[name])
        sleep(1.5)
        frame, after, chat = look()
        lines = lines_of(new_texts(before, after, frame.shape, chat))
        rec = {"window": name, "opened": len(lines) >= 3, "lines": lines, "picture": str(folder / f"{name}.jpg")}
        cv2.imwrite(rec["picture"], frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        (folder / f"{name}.json").write_text(json.dumps(lines, indent=0))
        if rec["opened"]:
            # the same key closes it; a window that's still there gets the Escape key, twice at most
            for how in (lambda: keys.combo(*WINDOWS[name]), lambda: keys.press("ESC"), lambda: keys.press("ESC")):
                how()
                sleep(1.0)
                f2, now, chat = look()
                left = lines_of(new_texts(before, now, f2.shape, chat))
                rec["closed"] = len(left) < max(3, len(lines) // 3)
                if rec["closed"]:
                    break
        say(f"[tour] {name}: " + (f"{len(lines)} lines, " + ("closed again" if rec.get("closed") else "STILL OPEN")
                                  if rec["opened"] else "didn't open"))
        for ln in lines[:40]:
            say(f"    {ln['box'][0]:>5},{ln['box'][1]:>5}  {ln['text']}")
        out.append(rec)
        if rec["opened"] and not rec.get("closed"):
            break                                    # don't pile windows on top of it
    return out
