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


class Wary:
    """Keeps clear of who has a red ring on the radar, while he walks (Marc, 26 Dec: "threat avoidance via the minimap").
    Every look gives places; the ring pulses, so one that isn't seen this time stays for keep_s. There is a price
    round each of them, never a wall: if there is no other way he still goes through. Only on trips out of town: in the
    cities red rings stand everywhere and none has bitten."""

    def __init__(self, most: float = 12.0, radius_m: float = 90.0, keep_s: float = 12.0, step_m: float = 12.0,
                 towns=(), town_m: float = 300.0, blocks=()):
        self.most, self.radius, self.keep, self.step = most, radius_m, keep_s, step_m
        self.towns, self.town = [tuple(t) for t in towns], town_m      # the ports: round them stand townspeople
        self.blocks = [tuple(b) for b in blocks]    # [(x, z, radius)]: a building he has just left, on the way he wants to go
        self.who, self.told = [], []                # [(x, z, last seen)], and where they stood when that last changed

    def look(self, seen, pos, now: float) -> bool:
        """seen: [(bearing from north, metres)]. True when the picture has changed."""
        spots = [(pos[0] + m * math.sin(math.radians(b)), pos[1] + m * math.cos(math.radians(b))) for b, m in seen]
        # 26 Dec, Bestine: a red ring 160 m from the starport, on his way out, and he went round and round among the houses
        # for ten minutes to keep clear of it. Who stands in a town is no threat.
        spots = [p for p in spots if all(math.dist(p, t) > self.town for t in self.towns)]
        old = [w for w in self.who if now - w[2] <= self.keep]
        for x, z in spots:                                       # the same one, a few steps on
            near = min(old, key=lambda w: math.dist(w[:2], (x, z)), default=None)
            if near is not None and math.dist(near[:2], (x, z)) <= 35.0:
                old.remove(near)
        self.who = [(x, z, now) for x, z in spots] + old
        here = [w[:2] for w in self.who]
        same = len(here) == len(self.told) and all(min((math.dist(p, q) for q in self.told), default=1e9) <= self.step for p in here)
        if not same:
            self.told = here
        return not same

    def price(self, x: float, z: float) -> float:
        """What a metre costs here: 1, and up to `most` more beside one of them. Two are worse than one."""
        solid = 30.0 if any(math.dist((x, z), b[:2]) < b[2] for b in self.blocks) else 0.0
        return 1.0 + solid + self.most * sum(max(0.0, 1.0 - math.dist((x, z), w) / self.radius) ** 2 for w in self.told)

    def way_round(self, pos, goal, ahead_m: float = 80.0, look_m: float = 280.0, cell: float = 10.0):
        """The point to make for now: about ahead_m along the cheapest way to the goal (or look_m towards it). None: nobody
        is anywhere near the straight line, go on as ever. The fine map stays out of it: one circle of prices there is
        25,000 cells, and he would stand still for minutes."""
        d = math.dist(pos, goal)
        if not (self.told or self.blocks) or d < 25.0:
            return None
        k = min(1.0, look_m / d)
        end = (pos[0] + (goal[0] - pos[0]) * k, pos[1] + (goal[1] - pos[1]) * k)
        n = max(1, int(d * k / cell))
        line = [(pos[0] + (end[0] - pos[0]) * i / n, pos[1] + (end[1] - pos[1]) * i / n) for i in range(n + 1)]
        if max(self.price(*q) for q in line) < 1.02:
            return None
        node = lambda q: (round((q[0] - pos[0]) / cell), round((q[1] - pos[1]) / cell))
        at = lambda c: (pos[0] + c[0] * cell, pos[1] + c[1] * cell)
        goal_c, most, cost = node(end), int(look_m / cell) + 14, {}
        best, came, heap, done = {(0, 0): 0.0}, {}, [(0.0, (0, 0))], set()
        while heap:
            _, c = heapq.heappop(heap)
            if c == goal_c:
                break
            if c in done:
                continue
            done.add(c)
            for i, j in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                e = (c[0] + i, c[1] + j)
                if abs(e[0]) > most or abs(e[1]) > most or e in done:
                    continue
                if e not in cost:
                    cost[e] = self.price(*at(e))
                g = best[c] + math.hypot(i, j) * cost[e]
                if g < best.get(e, 1e18):
                    best[e], came[e] = g, c
                    heapq.heappush(heap, (g + math.dist(e, goal_c), e))
        if goal_c not in came:
            return None
        way = [goal_c]
        while way[-1] in came:
            way.append(came[way[-1]])
        way = [at(c) for c in reversed(way)]
        # as far along it as the straight line there costs hardly more than the way itself
        out, walked, spent = way[min(1, len(way) - 1)], 0.0, 0.0
        for a, b in zip(way, way[1:]):
            walked += math.dist(a, b)
            spent += math.dist(a, b) * self.price(*b)
            m = max(1, int(math.dist(pos, b) / cell))
            straight = math.dist(pos, b) * sum(self.price(pos[0] + (b[0] - pos[0]) * i / m, pos[1] + (b[1] - pos[1]) * i / m)
                                               for i in range(1, m + 1)) / m
            if straight <= 1.1 * spent + 2.0:
                out = b
            if walked >= ahead_m:
                break
        return out
