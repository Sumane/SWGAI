import math
import heapq

import pytest

from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import BLOCKED, CLEAR, UNEXPLORED, NavDatabase, world_to_cell

P = "naboo"


@pytest.fixture
def db(tmp_path):
    return NavDatabase(str(tmp_path / "nav.db"))


def test_grid_db_roundtrip(db):
    assert db.get_state(P, 12.0, 7.0) == UNEXPLORED
    db.mark_clear(P, 12.0, 7.0)
    assert db.get_state(P, 12.0, 7.0) == CLEAR
    db.mark_blocked(P, 30.0, 30.0)
    assert db.get_state(P, 30.0, 30.0) == BLOCKED
    # blocking subdivides a 5x5 block of 5m cells into 1m cells
    assert db.get_stats(P)["res1_blocked"] >= 25
    run = db.start_run(P, 0, 0, 0, 0)
    db.complete_run(run)


def _path(planner, start, max_steps=200):
    pos, out = start, []
    for _ in range(max_steps):
        planner.update_start(*pos)
        wp = planner.next_waypoint()
        if wp is None:
            break
        out.append(wp)
        pos = wp
    return out


def test_plans_around_a_wall(db):
    # wall of blocked cells at x=50..55 between start and goal, gap at z >= 40
    for z in range(-40, 40, 5):
        db.mark_blocked(P, 52.0, z + 2.5)
    pl = DStarLite(db, P, cost_unexplored=1.0)
    pl.set_goal(102.5, 2.5)
    pl.set_start(2.5, 2.5)
    pl.initialise()
    assert pl.has_path()
    path = _path(pl, (2.5, 2.5))
    assert path, "no path found"
    cells = {(world_to_cell(x, 5), world_to_cell(z, 5)) for x, z in path}
    wall = {(world_to_cell(52.0, 5), world_to_cell(z + 2.5, 5)) for z in range(-40, 40, 5)}
    assert not cells & wall, "path goes through the wall"
    assert abs(path[-1][0] - 102.5) <= 10 and abs(path[-1][1] - 2.5) <= 10


def test_no_node_loss_while_replanning(db):
    """
    Every node in the open set must still be in the heap. The original planner
    lost 10-24 nodes in this scenario (obstacles appearing while moving).
    """
    import random
    random.seed(2)
    pl = DStarLite(db, P)
    pl.set_goal(150.0, 0.0)
    pl.set_start(0.0, 0.0)
    pl.initialise()
    for _ in range(40):
        for _ in range(3):
            pl.update_cell(random.uniform(-50, 150), random.uniform(-50, 50), BLOCKED)
        wp = pl.next_waypoint()
        if wp is None:
            break
        pl.update_start(*wp)
        assert pl._open_set <= {node for _, node in pl._open}


def test_km_uses_last_update_position(db):
    pl = DStarLite(db, P)
    pl.set_goal(200.0, 0.0)
    pl.set_start(0.0, 0.0)
    pl.initialise()
    pl.update_start(5.0, 0.0)     # one cell
    pl.update_start(10.0, 0.0)    # one more cell
    # Paper: km = h(s0,s1) + h(s1,s2); h is cost_clear per cell (admissible)
    assert pl._km == pytest.approx(2 * pl.h_per_cell)


def test_heuristic_never_overestimates(db):
    """The old heuristic was 5 per cell against an edge cost of 1-3: it overestimated."""
    pl = DStarLite(db, P)
    pl.set_goal(200.0, 0.0)
    pl.set_start(0.0, 0.0)
    pl.initialise()
    assert pl.path_cost() >= pl._calculate_key(pl._start)[0] - pl._km - 1e-6


def test_path_next_to_a_wall_does_not_loop(db):
    """Simulator failure: with the old heuristic the path read back from D* went in a circle."""
    pl = DStarLite(db, P)
    pl.set_goal(400.0, 0.0)
    pl.set_start(120.0, 40.0)
    pl.initialise()
    for z in range(-60, 61, 5):                 # a 120 m wall at x = 140..150
        pl.update_cell(142.5, z + 2.5, BLOCKED)
    path = pl.get_planned_path(400)
    assert len(set(path)) == len(path)
    assert math.hypot(path[-1][0] - 400, path[-1][1]) < 10


def test_note_cell_reaches_planner_cache(db):
    """Cells the navigator writes to the DB must change the plan (cache miss fix)."""
    pl = DStarLite(db, P)
    pl.set_goal(52.5, 2.5)
    pl.set_start(2.5, 2.5)
    pl.initialise()
    first = pl.next_waypoint()
    db.mark_blocked(P, *first)
    pl.note_cell(*first, BLOCKED)
    assert pl.next_waypoint() != first


def test_clear_cost_preference_is_configurable(db):
    for x in range(0, 60, 5):          # a known-clear detour to the north
        db.mark_clear(P, x + 2.5, 22.5)
    a = DStarLite(db, P, cost_unexplored=3.0)
    b = DStarLite(db, P, cost_unexplored=1.0)
    for pl in (a, b):
        pl.set_goal(57.5, 2.5)
        pl.set_start(2.5, 2.5)
        pl.initialise()
    assert a.path_cost() > b.path_cost()


def _coronet_holes(x, z):
    """Prior for the 22 Nov 14:07 run: the Coronet hospital (the bot's spawn) and the
    starport hall (the goal) are holes in the navmesh; everything else is walkable."""
    if -560.0 <= x <= -480.0 and -4545.0 <= z <= -4440.0:
        return 0.0                        # hospital (start inside)
    if -260.0 <= x <= -60.0 and -4730.0 <= z <= -4615.0:
        return 0.0                        # hall (goal inside)
    return 1.0


def test_hole_start_relieves_the_iteration_cap(db):
    """
    22 Nov 14:07 (hospital -> Coronet starport): the character spawned in the hospital,
    a navmesh hole, and the goal sat in the hall, another hole. Every replan hit the
    200k iteration cap (112 times in 900 s), so D* never returned a path and the bot
    never moved. hole_relax_m treats the ground within 30 m of a start that sits in a
    hole as walkable — the bot stands on it — and the plan comes back at once.
    """
    pl = DStarLite(db, "corellia", resolution=2, prior=_coronet_holes, hole_relax_m=0.0)
    pl.MAX_ITERATIONS = 200000                # (the cap of that day; since 24 Dec it is 1,000,000)
    pl.set_goal(-238.0, -4643.0)
    pl.set_start(-510.0, -4516.0)
    pl.initialise()
    assert not pl.has_path(), "pre-fix shape must still show the failure (iteration cap)"

    pl = DStarLite(db, "corellia", resolution=2, prior=_coronet_holes)   # hole_relax_m = 30 m
    pl.MAX_ITERATIONS = 200000
    pl.set_goal(-238.0, -4643.0)
    pl.set_start(-510.0, -4516.0)
    pl.initialise()
    assert pl.has_path()
    assert pl.path_cost() < float("inf")


def test_hole_relax_zone(db):
    """Relaxation reaches 30 m from a start in a hole, no further, and never at 0.

    A goal in a hole gets no relaxation: its walls stay walls, and the bot is steered
    to the hole's edge where the approach mode takes over (the 20 Nov starport pattern).
    """
    pl = DStarLite(db, "corellia", resolution=2, prior=_coronet_holes)
    pl.set_goal(-238.0, -4643.0)
    pl.set_start(-510.0, -4516.0)
    near_start = (-255, -2263)                     # 10 m north of the start
    far = (-200, -2258)                            # 110 m east of the start
    near_goal = (-119, -2325)                      # 10 m south of the goal (in the hall hole)
    assert pl._hole_relaxed(near_start)
    assert not pl._hole_relaxed(far)
    assert not pl._hole_relaxed(near_goal)
    pl.hole_relax_m = 0.0
    assert not pl._hole_relaxed(near_start)


def test_marks_near_an_old_obstacle_are_not_ignored(db):
    """
    Regression: blocking a cell creates 1m sub-cells around it. A neighbour
    blocked later kept its stale 'unexplored' sub-cells, and get_state() (which
    prefers 1m data) returned unexplored. The original returned 0 here twice.
    """
    db.mark_blocked(P, 132.0, 12.0)
    db.mark_blocked(P, 142.0, 12.0)
    assert db.get_state(P, 142.0, 12.0) == BLOCKED
    db.mark_clear(P, 142.0, 12.0)
    assert db.get_state(P, 142.0, 12.0) == CLEAR
