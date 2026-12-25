"""
What he steers by, read exactly (25 Dec 2026): the coordinates, the waypoint panel's distances and its arrows.

The digits under the radar and on the waypoint panel are a pixel font: the same digit is the same pixels, always, and every
digit has a cell of its own. So they needn't be recognised, only compared. The YOLO digit model that read them until now
was right most of the time, and what it got wrong was expensive: on 25 Dec "24m" came out as 1 (he had "arrived", 18 m short
of a delivery) and "74m" as 774 (he set off for the shuttleport and walked for 46 minutes).

Rule: exactly right or nothing. A cell counts only when one digit fits it well and no other comes near; else the whole number
is None and the caller asks the old models (hud.py). Works at 2560x1440 only, the size the client runs at.

The arrow is one shape, turned. The model called it one of 8 directions; laid over the shape in 3 degree steps it is good to
2 degrees (24 arrows of a walk with a known target, against the radar's compass: 2.1 degrees spread, none the wrong way
round). With the distance to the metre, one look says where a waypoint is.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

FONT = Path(__file__).resolve().parents[1] / "data" / "hud_font.json"
SIZE = (1440, 2560)
FIT, MARGIN = 0.80, 0.08            # correlation of a cell with its digit, and how far ahead of the second best


def _unit(a: np.ndarray) -> np.ndarray:
    a = a.astype(np.float32).ravel()
    a = a - a.mean()
    n = float(np.sqrt((a * a).sum()))
    return a / n if n > 1e-6 else a * 0


class Font:
    """Templates of one font: {char: rows of '.' and '#'}, all of one size."""

    def __init__(self, glyphs: dict):
        self.chars = sorted(glyphs)
        raw = [np.array([[1.0 if c == "#" else 0.0 for c in row] for row in glyphs[ch]], np.float32) for ch in self.chars]
        self.h, self.w = raw[0].shape
        self.raw = dict(zip(self.chars, raw))
        self.t = np.stack([_unit(r) for r in raw])

    def read(self, cell: np.ndarray) -> tuple[str | None, float]:
        """(digit, fit) of a cell; (None, fit) when none fits or two do."""
        if cell.shape != (self.h, self.w):
            return None, 0.0
        s = self.t @ _unit(cell)
        i = int(s.argmax())
        best = float(s[i])
        s[i] = -1.0
        return (self.chars[i] if best >= FIT and best - float(s.max()) >= MARGIN else None), best


@dataclass
class Row:
    distance: int
    right: int                          # x of the last column of the "m"
    top: int                            # y of the digits' first row
    fit: float
    deg: float | None = None            # where the arrow points, clockwise from straight ahead (0..360)


ARROWS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def sector(deg: float | None) -> str | None:
    return None if deg is None else ARROWS[int(((deg % 360.0) + 22.5) // 45) % 8]


class Arrow:
    """The panel's arrow: tip, two barbs, shaft. The measures were fitted to 53 arrows."""
    N, STEP, FIT = 23, 3, 0.80
    CX, CY, TIP, BARB, TAIL, HALF_W, SHAFT = 10.5, 12.5, 9.0, -1.5, 9.0, 3.2, 1.25

    def __init__(self):
        n, k = self.N, 8
        yy, xx = np.mgrid[:n, :n]
        self.disc = (xx - self.CX) ** 2 + (yy - self.CY) ** 2 <= 100
        bank = []
        for d in range(0, 360, self.STEP):
            u = np.array([math.sin(math.radians(d)), -math.cos(math.radians(d))])
            v = np.array([-u[1], u[0]])
            c, hw, sw = np.array([self.CX, self.CY]), self.HALF_W, self.SHAFT
            pts = [c + u * self.TIP, c + u * self.BARB + v * hw, c + u * self.BARB + v * sw, c - u * self.TAIL + v * sw,
                   c - u * self.TAIL - v * sw, c + u * self.BARB - v * sw, c + u * self.BARB - v * hw]
            im = np.zeros((n * k, n * k), np.uint8)
            cv2.fillPoly(im, [np.round((np.array(pts) + 0.5) * k).astype(np.int32)], 255)
            bank.append(_unit(cv2.resize(im, (n, n), interpolation=cv2.INTER_AREA)[self.disc]))
        self.bank = np.stack(bank)

    def read(self, frame, right: int, top: int) -> float | None:
        x0, y0 = right + 2, top - 8
        p = frame[y0:y0 + self.N, x0:x0 + self.N].astype(np.float32)
        if p.shape[:2] != (self.N, self.N):
            return None
        edge = np.concatenate([p[:3].reshape(-1, 3), p[-3:].reshape(-1, 3)])
        off = np.sqrt(((p - np.median(edge, axis=0)) ** 2).sum(axis=2))          # how unlike the panel behind it
        s = self.bank @ _unit(np.clip((off - 40.0) / 110.0, 0.0, 1.0)[self.disc])
        i, n = int(s.argmax()), len(s)
        if s[i] < self.FIT or s[i] - s[(i + n // 2) % n] < 0.03:                 # no arrow, or it could be the other way round
            return None
        a, b, c = float(s[i - 1]), float(s[i]), float(s[(i + 1) % n])
        bend = a - 2.0 * b + c
        return ((i + (0.5 * (a - c) / bend if bend < -1e-6 else 0.0)) * self.STEP) % 360.0


class PixelHud:
    # the three coordinate boxes: x of the left border (from the first one's), size of a box, digits' first row in it
    BOXES, BOX_W, BOX_H, TEXT_DY = (0, 59, 116), 50, 13, 3
    # where the digit cells start in a box for (how many digits, minus sign?): the number is centred
    CELLS = {(1, 0): 22, (2, 0): 18, (3, 0): 14, (4, 0): 10, (1, 1): 18, (2, 1): 15, (3, 1): 11, (4, 1): 7}

    def __init__(self, path=FONT):
        d = json.loads(Path(path).read_text())
        self.coord, self.dist, self.targ = Font(d["coords"]), Font(d["distance"]), Font(d["target"])
        self.m = np.array([[1.0 if c == "#" else 0.0 for c in r] for r in d["m"]], np.float32)
        self._at = (5, 1427)            # where the first box was last time (he can drag the radar about)
        ring = np.zeros((self.BOX_H, self.BOX_W), np.float32)
        ring[[0, -1], 1:-1] = ring[1:-1, [0, -1]] = 1.0
        self._ring = ring
        self.arrow = Arrow()
        self._right = None              # the column the distances end in, as last seen
        self.unsure = 0                 # rows of the last picture that are there but couldn't be read for sure

    # -- the coordinates -----------------------------------------------------
    def coords(self, frame) -> tuple[float, float, float] | None:
        """(x, height, z), all three read exactly, or None."""
        if frame is None or frame.shape[:2] != SIZE:
            return None
        got = self._coords_at(frame, *self._at)
        if got is None:
            at = self._find_boxes(frame)
            if at is None or at == self._at:
                return None
            got = self._coords_at(frame, *at)
            if got is not None:
                self._at = at
        return got

    def _find_boxes(self, frame):
        """The three boxes have a cyan border, 50 x 13, side by side."""
        y0 = SIZE[0] - 60
        c = frame[y0:, :260].astype(np.int16)
        cyan = np.clip(np.minimum(c[..., 0], c[..., 1]) - c[..., 2], 0, 160).astype(np.float32)
        r = cv2.matchTemplate(cyan, self._ring, cv2.TM_CCOEFF_NORMED)
        w = r.shape[1] - self.BOXES[2]
        s = r[:, :w] + r[:, self.BOXES[1]:self.BOXES[1] + w] + r[:, self.BOXES[2]:self.BOXES[2] + w]
        _, top, _, (x, y) = cv2.minMaxLoc(s)
        return (int(x), int(y) + y0) if top / 3.0 >= 0.45 else None

    def _coords_at(self, frame, bx, by):
        y = by + self.TEXT_DY
        if y + 8 > frame.shape[0] or bx < 0:
            return None
        out = []
        for dx in self.BOXES:
            # the darkest channel: the digits are white, the box is teal and lets a little of the scene through
            v = self._number(frame[y:y + 8, bx + dx:bx + dx + self.BOX_W].min(axis=2))
            if v is None:
                return None
            out.append(float(v))
        return tuple(out)

    def _number(self, strip) -> int | None:
        if strip.shape != (8, self.BOX_W):
            return None
        s = strip.astype(np.float32)
        inner = s[:, 2:-2]
        lo, hi = float(np.median(inner)), float(np.percentile(inner, 98))
        if hi - lo < 50:
            return None
        lit = ((inner - lo) / (hi - lo) > 0.5).any(axis=0)
        s = np.maximum(s, lo)                                    # (the digits throw a black shadow)
        xs = np.nonzero(lit)[0] + 2
        best = None
        for (n, neg), x0 in self.CELLS.items():
            for off in (0, 1, -1):                               # the centre falls between two pixels
                a = x0 + off
                first = a + (6 if neg else 0)
                end = first + 8 * n - 2
                if end > self.BOX_W or xs[0] < a or xs[-1] >= end:
                    continue                                     # something lit outside the number: not this layout
                if xs[0] > first + 1:
                    continue
                if neg and not (((s[4:6, a:a + 4] - lo) / (hi - lo)).mean() > 0.4
                                and ((s[:3, a:a + 4] - lo) / (hi - lo)).mean() < 0.35
                                and ((s[6:, a:a + 4] - lo) / (hi - lo)).mean() < 0.35):
                    continue
                txt, fits = "", []
                for k in range(n):
                    ch, fit = self.coord.read(s[:, first + 8 * k:first + 8 * k + 6])
                    if ch is None:
                        break
                    txt += ch
                    fits.append(fit)
                if len(txt) == n and (n == 1 or txt[0] != "0") and (best is None or min(fits) > best[0]):
                    best = (min(fits), -int(txt) if neg else int(txt))
        return None if best is None else best[1]

    # -- the target bar ---------------------------------------------------------
    # "m)" behind the digits, and the "(" before them with the empty column on its left
    _END = np.array([[c == "#" for c in r] for r in (
        ".........##..", "..........##.", "...........##", "####.##....##", "##.##.##...##", "##.##.##...##",
        "##.##.##...##", "##.##.##...##", "..........##.", ".........##..")], np.float32)
    _OPEN = np.array([[c == "#" for c in r] for r in (
        "...##", "..##.", ".##..", ".##..", ".##..", ".##..", ".##..", ".##..", "..##.", "...##")], np.float32)

    def target(self, frame) -> int | None:
        """How far his target is, off the bar at the top right ("Target: Mission Terminal(20m)"). None: nothing
        targeted, or not sure. 25 Dec: the text reader missed one in five, "(3m)" came out as "(30)", "( 4m)" as "( 4)"."""
        if frame is None or frame.shape[:2] != SIZE:
            return None
        x0, w = 1894, SIZE[1] - 1894
        g = frame[:50, x0:x0 + w].min(axis=2).astype(np.float32)      # white letters; the bar lets the scene through
        hit = cv2.matchTemplate(g, self._END, cv2.TM_CCOEFF_NORMED)
        _, top, _, (x, y) = cv2.minMaxLoc(hit)
        if top < 0.80:
            return None
        txt = ""
        for k in range(1, 7):
            a = x - 6 * k
            if a < 6:
                return None
            if k > 1 and _unit(g[y:y + 10, a:a + 5]) @ _unit(self._OPEN) >= FIT:
                return int(txt) if len(txt) == 1 or txt[0] != "0" else None
            ch, _ = self.targ.read(g[y + 1:y + 8, a:a + 6])
            if ch is None:
                return None
            txt = ch + txt
        return None

    @staticmethod
    def target_of(runner, frame) -> int | None:
        """target() with the reader this runner's HUD has; None without one."""
        px = getattr(getattr(getattr(runner, "hud", None), "waypoint_reader", None), "pixels", None)
        return px.target(frame) if px is not None and hasattr(px, "target") else None

    # -- the waypoint panel ----------------------------------------------------
    def rows(self, frame) -> list[Row]:
        """Every distance on the waypoint panel, top to bottom. A row whose digits aren't sure is left out."""
        if frame is None or frame.shape[:2] != SIZE:
            return []
        self.unsure = 0
        if self._right is not None:                              # the panel stays where it is: one narrow strip
            out = self._rows_in(frame, max(0, self._right - 62), min(SIZE[1], self._right + 4))
            if out:
                return out
        self.unsure = 0
        out = self._rows_in(frame, 2100, SIZE[1])
        self._right = out[0].right if out else self._right
        return out

    def _rows_in(self, frame, x0: int, x1: int) -> list[Row]:
        y0 = 200
        part = frame[y0:900, x0:x1].astype(np.int16)
        b, g, r = part[..., 0], part[..., 1], part[..., 2]
        green = np.clip(g - np.maximum(b, r), 0, 255).astype(np.float32)
        hit = cv2.matchTemplate(green, self.m, cv2.TM_CCOEFF_NORMED)
        out = []
        while len(out) < 12:
            _, top, _, (x, y) = cv2.minMaxLoc(hit)
            if top < 0.55:
                break
            hit[max(0, y - 6):y + 7, max(0, x - 40):x + 8] = -1.0
            if float(green[y + 2:y + 8, x:x + 7].max()) < 60:
                continue
            row = self._row(green, part, x, y)
            if row is None:
                self.unsure += x0 + x + 6 == self._right        # (elsewhere it is grass that looked like an "m")
            else:
                right, y = x0 + x + 6, y0 + y
                out.append(Row(row[0], right, y, row[1], self.arrow.read(frame, right, y)))
        return sorted(out, key=lambda w: w.top)

    def name_mask(self, frame, row: Row) -> np.ndarray | None:
        """The pixels of the row's name (cyan or orange letters), to know the same name again without reading it."""
        x0, y0 = row.right - 213, row.top - 3
        c = frame[y0:y0 + 15, max(0, x0):row.right - 47].astype(np.int16)
        if x0 < 0 or c.shape[0] != 15:
            return None
        m = (c.max(axis=2) - c.min(axis=2)) > 105
        return m if 15 <= int(m.sum()) <= 1200 else None

    def is_mission(self, frame, row: Row) -> bool | None:
        """
        A mission's name is orange, every other waypoint's light blue; None when it's neither for sure. 25 Dec (deliver_26): his
        own "route_mission" was read "117m", so it wasn't his any more; he took it for the mission, a paid delivery counted as
        failed, and another was given up 3 m from the NPC. In 22 rows: 200 to 280 orange pixels and no blue, or 126 and 0.
        """
        x0, y0 = row.right - 215, row.top - 3
        c = frame[y0:y0 + 16, max(0, x0):row.right - 50].astype(np.int16)
        if x0 < 0 or c.shape[0] != 16:
            return None
        lit = c.max(axis=2) > 110
        orange, blue = int((lit & (c[..., 2] > c[..., 0] + 40)).sum()), int((lit & (c[..., 0] > c[..., 2] + 25)).sum())
        if orange >= 40 and orange > 4 * blue:
            return True
        return False if blue >= 40 and blue > 4 * orange else None

    def _row(self, green, part, x, y):
        """The digits to the left of an "m" whose top left corner is (x, y): cells of 7."""
        luma = None
        txt, fits = "", []
        full = float(green[y + 2:y + 8, x:x + 7].max())
        for k in range(1, 7):
            a = x - 7 * k
            if a < 0:
                break
            cell = green[y:y + 8, a:a + 7]
            if (cell > 0.45 * full).sum() < 6:
                break                                            # nothing there: the number is over
            ch, fit = self.dist.read(cell)
            if luma is None:
                luma = part[y:y + 8, :x].astype(np.float32) @ np.array([0.114, 0.587, 0.299], np.float32)
            ch2, fit2 = self.dist.read(luma[:, a:a + 7])
            if ch is None or (ch2 is not None and fit2 > fit):
                if ch is not None and ch != ch2:
                    return None                                  # colour and brightness say different digits
                ch, fit = ch2, fit2
            elif ch2 is not None and ch2 != ch:
                return None
            if ch is None:
                return None
            txt = ch + txt
            fits.append(fit)
        if not txt or (len(txt) > 1 and txt[0] == "0"):
            return None
        return int(txt), min(fits)
