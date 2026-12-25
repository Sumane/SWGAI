"""
Move evidence (2 Dec 2026, Marc): the map no longer says "this cell is blocked". It records what
actually happened when the bot tried to move from one D* cell into a neighbour, and the planner
prices each move from that evidence every time it asks.

  * a failed move (stuck, bump) counts against that move: the cell entered, in that direction.
    Entering the same cell from another side is a different move (a doorway that is blocked at an
    angle but open head-on). Neighbouring directions (45 deg off) get half of it.
  * a clean pass (the bot was read in one cell, then in the next) counts for the move, and half
    for a move 45 deg off. Not for a move 90+ deg off (2 Dec run, west door: the bot slid north
    and south along a wall face 30 times, inside the cell it kept failing to cross eastwards;
    those sideways passes, at 0.25 each, outweighed the east fails 4.5 to 1. Walking along a
    wall says nothing about walking through it).
  * nothing fades and nothing is deleted: every record counts forever, more evidence outweighs
    old evidence. Kept per planet in the nav database (table nav_moves).
  * the planner caps the price of any move (the ceiling), so no amount of failures ever makes a
    move impossible: the bot retries it once every way round costs more.

Directions are the 8 neighbour steps, numbered 0..7 anticlockwise from +x (east):
0 E, 1 NE, 2 N, 3 NW, 4 W, 5 SW, 6 S, 7 SE (N = +z).
"""
from __future__ import annotations

import math
import time

STEP_DIR = {(1, 0): 0, (1, 1): 1, (0, 1): 2, (-1, 1): 3, (-1, 0): 4, (-1, -1): 5, (0, -1): 6, (1, -1): 7}


def move_dir(a, b):
    """Direction index of the step a -> b (neighbouring nodes), or None."""
    return STEP_DIR.get((b[0] - a[0], b[1] - a[1]))


def dir_steps(d1: int, d2: int) -> int:
    """How many 45 deg steps apart two directions are (0..4)."""
    k = abs(d1 - d2) % 8
    return min(k, 8 - k)


class MoveEvidence:
    """Per planet + D* resolution: {target node: {direction: [fails, passes]}}."""

    SCHEMA = """CREATE TABLE IF NOT EXISTS nav_moves (
        planet TEXT NOT NULL, res REAL NOT NULL, tx INTEGER NOT NULL, tz INTEGER NOT NULL,
        dir INTEGER NOT NULL, fails REAL NOT NULL DEFAULT 0, passes REAL NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL,
        PRIMARY KEY (planet, res, tx, tz, dir))"""

    def __init__(self, db, planet: str, res: float):
        self.db, self.planet, self.res = db, planet, float(res)
        self.moves: dict[tuple[int, int], dict[int, list[float]]] = {}
        self._near: dict[tuple[tuple[int, int], int], int] = {}     # near_failed cache
        # 24 Dec: steps that failed in this run and haven't worked since, not saved. Three old passes
        # outweigh five fresh bumps, so he pressed the same step at the west door five times.
        self.now: dict[tuple[tuple[int, int], int], float] = {}
        self.flips: set[tuple[int, int]] = set()     # cells that just turned into failed ones, or back
        self._between: dict = {}                     # between() cache
        self.twin: set[tuple[int, int]] = set()      # cells he has walked in the same building elsewhere,
        self.twin_wall: set[tuple[int, int]] = set() # or bumped into there (twins.py). Not his own, not saved
        with db._tx() as conn:
            conn.execute(self.SCHEMA)
            rows = conn.execute("SELECT tx, tz, dir, fails, passes FROM nav_moves WHERE planet = ? AND res = ?",
                                (planet, self.res)).fetchall()
        for tx, tz, d, f, p in rows:
            self.moves.setdefault((int(tx), int(tz)), {})[int(d)] = [float(f), float(p)]
        self._before = {n: sum(p for _f, p in r.values()) for n, r in self.moves.items()}
        # 24 Dec, night: every cell that anything he did can have a say in (ZONE cells round it). Outside it the
        # price of a move is the same everywhere, and D* needn't work it out cell by cell.
        self.zone: set[tuple[int, int]] = set()
        for n in self.moves:
            self._widen(n)
        self.line: dict[tuple[int, int], float] = {}     # cells on a line between bumps (see _draw_lines)
        self.side: dict[tuple[int, int], tuple[float, float, float]] = {}     # how sure, and which way he pushed against it
        self.line_new: set[tuple[int, int]] = set()      # of those, the ones the planner hasn't priced yet
        self._pushed: dict[tuple[int, int], tuple[float, float]] = {}   # failed cell: which way he pushed
        # 25 Dec: and the wall goes on past the last bump (see _draw_beyond): cell -> (how sure, which way he pushed)
        self.beyond: dict[tuple[int, int], tuple[float, float, float]] = {}
        self._bumps: dict[tuple[int, int], int] = {}     # how many failed cells in each BUCKET x BUCKET square
        self._wide: dict[tuple[int, int], int] = {}      # wide() cache
        self._today: dict[tuple[int, int], set] = {}     # bucket -> the cells he bumped into since the program started
        for n in list(self.moves):
            self._draw_lines(n)
        self.line_new.clear()

    LINE_M = 14.0                   # bumps this far apart can be the same wall
    _UNIT = [(math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)) for k in range(8)]

    def _draw_lines(self, n):
        """
        Walls are long and straight. Two bumps, made pushing the same way, up to 14 m apart: what lies between
        them is probably the same wall, and the more bumps lie on that line, the surer (the value: how many).
        Never where he has walked, and not in a port's building.

        25 Dec 01:25 to 01:38, Theed: a wall of 90 m at 45 degrees, 16 bumps, and D* sent him at every gap of 5 m
        between two of them, because nothing had failed THERE yet. Simulator, walls of 140 to 220 m: 22 of 24
        arrivals without this, 24 with it, and 18% faster. In Coronet's hall, as if never seen (short walls full
        of doors): 24 of 24 without, 20 to 22 with it, so not in there.
        """
        if self.failed(n) != (n in self._pushed):
            q = (n[0] // self.BUCKET, n[1] // self.BUCKET)
            self._bumps[q] = self._bumps.get(q, 0) + (1 if self.failed(n) else -1)
            self._wide.clear()
        if not self.failed(n):
            self._pushed.pop(n, None)
            return
        self._pushed.setdefault(n, (0.0, 0.0))
        if self._indoors(n):
            return
        fx = sum(f * self._UNIT[k][0] for k, (f, _p) in self.moves[n].items())
        fz = sum(f * self._UNIT[k][1] for k, (f, _p) in self.moves[n].items())
        size = math.hypot(fx, fz)
        if size < 0.3:
            return
        w = self._pushed[n] = (fx / size, fz / size)
        near = [(m, v) for m, v in self._pushed.items() if m != n and abs(m[0] - n[0]) <= 2 * self.LINE_M
                and abs(m[1] - n[1]) <= 2 * self.LINE_M and v[0] * w[0] + v[1] * w[1] > 0.3]
        self._draw_beyond(n, w, near)
        for m, v in near:
            dx, dz = m[0] - n[0], m[1] - n[1]
            d = math.hypot(dx, dz)
            if not 2.0 <= d <= self.LINE_M:
                continue
            ux, uz = dx / d, dz / d
            # pushed across the line, both times, and from the same side
            a, b = ux * w[1] - uz * w[0], ux * v[1] - uz * v[0]
            if abs(a) < 0.38 or abs(b) < 0.38 or a * b < 0:
                continue
            # how many bumps this wall has cost already: those on the line, pushed from this side
            on = 2 + sum(1 for q, qv in near if q != m and abs(ux * (q[1] - n[1]) - uz * (q[0] - n[0])) <= 1.3
                         and (ux * qv[1] - uz * qv[0]) * a > 0)
            cells = self._between_cells(n, m)
            if any(self.lived_in(c) > 0 for c in cells):
                continue
            for c in cells:
                if self.line.get(c, 0.0) < on:
                    self.line[c] = float(on)
                    self.line_new.add(c)
                    self.zone.add(c)
                # how sure, for the measured prices: it fades with the way to the nearest of the two. (His walks: a gap
                # of 3 to 6 m in a row of bumps is closed 60 to 93% of the time, one of 6 to 14 m 19 to 55%.)
                k = min(math.dist(c, n), math.dist(c, m))
                v = math.sqrt(min(self.ROW, on)) * max(0.0, 1.0 - k / self.BEYOND_M)
                if v > self.side.get(c, (0.0,))[0]:
                    self.side[c] = (v, *w)
                    self.line_new.add(c)
                    self.zone.add(c)

    BEYOND_M = 10                   # so far past the last bump a wall is still likely to go on
    BUCKET = 4
    ROW = 9                         # more bumps in a row than this don't make a wall any surer

    def _draw_beyond(self, n, w, near):
        """
        A wall doesn't end where he last hit it. His own walks, 24 and 25 Dec, steps onto new ground in line with a
        row of bumps: past two bumps 52% failed in the next 2 m, 31% up to 4.5 m, 11% from there; past four or more
        100%, 75%, 41% up to 8 m, then 10%. (Anywhere else on new ground: 2%.) In Kaadara's hospital he went one step
        past the last bump and tried again, for nine minutes.

        The value: root of the number of bumps on the line, falling to nothing BEYOND_M past the last one. It holds
        for steps that push the same way. It stops at ground he has walked.
        """
        best = None
        for m, v in near:
            dx, dz = m[0] - n[0], m[1] - n[1]
            d = math.hypot(dx, dz)
            if not 2.0 <= d <= self.LINE_M:
                continue
            ux, uz = dx / d, dz / d
            a, b = ux * w[1] - uz * w[0], ux * v[1] - uz * v[0]
            if abs(a) < 0.38 or abs(b) < 0.38 or a * b < 0:
                continue
            at = [0.0, d] + [ux * (q[0] - n[0]) + uz * (q[1] - n[1]) for q, qv in near if q != m
                             and abs(ux * (q[1] - n[1]) - uz * (q[0] - n[0])) <= 1.3 and (ux * qv[1] - uz * qv[0]) * a > 0]
            if best is None or len(at) > len(best[0]):
                best = (at, ux, uz)
        if best is None:
            return
        at, ux, uz = best
        # the row he is in: bumps further apart than LINE_M aren't the same wall
        at.sort()
        i = at.index(0.0)
        lo = hi = i
        while lo > 0 and at[lo] - at[lo - 1] <= self.LINE_M:
            lo -= 1
        while hi < len(at) - 1 and at[hi + 1] - at[hi] <= self.LINE_M:
            hi += 1
        sure = math.sqrt(min(self.ROW, hi - lo + 1))
        for end, s in ((at[hi], 1.0), (at[lo], -1.0)):
            p = (round(n[0] + end * ux), round(n[1] + end * uz))
            q = (round(n[0] + (end + s * self.BEYOND_M) * ux), round(n[1] + (end + s * self.BEYOND_M) * uz))
            for c in self._between_cells(p, q):
                if self.lived_in(c) > 0:
                    break
                k = math.hypot(c[0] - p[0], c[1] - p[1])
                v = sure * max(0.0, 1.0 - k / self.BEYOND_M)
                if v > self.beyond.get(c, (0.0,))[0]:
                    self.beyond[c] = (v, w[0], w[1])
                    self.line_new.add(c)
                    self.zone.add(c)

    def here(self, node) -> int:
        """How many cells within about 20 m he has bumped into since the program started (this walk, as a rule)."""
        q = (node[0] // self.BUCKET, node[1] // self.BUCKET)
        return sum(len(self._today.get((q[0] + i, q[1] + j), ())) for i in range(-5, 6) for j in range(-5, 6)) if self._today else 0

    def enclosed(self, node) -> float:
        """0..1: do the walls he has found today lie all round this cell (within about 20 m), or on one side of it? A house he
        passes is on one side, two of the eight directions or three; in a closed room it is six and more."""
        if not self._today:
            return 0.0
        q = (node[0] // self.BUCKET, node[1] // self.BUCKET)
        seen = {int(round(math.atan2(j, i) / (math.pi / 4))) % 8 for i in range(-5, 6) for j in range(-5, 6)
                if (i or j) and self._today.get((q[0] + i, q[1] + j))}
        return min(1.0, max(0.0, (len(seen) - 2.0) / 4.0))

    @staticmethod
    def pocket(node, bumped, bumps: int, sides: int) -> set:
        """The room he is in, as far as his bumps on this walk (bumped) tell: every cell inside the outline of those within about 20 m and
        3 m round it. Empty while they are few, or all on one side (a wall he follows, a house he passes)."""
        P = [c for c in bumped if abs(c[0] - node[0]) <= 22 and abs(c[1] - node[1]) <= 22]
        if len(P) < bumps or len({int(round(math.atan2(z - node[1], x - node[0]) / (math.pi / 4))) % 8
                                  for x, z in P if (x, z) != node}) < sides:
            return set()
        P = sorted(set(P))

        def half(pts):
            h = []
            for p in pts:
                while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                    h.pop()
                h.append(p)
            return h[:-1]
        H = half(P) + half(P[::-1])
        if len(H) < 3:
            return set()
        edges = []
        for (x0, z0), (x1, z1) in zip(H, H[1:] + H[:1]):
            d = math.hypot(x1 - x0, z1 - z0)
            edges.append((-(z1 - z0) / d, (x1 - x0) / d, x0, z0))
        xs, zs = [p[0] for p in P], [p[1] for p in P]
        return {(x, z) for x in range(min(xs) - 3, max(xs) + 4) for z in range(min(zs) - 3, max(zs) + 4)
                if all(nx * (x - x0) + nz * (z - z0) >= -3.0 for nx, nz, x0, z0 in edges)}

    def wide(self, node) -> int:
        """How many cells he has bumped into within about 12 m: some places are full of walls."""
        q = (node[0] // self.BUCKET, node[1] // self.BUCKET)
        n = self._wide.get(q)
        if n is None:
            g = self._bumps.get
            n = self._wide[q] = sum(g((q[0] + i, q[1] + j), 0) for i in range(-3, 4) for j in range(-3, 4))
        return n

    @staticmethod
    def _between_cells(a, b):
        """The cells on the line from a to b, side by side (no slipping through at the corners)."""
        n = 3 * max(abs(b[0] - a[0]), abs(b[1] - a[1]))
        out, last = [], a
        for i in range(1, n):
            c = (round(a[0] + (b[0] - a[0]) * i / n), round(a[1] + (b[1] - a[1]) * i / n))
            if c == last:
                continue
            if c[0] != last[0] and c[1] != last[1]:
                out.append((c[0], last[1]))
            out.append(c)
            last = c
        return [c for c in out if c != a and c != b]

    last_failed = None              # the cell of the last thing written down, if that was a failure
    ZONE = 5                        # further than any of the prices look (region_r 4)

    def _widen(self, n):
        x, z, r = n[0], n[1], self.ZONE
        self.zone.update((i, j) for i in range(x - r, x + r + 1) for j in range(z - r, z + r + 1))

    def _add(self, a, b, fails: float, passes: float) -> bool:
        d = move_dir(a, b)
        if d is None:
            return False
        before = self.failed(b)
        if tuple(b) not in self.moves:
            self._widen(tuple(b))
        rec = self.moves.setdefault(tuple(b), {}).setdefault(d, [0.0, 0.0])
        self.last_failed = tuple(b) if fails else None
        rec[0] = max(0.0, rec[0] + fails)
        rec[1] += passes
        if self.failed(b) != before:
            self._draw_lines(tuple(b))
            self.flips.add(tuple(b))        # the prices of cells near it change too (evidence_changed)
            self._near.clear()              # (only then: it was emptied at every step he took)
        with self.db._tx() as conn:
            conn.execute("INSERT INTO nav_moves (planet, res, tx, tz, dir, fails, passes, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(planet, res, tx, tz, dir) DO UPDATE SET "
                         "fails = ?, passes = ?, updated_at = ?",
                         (self.planet, self.res, b[0], b[1], d, rec[0], rec[1], time.time(),
                          rec[0], rec[1], time.time()))
        return True

    def add_fail(self, a, b, weight: float = 1.0, sure: bool = False) -> bool:
        """The bot tried to step from node a into neighbour b and couldn't. `sure`: a hop, which knows
        where it started and which way it pushed. Only that counts as "not working right now": the
        step a stop on the run is blamed on is a guess (simulated city, 2 s a look: 3 in 4 wrong)."""
        d = move_dir(a, b)
        if d is not None and sure:
            self.now[(tuple(b), d)] = self.now.get((tuple(b), d), 0.0) + weight
        if d is not None and weight >= 0.5:
            self._today.setdefault((b[0] // self.BUCKET, b[1] // self.BUCKET), set()).add(tuple(b))
        if d is not None:
            self.filed = [*self.filed[-199:], (time.time(), tuple(a), tuple(b), weight)]
        return self._add(a, b, weight, 0.0)

    filed = ()                       # the last failures written down: (when, from, to, weight)

    def take_back(self, since: float) -> list:
        """Failures written down from `since` on weren't the world's: off again. Returns the cells they were in."""
        back = [f for f in self.filed if f[0] >= since]
        self.filed = [f for f in self.filed if f[0] < since]
        for _t, a, b, w in back:
            self.now.pop((b, move_dir(a, b)), None)
            self._today.get((b[0] // self.BUCKET, b[1] // self.BUCKET), set()).discard(b)
            self._add(a, b, -w, 0.0)
        return [f[2] for f in back]

    def add_pass(self, a, b, weight: float = 1.0) -> bool:
        """The bot stepped from node a into neighbour b."""
        self.now.pop((tuple(b), move_dir(a, b)), None)
        return self._add(a, b, 0.0, weight)

    def tally(self, a, b) -> tuple[float, float]:
        """(fails, passes) that bear on the move a -> b, weighted by direction:
        fails 1 / 0.5 / 0 for the same / 45 deg / wider direction; passes the same."""
        recs = self.moves.get(tuple(b))
        d = move_dir(a, b)
        if not recs or d is None:
            return 0.0, 0.0
        fails = passes = 0.0
        for k, (f, p) in recs.items():
            s = dir_steps(k, d)
            fails += f * (1.0 if s == 0 else 0.5 if s == 1 else 0.0)
            passes += p * (1.0 if s == 0 else 0.5 if s == 1 else 0.0)
        return fails, passes

    def failing_now(self, a, b) -> float:
        """Failures of exactly this step in this run, since it last worked."""
        return self.now.get((tuple(b), move_dir(a, b)), 0.0)

    def between(self, node, reach: int = 2) -> float:
        """How often he had walked past this cell on both sides (the lesser side, the worst axis),
        before this run. 24 Dec 17:49, Coronet hall: x = -98 is a wall with 20 passes along one side of
        it and 12 along the other, and none across; never tried, so D* tried its cells one by one."""
        key = (tuple(node), reach)
        v = self._between.get(key)
        if v is None:
            v, w = 0.0, self._before
            if w:
                for dx, dz in ((1, 0), (0, 1), (1, 1), (1, -1)):
                    side = []
                    for s in (1, -1):
                        side.append(next((w[c] for c in ((node[0] + s * k * dx, node[1] + s * k * dz)
                                                         for k in range(1, reach + 1)) if w.get(c, 0.0) > 0), 0.0))
                    v = max(v, min(side))
            self._between[key] = v
        return v

    def failed(self, node) -> bool:
        """More fails than passes recorded into this cell, from any side."""
        recs = self.moves.get(tuple(node))
        return bool(recs) and sum(f for f, _p in recs.values()) > sum(p for _f, p in recs.values())

    def near_failed(self, node, r: int = 2) -> int:
        """How many OTHER cells within r (a (2r+1)^2 square) have failed: the region's evidence
        that this is a long wall, not one misread spot."""
        key = (tuple(node), r)
        n = self._near.get(key)
        if n is None:
            n = 0
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if (dx or dz) and self.failed((node[0] + dx, node[1] + dz)):
                        n += 1
            self._near[key] = n
        return n

    def lived_in(self, node) -> float:
        """Passes into this cell from any side: the bot has stood in it. (A quarter of one: in its twin.)"""
        own = sum(p for _f, p in self.moves.get(tuple(node), {}).values())
        return own if own > 0 or tuple(node) not in self.twin else 0.25

    def walked(self) -> set:
        """Every cell he has stood in, here or in the same building elsewhere."""
        return self.twin | {n for n, r in self.moves.items() if any(p > 0 for _f, p in r.values())}

    def lend(self, walked, bumped):
        """What he knows from the same building in another city. What he has found out here himself wins."""
        self.twin = {n for n in walked if not self.failed(n)}
        self.twin_wall = {n for n in bumped if n not in self.moves}
        self.zone |= self.twin | self.twin_wall
        both = self.twin | self.twin_wall
        if both:                        # inside a building the walls are short and full of doors: no lines there
            xs, zs = [c[0] for c in both], [c[1] for c in both]
            self.box = (min(xs), max(xs), min(zs), max(zs))
            self.line = {c: v for c, v in self.line.items() if not self._indoors(c)}

    box = None                      # the building he is in or near, as far as he knows it from its twin

    def _indoors(self, c) -> bool:
        b = self.box
        return b is not None and b[0] <= c[0] <= b[1] and b[2] <= c[1] <= b[3]

    def raw(self, b):
        return {k: tuple(v) for k, v in self.moves.get(tuple(b), {}).items()}

    def __len__(self):
        return sum(len(v) for v in self.moves.values())
