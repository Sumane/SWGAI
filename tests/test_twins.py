"""The same building in another city: what he learned in one starport he knows in all of them (24 Dec)."""
import math

import pytest

from jedai.data import load_travel_ports
from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import NavDatabase
from jedai.navigation.move_evidence import MoveEvidence
from jedai.navigation.reach import known_way
from jedai.navigation.twins import borrowed, turn_between

CORONET = {"transport": [0.5, 0.5], "terminals": [[48.5, 3.5], [51.5, 12.5], [48.5, -2.5], [51.5, -13.0]]}


def turned(port, deg, to):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    (ax, az), f = port["transport"], None
    f = lambda p: [to[0] + c * (p[0] - ax) - s * (p[1] - az), to[1] + s * (p[0] - ax) + c * (p[1] - az)]  # noqa: E731
    return {"transport": list(to), "terminals": [f(t) for t in port["terminals"]]}, f


def test_the_real_ports():
    """All starports but Theed's hangar are one building, all outposts another."""
    P = load_travel_ports()
    kinds = {}
    for planet, by in P.items():
        for name, e in by.items():
            if e.get("transport") and e.get("terminals"):
                kinds[name] = (turn_between(P["corellia"]["Coronet Starport"], e) is not None,
                               turn_between(P["yavin4"]["Yavin IV Labor Outpost"], e) is not None)
    assert sum(a for a, _ in kinds.values()) == 15 and sum(b for _, b in kinds.values()) == 12
    assert kinds["Mos Eisley Starport"] == (True, False) and kinds["Theed Spaceport"] == (False, False)
    assert kinds["Rebel Outpost"] == (False, True)


@pytest.fixture
def two(tmp_path):
    """He knows a corridor from the pad to the terminals in one city, and a wall beside it."""
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=1)
    ev = MoveEvidence(db, "corellia", 1)
    for x in range(5, 46):
        for z in (0, 1, 2):
            ev.add_pass((x - 1, z), (x, z))
    for x in range(5, 46):
        ev.add_fail((x, 2), (x, 3))
    for x in range(200, 230):                                   # and a street, far outside the building
        ev.add_pass((x - 1, 0), (x, 0))
    other, f = turned(CORONET, 113.0, (1000.5, -2000.5))
    return db, {"corellia": {"A": CORONET}, "talus": {"B": other}}, other, f


def cell(p):
    return math.floor(p[0]), math.floor(p[1])


def test_he_knows_the_way_in_the_other_city(two):
    db, ports, other, f = two
    walked, bumped, names = borrowed(db, "talus", other, ports, 1.0)
    assert names == ["A"] and 100 <= len(walked) <= 145 and 25 <= len(bumped) <= 50
    ev = MoveEvidence(db, "talus", 1)
    start, goal = cell(f((6.5, 1.5))), cell(f((43.5, 1.5)))
    assert known_way(ev, start, goal, near=1) is None
    ev.lend(walked, bumped)
    assert 35 <= known_way(ev, start, goal, near=1) <= 48
    assert not any(cell(f((x + .5, .5))) in walked for x in range(200, 230))       # the street isn't here


def _planner(db, ev, start, goal):
    pl = DStarLite(db, "talus", resolution=1)
    pl.evidence = ev
    pl.ev.update(w_fail=30.0, w_pass=60.0, w_now=60.0, twin_wall=45.0, twin_cost=1.5, near_fail=20.0)
    pl.set_goal(*goal)
    pl.set_start(*start)
    return pl


def test_what_he_knows_from_there_has_a_price_and_his_own_bump_beats_it(two):
    db, ports, other, f = two
    ev = MoveEvidence(db, "talus", 1)
    ev.lend(*borrowed(db, "talus", other, ports, 1.0)[:2])
    pl = _planner(db, ev, f((6.5, 1.5)), f((43.5, 1.5)))
    pl.initialise()
    n = cell(f((20.5, 1.5)))
    m = (n[0] + 1, n[1])
    assert n in ev.twin and pl._edge_cost(m, n) == pytest.approx(1.5)              # his own ground 1, new 3
    w = next(c for c in ev.twin_wall)
    assert pl._edge_cost((w[0] + 1, w[1]), w) >= 45.0
    ev.add_fail(m, n, sure=True)
    assert pl._edge_cost(m, n) >= 90.0                                             # it isn't the same here after all
    ev.lend(ev.twin | {n}, set())
    assert n not in ev.twin                                                         # and it stays that way


def test_nothing_of_it_is_saved(two):
    db, ports, other, _f = two
    ev = MoveEvidence(db, "talus", 1)
    ev.lend(*borrowed(db, "talus", other, ports, 1.0)[:2])
    assert len(MoveEvidence(db, "talus", 1)) == 0 and not MoveEvidence(db, "talus", 1).walked()


def test_a_starport_without_a_walk_borrows_kerens():
    """25 Dec, deliver_26: 13 minutes round Kaadara's starport with the ticket terminal inside."""
    from jedai.data import load_travel_ports
    ports = load_travel_ports()
    k = ports["naboo"]["Kaadara Starport"]
    assert k["indoor"] and k["walks_from"] == "Keren Starport" and k["entrance"] == [5211, 6679]
    assert k["terminal"] == [5247, 6685] and math.dist(k["to_entrance"][-1], k["terminal"]) < 4      # its own spots stay
    assert math.dist(k["to_board"][-1], k["board"]) < 7
    assert all(math.dist(a, b) < 9 for a, b in zip(k["to_entrance"], k["to_entrance"][1:]))
    # he had stood in this doorway: (5215..5221, 6677..6680)
    assert min(math.dist((5218, 6677), q) for q in k["to_entrance"]) < 1.5
    # who has a walk keeps it, who is another building gets none
    assert "walks_from" not in ports["naboo"]["Keren Starport"] and "walks_from" not in ports["corellia"]["Coronet Starport"]
    assert "walks_from" not in ports["naboo"]["Theed Spaceport"] and "walks_from" not in ports["naboo"]["Kaadara Shuttleport"]
    got = [n for ps in ports.values() for n, e in ps.items() if e.get("walks_from")]
    assert len(got) == 13, got
