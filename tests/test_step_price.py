"""Prices of steps, measured from his own walks (navigation/step_price.py), and D* with them."""
import json
import math

import pytest

from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import NavDatabase
from jedai.navigation.move_evidence import MoveEvidence
from jedai.navigation.step_price import FEATURES, StepPrice, features


def _ev(tmp_path):
    return MoveEvidence(NavDatabase(str(tmp_path / "n.db"), resolution=1), "naboo", 1.0)


def _planner(tmp_path, ev, start, goal, **change):
    p = DStarLite(ev.db, "naboo", resolution=1, cost_clear=1.0, cost_unexplored=3.0)
    p.evidence, p.steps = ev, StepPrice(change=change)
    p.set_goal(*goal)
    p.set_start(*start)
    p.initialise()
    return p


def test_the_file_fits_the_code():
    s = StepPrice()
    assert len(s.w) == len(FEATURES) and s.w0 < -2 and 10 < s.fail_cost_m < 60
    bad = {"features": ["x"], "intercept": 0, "weights": [0], "fail_cost_m": 1}
    with pytest.raises(ValueError):
        StepPrice(bad)


def test_what_happened_moves_the_price_the_right_way(tmp_path):
    ev, s = _ev(tmp_path), StepPrice()
    a, b = (0, 0), (0, 1)
    new = s.price(ev, a, b)
    assert 1.3 < new < 3.0
    ev.add_fail(a, b)
    s.forget()
    once = s.price(ev, a, b)
    ev.add_fail(a, b)
    s.forget()
    twice = s.price(ev, a, b)
    # once is a coin toss at the worst, twice has never worked again; and nothing is ever solid
    assert new < once < 60 and twice > 300 and math.isfinite(twice)
    for _ in range(4):
        ev.add_pass(a, b)
    s.forget()
    assert s.price(ev, a, b) < once


def test_a_row_of_bumps_is_a_wall_from_one_side_and_goes_on_past_its_end(tmp_path):
    ev = _ev(tmp_path)
    for x in (0, 4, 8):
        ev.add_fail((x, 0), (x, 1))                         # pushed north, three times
    i = {n: k for k, n in enumerate(FEATURES)}
    through, along, back = (features(ev, *s) for s in (((6, 0), (6, 1)), ((5, 1), (6, 1)), ((6, 2), (6, 1))))
    assert through[i["line"]] > 1 and along[i["line"]] == 0 and back[i["line"]] == 0
    past = [features(ev, (x, 0), (x, 1))[i["beyond"]] for x in (9, 12, 16, 20)]
    assert past[0] > past[1] > past[2] > 0 and past[3] == 0
    ev.add_pass((11, 0), (11, 1))                          # the row ends where he has walked: nothing new past it
    ev.add_fail((9, 0), (9, 1))
    assert (11, 1) not in {c for c, v in ev.beyond.items() if v[0] > past[0]}


def test_seen_open_is_worth_something_seen_wall_hardly(tmp_path):
    ev, s = _ev(tmp_path), StepPrice()
    n, o, w = (s.price(ev, (0, 0), (0, 1), seen) for seen in (None, (0.0, 2.0), (3.0, 0.0)))
    assert o < n < w < 1.5 * n


def test_every_bump_here_makes_the_other_gaps_worth_less(tmp_path):
    ev = _ev(tmp_path)
    for x in (0, 4):
        ev.add_fail((x, 0), (x, 1))
    gap, open_ground = ((2, 0), (2, 1)), ((2, -9), (2, -8))
    s = StepPrice(change={"place": 1.0})
    before = s.price(ev, *gap), s.price(ev, *open_ground)
    ev.add_fail((12, 5), (13, 5))                          # another wall, 10 m off
    s.forget()
    assert s.price(ev, *gap) > 1.2 * before[0] and s.price(ev, *open_ground) < 1.2 * before[1]


def test_prices_stay_right_while_the_record_grows(tmp_path):
    """D* only looks again at what a new bump can have changed. A planner made from scratch must agree."""
    ev = _ev(tmp_path)
    p = _planner(tmp_path, ev, (0.5, 0.5), (20.5, 30.5), place=1.2)
    for k, (a, b, ok) in enumerate([((0, 0), (1, 1), True), ((1, 1), (2, 2), True), ((2, 2), (2, 3), False), ((2, 2), (3, 3), False),
                                    ((5, 2), (5, 3), False), ((9, 2), (9, 3), False), ((9, 2), (9, 3), False), ((9, 2), (10, 2), True),
                                    ((13, 2), (13, 3), False), ((14, 2), (14, 3), True)]):
        (ev.add_pass if ok else ev.add_fail)(a, b)
        p.evidence_changed(b)
        p.update_start(a[0] + 0.5, a[1] + 0.5)
        p._ensure_consistent()
        q = _planner(tmp_path, ev, (a[0] + 0.5, a[1] + 0.5), (20.5, 30.5), place=1.2)
        assert p._g[p._start] == pytest.approx(q._g[q._start], rel=1e-6), k


def test_he_leaves_by_the_door_he_knows(tmp_path):
    """A closed room, the goal behind the north wall, the door he came in by in the south: with bumps in every wall
    the known way round is the cheaper one."""
    ev = _ev(tmp_path)
    way = [(0, z) for z in range(-14, 6)]
    for a, b in zip(way, way[1:]):
        ev.add_pass(a, b)
    for x in (-6, -3, 0, 3, 6):
        ev.add_fail((x, 8), (x, 9))
    for z in (-4, 0, 4):
        ev.add_fail((8, z), (9, z))
        ev.add_fail((-8, z), (-9, z))
    p = _planner(tmp_path, ev, (0.5, 5.5), (0.5, 40.5), place=1.2)
    path = [(math.floor(x), math.floor(z)) for x, z in p.get_planned_path(max_steps=400)]
    assert min(z for _x, z in path) < -8


def test_the_fit_finds_what_was_put_in(tmp_path):
    """tools/fit_prices.py on made-up logs: a wall that always stops him, open ground that never does."""
    import importlib.util
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("fit_prices", root / "tools" / "fit_prices.py")
    fp = importlib.util.module_from_spec(spec)
    sys.modules["fit_prices"] = fp
    spec.loader.exec_module(fp)
    for k in range(12):
        d = tmp_path / f"2026-12-26_1000{k:02d}_x"
        d.mkdir()
        x0 = 40 * k
        ticks = [{"t": 0.5 * i, "pos": [x0 + 0.5, i + 0.5]} for i in range(10)]
        ticks += [{"t": 10 + 0.5 * i, "pos": [x0 + i + 0.5, 9.5]} for i in range(12)]
        (d / "ticks.jsonl").write_text("\n".join(map(json.dumps, ticks)))
        bumps = [{"t": 5.0 + i / 10, "kind": "move_fail", "frm": [x0, 9], "to": [x0, 10], "why": "hop"} for i in range(3)]
        bumps += [{"t": 10.2 + i, "kind": "move_fail", "frm": [x0 + 2 * i, 9], "to": [x0 + 2 * i, 10], "why": "hop"} for i in range(1, 5)]
        (d / "events.jsonl").write_text("\n".join(map(json.dumps, bumps)))
    X, y, runs, _ = fp.replay(tmp_path, "2026-12-26")
    w = dict(zip(FEATURES, fp.fit(X, y)[1:]))
    assert y.sum() == 12 * 7 and w["failed"] + w["failed_again"] + w["failed_now"] > 0.5 and all(w[f] * fp.SIGN[f] >= 0 for f in FEATURES)


def test_ground_walked_before_there_were_step_records_is_known_ground(tmp_path):
    ev = _ev(tmp_path)
    ev.db.mark_clear("naboo", 3.5, 0.5, 1)
    p = _planner(tmp_path, ev, (0.5, 0.5), (9.5, 0.5))
    assert p._edge_cost((2, 0), (3, 0)) <= 1.5 < p._edge_cost((4, 0), (5, 0))


def test_a_room_he_has_bumped_about_in_gets_dearer_and_he_leaves(tmp_path):
    """25 Dec, deliver_21: nine minutes in Kaadara's cantina, one untried spot after the other, the door behind him."""
    bumps = [(6, 10, 7, 10), (6, 14, 7, 15), (0, 16, 0, 17), (-6, 14, -7, 15), (-6, 10, -7, 10), (6, 5, 7, 5), (3, 16, 3, 17)]
    left = {}
    for m in (0.0, 25.0):
        (tmp_path / str(m)).mkdir()
        ev = _ev(tmp_path / str(m))
        for z in range(-20, 12):
            ev.add_pass((0, z), (0, z + 1))                 # the way he came in
        p = _planner(tmp_path, ev, (0, 12), (0, 60), pocket_m=m)
        for x0, z0, x1, z1 in bumps:
            ev.add_fail((x0, z0), (x1, z1))
            p.evidence_changed((x1, z1))
        left[m] = [(math.floor(x), math.floor(z)) for x, z in p.get_planned_path(max_steps=400)]
        assert math.dist(left[m][-1], (0, 60)) < 2                      # never shut in: a price, not a wall
        assert bool(p.pocket) == bool(m)
        inside = p._edge_cost((3, 12), (4, 12)) - (StepPrice(change={"pocket_m": 0.0}).price(ev, (3, 12), (4, 12)))
        assert m <= inside + 1e-6 <= m + 1 and p._edge_cost((0, 5), (0, 6)) < 2.0      # walked ground costs what it did
    # the same prices a planner made afresh would have (nothing forgotten on the edge of the room)
    want = p.cost_to_goal((0, 12))
    q = _planner(tmp_path, ev, (0, 12), (0, 60), pocket_m=25.0)
    q.pocket = set(p.pocket)
    q.initialise()
    assert q.cost_to_goal((0, 12)) == pytest.approx(want)
    q.new_walk()
    r = _planner(tmp_path, ev, (0, 12), (0, 60), pocket_m=25.0)
    assert not q.pocket and q.cost_to_goal((0, 12)) == pytest.approx(r.cost_to_goal((0, 12)))


def test_bumps_on_one_side_or_from_another_walk_make_no_room(tmp_path):
    ev = _ev(tmp_path)
    p = _planner(tmp_path, ev, (0, 0), (0, 60), pocket_m=25.0)
    for x in range(-12, 13, 3):
        ev.add_fail((x, 4), (x, 5))
        p.evidence_changed((x, 5))
        p.set_start(x, 4)
    walls = len(p.pocket)
    p = _planner(tmp_path, ev, (0, 0), (0, 60), pocket_m=25.0)
    ev.add_fail((0, -4), (0, -5))
    p.evidence_changed((0, -5))
    assert not p.pocket                                       # one bump on this walk, whatever he knew before
    assert MoveEvidence.pocket((0, 5), [(x, 5) for x in range(-12, 13, 3)], 6, 4) == set() and walls < 400
