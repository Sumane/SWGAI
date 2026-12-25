"""
Run when it hurts (25 Dec 2026, deliver_22).

South-east Kaadara, (5376,6681): somebody of the Skaak Tipper gang hit him at t = 912 s. He bumped on along his wall and was
down at 965. He got up at 972 and had 27 seconds of peace, bumped on, and was dead at 1016. The one thing he knows for sure
there is the ground he has just walked: back along it nothing is in the way. So:

  * hit twice, or once hard: run back over his own track, at once, without looking round (way_back + route.RouteFollower)
  * down: keys up, wait, and run when he stands again. Down with the clone window up: dead
  * the walk ends then ("attacked") and the chain decides: the same goal by another way, or something else
  * the place costs more from then on (Dangers): a price that falls off with the distance, never a ban, kept per planet
"""
from __future__ import annotations

import heapq
import math
import time


def way_back(track, far_m: float = 80.0, link_m: float = 3.0):
    """
    Over the points he has stood on (oldest first), the shortest way from the last one to one at least far_m away as the
    crow flies; if he hasn't been that far away, to the farthest. Loops and the bumping about at a wall are cut out:
    points within link_m of each other are joined. [] when there is nowhere to go (all of it within 15 m).
    """
    P, seen = [], {}
    order = []
    for x, z in track:
        c = (round(x), round(z))
        if c not in seen:
            seen[c] = len(P)
            P.append(c)
        order.append(seen[c])
    if len(P) < 2:
        return []
    G: dict[int, set] = {i: set() for i in range(len(P))}
    for a, b in zip(order, order[1:]):                       # one reading to the next: he went there (not a shuttle's jump)
        if a != b and math.dist(P[a], P[b]) <= 15.0:
            G[a].add(b)
            G[b].add(a)
    grid: dict[tuple[int, int], list] = {}
    for i, (x, z) in enumerate(P):
        grid.setdefault((x // 3, z // 3), []).append(i)
    for i, (x, z) in enumerate(P):
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for j in grid.get((x // 3 + dx, z // 3 + dz), ()):
                    # (1.5 m: the next cell. Farther apart there may be a wall between two of his tracks)
                    if j != i and math.dist(P[i], P[j]) <= min(link_m, 1.5):
                        G[i].add(j)
    start = order[-1]
    best, prev, Q, goal, most = {start: 0.0}, {}, [(0.0, start)], None, 15.0
    while Q:
        d, i = heapq.heappop(Q)
        if d > best[i]:
            continue
        air = math.dist(P[i], P[start])
        if air >= far_m:
            goal = i
            break
        if air > most:
            goal, most = i, air
        for j in G[i]:
            n = d + math.dist(P[i], P[j])
            if n < best.get(j, 1e9):
                best[j], prev[j] = n, i
                heapq.heappush(Q, (n, j))
    if goal is None:
        return []
    out = [goal]
    while out[-1] != start:
        out.append(prev[out[-1]])
    return [(float(P[i][0]), float(P[i][1])) for i in out[::-1]]


class Alarm:
    """Is somebody at him? Fed with what health.Hurt says: True when he should run."""

    def __init__(self, hard: int = 12, within_s: float = 20.0):
        self.hard, self.within, self.hits = hard, within_s, []

    def hit(self, lost: int, now: float) -> bool:
        self.hits = [(t, n) for t, n in self.hits if now - t <= self.within] + [(now, lost)]
        return len(self.hits) >= 2 or lost >= self.hard

    def last(self) -> float:
        return self.hits[-1][0] if self.hits else -1e9


class Dangers:
    """Where he has been attacked, per planet, kept for good in the nav database: [(x, z)]."""

    SCHEMA = """CREATE TABLE IF NOT EXISTS nav_dangers (
        planet TEXT NOT NULL, x REAL NOT NULL, z REAL NOT NULL, at REAL NOT NULL)"""

    def __init__(self, db, planet: str):
        self.db, self.planet = db, planet
        with db._tx() as conn:
            conn.execute(self.SCHEMA)
            self.places = [(float(x), float(z)) for x, z in
                           conn.execute("SELECT x, z FROM nav_dangers WHERE planet = ?", (planet,)).fetchall()]

    def add(self, x: float, z: float):
        self.places.append((float(x), float(z)))
        with self.db._tx() as conn:
            conn.execute("INSERT INTO nav_dangers VALUES (?, ?, ?, ?)", (self.planet, float(x), float(z), time.time()))

    def near(self, x: float, z: float) -> float:
        """Metres to the nearest of them."""
        return min((math.dist((x, z), p) for p in self.places), default=float("inf"))

    def cells(self, res: float, most: float, radius_m: float) -> dict:
        """{cell: what a metre there costs on top}: `most` at the spot, nothing radius_m away. Two attacks at one place
        cost no more than one: what counts is the nearest."""
        out: dict[tuple[int, int], float] = {}
        n = int(radius_m / res) + 1
        for x, z in self.places if most > 0 else ():
            cx, cz = math.floor(x / res), math.floor(z / res)
            for i in range(-n, n + 1):
                for j in range(-n, n + 1):
                    v = most * (1.0 - math.hypot(i, j) * res / radius_m)
                    if v > out.get((cx + i, cz + j), 0.0):
                        out[(cx + i, cz + j)] = v
        return out
