"""
Is the client in pointer mode or in mouse-look mode? (24 Dec)

In mouse-look, moving the mouse turns the camera and clicks on the HUD icons do nothing; left ALT
toggles it. Turning with the keys works in both (the 2 Dec runs were in either). In pointer mode the
radar shows its window frame: two bright cyan corner marks to its right (at 1280x720: x 80..82 with
the default layout, 85..87 with Marc's, y 636..710). In mouse-look they are gone. Checked on 44
screenshots from 29 Nov to 24 Dec.
"""
from __future__ import annotations

import time

import numpy as np

BOX = (79 / 1280, 634 / 720, 91 / 1280, 712 / 720)      # x0, y0, x1, y1 as fractions
MIN_FRAC = 0.06                                         # of the box that is the frame's cyan


def frame_cyan_fraction(frame) -> float:
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = BOX
    c = frame[int(y0 * h):int(round(y1 * h)), int(x0 * w):int(round(x1 * w))].astype(np.int16)
    if c.size == 0:
        return 0.0
    b, g, r = c[..., 0], c[..., 1], c[..., 2]
    return float(((b > 190) & (g > 190) & (r < 110)).mean())


def pointer_mode(frame) -> bool | None:
    """True = pointer mode, False = mouse-look, None = no HUD to tell from (radar not on screen)."""
    if frame_cyan_fraction(frame) >= MIN_FRAC:
        return True
    return False if radar_shown(frame) else None


def radar_shown(frame) -> bool:
    """The three coordinate boxes under the radar have teal borders whatever the mode."""
    h, w = frame.shape[:2]
    c = frame[int(711 / 720 * h):h, 0:int(88 / 1280 * w)].astype(np.int16)
    if c.size == 0:
        return False
    b, g, r = c[..., 0], c[..., 1], c[..., 2]
    return float(((b - r > 40) & (g - r > 30)).mean()) >= 0.25


def ensure_pointer_mode(screen, keys, sleep=time.sleep, log=print) -> bool | None:
    """Switch to pointer mode if the client is in mouse-look. True = in pointer mode now,
    False = it wouldn't switch, None = couldn't tell (nothing pressed)."""
    seen = pointer_mode(screen.grab())
    if seen is not False:
        return seen
    sleep(0.3)
    if pointer_mode(screen.grab()) is not False:        # one bad frame is not a reason to toggle
        return True
    log("[mouse] the client is in mouse-look mode: switching to the pointer (ALT)")
    keys.press("ALT")
    for _ in range(5):
        sleep(0.4)
        if pointer_mode(screen.grab()):
            return True
    keys.press("ALT")                                   # that did nothing useful: put it back
    log("[mouse] ALT didn't bring the pointer: menus may not work")
    return False
