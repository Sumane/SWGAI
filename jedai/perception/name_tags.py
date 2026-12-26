"""
Where the names of people in view stand, found by their pixels (26 Dec, deliver_29).

"Iki" stood 2 m in front of him and he saw nobody: the text finder overlooks three letters 10 pixels high. The game
writes names in pure white, one pixel sharp, on a dark rim. Nothing else in the picture looks like that: water, lamps and
walls are brighter in patches or blurred. This only says WHERE a name stands; reading it is the OCR's job.
"""
from __future__ import annotations

import numpy as np

SIZE = (1440, 2560)
REGION = (0.12, 0.08, 0.86, 0.72)        # no HUD, no chat


def find(frame) -> list[tuple[int, int, int, int]]:
    """Boxes (x0, y0, x1, y1) of the white names in view."""
    if frame is None or frame.shape[:2] != SIZE:
        return []
    import cv2
    h, w = SIZE
    x0, y0, x1, y1 = int(REGION[0] * w), int(REGION[1] * h), int(REGION[2] * w), int(REGION[3] * h)
    view = frame[y0:y1, x0:x1]
    low = cv2.cvtColor(view, cv2.COLOR_BGR2GRAY)
    # (white by its brightness, not by all three colours alike: a saved picture smears sunlit ground into the letters)
    white = (low >= 215) & (view.min(axis=2) >= 130)
    n, lab, st, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), connectivity=8)
    letter = (st[:, 2] <= 14) & (st[:, 3] <= 14) & (st[:, 4] <= 70)
    letter[0] = False
    letters = letter.astype(np.uint8)[lab]
    n, _, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(letters, np.ones((1, 11), np.uint8)), connectivity=8)
    out = []
    for x, y, bw, bh, _a in st[1:].tolist():
        if not (8 <= bh <= 15 and 16 <= bw <= 330):
            continue
        a, b = x + 5, x + bw - 5
        # with a rim of two pixels round them, to see how sharp they stand out
        ya, yb, xa, xb = max(0, y - 2), y + bh + 2, max(0, a - 2), b + 2
        text = letters[ya:yb, xa:xb]
        if int(text.sum()) < 18:
            continue
        rim = low[ya:yb, xa:xb][(cv2.dilate(text, np.ones((3, 3), np.uint8)) - text) > 0]
        if rim.size and float((rim < 170).mean()) >= 0.9:
            out.append((a + x0, y + y0, b + x0, y + bh + y0))
    return out
