"""
29 Nov (Marc, run 7: 55 stucks, the same railing hit again and again, and the vision map
redrawn from scratch at every scan):
  * bumps: walls are finite and dearer with every bump this session; walking through a cell
    cancels its bumps; earlier sessions' walls are cheap; unseal never forgets this session's;
  * vision: one vote per scan per cell (a wall seen by any frame beats frames that saw past it),
    votes add up over scans and fade instead of being wiped; wall cost tiered by votes.
"""
import math

import numpy as np
import pytest

from jedai.config import load_settings
from jedai.navigation import navigator as navmod
from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import BLOCKED, NavDatabase
from jedai.navigation.navigator import Navigator
from jedai.navigation.occupancy import OCC, OccupancyGrid, VisionLayer
from test_navigator import FakeRunner

P = "naboo"
COSTS = [500.0, 2000.0, 10000.0]


@pytest.fixture(autouse=True)
def _fresh_session():
    navmod.reset_session_bumps()
    yield
    navmod.reset_session_bumps()


def _walled_planner(db):
    """Start at (1,1) inside a closed ring of BLOCKED 2 m cells, goal 40 m east."""
    pl = DStarLite(db, P, resolution=2)
    for i in range(-2, 4):
        for j in range(-2, 4):
            if i in (-2, 3) or j in (-2, 3):
                db._set_state(P, i * 2 + 1, j * 2 + 1, BLOCKED, 2)
    pl.set_goal(41.0, 1.0)
    pl.set_start(1.0, 1.0)
    return pl


def test_infinite_walls_seal_the_bot_in(tmp_path):
    pl = _walled_planner(NavDatabase(str(tmp_path / "n.db")))
    pl.initialise()
    assert not pl.has_path()                       # the old behaviour: "unseal" had to wipe walls


def test_finite_walls_always_leave_a_route_through_the_least_bumped(tmp_path):
    pl = _walled_planner(NavDatabase(str(tmp_path / "n.db")))
    pl.bump_costs = COSTS
    pl.initialise()
    assert pl.has_path()
    # bump the east side of the ring hard: the route leaves another way
    for j in range(-2, 4):
        for _ in range(3):
            pl.add_bump(7.0, j * 2 + 1)
    pl.update_start(1.0, 1.0)
    path = pl.get_planned_path(max_steps=6)
    assert pl.has_path()
    assert not any(abs(x - 7.0) < 0.5 and -4 <= z <= 7 for x, z in path)


def test_bump_cost_grows_with_each_bump_and_walking_cancels_it(tmp_path):
    pl = DStarLite(NavDatabase(str(tmp_path / "n.db")), P, resolution=2)
    pl.bump_costs = COSTS
    node = (5, 0)
    assert pl._wall_cost(node, BLOCKED) == pl.prior_wall_cost      # an earlier session's wall
    costs = []
    for _ in range(4):
        pl.add_bump(11.0, 1.0)
        costs.append(pl._wall_cost(node, BLOCKED))
    assert costs == [500.0, 2000.0, 10000.0, 10000.0]
    assert pl.clear_bumps(11.0, 1.0) is True
    assert pl.bumps_at(11.0, 1.0) == 0
    pl.add_bump(11.0, 1.0)
    pl.add_bump(11.0, 1.0)
    pl.add_bump(11.0, 1.0)
    assert pl._wall_cost(node, BLOCKED) == 2000.0                   # walked: capped


def _bump_nav(tmp_path):
    cfg = dict(load_settings(local_file="none.yaml").nav, cell_size=2.0, map_only_when_stuck=False,
               two_strikes=False, walked_trust_hours=0, bump_costs=COSTS, prior_wall_cost=100.0)
    r = FakeRunner(tmp_path)
    r.planner = DStarLite(r.db, r.planet, resolution=2)
    r.mounted = False
    r.events = []
    r.rec = type("R", (), {"event": lambda self, k, **f: r.events.append((k, f))})()
    nav = Navigator(r, cfg)
    r.planner.set_goal(41.0, 1.0)
    r.planner.set_start(1.0, 1.0)
    r.planner.initialise()
    r.planner_active = True
    return nav, r


def test_each_stuck_adds_a_bump_and_a_new_planner_keeps_them(tmp_path):
    nav, r = _bump_nav(tmp_path)
    nav._apply_penalties()
    for _ in range(3):
        nav.mark(5.0, 1.0, BLOCKED, replan_now=True)
    assert r.planner.bumps_at(5.0, 1.0) == 3
    assert [f["n"] for k, f in r.events if k == "bump"] == [1, 2, 3]
    # a new leg / layer switch: a fresh planner gets this session's bumps
    r.planner = DStarLite(r.db, r.planet, resolution=2)
    r.planner.set_goal(41.0, 1.0)
    r.planner.set_start(1.0, 1.0)
    r.planner.initialise()
    nav._apply_penalties()
    assert r.planner.bumps_at(5.0, 1.0) == 3
    assert r.planner._wall_cost((2, 0), BLOCKED) == 10000.0


def test_walking_through_a_bumped_cell_clears_it(tmp_path):
    nav, r = _bump_nav(tmp_path)
    nav._apply_penalties()
    nav.mark(5.0, 1.0, BLOCKED, replan_now=True)
    assert r.planner.bumps_at(5.0, 1.0) == 1
    nav.mark_clear_interpolated((1.0, 1.0), 1.0, now=10.0)
    nav.mark_clear_interpolated((5.0, 1.0), 1.0, now=11.0)        # read standing in the middle of it
    assert r.planner.bumps_at(5.0, 1.0) == 0
    assert any(k == "bump_cleared" for k, _ in r.events)


def test_unseal_keeps_this_sessions_walls(tmp_path):
    nav, r = _bump_nav(tmp_path)
    old = navmod.session_bumps(r.planet, 2)
    old["t0"] = 0.0                                 # the session started before the wall was marked
    r.db._set_state(P, 3.0, 1.0, BLOCKED, 2)
    r.planner.has_path = lambda: False
    r._switch_layer = lambda *a: None
    nav.cfg = dict(nav.cfg, unseal_max=1)
    nav._unseal((1.0, 1.0))
    assert r.db.get_state(P, 3.0, 1.0, 2) == BLOCKED
    old["t0"] = 1e18                                # now it's from an earlier session
    nav._unseal_t = 0.0
    nav._unseal((1.0, 1.0))                         # but only one unseal is allowed
    assert r.db.get_state(P, 3.0, 1.0, 2) == BLOCKED


# -- vision votes ----------------------------------------------------------------------------

def _mapper(votes=None):
    from jedai.navigation.vision_map import VisionMapper
    cfg = {"refresh_radius_m": 15.0,
           "votes": dict({"enabled": True, "decay": 0.8, "wall_tiers": [[0.9, 10], [1.7, 50], [2.4, 150]]},
                         **(votes or {}))}
    return VisionMapper(depth=None, camera=None, d_res=2.0, cfg=cfg)


def _frame(vm, hit_cells=(), free_cells=()):
    """Feed one fake frame into the scratch grid: hits and frees as given."""
    s = vm._scratch
    h = np.array(hit_cells, np.int64).reshape(-1, 2)
    f = np.array(free_cells, np.int64).reshape(-1, 2)
    s.add_cells(f, float(s.c["l_free"]))
    s.add_cells(h, float(s.c["l_hit"]))
    vm._scan_hits.append(h)


def test_a_wall_seen_by_one_frame_beats_five_that_saw_past_it():
    vm = _mapper()
    rail = [(10, 0), (11, 0)]                       # a railing: two fine cells, 5 m east
    vm.begin_scan()
    _frame(vm, hit_cells=rail)
    for _ in range(5):                              # floor seen under / past it
        _frame(vm, free_cells=rail + [(4, 0), (5, 0)])
    vm.end_scan((0.0, 0.0))
    assert vm.grid.state_at(5.25, 0.25) == OCC
    assert vm.grid.state_at(2.25, 0.25) != OCC


def test_votes_add_up_over_scans_and_a_one_off_fades():
    vm = _mapper()
    wall = [(10, 0), (11, 0)]
    for k in range(3):
        vm.begin_scan()
        _frame(vm, hit_cells=wall + ([(0, 10), (1, 10)] if k == 0 else []))
        vm.end_scan((0.0, 0.0))
    assert vm.grid.logodds(10, 0)[0] == pytest.approx(1 + 0.8 + 0.64)   # 3 votes, faded
    assert vm.grid.logodds(0, 10)[0] < 0.9          # seen once, then not: no longer a wall
    node = (2, 0)                                   # the D* cell holding the wall
    assert vm.layer.multiplier(node) == 150         # seen by 3 scans: top tier


def test_open_votes_take_a_wall_back_down():
    vm = _mapper()
    cells = [(10, 0), (11, 0)]
    vm.begin_scan()
    _frame(vm, hit_cells=cells)
    vm.end_scan((0.0, 0.0))
    assert vm.grid.state_at(5.25, 0.25) == OCC
    vm.begin_scan()
    for _ in range(3):
        _frame(vm, free_cells=cells)
    vm.end_scan((0.0, 0.0))
    assert vm.grid.state_at(5.25, 0.25) != OCC


def test_voting_map_ignores_frames_outside_a_scan():
    vm = _mapper()
    assert vm.voting
    vm.depth = type("D", (), {"infer": lambda self, f, c, **k: np.ones((4, 4))})()
    assert vm.tick(np.zeros((4, 4, 3)), (0, 0), (1.0, 0.0)) == set()
    assert vm.frames == 0


def test_runner_scan_votes(tmp_path):
    """A real scan through the runner: votes on, the wall map builds and D* is told."""
    from test_vision_geometry import ROOM, render_depth
    from test_vision_runner import SimWorld, _scan_runner

    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    seen_h = {}

    def grab():
        f = np.full((180, 320, 3), 80, np.uint8)
        seen_h[id(f)] = (world.now_h(), world.pos)
        return f
    r.screen = type("S", (), {"grab": staticmethod(grab)})()

    class Follow:
        last_ms = 1.0

        def infer(self, frame, camera):
            h, pos = seen_h[id(frame)]
            return render_depth(camera.resized(320, 180), pos, (math.sin(h), math.cos(h)), ROOM)

    from jedai.navigation.vision_map import VisionMapper
    old = r.vision
    vm = VisionMapper(Follow(), old.camera, old.layer.d_res,
                      dict(old.c, votes={"enabled": True, "decay": 0.8, "wall_tiers": [[0.9, 10], [1.7, 50], [2.4, 150]]}))
    r.vision = vm
    r.planner.hints = vm.layer
    r.vision_cfg = dict(r.vision_cfg, scan={"fresh_map": "local"}, save_scan_frames=True)
    noted = []
    r.planner.note_hints = lambda cells: noted.append(set(cells))
    (tmp_path / "run").mkdir()
    r.rec.dir = tmp_path / "run"
    assert r._scan("start") is True
    first = dict(vm.layer._mult)
    assert any(m == 10 for m in first.values())     # walls at one vote
    assert noted and set(first) <= set().union(*noted)
    assert r._scan("step") is True                  # same spot again: the walls firm up
    assert any(m == 50 for m in vm.layer._mult.values())
    import json
    meta = json.loads((tmp_path / "run" / "scan_01_frames" / "scan.json").read_text())
    assert len(meta["frames"]) == 15 and meta["pos"] == [0.0, 0.0]
    assert (tmp_path / "run" / "scan_01_frames" / "00.jpg").exists()
    assert (tmp_path / "run" / "scan_02_frames" / "scan.json").exists()


def test_wall_tiers_one_two_three_scans():
    vm = _mapper()
    wall = [(10, 0), (11, 0)]
    seen = []
    for _ in range(3):
        vm.begin_scan()
        _frame(vm, hit_cells=wall)
        vm.end_scan((0.0, 0.0))
        seen.append(vm.layer.multiplier((2, 0)))
    assert seen == [10, 50, 150]


# -- collision-model training data -----------------------------------------------------------

def test_walk_frames_are_logged_on_foot(tmp_path):
    from test_vision_runner import make_vision_runner
    r = make_vision_runner(tmp_path)
    r.s.raw["walk_frames"] = {"enabled": True, "interval_s": 0.0, "width": 160}
    (tmp_path / "run").mkdir()
    r.rec.dir = tmp_path / "run"
    r.rec.t = lambda: 1.5
    r.mounted = False
    frame = np.full((180, 320, 3), 90, np.uint8)
    r._log_walk_frame(frame, (10.0, 20.0), 0.9)
    r._log_walk_frame(frame, (11.0, 20.0), 0.9)
    r.mounted = True
    r._log_walk_frame(frame, (12.0, 20.0), 0.9)          # mounted: not logged
    import json
    lines = (tmp_path / "run" / "walk_frames" / "frames.jsonl").read_text().splitlines()
    assert len(lines) == 2
    rec = json.loads(lines[0])
    assert rec["file"] == "00000.jpg" and rec["pos"] == [10.0, 20.0] and rec["t"] == 1.5
    import cv2
    assert cv2.imread(str(tmp_path / "run" / "walk_frames" / "00000.jpg")).shape[1] == 160


def test_walk_frames_labelled_from_what_happened_next(tmp_path):
    import importlib.util
    import json
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "lwf", Path(__file__).resolve().parents[1] / "tools" / "label_walk_frames.py")
    lwf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lwf)
    run = tmp_path / "run"
    (run / "walk_frames").mkdir(parents=True)
    frames = []
    for i in range(10):                     # walking east at 2 m/s for 5 s, frame every 0.5 s
        frames.append({"t": i * 0.5, "file": f"{i:05d}.jpg", "pos": [i * 1.0, 0.0], "state": "MOVING"})
    for i in range(10, 19):                 # pressed against a wall at x=10
        frames.append({"t": i * 0.5, "file": f"{i:05d}.jpg", "pos": [10.0, 0.0], "state": "MOVING"})
    (run / "walk_frames" / "frames.jsonl").write_text("\n".join(json.dumps(f) for f in frames))
    (run / "events.jsonl").write_text(json.dumps({"t": 8.0, "kind": "stuck", "pos": [10.0, 0.0]}))
    lab = {f: l for f, l, *_ in lwf.label_run(run)}
    assert lab["00000.jpg"] == "clear"      # 3 m ahead freely, stuck 8 s later
    assert lab["00012.jpg"] == "blocked"    # 2 s before the stuck, 0 m from it
    assert lab["00017.jpg"] == "unknown"    # t=8.5, after the stuck: not ahead of it
    assert lab["00009.jpg"] in ("blocked", "unknown")


def test_labels_skip_position_jumps(tmp_path):
    import importlib.util
    import json
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "lwf", Path(__file__).resolve().parents[1] / "tools" / "label_walk_frames.py")
    lwf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lwf)
    run = tmp_path / "run"
    (run / "walk_frames").mkdir(parents=True)
    # standing still, then a misread: 6 m in 0.5 s (12 m/s), then still again
    pts = [0, 0, 0, 0, 6, 6, 6, 6, 6, 6]
    frames = [{"t": i * 0.5, "file": f"{i:05d}.jpg", "pos": [float(x), 0.0], "state": "MOVING"}
              for i, x in enumerate(pts)]
    (run / "walk_frames" / "frames.jsonl").write_text("\n".join(json.dumps(f) for f in frames))
    (run / "events.jsonl").write_text("")
    lab = [l for _, l, *_ in lwf.label_run(run)]
    assert "clear" not in lab                   # the jump is not 6 m of free walking


# -- lining scans up -------------------------------------------------------------------------

def _room_cells(res, deg=0.0, dx=0.0, dz=0.0):
    """Wall cells of an L-shaped room corner plus a pillar, seen from (0, 0); open floor inside."""
    pts = [(x, 6.0) for x in np.arange(-6, 6, 0.25)] + [(6.0, z) for z in np.arange(-6, 6, 0.25)] \
        + [(-3 + 0.25 * i, -2 + 0.25 * j) for i in range(4) for j in range(4)]
    free = [(x, z) for x in np.arange(-5, 5.5, 0.5) for z in np.arange(-5, 5.5, 0.5)
            if not (-3.3 <= x <= -1.9 and -2.3 <= z <= -0.9)]
    th = math.radians(deg)
    c, s = math.cos(th), math.sin(th)

    def cells(p):
        p = np.array(p)
        x = c * p[:, 0] - s * p[:, 1] + dx
        z = s * p[:, 0] + c * p[:, 1] + dz
        return np.unique(np.stack([np.floor(x / res), np.floor(z / res)], 1).astype(np.int64), axis=0)
    h, f = cells(pts), cells(free)
    hk = set(map(tuple, h.tolist()))
    f = np.array([q for q in f.tolist() if tuple(q) not in hk], np.int64).reshape(-1, 2)
    return h, f


def _vote(vm, hit, free, pos=(0.0, 0.0)):
    vm.begin_scan()
    s = vm._scratch
    s.add_cells(free, float(s.c["l_free"]) * 3)
    vm._scan_hits.append(hit)
    return vm.end_scan(pos)


def _strong_walls_after_bad_scans(align):
    vm = _mapper({"align": {"enabled": align, "min_wall_cells": 20}})
    res = vm.grid.res
    for _ in range(2):                                  # the map knows the room (2 votes)
        _vote(vm, *_room_cells(res))
    for k in range(3):                                  # then three scans 8 deg / 0.5 m off
        _vote(vm, *_room_cells(res, deg=8.0 * (-1) ** k, dx=0.5))
    return vm, int((vm.grid.window(-10, -10, 10, 10)[0] > 2.4).sum())


def test_mis_rotated_scans_are_lined_up_and_firm_up_the_real_walls():
    """Run 8's spokes: unaligned, the off scans spread their votes thin round the walls; lined
    up, they land on the walls already there, which reach the top tier."""
    vm, aligned = _strong_walls_after_bad_scans(True)
    a = vm.last_align
    assert a["used"] and abs(a["deg"] + 8.0) <= 2.5 and abs(a["dx"] + 0.5) <= 0.5
    _, unaligned = _strong_walls_after_bad_scans(False)
    assert aligned >= 2 * unaligned


def test_alignment_leaves_a_good_scan_alone_and_needs_a_map():
    vm = _mapper({"align": {"enabled": True, "min_wall_cells": 20}})
    res = vm.grid.res
    _vote(vm, *_room_cells(res))
    assert vm.last_align["skipped"]                     # first scan: nothing to line up with
    _vote(vm, *_room_cells(res))
    assert vm.last_align["used"] is False               # already in place


# -- memory between runs (29 Nov, Marc) ------------------------------------------------------

def test_vision_map_is_kept_between_runs(tmp_path):
    vm = _mapper()
    wall = [(10, 0), (11, 0)]
    for _ in range(3):
        vm.begin_scan()
        _frame(vm, hit_cells=wall)
        vm.end_scan((0.0, 0.0))
    before = vm.layer.multiplier((2, 0))
    f = tmp_path / "vision_maps" / "corellia.npz"
    assert vm.save(f) >= 1
    fresh = _mapper()                               # the next run: a new mapper
    assert fresh.layer.multiplier((2, 0)) == 1.0
    assert fresh.load(f) >= 1
    assert fresh.layer.multiplier((2, 0)) == before == 150
    assert fresh.grid.logodds(10, 0)[0] == pytest.approx(vm.grid.logodds(10, 0)[0])
    assert _mapper().load(tmp_path / "nope.npz") == 0   # no file yet: empty map, no error


def test_settings_keep_memory():
    from jedai.config import load_settings
    s = load_settings(local_file="none.yaml")
    assert s.nav.get("area_layers") is False        # boxed in no longer wipes an area
    assert s.nav.get("prior_wall_cost") >= 1000     # remembered walls count
    assert s.raw["vision"].get("memory") is True


def test_two_cities_far_apart_load_at_once(tmp_path):
    """24 Dec 22:10, Keren: the saved map of Naboo held Theed and Keren, 6 km apart. Loading it went over
    every square metre in between (9 million) while the character stood still."""
    import time

    import numpy as np

    from jedai.navigation.occupancy import TILE
    vm = _mapper()
    vm.layer.track_votes = True
    rng, span = np.random.default_rng(1), TILE * vm.grid.res
    near = [(3, -2), (4, -2), (3, -1), (6, 1)]
    for k in near:
        vm.grid.tiles[k] = rng.choice([-2.0, 0.0, 0.0, 2.0], size=(TILE, TILE)).astype(np.float32)
    f = tmp_path / "naboo.npz"
    vm.save(f)
    one = _mapper()
    one.layer.track_votes = True
    assert one.load(f) == 4
    # the same as one box round all of them, as it was
    box = _mapper()
    box.layer.track_votes = True
    box.grid.tiles = {k: v.copy() for k, v in one.grid.tiles.items()}
    box.layer.refresh(3 * span, -2 * span, 7 * span, 2 * span)
    assert one.layer._mult == box.layer._mult and one.layer._votes == box.layer._votes and one.layer._votes
    # and now a second city
    vm.grid.tiles[(3 + int(6000 / span), -2)] = vm.grid.tiles[(3, -2)].copy()
    vm.grid.tiles[(3, -2 + int(1400 / span))] = vm.grid.tiles[(3, -2)].copy()
    vm.save(f)
    t0 = time.time()
    assert one.load(f) == 6
    assert time.time() - t0 < 10.0
    # another planet: nothing of this one stays behind
    one.load(tmp_path / "rori.npz")
    assert not one.layer._mult and not one.layer._votes
