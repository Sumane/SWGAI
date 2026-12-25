"""
2 Dec 2026 (Marc): evidence instead of walls. Moves between neighbouring 2 m cells are priced
from what happened on them (fails / passes, by direction, kept forever) and vision's votes,
capped so nothing is ever impassable.

The litmus case is the Coronet starport west door: a gap at x = -128 from z = -4720 to -4726
(nodes x -64, z -2363..-2360), entered heading east.
"""
import math

import pytest

from jedai.config import load_settings
from jedai.navigation import navigator as navmod
from jedai.navigation.dstar_lite import DStarLite, world_to_cell
from jedai.navigation.grid_db import BLOCKED, CLEAR, NavDatabase
from jedai.navigation.move_evidence import MoveEvidence, dir_steps, move_dir
from jedai.navigation.navigator import Navigator
from test_navigator import FakeRunner

P = "corellia"
E, NE, N, SE = (1, 0), (1, 1), (0, 1), (1, -1)


def _planner(tmp_path, **ev):
    db = NavDatabase(str(tmp_path / "nav.db"))
    pl = DStarLite(db, P, resolution=2, bound_margin_m=120.0)
    pl.evidence = MoveEvidence(db, P, 2)
    pl.ev.update(ev)
    return pl, db


def _fail_into(pl, node, dirs, n):
    for d in dirs:
        a = (node[0] - d[0], node[1] - d[1])
        for _ in range(n):
            pl.evidence.add_fail(a, node)


def _nodes(path):
    return [(world_to_cell(x, 2), world_to_cell(z, 2)) for x, z in path]


def _w(node):          # world centre of a node
    return node[0] * 2 + 1.0, node[1] * 2 + 1.0


def test_directions():
    assert move_dir((0, 0), (1, 0)) == 0 and move_dir((0, 0), (0, 1)) == 2 and move_dir((0, 0), (1, -1)) == 7
    assert move_dir((0, 0), (2, 0)) is None
    assert dir_steps(0, 1) == 1 and dir_steps(0, 7) == 1 and dir_steps(1, 5) == 4


def test_a_door_blocked_at_an_angle_stays_open_head_on(tmp_path):
    """Coronet west door: fails coming in diagonally must not shut the straight way in."""
    pl, _db = _planner(tmp_path)
    door = [(-64, z) for z in range(-2363, -2359)]          # z -4726..-4720
    wall = [(-64, z) for z in range(-2390, -2330) if (-64, z) not in door]
    for c in wall:                                           # solid: failed from every western side
        _fail_into(pl, c, (E, NE, SE), 3)
    for c in door:                                           # the angled approaches catch the frame
        _fail_into(pl, c, (NE, SE), 2)
    mid = (-64, -2362)
    head_on, angled = pl._evidence_cost((-65, -2362), mid), pl._evidence_cost((-65, -2363), mid)
    assert head_on < angled
    pl.evidence.add_pass((-65, -2362), mid)                  # it once walked straight in
    assert pl._evidence_cost((-65, -2362), mid) == pytest.approx(pl.cost_unexplored)
    # from south-west of the door, heading for the hall inside: the route goes through the door
    pl.set_goal(*_w((-50, -2362)))
    pl.set_start(*_w((-75, -2372)))
    pl.initialise()
    nodes = _nodes(pl.get_planned_path(max_steps=60))
    crossing = [n for n in nodes if n[0] == -64]
    assert crossing and all(n in door for n in crossing), crossing


def _corridor(pl, gap_z=None, exit_fails=3):
    """A wall along node x = 0 (z -40..40), solid (10 fails from each western side), the exit at
    z = 0 misread exit_fails times, and optionally a second gap at gap_z (never tried). Start
    west, goal east. The planner should try whatever has the least evidence against it."""
    for z in range(-40, 41):
        if z == 0 or z == gap_z:
            continue
        _fail_into(pl, (0, z), (E, NE, SE), 10)
    _fail_into(pl, (0, 0), (E, NE, SE), exit_fails)
    pl.set_goal(*_w((6, 0)))
    pl.set_start(*_w((-3, 0)))
    pl.initialise()
    return [n for n in _nodes(pl.get_planned_path(max_steps=120)) if n[0] == 0]


def test_a_misread_only_entrance_is_never_sealed(tmp_path):
    pl, _ = _planner(tmp_path)
    crossing = _corridor(pl)
    assert pl.has_path() and crossing == [(0, 0)]            # 3 misreads, still the way in


def test_a_close_way_round_beats_retrying_the_failed_entrance(tmp_path):
    pl, _ = _planner(tmp_path)
    assert _corridor(pl, gap_z=2) == [(0, 2)]                # 4 m away: go round


def test_a_far_way_round_loses_to_retrying_a_door_bumped_once(tmp_path):
    pl, _ = _planner(tmp_path)
    assert _corridor(pl, gap_z=30, exit_fails=1) == [(0, 0)]  # one bump, 60 m away: retry the door


def test_bumping_the_same_thing_again_and_again_sends_it_round(tmp_path):
    """2 Dec 18:03 (Marc): bumps never stop adding up, so each one pushes it further round.
    Gap 40 m to the side: one bump, retry the door; three, go round; five: even 60 m."""
    for fails, gap, way in ((1, 20, (0, 0)), (3, 20, (0, 20)), (5, 30, (0, 30))):
        (tmp_path / str(fails)).mkdir()
        pl, _ = _planner(tmp_path / str(fails))
        assert _corridor(pl, gap_z=gap, exit_fails=fails) == [way], (fails, gap)


def test_every_bump_adds_even_on_a_wall_the_scans_maxed_out(tmp_path):
    pl, _ = _planner(tmp_path)
    pl.hints = _Votes()
    a, b = (0, 0), (1, 0)
    pl.hints._votes[b] = (4.0, 0.0)                          # seen as wall by 4+ scans
    prev = pl._evidence_cost(a, b)
    for _ in range(4):
        pl.evidence.add_fail(a, b)
        now = pl._evidence_cost(a, b)
        assert now >= prev + pl.ev["w_fail"] - 1e-6          # the full 15 every time
        prev = now
    assert math.isfinite(prev)


def test_the_ceiling_is_set_in_metres(tmp_path):
    """The ceiling caps what the scans SAW (ceiling_m of walked ground -> cost; past it 10%);
    bumps add on top of it, uncapped (2 Dec 18:03)."""
    pl, _ = _planner(tmp_path, ceiling=15.0, w_vision_wall=5.0)
    pl.hints = _Votes()
    a, b = (0, 0), (1, 0)
    pl.hints._votes[b] = (3.0, 0.0)
    assert pl._evidence_cost(a, b) == pytest.approx(pl.cost_unexplored + 15.0)
    pl.hints._votes[b] = (4.0, 0.0)
    assert pl._evidence_cost(a, b) == pytest.approx(pl.cost_unexplored + 15.0 + 0.1 * 5.0)
    pl.evidence.add_fail(a, b)
    assert pl._evidence_cost(a, b) == pytest.approx(pl.cost_unexplored + 15.5 + pl.ev["w_fail"])


class _Votes:
    track_votes = True

    def __init__(self):
        self._votes = {}


def test_contact_outweighs_vision(tmp_path):
    """A cell vision calls clear (an odd texture) that the bot can't get into."""
    pl, _ = _planner(tmp_path)
    pl.hints = _Votes()
    a, b = (0, 0), (1, 0)
    plain = pl._evidence_cost(a, b)
    pl.hints._votes[b] = (0.0, 3.0)                          # three scans saw floor
    seen_clear = pl._evidence_cost(a, b)
    assert seen_clear < plain
    pl.evidence.add_fail(a, b)                               # one failed try
    one_fail = pl._evidence_cost(a, b)
    assert one_fail > plain                                  # one try beats three looks
    pl.evidence.add_fail(a, b)
    assert pl._evidence_cost(a, b) > one_fail
    two_fails = pl._evidence_cost(a, b)
    pl.evidence.add_pass((1, -1), b)                         # got in from the south once:
    assert pl._evidence_cost(a, b) == two_fails              # says nothing about the east side (2 Dec)
    pl.evidence.add_pass((0, -1), b)                         # got in heading NE: 45 deg off, counts half
    assert pl._evidence_cost(a, b) < two_fails
    # 2 Dec 17:02: a seen wall must steer D* (at 1 unit a vote it walked into one 3 times),
    # but one scan still counts for less than one failed try, and nothing is impassable
    pl.hints._votes[(9, 9)] = (1.0, 0.0)
    one_vote = pl._evidence_cost((8, 9), (9, 9))
    pl.hints._votes[(9, 9)] = (0.0, 0.0)
    pl.evidence.add_fail((8, 9), (9, 9))
    one_fail_here = pl._evidence_cost((8, 9), (9, 9))
    assert pl.cost_unexplored + 5.0 < one_vote < one_fail_here
    pl.hints._votes[(5, 5)] = (4.0, 0.0)
    assert pl._evidence_cost((4, 5), (5, 5)) == pytest.approx(pl.cost_unexplored + 30.0 + 0.1 * 2.0)


def test_walked_ground_is_cheapest(tmp_path):
    pl, db = _planner(tmp_path)
    pl.hints = _Votes()
    pl.hints._votes[(1, 0)] = (0.0, 5.0)                     # vision very sure it's clear
    db._set_state(P, *_w((2, 0)), CLEAR, 2)
    pl._cell_states[(2, 0)] = CLEAR
    assert pl._evidence_cost((1, 0), (2, 0)) < pl._evidence_cost((0, 0), (1, 0)) < pl.cost_unexplored


def test_evidence_is_kept_forever(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"))
    ev = MoveEvidence(db, P, 2)
    ev.add_fail((0, 0), (1, 0), 1.0)
    ev.add_fail((0, 0), (1, 0), 1.0)
    ev.add_pass((1, 1), (1, 0))
    again = MoveEvidence(NavDatabase(str(tmp_path / "nav.db")), P, 2)      # next run
    assert again.raw((1, 0)) == {0: (2.0, 0.0), 6: (0.0, 1.0)}
    assert MoveEvidence(db, "naboo", 2).raw((1, 0)) == {}                  # per planet


def test_legacy_walls_are_evidence_not_walls(tmp_path):
    pl, db = _planner(tmp_path)
    pl._cell_states[(1, 0)] = BLOCKED                        # a mark from before 2 Dec
    c = pl._evidence_cost((0, 0), (1, 0))
    assert math.isfinite(c) and c == pytest.approx(pl.cost_unexplored + pl.ev["w_fail"])


# -- the navigator records the evidence ------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh_session():
    navmod.reset_session_bumps()
    yield


def _nav(tmp_path):
    cfg = dict(load_settings(local_file="none.yaml").nav, cell_size=2.0, map_only_when_stuck=False,
               two_strikes=False, walked_trust_hours=0)
    r = FakeRunner(tmp_path)
    r.planner = DStarLite(r.db, r.planet, resolution=2)
    r.planner.evidence = MoveEvidence(r.db, r.planet, 2)
    r.mounted = False
    r.events = []
    r.rec = type("R", (), {"event": lambda self, k, **f: r.events.append((k, f))})()
    nav = Navigator(r, cfg)
    r.planner.set_goal(41.0, 1.0)
    r.planner.set_start(1.0, 1.0)
    r.planner.initialise()
    r.planner_active = True
    return nav, r


def test_a_stuck_is_a_failed_move_not_a_wall(tmp_path):
    nav, r = _nav(tmp_path)
    assert nav.mark(5.0, 1.0, BLOCKED, replan_now=True, from_pos=(3.0, 1.0)) is True
    assert r.db.get_state(r.planet, 5.0, 1.0) != BLOCKED                    # no wall written
    assert r.planner.evidence.raw((2, 0)) == {0: (1.0, 0.0)}               # (1,0) -> (2,0), east
    ev = [f for k, f in r.events if k == "move_fail"]
    assert ev and ev[0]["to"] == (2, 0)
    # a cell two away (the "cell ahead") blames the first step towards it
    nav.mark(9.0, 5.0, BLOCKED, from_pos=(5.0, 1.0))
    assert r.planner.evidence.raw((3, 1)) == {1: (1.0, 0.0)}


def test_walking_records_clean_passes(tmp_path):
    nav, r = _nav(tmp_path)
    nav.mark_clear_interpolated((1.0, 1.0), 1.0, now=10.0)
    nav.mark_clear_interpolated((7.0, 1.0), 1.0, now=12.0)                 # 3 cells east
    ev = r.planner.evidence
    assert ev.raw((1, 0)) == {0: (0.0, 1.0)} and ev.raw((2, 0)) == {0: (0.0, 1.0)} and ev.raw((3, 0)) == {0: (0.0, 1.0)}


def test_sliding_along_a_wall_is_no_evidence_for_walking_through_it(tmp_path):
    """2 Dec run (west door): 30 north/south slides inside the cell it kept failing to cross
    eastwards outweighed the east fails. Passes 90+ deg off count nothing."""
    pl, _db = _planner(tmp_path)
    ev = pl.evidence
    c = (-61, -2361)
    for _ in range(20):
        ev.add_pass((c[0], c[1] - 1), c)                    # north into it
        ev.add_pass((c[0], c[1] + 1), c)                    # south into it
    ev.add_fail((c[0] - 1, c[1]), c)                        # east into it: stuck
    assert ev.tally((c[0] - 1, c[1]), c) == (1.0, 0.0)
    f, p = ev.tally((c[0] - 1, c[1] - 1), c)                # NE into it: half of N's passes
    assert p == 10.0 and f == 0.5


def test_a_stuck_inside_a_cell_it_has_stood_in_blames_the_next_cell_too(tmp_path):
    """The bot's centre gets into the cell ahead before its body hits the wall: if it has
    stood in that cell, the failure is split with the same move one further on (one stuck = one unit)."""
    nav, r = _nav(tmp_path)
    ev = r.planner.evidence
    ev.add_pass((2, 1), (2, 0))                             # it has stood in (2, 0)
    nav.mark(5.0, 1.0, BLOCKED, replan_now=True, from_pos=(3.0, 1.0))
    assert ev.raw((2, 0))[0][0] == 0.5                      # (1,0) -> (2,0) east, half
    assert ev.raw((3, 0)) == {0: (0.5, 0.0)}                # and (2,0) -> (3,0) east, half
    lived = [f for k, f in r.events if k == "move_fail" and f.get("why") == "lived_in"]
    assert lived and lived[0]["to"] == (3, 0)
    # a cell never stood in: only the one move
    nav.mark(1.0, 9.0, BLOCKED, from_pos=(1.0, 7.0))
    assert ev.raw((0, 5)) == {} and ev.raw((0, 4)) == {2: (1.0, 0.0)}


def test_one_stuck_is_one_unit_of_evidence(tmp_path):
    """2 Dec run C: blaming D*'s next cell and the cell ahead, each doubled by the lived-in
    rule, put up to 4 fails on one bump; one bump on the learned route sent it off exploring.
    Whatever a stuck blames, the fails it adds come to 1."""
    nav, r = _nav(tmp_path)
    ev = r.planner.evidence
    ev.add_pass((2, 1), (2, 0))
    ev.add_pass((3, 1), (3, 1 - 1))
    nav._fail_share = 0.5                                   # as _mark_in_front sets for two cells
    nav.mark(5.0, 1.0, BLOCKED, from_pos=(3.0, 1.0))
    nav.mark(5.0, 3.0, BLOCKED, from_pos=(3.0, 1.0))
    nav._fail_share = 1.0
    total = sum(f for node in ev.moves for f, _p in ev.moves[node].values())
    assert total == pytest.approx(1.0)


def test_a_walked_door_is_open_whatever_the_scans_say(tmp_path):
    """2 Dec 17:41: the scans had voted the west door as wall, like the thick band of wall it
    is in; at 8 a vote D* left the door (walked a dozen times) and went south along the
    building looking for holes in the noisy wall line. Wall votes don't count in a cell the
    bot has stood in, from whatever side it came."""
    pl, _db = _planner(tmp_path)
    pl.hints = _Votes()
    for x in range(-68, -63):                                # a 10 m band seen as wall
        for z in range(-2400, -2330):
            pl.hints._votes[(x, z)] = (4.0, 0.0)
    for x in range(-68, -63):                                # one speckle gap further south
        for z in (-2380, -2381):
            pl.hints._votes[(x, z)] = (0.0, 0.0)
    for x in range(-69, -62):                                # walked in along one row, heading east
        pl.evidence.add_pass((x - 1, -2363), (x, -2363))
    pl.set_goal(*_w((-55, -2362)))
    pl.set_start(*_w((-72, -2360)))
    pl.initialise()
    nodes = _nodes(pl.get_planned_path(max_steps=80))
    crossing = [n for n in nodes if n[0] == -64]
    assert crossing and all(-2364 <= n[1] <= -2359 for n in crossing), crossing
    # a never-walked cell keeps its vision wall
    assert pl._evidence_cost((-65, -2370), (-64, -2370)) > pl.cost_unexplored + 25.0


def test_walked_ground_is_not_priced_by_bumps_nearby(tmp_path):
    """2 Dec 19:01 (why_route 18:16): a walked cell on the run-A route cost 10 because three
    cells near it had failed (the region guess). Walked ground pays only for bumps INTO it."""
    pl, _db = _planner(tmp_path)
    for z in (-1, 1, 2):
        _fail_into(pl, (3, z), (E,), 3)                      # wall bumps just beside the route
    pl.evidence.add_pass((1, 0), (2, 0))                     # walked (2,0) heading east
    assert pl._evidence_cost((2, 1), (2, 0)) == pytest.approx(pl.cost_unexplored)   # from the north: no guesses
    assert pl._evidence_cost((0, 5), (1, 5)) == pytest.approx(pl.cost_unexplored)   # far away: nothing
    assert pl._evidence_cost((2, 3), (3, 3)) > pl.cost_unexplored   # unwalked cell by the bumps: still dearer


def test_a_new_failure_reprices_everything_its_price_reaches(tmp_path):
    """24 Dec: region and clearance prices look at failures several cells away, but only the direct
    neighbours were repriced, so D* kept planning with old prices beside a wall he had just found."""
    ev = dict(w_fail=30.0, w_pass=60.0, region=6.0, region_r=4, near_fail=20.0, clearance=0.7)
    pl, db = _planner(tmp_path, **ev)
    pl.set_goal(*_w((20, 0)))
    pl.set_start(*_w((0, 0)))
    pl.initialise()
    for z in range(-3, 4):                              # a wall across the way, found one bump at a time
        for _ in range(2):
            pl.evidence.add_fail((9, z), (10, z))
            pl.evidence_changed((10, z))
    inc = pl.get_planned_path(max_steps=60)
    fresh = DStarLite(db, P, resolution=2, bound_margin_m=120.0)
    fresh.evidence = pl.evidence
    fresh.ev.update(ev)
    fresh.set_goal(*_w((20, 0)))
    fresh.set_start(*_w((0, 0)))
    fresh.initialise()
    new = fresh.get_planned_path(max_steps=60)

    def price(path):
        n = _nodes(path)
        return sum(fresh._edge_cost(a, b) for a, b in zip(n, n[1:]))
    assert price(inc) == pytest.approx(price(new), abs=0.01)


def test_he_walks_through_the_middle_of_a_door(tmp_path):
    """24 Dec, west door: the opening is 6 m wide and every cell of it has been walked, but the route
    brushed the pillar beside it."""
    pl, _db = _planner(tmp_path, clearance=0.7, w_fail=30.0, w_pass=60.0, region=6.0, region_r=4)
    pl.cost_clear = pl.cost_unexplored = 1.0            # as in settings, for walked cells
    for x in range(-6, 7):                              # walked everywhere on both sides and in the gap
        for z in range(-6, 7):
            if x != 0 or -1 <= z <= 1:
                pl.evidence.add_pass((x - 1, z), (x, z))
    for z in (-3, -2, 2, 3):                            # the frame either side
        _fail_into(pl, (0, z), (E, NE, SE), 3)
    pl.set_goal(*_w((5, 1)))
    pl.set_start(*_w((-5, 1)))
    pl.initialise()
    gap = [z for x, z in _nodes(pl.get_planned_path(max_steps=40)) if x == 0]
    assert gap == [0]


def test_a_step_that_fails_now_beats_old_passes_until_it_works(tmp_path):
    """24 Dec, west door: three passes on file, so he pressed the same step five times."""
    pl, db = _planner(tmp_path, w_fail=30.0, w_pass=60.0, w_now=60.0)
    a, b = (0, 0), (1, 0)
    for _ in range(3):
        pl.evidence.add_pass(a, b)
    cheap, other = pl._edge_cost(a, b), pl._edge_cost((1, 1), b)
    pl.evidence.add_fail(a, b, sure=True)
    assert pl._edge_cost(a, b) >= cheap + 60.0
    assert pl._edge_cost((1, 1), b) == other                    # only that step, not the cell
    pl.evidence.add_pass(a, b)
    assert pl._edge_cost(a, b) == cheap                         # it worked: forgotten
    pl.evidence.add_fail(a, b, sure=True)
    assert MoveEvidence(db, P, 2).failing_now(a, b) == 0.0      # and never saved as such


def test_a_guessed_failure_is_not_held_against_the_step_right_now(tmp_path):
    """A stop on the run is blamed on a step he may never have pressed against. It counts as evidence,
    but only a hop's failure adds the "not working right now" surcharge."""
    pl, _db = _planner(tmp_path, w_now=60.0)
    a, b = (5, 5), (6, 5)
    pl.evidence.add_fail(a, b)
    assert pl.evidence.tally(a, b)[0] == 1.0 and pl.evidence.failing_now(a, b) == 0.0
    pl.evidence.add_fail(a, b, sure=True)
    assert pl.evidence.failing_now(a, b) == 1.0


def test_a_thin_wall_he_always_walked_past_is_not_tried_cell_by_cell(tmp_path):
    """24 Dec 17:49, Coronet hall: x = -98, 20 passes along one side of it, 12 along the other, none
    across. Never tried, so it cost next to nothing, and he poked at one cell of it after another."""
    pl, db = _planner(tmp_path, between=6.0)
    ev = pl.evidence
    for z in range(-8, 8):
        for _ in range(8):
            ev.add_pass((-1, z), (-1, z + 1))
            ev.add_pass((1, z), (1, z + 1))
    ev2 = MoveEvidence(db, P, 2)                                 # the next run
    assert ev2.between((0, 0)) == 8.0 and ev2.between((2, 0)) == 0.0
    before = pl._edge_cost((-1, 0), (0, 0))
    pl.evidence = ev2
    assert pl._edge_cost((-1, 0), (0, 0)) == pytest.approx(before + 48.0)
    ev2.add_pass((-1, 0), (0, 0))                                # he did cross it: ordinary ground
    assert pl._edge_cost((-1, 0), (0, 0)) < before + 1.0


# --- 25 Dec, Theed: 90 m of wall at 45 degrees, 16 bumps, and he tried every gap of 5 m between them ---
def _wall(tmp_path, bumps):
    from jedai.navigation.grid_db import NavDatabase
    ev = MoveEvidence(NavDatabase(str(tmp_path / "w.db"), resolution=1), "naboo", 1.0)
    for a, b in bumps:
        ev.add_fail(a, b)
    return ev


def test_between_bumps_into_one_wall_is_more_wall(tmp_path):
    from jedai.navigation.dstar_lite import DStarLite
    from jedai.navigation.grid_db import NavDatabase
    ev = _wall(tmp_path, [((0, 1), (0, 0)), ((8, 1), (8, 0))])                 # pushed south, twice
    assert ev.line[(4, 0)] == 2 and (4, 1) not in ev.line and (12, 0) not in ev.line
    ev.add_fail((16, 1), (16, 0))
    assert ev.line[(12, 0)] == 3                                            # the more, the surer
    assert (4, 0) in ev.zone and ev.line_new                                 # D* must price it again
    pl = DStarLite(NavDatabase(str(tmp_path / "w.db"), resolution=1), "naboo", resolution=1)
    pl.evidence = ev
    before = pl._edge_cost((12, 1), (12, 0))
    pl.ev["line"] = 5.0
    assert pl._edge_cost((12, 1), (12, 0)) == before + 15.0
    ev.add_pass((12, 1), (12, 0))                                            # there was a gap after all
    assert pl._edge_cost((12, 1), (12, 0)) <= before


def test_no_line_where_it_is_not_one_wall(tmp_path):
    assert not _wall(tmp_path, [((0, 1), (0, 0)), ((8, -1), (8, 0))]).line       # from two sides: two things
    (tmp_path / "b").mkdir()
    assert not _wall(tmp_path / "b", [((0, 1), (0, 0)), ((0, 9), (0, 8))]).line  # pushed along it
    (tmp_path / "c").mkdir()
    ev = _wall(tmp_path / "c", [((0, 1), (0, 0))])
    ev.add_pass((4, 1), (4, 0))
    ev.add_fail((8, 1), (8, 0))
    assert not ev.line                                                       # he has walked through there
    (tmp_path / "d").mkdir()
    ev = _wall(tmp_path / "d", [((0, 1), (0, 0)), ((8, 1), (8, 0))])
    ev.lend({(-5, -5), (20, 20)}, set())                                     # a port's building: short walls, doors
    assert not ev.line
