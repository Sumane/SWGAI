"""
The route D* planned against the one he walked (Marc, 25 Dec 2026: "we should also have an estimated route from D* to
compare to the route the bot actually took").

Every time D* makes a new route the navigator writes a "plan" event into the run's log: the route, its length, how much
of it is ground he knows, how many failed steps it expects and how long it should take. When the walk is over the two
are laid over each other: plan.png in the run folder, a line in the console, and tools/legs.py for many walks.

The seconds are the check on the cell prices: a price is time (step_price.py), so if walks keep taking longer than
planned, the prices are wrong, and the picture shows where.
"""
from __future__ import annotations

import math

S_PER_M = 0.65          # a metre with everything in: running, turning, looking (99 walks, 24 and 25 Dec: 0.54 to 0.76)


def corners(path) -> list:
    """The route without the points on its straight stretches."""
    out = []
    for i, p in enumerate(path):
        if 0 < i < len(path) - 1:
            a, b = path[i - 1], path[i + 1]
            if abs((p[0] - a[0]) * (b[1] - p[1]) - (p[1] - a[1]) * (b[0] - p[0])) < 1e-6:
                continue
        out.append((round(p[0], 1), round(p[1], 1)))
    return out


def describe(planner, target=None, max_steps: int = 3000) -> dict | None:
    """The route the planner has now, as the fields of a "plan" event."""
    path = planner.get_planned_path(max_steps=max_steps)
    if len(path) < 2:
        return None
    ev, steps, res = planner.evidence, getattr(planner, "steps", None), float(planner.resolution)
    nodes = [(math.floor(x / res), math.floor(z / res)) for x, z in path]
    metres = known = fails = 0.0
    for a, b in zip(nodes, nodes[1:]):
        d = math.dist(a, b) * res
        metres += d
        known += d if ev is not None and ev.lived_in(b) > 0 else 0.0
        if steps is not None and ev is not None:
            p = steps.chance(ev, a, b)
            fails += min(20.0, p / (1.0 - p))
    fail_m = steps.fail_cost_m if steps is not None else 0.0
    left = math.dist(path[-1], target) if target is not None else 0.0
    return {"path": corners(path), "metres": round(metres), "known": round(known / max(metres, 1e-6), 2),
            "fails": round(fails, 1), "secs": round((metres + fail_m * fails) * S_PER_M), "left": round(max(0.0, left - 2.0))}


def compare(ticks, events) -> dict | None:
    """First plan against the whole walk. None: no plan in the log."""
    plans = [e for e in events if e.get("kind") == "plan" and len(e.get("path") or ()) > 1]
    pos = [(t["t"], t["pos"][0], t["pos"][1]) for t in ticks if t.get("pos")]
    if not plans or len(pos) < 2:
        return None
    first = plans[0]
    walk = [p for p in pos if p[0] >= first["t"] - 1.0] or pos
    end = next((e for e in reversed(events) if e.get("kind") == "end"), {})
    walked = sum(math.dist(a[1:], b[1:]) for a, b in zip(walk, walk[1:]))
    # the first plan may only reach part of the way: the rest counts as the straight line
    out = {"planned_m": round(first["metres"] + first.get("left", 0)), "walked_m": round(walked),
           "planned_s": round(first["secs"] + first.get("left", 0) * S_PER_M), "took_s": round(walk[-1][0] - walk[0][0]),
           "planned_fails": first.get("fails"), "fails": sum(e.get("kind") == "move_fail" for e in events),
           "known": first.get("known"), "plans": len(plans), "result": end.get("result") or "cut off"}
    out["off_m"] = round(max(_off(p[1:], first["path"]) for p in walk)) if not first.get("left") else None
    # where the time went: the 8 m square he spent longest in
    spent = {}
    for a, b in zip(walk, walk[1:]):
        k = (int(a[1] // 8), int(a[2] // 8))
        spent[k] = spent.get(k, 0.0) + min(20.0, b[0] - a[0])
    k = max(spent, key=spent.get)
    out["longest"] = {"at": [k[0] * 8 + 4, k[1] * 8 + 4], "secs": round(spent[k])}
    return out


def _off(p, path) -> float:
    """How far p is from the route."""
    best = 1e9
    for a, b in zip(path, path[1:]):
        dx, dz = b[0] - a[0], b[1] - a[1]
        q = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dz) / max(1e-9, dx * dx + dz * dz)))
        best = min(best, math.hypot(p[0] - a[0] - q * dx, p[1] - a[1] - q * dz))
    return best


def say(c: dict) -> str:
    s = (f"[plan] planned {c['planned_m']} m in {c['planned_s']} s, walked {c['walked_m']} m in {c['took_s']} s ({c['result']}); "
         f"failed steps {c['planned_fails']:g} expected, {c['fails']} happened; {c['plans']} plans")
    if c["took_s"] > 1.5 * c["planned_s"] + 15:
        s += f"; longest at ({c['longest']['at'][0]},{c['longest']['at'][1]}): {c['longest']['secs']} s"
    return s


def draw(ticks, events, size: int = 1000):
    """Planned (yellow, later plans grey) and walked (green to red with time), bumps as red squares. North is up."""
    import cv2
    import numpy as np
    plans = [e for e in events if e.get("kind") == "plan" and len(e.get("path") or ()) > 1]
    pos = [(t["t"], t["pos"][0], t["pos"][1]) for t in ticks if t.get("pos")]
    c = compare(ticks, events)
    if c is None:
        return None
    pts = [p[1:] for p in pos] + [tuple(q) for q in plans[0]["path"]]
    xs, zs = [p[0] for p in pts], [p[1] for p in pts]
    span = max(max(xs) - min(xs), max(zs) - min(zs), 20.0) * 1.12
    cx, cz, s = (max(xs) + min(xs)) / 2, (max(zs) + min(zs)) / 2, size / span

    def P(p):
        return int(size / 2 + (p[0] - cx) * s), int(60 + size / 2 - (p[1] - cz) * s)
    img = np.full((size + 60, size, 3), 250, np.uint8)
    g = 10 if span < 150 else 50 if span < 700 else 200
    for v in range(int((cx - span / 2) // g) * g, int(cx + span / 2) + g, g):
        cv2.line(img, P((v, cz - span)), P((v, cz + span)), (228, 228, 228), 1)
        cv2.putText(img, str(v), (P((v, cz))[0] + 2, size + 52), 0, 0.4, (130, 130, 130), 1)
    for v in range(int((cz - span / 2) // g) * g, int(cz + span / 2) + g, g):
        cv2.line(img, P((cx - span, v)), P((cx + span, v)), (228, 228, 228), 1)
        cv2.putText(img, str(v), (3, P((cx, v))[1] - 3), 0, 0.4, (130, 130, 130), 1)
    for e in plans[1:]:
        for a, b in zip(e["path"], e["path"][1:]):
            cv2.line(img, P(a), P(b), (200, 200, 200), 1, cv2.LINE_AA)
    for a, b in zip(plans[0]["path"], plans[0]["path"][1:]):
        cv2.line(img, P(a), P(b), (0, 190, 240), 7, cv2.LINE_AA)
    t0, t1 = pos[0][0], max(pos[-1][0], pos[0][0] + 1)
    for a, b in zip(pos, pos[1:]):
        f = (b[0] - t0) / (t1 - t0)
        cv2.line(img, P(a[1:]), P(b[1:]), (40, int(150 * (1 - f)), int(220 * f)), 2, cv2.LINE_AA)
    r = max(3, int(s / 2))
    for e in events:
        if e.get("kind") == "move_fail" and e.get("to"):
            x, y = P((e["to"][0] + 0.5, e["to"][1] + 0.5))
            cv2.rectangle(img, (x - r, y - r), (x + r, y + r), (40, 40, 210), 2)
    cv2.circle(img, P(pos[0][1:]), 8, (60, 140, 0), -1)
    cv2.circle(img, P(pos[-1][1:]), 8, (0, 0, 200), -1)
    img[:60] = 40
    cv2.putText(img, f"planned (yellow) {c['planned_m']} m, {c['planned_s']} s, {c['planned_fails']:g} failed steps, {100 * (c['known'] or 0):.0f}% known ground",
                (10, 23), 0, 0.55, (0, 210, 255), 1, cv2.LINE_AA)
    cv2.putText(img, f"walked {c['walked_m']} m, {c['took_s']} s, {c['fails']} failed steps (red squares), {c['plans']} plans: {c['result']}",
                (10, 48), 0, 0.55, (240, 240, 240), 1, cv2.LINE_AA)
    return img
