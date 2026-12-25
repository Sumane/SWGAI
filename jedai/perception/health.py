"""
Health, action and mind off the three bars top left (25 Dec). Full bars of Sumane: 336, 432 and 480 pixels.
"""
from __future__ import annotations

import numpy as np

SIZE = (1440, 2560)
X0, X1 = 27, 635                        # where the bars begin, and how far they could reach
ROWS = ((24, 2), (32, 1), (40, 0))      # the middle row of each bar, and its colour channel (blue, green, red)


def bars(frame) -> tuple[int, int, int] | None:
    """(health, action, mind) in pixels of bar, or None if the bars aren't there."""
    if frame is None or frame.shape[:2] != SIZE:
        return None
    out = []
    for y, ch in ROWS:
        r = frame[y, X0:X1].astype(np.int16)
        other = np.maximum(r[:, (ch + 1) % 3], r[:, (ch + 2) % 3])
        lit = (r[:, ch] > 150) & (r[:, ch] - other > 70)
        n = int(np.argmin(lit)) if not lit.all() else len(lit)
        out.append(n)
    return tuple(out) if out[2] > 0 or out[1] > 0 else None


class Hurt:
    """Tells when he is being hurt: the health bar falls by `share` of its full length within a few seconds."""

    def __init__(self, share: float = 0.05, within_s: float = 4.0):
        self.share, self.within, self.full, self.seen = share, within_s, 0, []

    def look(self, frame, now: float) -> int | None:
        """Per cent of his health just lost (once per loss), or None."""
        b = bars(frame)
        if b is None or b[0] == 0:                      # (a window over the bar; dead is told by the clone window)
            return None
        self.full = max(self.full, b[0])
        self.seen = [(t, h) for t, h in self.seen if now - t <= self.within] + [(now, b[0])]
        lost = max(h for _t, h in self.seen) - b[0]
        if self.full and lost >= self.share * self.full:
            self.seen = [(now, b[0])]
            return round(100.0 * lost / self.full)
        return None
