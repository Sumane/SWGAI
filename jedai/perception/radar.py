"""
The radar as a compass (25 Dec).

The ring round the radar (bottom left) turns with him: a triangle marks north, a knob south, bars east and west. So the
way he faces is on every single picture, to about two degrees, and nothing here had ever read it. Until now the heading
was worked out: from the last metres walked, from how long a turn key was held, from the waypoint's arrow (45 degrees
wide), from the picture's own movement. In the pictures of old runs that was up to 100 degrees off (24 Dec 18:02), with
dead turn keys 150 (24 Dec 12:12), and 5 to 16 degrees in a good one.

How: the ring is unrolled into a strip (angle by radius) and laid over a stored strip whose north is at 0
(jedai/data/radar_ring.npy, the mean of 75 pictures). The shift that fits best is where north is on the ring.
What lies under the see-through ring doesn't matter: fit 0.57 to 0.8 at the right place, 0.2 to 0.4 at the next best; 0.3 at most where there is no radar.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

TEMPLATE = Path(__file__).resolve().parents[1] / "data" / "radar_ring.npy"
CENTRE = (87.5, 1351.0)              # of the ring, on a 2560x1440 screen
RADII = (55.0, 70.0)
NORTH_DEG = -0.7                     # what is left of the template's own zero (N and S mark, and 5 straight runs)


class RadarCompass:
    def __init__(self, centre=CENTRE, min_fit: float = 0.42, min_lead: float = 0.15):
        t = np.load(TEMPLATE).astype(np.float32)
        self.rows, self.n = t.shape
        self._t = np.conj(np.fft.rfft(t / t.std(), axis=1))
        self.centre, self.min_fit, self.min_lead = centre, min_fit, min_lead
        self._maps = {}
        self._sought = self._sure = False
        self._unread = 0

    def _grid(self, h: int, centre):
        key = (h, centre)
        if key not in self._maps:
            k = h / 1440.0
            a = np.arange(self.n) * 2 * np.pi / self.n
            r = np.linspace(*RADII, self.rows)[:, None] * k
            x = (centre[0] * k + r * np.sin(a)).astype(np.float32)
            y = (centre[1] * k - r * np.cos(a)).astype(np.float32)
            x0, y0 = int(x.min()) - 2, int(y.min()) - 2
            self._maps[key] = (x - x0, y - y0, x0, y0, int(x.max()) + 3, int(y.max()) + 3)
        return self._maps[key]

    def _fit(self, frame, centre):
        """(where north is on the ring, deg clockwise from the top; how well it fits; how well the next best does)."""
        import cv2
        x, y, x0, y0, x1, y1 = self._grid(frame.shape[0], centre)
        if x0 < 0 or y0 < 0 or x1 > frame.shape[1] or y1 > frame.shape[0]:
            return None
        p = cv2.remap(frame[y0:y1, x0:x1], x, y, cv2.INTER_LINEAR).astype(np.float32)
        g = 0.5 * p[..., 0] + 0.5 * p[..., 1] - 0.6 * p[..., 2]          # the ring is teal
        g -= g.mean(axis=1, keepdims=True)
        sd = float(g.std())
        if sd < 1.0:
            return None
        c = np.fft.irfft((np.fft.rfft(g / sd, axis=1) * self._t).sum(0), n=self.n) / g.size
        i = int(c.argmax())
        a, b, d = float(c[i - 1]), float(c[i]), float(c[(i + 1) % self.n])
        q = (a - d) / (2.0 * (a - 2.0 * b + d)) if abs(a - 2.0 * b + d) > 1e-9 else 0.0
        step = 360.0 / self.n
        away = np.abs((np.arange(self.n) - i + self.n // 2) % self.n - self.n // 2) * step > 15.0
        return (i + q) * step + NORTH_DEG, b, float(c[away].max())

    def _good(self, fit) -> bool:
        return fit is not None and fit[1] >= self.min_fit and fit[1] - fit[2] >= self.min_lead

    def read(self, frame):
        """The bearing he faces, degrees clockwise from north (0..360), or None when there's no ring to read."""
        if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[0] < 400:
            return None
        fit = self._fit(frame, self.centre)
        if self._good(fit):
            self._sure = True                    # the place is right: one covered-up ring later doesn't change that
        elif not self._sought and not self._sure:
            # once: a few pixels beside where it was on this machine (another client, another resolution). Only when four
            # looks in a row found nothing: 25 Dec, one ring half covered by a plant moved it by 2 px, and two of the
            # next 14 headings came out exactly backwards.
            self._unread += 1
            if self._unread < 4:
                return None
            self._sought = True
            around = [(self.centre[0] + dx, self.centre[1] + dz) for dx in range(-6, 7, 2) for dz in range(-6, 7, 2)]
            fits = [(f[1], c, f) for c in around if (f := self._fit(frame, c)) is not None
                    and f[1] >= 0.5 and f[1] - f[2] >= 0.15]                # (a screen with no radar at all mustn't move it)
            if fits:
                _s, self.centre, fit = max(fits, key=lambda t: t[0])
                print(f"[radar] the ring is at {self.centre}")
        if not self._good(fit):
            return None
        return (-fit[0]) % 360.0
