"""
Which of several spots is the cheapest to walk to? D* answers "how do I get THERE"; at a port the
question is "where can I stand to do it": anywhere within range of any of the ticket terminals.

24 Dec, Coronet: he walked 117 m round the hall to one terminal and 137 m back to the shuttle,
while another stood 4 m behind the wall he had come past, and the server sells through walls.
"""
from __future__ import annotations

import heapq

STEPS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))


def costs(planner, start, box, targets=None, back=False, extra=60.0, limit=600.0) -> dict:
    """{cell: price of the cheapest walk start -> cell} (back=True: cell -> start), at the planner's
    own prices. Stays inside box (x0, x1, z0, z1, cells). With targets, stops once it is `extra`
    dearer than the first of them it reached. start: a cell, or {cell: what it costs to begin there}."""
    x0, x1, z0, z1 = box
    best = dict(start) if isinstance(start, dict) else {start: 0.0}
    done, heap = {}, [(c, n) for n, c in best.items()]
    heapq.heapify(heap)
    targets = set(targets or ())
    while heap:
        c, n = heapq.heappop(heap)
        if n in done:
            continue
        if c > limit:
            break
        done[n] = c
        if n in targets:
            limit = min(limit, c + extra)
        for dx, dz in STEPS:
            m = (n[0] + dx, n[1] + dz)
            if m in done or not (x0 <= m[0] <= x1 and z0 <= m[1] <= z1):
                continue
            w = c + (planner._edge_cost(m, n) if back else planner._edge_cost(n, m))
            if w < best.get(m, float("inf")):
                best[m] = w
                heapq.heappush(heap, (w, m))
    return done


def known_way(evidence, start, goal, near=3, slack=0):
    """
    Length in cells of the shortest way start -> goal over ground he has stood on, or None if what he
    knows doesn't join up. Both ends may lie up to `near` cells off it; slack=1 steps over gaps of one
    cell too: a track can have holes where he ran between two looks.
    """
    walked = evidence.walked()
    if not walked:
        return None

    def close(c):
        return [(c[0] + dx, c[1] + dz) for dx in range(-near, near + 1) for dz in range(-near, near + 1)
                if (c[0] + dx, c[1] + dz) in walked]
    ends = set(close(goal))
    heap = [(0.0, n) for n in close(start)]
    if not ends or not heap:
        return None
    heapq.heapify(heap)
    jumps = [(dx, dz, (dx * dx + dz * dz) ** 0.5) for dx in range(-1 - slack, 2 + slack)
             for dz in range(-1 - slack, 2 + slack) if dx or dz]
    done = set()
    while heap:
        c, n = heapq.heappop(heap)
        if n in done:
            continue
        if n in ends:
            return c
        done.add(n)
        for dx, dz, d in jumps:
            m = (n[0] + dx, n[1] + dz)
            if m in walked and m not in done:
                heapq.heappush(heap, (c + d, m))
    return None


def known_part(evidence, start, goal, unknown=3.0, join=25, slack=1):
    """
    The way he knows doesn't run from here all the way to the goal: is it still worth taking? Off to it (at
    most `join` cells), along it, and off again to the goal, a cell he doesn't know costing `unknown` times
    a known one. Returns (cell where he leaves it, cells along it, cells left from there in a straight line),
    or None when straight across is as good. (24 Dec 22:53, Bela Vistal: he had walked from the shuttleport
    to the fountain, the ticket terminal was 10 m beside that track, and he set off exploring.)
    """
    walked = evidence.walked()

    def far(a, b):
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
    heap = [(unknown * far(n, start), 0.0, n) for n in walked
            if abs(n[0] - start[0]) <= join and abs(n[1] - start[1]) <= join]
    if not heap:
        return None
    heapq.heapify(heap)
    jumps = [(dx, dz, (dx * dx + dz * dz) ** 0.5) for dx in range(-1 - slack, 2 + slack)
             for dz in range(-1 - slack, 2 + slack) if dx or dz]
    direct = unknown * far(start, goal)
    best, at, done = direct, None, set()
    while heap:
        c, along, n = heapq.heappop(heap)
        if c >= best:
            break                                   # further along can't be cheaper any more
        if n in done:
            continue
        done.add(n)
        left = far(n, goal)
        if c + unknown * left < best:
            best, at = c + unknown * left, (n, along, left)
        for dx, dz, d in jumps:
            m = (n[0] + dx, n[1] + dz)
            if m in walked and m not in done:
                heapq.heappush(heap, (c + d, along + d, m))
    return at if at is not None and best <= 0.8 * direct and at[1] > 6 else None
