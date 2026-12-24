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
        rec[0] += fails
        rec[1] += passes
        if self.failed(b) != before:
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
        return self._add(a, b, weight, 0.0)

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

    def raw(self, b):
        return {k: tuple(v) for k, v in self.moves.get(tuple(b), {}).items()}

    def __len__(self):
        return sum(len(v) for v in self.moves.values())
