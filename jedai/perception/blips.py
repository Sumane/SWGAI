"""
Who is on the radar (25 Dec, the first step of a sense of danger).

People and things are white dots. A few have a coloured ring round them, with a yellow dot inside: 3 in Bela Vistal, 4 or 5
round the port of Kaadara. The old manual says red is what can attack; whether each of these would is not known yet, in the
cities none of them has. So this only says where they are; the runs write it down beside his health (runner, event "blips"),
and that will tell which of them bite.

The radar is a true map, the way he faces is up: 7.5 m a pixel at a range of 512 m (harness/radar_zoom.py).
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .radar import CENTRE

M_PER_PX = 7.5 / 512.0                  # times the range written on the radar
HALF = 54                               # pixels from the middle to where the ring round the map begins
SIZE = (1440, 2560)


def _ring(inner: float, outer: float) -> np.ndarray:
    """+ on the ring, - in the middle and just outside; sums to 1 on a perfect ring, 0 on plain red."""
    n = int(math.ceil(outer)) + 1
    y, x = np.mgrid[-n:n + 1, -n:n + 1]
    d = np.hypot(x, y)
    on, off = ((d >= inner) & (d <= outer)).astype(np.float32), (d <= inner - 1.0).astype(np.float32)
    return on / on.sum() - off / max(1.0, off.sum())


# (the ring pulses: now a thin one, now a broad one)
KERNELS = [_ring(i, o) for i, o in ((3.2, 5.0), (3.2, 6.5), (4.5, 6.5), (5.5, 7.5), (5.5, 8.5), (3.2, 8.0))]


def ringed(frame, fit: float = 0.55) -> list[tuple[float, float]]:
    """[(right, up)] in pixels from the middle of the radar of every dot with a red ring."""
    if frame is None or frame.shape[:2] != SIZE:
        return []
    cx, cy = CENTRE
    x0, y0 = int(cx) - HALF - 8, int(cy) - HALF - 8
    p = frame[y0:y0 + 2 * HALF + 17, x0:x0 + 2 * HALF + 17].astype(np.int16)
    red = ((p[..., 2] > 170) & (p[..., 1] < 95) & (p[..., 0] < 95)).astype(np.float32)
    if red.sum() < 15:
        return []
    best = np.full(red.shape, -1.0, np.float32)
    for k in KERNELS:
        best = np.maximum(best, cv2.filter2D(red, cv2.CV_32F, k, borderType=cv2.BORDER_CONSTANT))
    out = []
    while True:
        _, top, _, (x, y) = cv2.minMaxLoc(best)
        if top < fit:
            return out
        best[max(0, y - 5):y + 6, max(0, x - 5):x + 6] = -1.0
        dx, dy = x0 + x - cx, cy - (y0 + y)
        if math.hypot(dx, dy) <= HALF:
            out.append((dx, dy))


def around(frame, facing_deg, range_m: float = 512.0, **kw) -> list[tuple[int, int]]:
    """[(bearing from north, metres)] of the ringed dots, nearest first. facing_deg: the way he faces."""
    if facing_deg is None:
        return []
    got = []
    for dx, dy in ringed(frame, **kw):
        got.append((round((facing_deg + math.degrees(math.atan2(dx, dy))) % 360.0), round(math.hypot(dx, dy) * M_PER_PX * range_m)))
    return sorted(got, key=lambda g: g[1])
