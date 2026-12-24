"""
The same building in another city (24 Dec 2026).

15 of the 16 starports are one building, turned: put the shuttle of one on the shuttle of another and
turn it until the ticket terminals meet, and they fit to half a metre. 339 of the 386 cells he had walked
in Keren then lie on cells he had walked in Coronet, 3 on a wall. The outposts are one building too, on
seven planets. A player who knows the starport in Coronet knows it in Mos Eisley, and so should he:
where he has little of his own, what he learned in its twins counts as ground he knows.

Only his own experience (walked and bumped cells), only inside the building, never saved, and one bump of
his own on the spot beats it. Nothing here reads game geometry: the ports are matched by where their
terminals and shuttle are (jedai/data/travel_ports.json).
"""
from __future__ import annotations

import math

import numpy as np

FIT_M = 0.7                 # terminals and shuttle must agree this well (the ones we know: 0.06 to 0.47)


def _spots(entry):
    if not isinstance(entry, dict) or not entry.get("terminals") or not entry.get("transport"):
        return None
    return [tuple(map(float, t[:2])) for t in entry["terminals"]], tuple(map(float, entry["transport"][:2]))


def _angle(terms, ship):
    """The way from the shuttle to the middle of the terminals: the building's own x axis."""
    mx, mz = sum(t[0] for t in terms) / len(terms), sum(t[1] for t in terms) / len(terms)
    return math.atan2(mz - ship[1], mx - ship[0])


def turn_between(a, b):
    """Radians to turn port a (about its shuttle) so that it lies on port b; None: another building."""
    sa, sb = _spots(a), _spots(b)
    if sa is None or sb is None or len(sa[0]) != len(sb[0]):
        return None
    turn = _angle(*sb) - _angle(*sa)
    c, s = math.cos(turn), math.sin(turn)
    (ta, (ax, az)), (tb, (bx, bz)) = sa, sb
    worst = 0.0
    for x, z in ta:
        q = (bx + c * (x - ax) - s * (z - az), bz + s * (x - ax) + c * (z - az))
        worst = max(worst, min(math.dist(q, t) for t in tb))
    return turn if worst <= (FIT_M if len(ta) > 1 else 0.3) else None


def _inside(x, z, entry):
    """Which of these spots belong to the building (arrays). Beyond it every city is different."""
    terms, ship = _spots(entry)
    a = _angle(terms, ship)
    c, s = math.cos(a), math.sin(a)
    u, w = c * (x - ship[0]) + s * (z - ship[1]), -s * (x - ship[0]) + c * (z - ship[1])
    if len(terms) == 1:                                     # an outpost: the hut and the pad beside it
        reach = math.dist(terms[0], ship)
        return np.hypot(u - reach / 2.0, w) <= 26.0
    # a starport: the round hall and its landing field, measured from the shuttle (Coronet's map)
    return (u >= -28.0) & (u <= 83.0) & (w >= -62.0) & (w <= 47.0) & (np.hypot(u - 28.0, w + 8.0) <= 64.0)


def borrowed(db, planet: str, entry: dict, ports: dict, res: float):
    """
    (walked cells, bumped cells, [the ports they come from]) for the port `entry` on `planet`, from
    every port with the same building. Bumped = failed more often than not, and never stood in.
    """
    walked, bumped, names = set(), set(), []
    if _spots(entry) is None:
        return walked, bumped, names
    bx, bz = _spots(entry)[1]
    for other, by_name in ports.items():
        if not isinstance(by_name, dict):
            continue
        for name, e in by_name.items():
            if other == planet and e is entry:
                continue
            turn = turn_between(e, entry)
            if turn is None:
                continue
            ax, az = _spots(e)[1]
            k = 96.0 / res
            with db._tx() as conn:
                rows = conn.execute(
                    "SELECT tx, tz, SUM(fails), SUM(passes) FROM nav_moves WHERE planet = ? AND res = ? "
                    "AND tx BETWEEN ? AND ? AND tz BETWEEN ? AND ? GROUP BY tx, tz",
                    (other, float(res), ax / res - k, ax / res + k, az / res - k, az / res + k)).fetchall()
            if not rows:
                continue
            table = {(int(x), int(z)): (f, p) for x, z, f, p in rows}
            # ask of every cell here which cell it is over there: turning cells one by one leaves holes, and
            # spreading them to fill those eats the walls
            n = int(95.0 / res)
            gx, gz = np.meshgrid(np.arange(-n, n + 1), np.arange(-n, n + 1), indexing="ij")
            tx, tz = gx.ravel() + math.floor(bx / res), gz.ravel() + math.floor(bz / res)
            u, w = (tx + 0.5) * res - bx, (tz + 0.5) * res - bz
            c, s = math.cos(-turn), math.sin(-turn)
            x, z = ax + c * u - s * w, az + s * u + c * w
            keep = _inside(x, z, e)
            here = zip(tx[keep].tolist(), tz[keep].tolist())
            there = zip(np.floor(x[keep] / res).astype(int).tolist(), np.floor(z[keep] / res).astype(int).tolist())
            got, hit = set(), set()
            for a, b in zip(here, there):
                f, p = table.get(b, (0.0, 0.0))
                if p > 0:
                    got.add(a)
                elif f > 0:
                    hit.add(a)
            if len(got) < 10:
                continue
            walked |= got
            bumped |= hit
            names.append(name)
    return walked, bumped - walked, names
