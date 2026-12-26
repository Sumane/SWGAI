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


def _in_bestine(tmp_path, pos):
    import jedai.harness.chain as C
    from jedai.harness.skill import Result
    from jedai.harness.state import WorldState
    ch = C.Chain.__new__(C.Chain)
    ch.settings, ch.state, ch.at, ch.legs = NS(planet="tatooine", raw={"harness": {}}), WorldState(tmp_path / "w.db"), list(pos), []
    ch._pos = lambda: tuple(ch.at)

    def step(skill, why, **kw):
        ch.legs.append((round(kw["x"]), round(kw["z"])))
        ch.at = [kw["x"], kw["z"]]
        return Result("ok", "", {})
    ch.step = step
    return ch


def test_out_of_the_starport_by_its_door_and_round_it(tmp_path):
    """26 Dec: 40 minutes along the west wall of Bestine's starport. The door is in the east, the hut in the west."""
    ch = _in_bestine(tmp_path, (-1408.0, -3537.0))
    port = ch.port_around(ch._pos())
    assert port["name"] == "Bestine Starport"
    assert ch.leave_port(port).ok
    door, mid = (-1292, -3591), port["transport"][:2]
    assert 9 < math.dist(ch.legs[0], (-1328, -3597)) < 15 and ch.legs[0][0] > -1328      # inside the hall, not at its wall
    assert door in ch.legs and ch.legs[-1][0] > door[0]
    assert math.dist(ch.legs[-1], mid) > math.dist(door, mid) + 10
    # from there to the hut: round the building, not back in at the door
    w, hut, pos = Wary(blocks=[(*mid, ch.PORT_M - 10.0)]), (-4512.0, -2270.0), tuple(ch.at)
    way = [pos]
    while way[-1][0] > -1600 and len(way) < 30:
        p = w.way_round(way[-1], hut)
        if p is None:
            d = math.dist(way[-1], hut)
            p = tuple(way[-1][i] + (hut[i] - way[-1][i]) * 60 / d for i in (0, 1))
        way.append(p)
    assert way[-1][0] <= -1600 and nearest(way, mid) > 70
    assert ch.leave_port(port).reason == "outside" and ch.port_around((-1600.0, -3500.0)) is None


def test_from_the_landing_place_by_the_recorded_walk(tmp_path):
    ch = _in_bestine(tmp_path, (-1367.0, -3601.0))
    port = ch.port_around(ch._pos())
    assert ch.leave_port(port).ok
    south = [q for q in ch.legs if q[1] < -3625]
    assert len(south) >= 3 and ch.legs.index(south[0]) < ch.legs.index((-1292, -3591))
