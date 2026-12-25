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


def _slow_price(pl, a, b):
    """The price worked out in full, as before 24 Dec's short cut for ground where nothing ever happened."""
    zone, pl.evidence.zone = pl.evidence.zone, None
    try:
        return pl._edge_cost(a, b)
    finally:
        pl.evidence.zone = zone


@pytest.mark.parametrize("known", [None, 40.0])
def test_the_short_cut_for_untouched_ground_changes_no_price(tmp_path, known):
    import random
    pl = _planner(tmp_path, known_factor=5.0, region=6.0, region_r=4, clearance=0.7, between=6.0, twin_wall=45.0)
    ev, r = pl.evidence, random.Random(4)
    _track(ev, ROUND)
    pl.known_way = known
    pl.hints = NS(track_votes=True, _votes={(30, 5): (0.0, 2.0)}, multiplier=lambda n: 1.0)
    pl._cell_states[(-15, 3)], pl._slow[(28, 8)] = 1, 4.0

    def same():
        for _ in range(4000):
            a = (r.randint(-20, 40), r.randint(-15, 25))
            b = (a[0] + r.choice((-1, 0, 1)), a[1] + r.choice((-1, 0, 1)))
            if a != b:
                assert pl._edge_cost(a, b) == pytest.approx(_slow_price(pl, a, b)), (a, b)
    same()
    assert (38, 20) not in ev.zone
    for _ in range(2):
        ev.add_fail((37, 20), (38, 20), sure=True)          # something new, out there
    ev.lend({(-18, -12)}, {(-18, -14)})
    same()


def test_a_step_that_worked_does_not_empty_what_it_knows_of_the_walls(tmp_path):
    ev = _planner(tmp_path).evidence
    ev.add_fail((0, 0), (1, 0))
    assert ev.near_failed((3, 0), 4) == 1 and ev._near
    ev.add_pass((10, 0), (11, 0))
    assert ev._near
    ev.add_pass((0, 1), (1, 0))                             # and this one takes the wall away
    ev.add_pass((0, 1), (1, 0))
    assert ev.near_failed((3, 0), 4) == 0


def test_new_ground_is_planned_a_bit_at_a_time_a_known_way_to_its_end(tmp_path):
    """24 Dec, night: 180 m of new ground was 13 s of planning, 260 m gave no route at all."""
    from jedai.navigation.navigator import Navigator
    pl = _planner(tmp_path, known_factor=5.0)
    _track(pl.evidence, [(x, 0) for x in range(0, 201)])
    n = Navigator.__new__(Navigator)
    n.cfg = {"dstar_horizon_m": 300.0, "dstar_horizon_new_m": 120.0}
    n.r = NS(planner=pl)
    n._node = lambda x, z: (int(x // 1), int(z // 1))
    x, z, carrot = n._dstar_goal(0.5, 200.5, (0.5, 0.5))
    assert carrot and z == pytest.approx(120.5) and n._horizon == 120.0
    assert n._dstar_goal(200.5, 0.5, (0.5, 0.5)) == (200.5, 0.5, False)
    assert n._dstar_goal(0.5, 100.5, (0.5, 0.5)) == (0.5, 100.5, False)
    n.cfg["dstar_horizon_new_m"] = 0.0
    assert n._dstar_goal(0.5, 200.5, (0.5, 0.5)) == (0.5, 200.5, False)


def test_as_far_as_he_knows_the_way_then_explore(tmp_path):
    """24 Dec 22:53, Bela Vistal: the ticket terminal was 10 m beside the track he had walked an hour before."""
    from jedai.navigation.navigator import Navigator
    from jedai.navigation.reach import known_part
    pl = _planner(tmp_path, known_factor=5.0)
    track = [(x, 0) for x in range(0, 41)] + [(40, z) for z in range(1, 41)] + [(x, 40) for x in range(41, 151)]
    _track(pl.evidence, track)
    cell, way, left = known_part(pl.evidence, (0, 0), (150, 52))
    assert cell[1] == 40 and 140 <= cell[0] <= 150 and left < 13 and way > 150
    assert known_part(pl.evidence, (0, 0), (-150, 0)) is None          # it leads the other way
    assert known_part(pl.evidence, (0, 60), (150, 52)) is None         # too far off it
    assert known_part(pl.evidence, (-6, 3), (150, 52))[0] == cell      # a few metres beside it is fine
    n = Navigator.__new__(Navigator)
    n.cfg = {"dstar_horizon_m": 300.0, "dstar_horizon_new_m": 80.0}
    n.r = NS(planner=pl)
    n._node = lambda x, z: (int(x // 1), int(z // 1))
    goal = n._dstar_goal(150.5, 52.5, (0.5, 0.5))
    assert goal == (cell[0] + 0.5, 40.5, True) and n._horizon == 16.0
    n._look_for_known_way((0.5, 0.5), goal[:2])
    assert pl.known_way == pytest.approx(way, rel=0.05)


def test_a_straight_line_may_run_beside_his_track_but_not_near_a_bump(tmp_path):
    """24 Dec 22:54, Bela Vistal: he copied every zigzag of the way there in hops of 1 m."""
    from jedai.navigation.navigator import Navigator
    pl = _planner(tmp_path, known_factor=5.0, clearance=0.7)
    track = [(x, 1 if x % 7 == 3 else 0) for x in range(0, 13)]
    _track(pl.evidence, track)
    pl.known_way = 12.0
    n = Navigator.__new__(Navigator)
    n.r = NS(planner=pl)
    n._node = lambda x, z: (int(x // 1), int(z // 1))
    pl.get_planned_path = lambda max_steps=60: [(x + .5, z + .5) for x, z in track]
    a, b = (0.5, 0.5), (12.5, 0.5)
    n.cfg = {"cut_slack": 1.0, "cut_beside": 0}
    assert n._line_as_good_as_route(a, b) is False
    n.cfg["cut_beside"] = 2
    assert n._line_as_good_as_route(a, b) is True
    pl.evidence.add_fail((3, 1), (3, 0))                             # that's why he went round it
    pl.evidence.add_fail((2, 0), (3, 0))
    assert n._line_as_good_as_route(a, b) is False


def test_the_way_he_came_is_on_the_map_when_he_arrives(tmp_path):
    """25 Dec, Theed: he had felt his way through the alleys in hops, which wrote nothing down, and on the
    way back it was "no way he knows"."""
    import math
    import types
    from jedai.navigation.navigator import Navigator
    from jedai.navigation.reach import known_way
    ev = MoveEvidence(NavDatabase(str(tmp_path / "n.db"), resolution=1), "naboo", 1.0)
    nav = types.SimpleNamespace(_evidence=lambda: ev, mounted=False, cell=1.0,
                                _node=lambda x, z: (int(math.floor(x)), int(math.floor(z))))
    # east 20 m, into a dead end to the north and back, on to the east; readings 2-4 m apart
    pts = [(float(x), 0.0) for x in range(0, 21, 4)] + [(20.0, 6.0), (20.0, 12.0), (20.0, 5.0), (20.0, 0.0)] \
        + [(float(x), 0.0) for x in range(23, 45, 3)]
    assert Navigator.remember_way(nav, pts) >= 40
    w = ev.walked()
    assert (10, 0) in w and (30, 0) in w and (20, 9) not in w
    assert known_way(ev, (0, 0), (43, 0), slack=0) is not None
    assert Navigator.remember_way(nav, pts) == 0                        # nothing new the second time
    ev2 = MoveEvidence(NavDatabase(str(tmp_path / "n2.db"), resolution=1), "naboo", 1.0)
    nav._evidence = lambda: ev2
    assert Navigator.remember_way(nav, [(0.0, 0.0), (3.0, 0.0), (90.0, 0.0), (93.0, 0.0)]) == 3
    assert (50, 0) not in ev2.walked()                                  # no readings there: nothing made up


def test_old_walks_go_on_the_map_from_their_logs(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    db = tmp_path / "nav.db"
    MoveEvidence(NavDatabase(str(db), resolution=1), P, 1)
    for name, end, mounted in (("2026-12-24_120000_a", "arrived", False), ("2026-12-24_130000_b", "stuck", False),
                               ("2026-12-24_140000_c", "arrived", True), ("2026-12-01_120000_d", "arrived", False)):
        d = tmp_path / "logs" / name
        d.mkdir(parents=True)
        z = 10.0 * len(list((tmp_path / "logs").iterdir()))
        (d / "ticks.jsonl").write_text("\n".join(json.dumps(
            {"pos": [float(x), z], "layer": P, "mounted": mounted}) for x in range(0, 31, 3)))
        (d / "events.jsonl").write_text(json.dumps({"kind": "start"}) + "\n" + json.dumps({"kind": "end", "result": end}))
    root = Path(__file__).resolve().parents[1]

    def tool(*a):
        r = subprocess.run([sys.executable, str(root / "tools" / "remember_ways.py"), "--db", str(db), "--logs",
                            str(tmp_path / "logs"), *a], capture_output=True, text=True, cwd=root)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip().splitlines()[-1]
    assert tool() == "30 steps would be added (dry run)"
    assert MoveEvidence(NavDatabase(str(db), resolution=1), P, 1).walked() == set()
    assert tool("--apply") == "30 steps added" and tool() == "0 steps would be added (dry run)"
    assert (15, 10) in MoveEvidence(NavDatabase(str(db), resolution=1), P, 1).walked()


def test_the_same_bump_twice_on_ground_he_knows_is_no_guess(tmp_path):
    """25 Dec, simulator, Theed: he stopped at a cell he had walked through before; "suspect, 1st bump", 12 times
    in a row, because the old passes outweighed a guess, and gave up as trapped."""
    from jedai.navigation.grid_db import SUSPECT
    from jedai.navigation.navigator import Navigator
    pl = _planner(tmp_path, w_now=60.0)
    _track(pl.evidence, [(x, 0) for x in range(0, 12)])
    for _ in range(5):
        pl.evidence.add_pass((4, 0), (5, 0))
    n = Navigator.__new__(Navigator)
    n.cfg, n._blamed, n._last_mark_pos, n.r = {}, {}, None, NS(planner=pl, mounted=False)
    n._evidence, n._ev = (lambda: pl.evidence), (lambda *a, **k: None)
    n._node = lambda x, z: (int(x // 1), int(z // 1))
    price = lambda: pl._edge_cost((4, 0), (5, 0))
    first = price()
    n._record_fail(5.5, 0.5, SUSPECT, (4.5, 0.5))
    assert price() == pytest.approx(first, abs=2.0)              # once: his old steps say it's a way
    n._record_fail(5.5, 0.5, SUSPECT, (4.5, 0.5))
    assert price() > first + 20                                  # twice: not now, go round
    n._record_passes([(4.5, 0.5), (5.5, 0.5)])                   # he got through: forgotten
    assert price() == pytest.approx(first, abs=2.0) and n._blamed == {}


# --- 25 Dec: a way with a short hole in it, and what lies between two walks ------------------------
def _nav_with(tmp_path, tracks):
    """A navigator whose map holds these tracks: lists of cells, a metre apart."""
    from jedai.navigation.navigator import Navigator
    pl = _planner(tmp_path, known_factor=5.0)
    for t in tracks:
        _track(pl.evidence, t)
    n = Navigator.__new__(Navigator)
    n.cfg, n.r = {}, NS(planner=pl)
    n._node = lambda x, z: (int(x // 1), int(z // 1))
    n._ev = lambda *a, **k: None
    return n, pl


def test_a_shorter_way_with_a_short_hole_beats_a_long_one_he_knows_all_of(tmp_path):
    """Theed: 190 m of a walk whose first 9 m weren't on the map, against 292 m through an alley."""
    short = [(x, 0) for x in range(0, 60)]                                      # 9 m short of the goal at x = 69
    long = [(0, z) for z in range(0, 45)] + [(x, 44) for x in range(1, 70)] + [(69, z) for z in range(43, -1, -1)]
    n, pl = _nav_with(tmp_path, [short, long])
    pl.set_goal(69, 0)
    assert not n._look_for_known_way((0, 0), (69, 0))
    assert 60 < pl.known_way < 80 and (65, 0) in pl.known_gap and (30, 20) not in pl.known_gap
    pl.set_start(0, 0)
    pl.initialise()
    assert max(z for _, z in pl.get_planned_path(max_steps=200)) < 8


def test_a_long_hole_is_no_known_way(tmp_path):
    n, pl = _nav_with(tmp_path, [[(x, 0) for x in range(0, 40)]])
    pl.set_goal(90, 0)
    ready = n._look_for_known_way((0, 0), (90, 0))
    assert pl.known_way is None and pl.known_gap == () and ready and pl.path_cost() < float("inf")


def test_what_lies_between_two_walks_is_part_of_the_next_ones_track(tmp_path, monkeypatch):
    from jedai.navigation import runner as rm
    t = {"now": 1000.0}
    monkeypatch.setattr(rm.time, "time", lambda: t["now"])
    r = rm.NavigationRunner.__new__(rm.NavigationRunner)
    r.planet = "naboo"
    r._crumbs = [(100.0, 5, 5, "naboo"), (990.0, 900, 900, "corellia"), (991.0, 0, 0, "naboo"), (995.0, 3, 0, "naboo"),
                 (999.0, 3, 10, "naboo")]
    got = r._since_last_walk()
    assert got[0] == (0, 0) and got[-1] == (3, 10) and len(got) == 5            # the 10 m to the NPC are filled in
    r._crumbs += [(1000.0, 40, 10, "naboo")]                                    # 37 m at once: not walked
    assert r._since_last_walk() == [(40, 10)]
