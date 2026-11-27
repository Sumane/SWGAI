"""Depth hints: column rays from a depth image, capped/fading multipliers, and how D* uses them."""
import math

import numpy as np
import pytest

from jedai.navigation.depth_hints import DepthHints
from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import BLOCKED, CLEAR, SUSPECT, NavDatabase, world_to_cell
from jedai.perception.depth_columns import Ray, column_rays, ground_distance
from tests.test_depth_grid import synthetic_scene

P = "naboo"
# the synthetic scene is a level first-person camera: horizon at mid-height, eye 1.7 m, no HUD
LEVEL = {"hfov_deg": 60.0, "horizon_frac": 0.5, "cam_height_m": 1.7, "rows": [0.52, 0.98],
         "cols": [0.05, 0.95], "player_mask": [0.0, 1.0, 0.0, 1.0], "sectors": 15,
         "min_range_m": 2.0, "max_range_m": 30.0}


# -- depth image -> rays ------------------------------------------------------------------
def test_wall_ahead_gives_a_blocked_ray_at_about_the_right_distance():
    rel, f, cx, cy = synthetic_scene(wall_at=12.0, wall_x=(-3.0, 3.0))
    rays = column_rays(rel, LEVEL)
    assert len(rays) == 15
    mid = min(rays, key=lambda r: abs(r.angle_deg))
    assert mid.blocked_at_m is not None and abs(mid.blocked_at_m - 12.0) < 2.0
    # 25+ degrees out, the 6 m wide wall 12 m away isn't in the way: clear
    side = [r for r in rays if abs(r.angle_deg) > 25]
    assert side and all(r.blocked_at_m is None for r in side)


def test_open_ground_is_clear_in_every_direction():
    rel, *_ = synthetic_scene(wall_at=1e5)
    rays = column_rays(rel, LEVEL)
    assert rays and all(r.blocked_at_m is None and r.clear_m > 10 for r in rays)


def test_no_ground_or_a_dead_frame_gives_no_rays():
    assert column_rays(np.zeros((360, 640))) == []            # black / flat frame
    assert column_rays(np.full((360, 640), np.nan)) == []


def test_the_player_mask_stops_the_character_reading_as_a_wall():
    rel, *_ = synthetic_scene(wall_at=1e5)
    rel = rel.copy()
    h, w = rel.shape
    rel[int(0.6 * h):, int(0.45 * w):int(0.55 * w)] = rel.max() * 1.5   # "the player": very near, flat
    unmasked = column_rays(rel, LEVEL)
    masked = column_rays(rel, {**LEVEL, "player_mask": [0.44, 0.58, 0.56, 1.0]})
    assert any(r.blocked_at_m is not None for r in unmasked)
    assert all(r.blocked_at_m is None for r in masked)


def test_ground_distance_geometry():
    assert ground_distance(100, 100, 500, 2.0) == math.inf
    assert ground_distance(200, 100, 500, 2.0) == pytest.approx(10.0)


# -- multipliers ------------------------------------------------------------------------
def test_a_cell_needs_several_frames_before_it_counts():
    h = DepthHints(2, {"min_obs": 3})
    node = (5, 5)
    for i in range(2):
        h.observe_cells({node: +1}, now=i)
        assert h.multiplier(node) == 1.0
    changed = h.observe_cells({node: +1}, now=2)
    assert node in changed and h.multiplier(node) == pytest.approx(3.0)


def test_multipliers_are_capped_both_ways():
    h = DepthHints(2, {"min_obs": 1, "clear_mult": 0.8, "blocked_mult": 3.0})
    for i in range(20):
        h.observe_cells({(0, 0): +1, (1, 0): -1}, now=i)
    assert h.multiplier((0, 0)) == pytest.approx(3.0)
    assert h.multiplier((1, 0)) == pytest.approx(0.8)
    # mixed evidence lands in between
    h.observe_cells({(2, 0): +1}, now=0)
    h.observe_cells({(2, 0): -1}, now=0)
    assert h.multiplier((2, 0)) == pytest.approx(1.0)


def test_old_evidence_fades_back_to_neutral():
    h = DepthHints(2, {"min_obs": 3, "half_life_s": 60})
    for i in range(3):
        h.observe_cells({(0, 0): +1}, now=i)
    assert h.multiplier((0, 0)) > 2.9
    changed = h.expire(now=2 + 60 * 3)          # 3 half-lives: weight 3 -> 0.375 < min_obs
    assert (0, 0) in changed and h.multiplier((0, 0)) == 1.0
    h.expire(now=10_000)
    assert len(h) == 0


def test_rays_land_in_the_right_world_cells():
    h = DepthHints(2)
    # facing +Z from (100, 200); straight ahead blocked at 10 m; 90 deg right clear to 6 m
    cells = h.rays_to_cells((100.0, 200.0), (0.0, 1.0),
                            [Ray(0.0, 10.0, 10.0), Ray(90.0, 6.0, None)], min_range_m=2.0)
    c = lambda x, z: (world_to_cell(x, 2), world_to_cell(z, 2))
    assert cells[c(100, 210)] == +1                     # the obstacle foot
    assert cells[c(100, 204)] == -1                     # ground before it
    assert cells[c(105, 200)] == -1                     # "right" of +Z is +X (right_turn_sign -1)
    assert c(100, 216) not in cells                     # behind the wall: unknown, not clear


# -- D* --------------------------------------------------------------------------------------
@pytest.fixture
def db(tmp_path):
    return NavDatabase(str(tmp_path / "nav.db"), resolution=2)


def _planner(db, hints=None, prior=None):
    p = DStarLite(db, P, resolution=2, cost_unexplored=3.0, bound_margin_m=40, prior=prior,
                  cost_prior_blocked=500.0)
    p.hints = hints
    p.set_goal(0, 60)
    p.set_start(0, 0)
    p.initialise()
    return p


def _route(p, start=(0.0, 0.0), steps=80):
    pos, out = start, []
    for _ in range(steps):
        p.update_start(*pos)
        wp = p.next_waypoint()
        if wp is None:
            break
        out.append(wp)
        pos = wp
        if math.hypot(wp[0], wp[1] - 60) < 4:
            break
    return out


def test_a_wide_looks_blocked_band_is_still_crossed_if_going_round_costs_more(db):
    """A nudge, not a wall: 3x on one band of cells isn't worth a long detour - contact decides."""
    h = DepthHints(2, {"min_obs": 1})
    band = {(world_to_cell(x, 2), world_to_cell(30, 2)): +1 for x in range(-30, 31, 2)}
    p = _planner(db, h)
    p.note_hints(h.observe_cells(band, now=0))
    assert any(abs(x) < 3 and 28 <= z <= 32 for x, z in _route(p))


def test_looks_blocked_straight_ahead_makes_dstar_try_round_first(db):
    h = DepthHints(2, {"min_obs": 1})
    p = _planner(db, h)
    straight = _route(p)
    assert max(abs(x) for x, _ in straight) < 3          # no hints: straight up the middle
    # a 10 m wide obstacle, 2 cells deep (rays mark blocked_depth_m beyond the foot)
    wall = {(world_to_cell(x, 2), world_to_cell(z, 2)): +1 for x in range(-4, 5, 2) for z in (30, 32)}
    p2 = _planner(db, h)
    p2.note_hints(h.observe_cells(wall, now=0))
    around = _route(p2)
    crossing = [x for x, z in around if 29 <= z <= 33]
    assert crossing and min(abs(x) for x in crossing) > 4    # goes round the "looks blocked" patch


def test_hints_never_touch_tested_cells(db):
    h = DepthHints(2, {"min_obs": 1})
    p = _planner(db, h)
    clear, blocked, suspect = (world_to_cell(0, 2), world_to_cell(10, 2)), \
        (world_to_cell(2, 2), world_to_cell(10, 2)), (world_to_cell(4, 2), world_to_cell(10, 2))
    p._cell_states.update({clear: CLEAR, blocked: BLOCKED, suspect: SUSPECT})
    h.observe_cells({clear: +1, blocked: -1, suspect: -1}, now=0)
    origin = (world_to_cell(0, 2), world_to_cell(8, 2))
    assert p._edge_cost(origin, clear) == p.cost_clear                    # still 1.0, not 3.0
    assert p._edge_cost(origin, blocked) == float("inf")                  # a wall stays a wall
    assert p._edge_cost(origin, suspect) == pytest.approx(p.cost_suspect * math.sqrt(2))


def test_hints_never_reopen_a_navmesh_wall_or_go_below_clear(db):
    h = DepthHints(2, {"min_obs": 1, "clear_mult": 0.1})          # absurdly strong "looks clear"
    prior = lambda wx, wz: 0.0 if wz > 20 else None                    # navmesh: wall beyond z=20
    p = _planner(db, h, prior=prior)
    wall_cell = (world_to_cell(0, 2), world_to_cell(30, 2))
    open_cell = (world_to_cell(0, 2), world_to_cell(10, 2))
    h.observe_cells({wall_cell: -1, open_cell: -1}, now=0)
    assert p._edge_cost((wall_cell[0], wall_cell[1] - 1), wall_cell) == 500.0
    assert p._edge_cost((open_cell[0], open_cell[1] - 1), open_cell) == p.cost_clear


def test_runner_tick_without_a_model_turns_itself_off():
    """A missing model must never stop the drive: one line, hints off, keep going."""
    from jedai.navigation.runner import NavigationRunner

    class Model:
        error = "FileNotFoundError: no depth weights"
        def infer(self, frame):
            return None

    class Nav:
        heading, state, MOVING = (0.0, 1.0), "MOVING", "MOVING"
        def heading_stable(self):
            return True

    class Rec:
        events = []
        def event(self, kind, **kw):
            self.events.append(kind)

    r = NavigationRunner.__new__(NavigationRunner)
    r.depth_hints, r.depth_model, r.depth_cfg = DepthHints(2), Model(), {"interval_s": 0}
    r._depth_t = r._depth_expire_t = r._depth_log_t = 0.0
    r._depth_frames = 0
    r.navigator, r.rec = Nav(), Rec()
    r.planner = type("P", (), {"hints": "x", "note_hints": lambda self, n: None})()
    r._depth_tick(np.full((360, 640, 3), 100, np.uint8), (0.0, 0.0))
    assert r.depth_hints is None and r.planner.hints is None and "depth_hints_off" in r.rec.events
