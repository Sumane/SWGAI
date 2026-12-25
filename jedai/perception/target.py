"""The target frame after TAB (proposal 25 Dec, docs/proposals/tar_blip.md; OFF by default).

When the runner presses the target key once (a ringed radar dot near, and he stands still), the game
shows who he has targeted. This reads what that frame says - name, colour, distance - so the run can
write it down beside the radar reading. The frame's place on the screen is NOT confirmed yet: the
first live shot of a real target will say (the proposal asks Claude to check it against a run
folder). v1 reads two strips (the top, then the left under it) and keeps whatever looks like a name
or a distance, so a wrong guess logs an empty reading instead of failing.
"""
from __future__ import annotations

import re

SIZE = (1440, 2560)                       # (h, w) of the frame, as everywhere in perception
STRIPS = ((0, 40, 2560, 190), (0, 190, 700, 380))   # (x0, y0, x1, y1); NOT CONFIRMED, see above


def due(seen, range_m, moved_m, since_s, cooldown_s) -> bool:
    """True when a ringed dot is within range_m, he has moved at most 2 m since the last sample and
    the cooldown has passed. Pure: the runner's gate, testable without a game (test_tar_blip)."""
    if not seen or not any(m <= range_m for _bearing, m in seen):
        return False
    return moved_m <= 2.0 and since_s >= cooldown_s


def read_target(frame, ocr) -> dict:
    """{'name', 'distance_m', 'color'} best effort from the target frame's strips. Every field stays
    None when nothing of that kind is read; the caller still logs the shot."""
    out = {"name": None, "distance_m": None, "color": None}
    if frame is None or ocr is None or getattr(frame, "shape", (0,))[:2] != SIZE:
        return out
    from ..harness.skills.datapad import ocr_boxes     # local: keeps perception free of skill imports
    boxes = []
    for x0, y0, x1, y1 in STRIPS:
        boxes += ocr_boxes(ocr, frame[y0:y1, x0:x1], x0, y0)
    for text, (bx1, by1, bx2, by2) in boxes:
        m = re.search(r"(\d+)\s*m\b", text)
        if m and out["distance_m"] is None:
            out["distance_m"] = float(m.group(1))
    named = next(((t, b) for t, b in boxes if re.fullmatch(r"[a-z][a-z'.\- ]{2,}", t)), None)
    if named is None:
        return out
    text, (bx1, by1, bx2, by2) = named
    out["name"] = text
    crop = frame[by1:by2 + 1, bx1:bx2 + 1]
    if crop.size:
        b, g, r = (crop[..., i].astype(int) for i in range(3))
        red = int(((r > 150) & (g < 100) & (b < 100)).sum())
        white = int(((r > 180) & (g > 180) & (b > 180)).sum())
        out["color"] = "red" if red > white else ("white" if white else None)
    return out