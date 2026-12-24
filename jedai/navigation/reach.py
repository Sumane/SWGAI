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
