"""24 Dec, evening (Marc): "if the bot has a known path to the waypoint, he should use it 99% of the time.
Seems silly doing slow exploration when it previously navigated there already.\""""
from types import SimpleNamespace as NS

import pytest

from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import NavDatabase
from jedai.navigation.move_evidence import MoveEvidence
from jedai.navigation.reach import costs, known_way

P = "corellia"


def _track(ev, cells):
    for a, b in zip(cells, cells[1:]):
        ev.add_pass(a, b)
        ev.add_pass(b, a)


def _planner(tmp_path, **kw):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=1)
    pl = DStarLite(db, P, resolution=1)
    pl.evidence = MoveEvidence(db, P, 1)
    pl.ev.update(kw)
    return pl


#  the way he knows: up, along, down again (40 cells); straight across is 20 cells he's never stood in
ROUND = [(0, z) for z in range(0, 11)] + [(x, 10) for x in range(1, 21)] + [(20, z) for z in range(9, -1, -1)]


def _new(pl, a, b):
    pl.set_goal(b[0] + .5, b[1] + .5)
    pl.set_start(a[0] + .5, a[1] + .5)
    pl.initialise()
    import math
    way = [(math.floor(x), math.floor(z)) for x, z in pl.get_planned_path(max_steps=200)]
    assert way[-1] == b or abs(way[-1][0] - b[0]) + abs(way[-1][1] - b[1]) <= 2
    return sum(pl.evidence.lived_in(c) <= 0 for c in way)


def test_known_way_joins_up_or_not(tmp_path):
    ev = _planner(tmp_path).evidence
    _track(ev, ROUND)
    assert known_way(ev, (0, 0), (20, 0)) == pytest.approx(35, abs=5)
    assert known_way(ev, (0, 0), (60, 0)) is None
    _track(ev, [(22, z) for z in range(0, 9)])                       # one cell of gap: a wall, perhaps
    assert known_way(ev, (0, 0), (26, 8), near=3) is None or known_way(ev, (0, 0), (25, 8)) is None
    assert known_way(ev, (0, 0), (25, 8), slack=1) is not None


def test_a_way_he_knows_beats_a_short_cut_he_does_not(tmp_path):
    pl = _planner(tmp_path, known_factor=5.0)
    _track(pl.evidence, [c for c in ROUND for _ in (0,)])
    pl.cost_unexplored = 1.5                                         # looks open: a tempting short cut
    pl.known_way = None
    assert _new(pl, (0, 0), (20, 0)) > 10                            # it takes the short cut
    pl2 = _planner(tmp_path, known_factor=5.0)
    pl2.cost_unexplored, pl2.known_way = 1.5, 40.0
    assert _new(pl2, (0, 0), (20, 0)) == 0                           # and now it doesn't


def test_when_the_way_he_knows_fails_him_he_still_gets_round(tmp_path):
    pl = _planner(tmp_path, known_factor=5.0, w_now=60.0, w_fail=30.0)
    _track(pl.evidence, ROUND)
    pl.known_way = 40.0
    for z in (9, 10, 11):                                            # something new stands across it
        for _ in range(4):
            pl.evidence.add_fail((9, 10), (10, z), sure=True)
    assert _new(pl, (0, 0), (20, 0)) > 0


def test_cheapest_of_several_places(tmp_path):
    pl = _planner(tmp_path)
    _track(pl.evidence, [(x, 0) for x in range(-30, 6)])
    pl.set_goal(0.5, 0.5), pl.set_start(0.5, 0.5), pl.initialise()
    c = costs(pl, (0, 0), (-40, 40, -40, 40), targets=[(5, 0), (-30, 0)], extra=100.0)
    assert c[(5, 0)] < c[(-30, 0)]
    near = costs(pl, (0, 0), (-40, 40, -40, 40), targets=[(5, 0), (-30, 0)], extra=5.0)
    assert (5, 0) in near and (-30, 0) not in near                   # not worth looking any further


def _seller(tmp_path):
    from jedai.harness.skills.travel import TravelTo
    pl = _planner(tmp_path)
    #  the hall behind the wall x = 0 has the terminal at (2, 0); he comes from x = -30, the way round is long
    _track(pl.evidence, [(x, 0) for x in range(-30, -1)])
    _track(pl.evidence, [(-30, z) for z in range(0, 40)] + [(x, 39) for x in range(-29, 5)] + [(4, z) for z in range(38, -1, -1)])
    t = TravelTo.__new__(TravelTo)
    t.runner = NS(planner=pl)
    return t, {"terminal": [4, 1], "terminals": [[2.0, 0.0]], "board": [-30, 5]}


def test_he_buys_from_this_side_of_the_wall(tmp_path):
    """Coronet: 117 m round the hall to a terminal that stood 4 m behind the wall beside him."""
    t, port = _seller(tmp_path)
    (x, z), term = t._place((-30.0, 3.0), port, "buy")
    assert x < 0 and abs(x - 2.0) <= t.BUY_AIM_M and term == (2.0, 0.0)


def test_where_they_refused_to_sell_he_does_not_go_again(tmp_path):
    t, port = _seller(tmp_path)
    (x, z), _ = t._place((-30.0, 3.0), port, "buy", avoid=[[-2.0, 0.0]])
    assert x > 0                                                     # round to the other side
    assert t._place((-30.0, 3.0), {"terminal": [4, 1]}, "buy") is None       # no positions: as before


def test_no_scan_on_ground_he_knows_within_a_metre(tmp_path):
    """13 of 13 scans on the last walks of the big trip, up to 97 s of a 210 s walk."""
    from jedai.navigation.runner import NavigationRunner
    ev = _planner(tmp_path).evidence
    _track(ev, [(x, 0) for x in range(0, 30)])
    r = NavigationRunner.__new__(NavigationRunner)
    r.cfg, r.vision_cfg = {"hop_mode": True}, {}
    r._scan_cfg = lambda: {"skip_walked_m": 12.0}
    r.db, r.planner_active = NS(res=1), True
    r.navigator = NS(_node=lambda x, z: (int(x // 1), int(z // 1)), known_target=None)
    path = [(x + .5, 1.5) for x in range(0, 13)]                     # one metre beside his own track
    r.planner = NS(evidence=ev, get_planned_path=lambda max_steps: path)
    assert r._route_walked((0.5, 1.5)) is True
    path[6] = (6.5, 4.5)
    assert r._route_walked((0.5, 1.5)) is False


def test_he_boards_from_the_first_place_in_reach_of_the_shuttle(tmp_path):
    """The server lets him board within 25 m of the shuttle; he used to walk up to its ticket collector."""
    t, port = _seller(tmp_path)
    port["transport"] = [-60.0, 0.0]
    (x, z), ship = t._place((-3.0, 0.0), port, "board")
    assert ship == (-60.0, 0.0) and 8.0 <= abs(x + 60.0) <= t.BOARD_AIM_M
    assert x > -60.0                                                 # on the side he comes from
    assert t._place((-3.0, 0.0), {"board": [0, 0]}, "board") is None


def test_every_port_has_its_places():
    from jedai.data import load_travel_ports, load_world_points
    import math
    ports, points = load_travel_ports(), load_world_points()
    assert len(ports) == 10
    for planet, by_name in ports.items():
        for name, p in by_name.items():
            assert any(w["name"] == name for w in points[planet]["travel"]), (planet, name)
            if p.get("terminals"):
                assert p["terminal"] and p.get("transport") and (p.get("board") or p.get("near_pad"))
                assert all(math.dist(q, p["transport"]) < 80 for q in p["terminals"]), (planet, name)
