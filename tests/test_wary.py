"""26 Dec, Marc: threat avoidance via the minimap. Out of town he keeps clear of the red rings."""
import math
from types import SimpleNamespace as NS

import pytest

from jedai.navigation.flee import Wary


def nearest(way, mob):
    pts = [(a[0] + (b[0] - a[0]) * i / 20, a[1] + (b[1] - a[1]) * i / 20) for a, b in zip(way, way[1:]) for i in range(21)]
    return min(math.dist(p, mob) for p in pts)


def walk(w, pos, goal, now=0.0):
    way = [pos]
    while math.dist(pos, goal) > 25 and len(way) < 60:
        p = w.way_round(pos, goal)
        if p is None:
            d = math.dist(pos, goal)
            p = tuple(pos[i] + (goal[i] - pos[i]) * min(1.0, 60 / d) for i in (0, 1))
        pos = p
        way.append(pos)
    return way + [goal]


def test_nobody_near_means_straight_on():
    w = Wary()
    assert w.way_round((0, 0), (1000, 0)) is None
    w.look([(0, 300)], (0, 0), 0)                       # north, he goes east
    assert w.way_round((0, 0), (1000, 0)) is None


def test_round_one_in_the_way_and_on_to_the_goal():
    w = Wary()
    w.look([(90, 150)], (0, 0), 0)                      # bearing 90 is east
    way = walk(w, (0, 0), (600, 0))
    assert nearest(way, (150, 0)) > 50 and way[-1] == (600, 0)
    assert sum(math.dist(a, b) for a, b in zip(way, way[1:])) < 700


def test_between_two_he_takes_the_wider_side_and_a_ring_of_them_does_not_hold_him():
    w = Wary()
    w.look([(90 - math.degrees(math.atan2(30, 200)), math.hypot(30, 200)), (90 + math.degrees(math.atan2(150, 200)), 250)], (0, 0), 0)
    way = walk(w, (0, 0), (500, 0))
    assert min(nearest(way, (200, 30)), nearest(way, (200, -150))) > 45
    w = Wary()
    w.look([(b, 120) for b in range(0, 360, 30)], (0, 0), 0)
    assert walk(w, (0, 0), (500, 0))[-1] == (500, 0)    # a price, never a wall


def test_one_that_is_not_seen_for_a_moment_stays_and_one_that_walks_is_one():
    w = Wary()
    assert w.look([(90, 100)], (0, 0), 0) and not w.look([], (0, 0), 3) and w.told == w.told and len(w.who) == 1
    assert w.look([(90, 120)], (0, 0), 6) and len(w.who) == 1      # 20 m on: moved, not a second one
    assert w.look([], (0, 0), 30) and not w.who


@pytest.mark.parametrize("wild", [True, False])
def test_only_on_a_trip_out_of_town(tmp_path, monkeypatch, wild):
    from test_trip import _badger
    ch = _badger(tmp_path, monkeypatch)
    runner, seen = NS(wary=None), []
    ch.registry = NS(names=lambda: ["navigate_to"], get=lambda n: NS(runner=runner))
    step = ch.step
    ch.step = lambda *a, **k: seen.append(runner.wary) or step(*a, **k)
    ch.badge("badge_fountain", walk=True, wild=wild)
    assert (seen[0] is not None) is wild and runner.wary is None


def test_townspeople_do_not_keep_him_in_town():
    """26 Dec, Bestine: the real places. One red ring at (-1500, -3525), the starport at (-1361, -3600)."""
    port, he, hut, him = (-1361.2, -3600.0), (-1427.0, -3572.0), (-4512.0, -2270.0), (-1500.0, -3525.0)
    b, m = math.degrees(math.atan2(him[0] - he[0], him[1] - he[1])) % 360, math.dist(he, him)
    without, w = Wary(), Wary(towns=[port])
    without.look([(b, m)], he, 0), w.look([(b, m)], he, 0)
    assert without.way_round(he, hut) is not None and w.way_round(he, hut) is None
    out = (-1900.0, -3370.0)                                   # and outside they count again
    w.look([(293, 150)], out, 20)
    assert w.way_round(out, hut) is not None
