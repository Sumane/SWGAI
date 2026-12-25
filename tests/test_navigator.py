import math

import pytest

from jedai.config import load_settings
from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import BLOCKED, CLEAR, NavDatabase
from jedai.navigation.navigator import Navigator

# The marking-rule tests below were written for the 5 m, map-everything mode;
# the 8 Nov mode (2 m cells, map only when stuck, two strikes) has its own tests.
CFG = dict(load_settings(local_file="none.yaml").nav, cell_size=5.0,
           map_only_when_stuck=False, two_strikes=False)
NEW_CFG = load_settings(local_file="none.yaml").nav


class FakeKeys:
    def __init__(self):
        self.log = []

    def __getattr__(self, name):
        return lambda *a, **k: self.log.append((name, a))


class FakeRunner:
    """Minimal stand-in for NavigationRunner."""

    def __init__(self, tmp_path):
        self.planet = "naboo"
        self.db = NavDatabase(str(tmp_path / "nav.db"))
        self.planner = DStarLite(self.db, self.planet)
        self.planner_active = False
        self.keys = FakeKeys()
        self.positions = []
        self.distance = None

    def read_position(self):
        return self.positions.pop(0) if self.positions else None

    def read_target_distance(self):
        return self.distance

    def should_stop(self):
        return False


@pytest.fixture
def nav(tmp_path):
    return Navigator(FakeRunner(tmp_path), CFG)


def test_steering_uses_angle_not_metres(nav):
    nav.heading = (1.0, 0.0)
    # 5 degrees off at 20m: sin(5°)=0.087 < 0.15 deadband -> straight.
    # (The old unnormalised cross product gave 1.7 here and steered.)
    x, z = 20 * math.cos(math.radians(5)), 20 * math.sin(math.radians(5))
    assert nav.steer_toward((0, 0), x, z) == 0
    # 30 degrees off. Heading east, target 30° anticlockwise (north-east).
    x, z = 20 * math.cos(math.radians(30)), 20 * math.sin(math.radians(30))
    # Measured SWG convention (right_turn_sign -1): RIGHT turns clockwise, so turn LEFT
    nav.cfg = dict(nav.cfg, right_turn_sign=-1)
    assert nav.steer_toward((0, 0), x, z) == -1
    assert nav.steer_toward((0, 0), x, -z) == 1
    # Original v0.20 assumption (sign 1) gave the opposite
    nav.cfg = dict(nav.cfg, right_turn_sign=1)
    assert nav.steer_toward((0, 0), x, z) == 1


def test_target_behind_keeps_turning_one_way(nav):
    """Sim failure: left/right/left taps for a target behind = drove 700 m the wrong way."""
    nav.heading = (1.0, 0.0)
    first = nav.steer_toward((0, 0), -100, 1)
    assert first != 0
    assert nav.steer_toward((0, 0), -100, -1) == first     # wobble across the line: same side
    nav.heading = (0.0, 1.0)
    nav.steer_toward((0, 0), -100, 0)
    nav.heading = (-1.0, 0.0)                               # turned round
    assert nav.steer_toward((0, 0), -100, 0) == 0


def _drive(nav, start, heading, n, step=2.0):
    x, z = start
    for _ in range(n):
        x, z = x + heading[0] * step, z + heading[1] * step
        nav.update_heading((x, z))
    return x, z


def _arrow(pos, heading, target):
    """HUD arrow, clockwise from facing (measured SWG convention)."""
    b = math.atan2(target[1] - pos[1], target[0] - pos[0])
    rel = (math.atan2(heading[1], heading[0]) - b) % (2 * math.pi)
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((math.degrees(rel) + 22.5) // 45) % 8]


def _observe_drive(nav, target, start, heading, metres, turn_deg_per_m=0.0):
    x, z = start
    yaw = math.atan2(heading[1], heading[0])
    for _ in range(int(metres / 2)):
        yaw += math.radians(turn_deg_per_m) * 2
        x, z = x + 2 * math.cos(yaw), z + 2 * math.sin(yaw)
        nav.update_heading((x, z))
        d = int(math.hypot(target[0] - x, target[1] - z))
        nav.observe_target((x, z), d, _arrow((x, z), (math.cos(yaw), math.sin(yaw)), target))
    return x, z


def test_far_target_found_from_distances_not_one_arrow_reading(nav):
    """
    Marc's first real drive: target 2.9 km away, 15° off the arrow's centre.
    v0.20 projected the target once along the heading (~750 m sideways out)
    and D* drove there. Readings along a curve must pin it down.
    """
    target = (2900.0, 0.0)
    _observe_drive(nav, target, (0, 0), (math.cos(math.radians(40)), math.sin(math.radians(40))),
                   600, turn_deg_per_m=-0.1)
    assert nav.est_locked and nav.r.planner_active
    err = math.hypot(nav.target_wx - target[0], nav.target_wz - target[1])
    assert err < 100, err
    gx, gz = nav._goal_xy
    assert math.hypot(gx - target[0], gz - target[1]) < 150


def test_no_d_star_goal_until_confident(nav):
    """Driving straight at it, sideways position is unknown: follow the arrow, no D* goal."""
    _observe_drive(nav, (2900.0, 0.0), (0, 0), (1.0, 0.0), 100)
    assert not nav.est_locked and not nav.r.planner_active
    assert nav.target_wx is not None          # still a best guess for recalibration


def test_goal_moves_when_estimate_improves(nav):
    target = (300.0, 100.0)
    pos = _observe_drive(nav, target, (0, 0), (1.0, 0.0), 100)
    first = nav._goal_xy
    assert first is not None
    nav.pivot(-1, 90.0)                                     # (24 Dec: turns count as they're made)
    _observe_drive(nav, target, pos, (0.0, 1.0), 60)        # sideways: better geometry
    assert math.hypot(nav._goal_xy[0] - target[0], nav._goal_xy[1] - target[1]) < 30
    assert nav.r.planner.has_path()


def test_arrow_fallback_turns_round_when_target_behind(nav):
    assert nav.tick((0, 0), 1.0, "S", 100) != 0
    assert nav.tick((0, 0), 1.0, "SE", 100) == 1
    assert nav.tick((0, 0), 1.0, "SW", 100) == -1


def test_enter_recal_without_position_does_not_crash(nav):
    nav._recal_origin = (0, 0)
    assert nav._enter_recal(None) == "STOP"
    assert nav.state == Navigator.RECALIBRATING


def test_recal_candidates_skip_blocked(nav):
    nav.r.db.mark_blocked("naboo", 7.5, 2.5)
    cands = nav.recal_candidates((2.5, 2.5))
    assert len(cands) == 7
    assert all((c[1], c[2]) != (7.5, 2.5) for c in cands)


def test_tick_arrow_fallback_and_stop(nav, monkeypatch):
    t = [1000.0]
    monkeypatch.setattr("jedai.navigation.navigator.time.time", lambda: t[0])
    assert nav.tick((0, 0), 1.0, "NW", 100) == -1
    assert nav.tick((0, 0), 1.0, "E", 100) == 1
    results = []
    for _ in range(12):                      # FORWARD held, never leaves the spot
        t[0] += 0.3
        results.append(nav.tick((0, 0), 0.0, "N", 100))
        if results[-1] == "STOP":
            break
    assert results[-1] == "STOP" and 1.8 <= t[0] - 1000.0 <= 2.4
    assert nav.tick((0, 0), 0.0, "N", 100) == "RECAL"


def test_tick_steers_by_bearing_when_the_arrow_never_comes(nav):
    """21 Nov (Corellia after a fresh login): the HUD waypoint window is closed, so the
    arrow is always None and the old fallback returned 0 = drive straight and wander
    (the 21:39 goto: ~15 min circling the plaza pillars at 6.9 km from the target).
    When the target's coordinates are known (known_target), tick steers by bearing
    instead of giving up."""
    nav.known_target = (200.0, 0.0)
    nav.heading = (1.0, 0.0)                # facing east, target due east: straight
    assert nav.tick((0, 0), 1.0, None, 200) == 0
    # target 90 deg off the heading: must steer, and keep the same side across wobbles
    nav.known_target = (0.0, 200.0)
    nav.heading = (1.0, 0.0)
    # (24 Dec: 90 deg off on foot = turn on the spot, it can't be reached on the run)
    assert nav.tick((0, 0), 1.0, None, 200) == "PIVOT"
    side = nav.pivot_side
    assert side in (-1, 1)
    nav.known_target = (0.5, 200.0)         # a metre of wobble: same side
    assert nav.tick((0, 0), 1.0, None, 200) == "PIVOT" and nav.pivot_side == side
    # nothing known (and no active D* goal from the known_target phase): the old
    # behaviour stands (drive straight)
    nav.known_target = None
    nav.r.planner_active = False
    assert nav.tick((0, 0), 1.0, None, 200) == 0


def test_clear_marks_reach_planner(nav):
    nav.r.planner.set_goal(100, 0)
    nav.r.planner.set_start(0, 0)
    nav.r.planner.initialise()
    nav.r.planner_active = True
    nav.mark_clear_interpolated((0, 0), 1.0, now=10.0)    # first call: remember start
    nav.mark_clear_interpolated((20, 0), 1.0, now=11.0)   # 20m later: stamp the line
    assert nav.r.db.get_state("naboo", 10, 0) == CLEAR
    assert nav.r.planner._state((2, 0)) == CLEAR


def test_attempt_cell_never_marks_blocked(nav, monkeypatch):
    """In-game: probes too short to get moving said "moved 0.0m" and walled in clear cells."""
    monkeypatch.setattr("time.sleep", lambda s: None)
    nav.r.read_position = lambda: (0.0, 0.0)          # bot never moves
    nav.heading = (0.95, 0.31)                         # already facing the cell
    ok, _ = nav.attempt_cell((0, 0), 7.5, 2.5, duration=0.01)
    assert not ok and nav.r.db.get_state("naboo", 7.5, 2.5) != BLOCKED


def test_unstick_backs_off_turns_and_goes(nav, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    positions = iter([(0.0, 0.0), (0.0, -10.0)])
    nav.r.read_position = lambda: next(positions, (0.0, -10.0))
    nav.cfg = dict(nav.cfg, wall_follow=False)
    nav.heading = (1.0, 0.0)
    nav._last_arrow = "E"                              # target on the right
    assert nav.do_recal((0, 0)) is True and nav.state == Navigator.MOVING
    names = [n for n, _ in nav.r.keys.log]
    assert names.index("key_down") < names.index("tap")          # back off before turning
    tap = next(a for n, a in nav.r.keys.log if n == "tap")
    assert tap == ("RIGHT", pytest.approx(45 / 42))              # 45° standing still: 42°/s, not 100
    assert nav.heading == pytest.approx((0.0, -1.0))             # measured from the move


# --- mounted vs on foot ------------------------------------------------------

def test_mounted_maps_clear_but_not_blocked(nav):
    nav.r.mounted = True
    nav.mark_clear_interpolated((0, 0), 1.0, now=10.0)
    nav.mark_clear_interpolated((20, 0), 1.0, now=11.0)
    assert nav.r.db.get_state("naboo", 10, 0) == CLEAR          # driven through = clear
    assert nav.mark(30, 30, BLOCKED, replan_now=True) is False  # can't confirm on a vehicle
    assert nav.r.db.get_state("naboo", 30, 30) != BLOCKED
    nav.r.mounted = False
    assert nav.mark(30, 30, BLOCKED) is True
    assert nav.r.db.get_state("naboo", 30, 30) == BLOCKED


def test_mounted_mapping_none_option(nav):
    nav.r.mounted = True
    nav.cfg = dict(nav.cfg, mounted_mapping="none")
    assert nav.mark(10, 0, CLEAR) is False


def test_stuck_twice_same_place_on_vehicle_dismounts(nav):
    nav.r.mounted = True
    nav.heading = (1.0, 0.0)
    assert nav._enter_recal((100, 100)) == "STOP"           # first time: recalibrate
    assert nav.r.db.get_state("naboo", 101, 100) != BLOCKED  # ...without marking a wall
    assert nav._enter_recal((105, 102)) == "DISMOUNT"        # second time within 15m


def test_stuck_in_different_places_does_not_dismount(nav):
    nav.r.mounted = True
    nav.heading = (1.0, 0.0)
    assert nav._enter_recal((100, 100)) == "STOP"
    assert nav._enter_recal((300, 100)) == "STOP"            # 200m away: new place


def test_on_foot_never_dismounts_and_maps(nav):
    nav.r.mounted = False
    nav.heading = (1.0, 0.0)
    for _ in range(3):
        assert nav._enter_recal((100, 100)) == "STOP"
    assert nav.r.db.get_state("naboo", 105, 100) == BLOCKED   # the cell in front
    assert nav.r.db.get_state("naboo", 105, 95) != BLOCKED    # never the cells beside it
    assert nav.r.db.get_state("naboo", 105, 105) != BLOCKED


def test_stuck_marks_only_dstar_next_cell(nav):
    """Marc's rule: can't get into the cell D* is routing to -> that cell is blocked, D* reroutes."""
    nav.r.mounted = False
    nav.r.planner.set_goal(100, 2.5)
    nav.r.planner.set_start(2.5, 2.5)
    nav.r.planner.initialise()
    nav.r.planner_active = True
    first = nav.r.planner.get_planned_path(max_steps=2)[1]
    nav.heading = (1.0, 0.0)                    # facing the cell (8 Nov: only a faced cell is blamed)
    nav._enter_recal((2.5, 2.5))
    assert nav.r.db.get_state("naboo", *first) == BLOCKED
    blocked = [(x, z) for x in range(-5, 15, 5) for z in range(-5, 15, 5)
               if nav.r.db.get_state("naboo", x + 2.5, z + 2.5) == BLOCKED]
    assert len(blocked) == 1                    # only that one
    assert nav.r.planner.get_planned_path(max_steps=2)[1] != first   # rerouted


def test_stuck_starts_wall_following_angled_into_the_wall(nav, monkeypatch):
    """Wall-following is off by default now (in-game it drove big circles); still works if enabled."""
    monkeypatch.setattr("time.sleep", lambda s: None)
    nav.cfg = dict(nav.cfg, wall_follow=True)
    nav.heading = (1.0, 0.0)                     # facing the wall (east)
    nav._last_arrow = "E"                        # target to the right
    assert nav.do_recal((0, 0)) is True
    esc = nav._escape
    assert esc["why"] == "follow"
    # RIGHT of east is south (-Z) with the measured convention; 60° from the wall
    assert esc["desired"][1] < -0.8 and esc["desired"][0] > 0.4
    # sliding south along the wall keeps following
    assert nav._follow_step((0.0, -5.0), esc) is True
    # moving freely the way it faces twice = past the wall
    p = (0.0, -5.0)
    for _ in range(2):
        p = (p[0] + esc["desired"][0] * 5, p[1] + esc["desired"][1] * 5)
        still = nav._follow_step(p, esc)
    assert still is False



class FakeRunner2(FakeRunner):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.db = NavDatabase(str(tmp_path / "nav2.db"), resolution=2)
        self.planner = DStarLite(self.db, self.planet, resolution=2)


def _route_east(n):
    n.r.planner.set_goal(60.0, 1.0)
    n.r.planner.set_start(1.0, 1.0)
    n.r.planner.initialise()
    n.r.planner_active = True


def test_walked_cells_are_remembered_as_clear(tmp_path):
    """28 Nov (Marc): navmesh gone, "keep a clear path so the bot can build up a memory of where
    it's been": the live settings record every walked cell CLEAR."""
    n = Navigator(FakeRunner2(tmp_path), NEW_CFG)
    assert n.mark(5.0, 5.0, CLEAR) is True
    assert n.r.db.get_state("naboo", 5.0, 5.0) == CLEAR


def test_map_only_when_stuck_option_still_skips_clear_marks(tmp_path):
    """The 8 Nov mode (navmesh was the map), kept as an option: no clear marks while driving."""
    n = Navigator(FakeRunner2(tmp_path), dict(NEW_CFG, map_only_when_stuck=True))
    assert n.mark(5.0, 5.0, CLEAR) is False
    from jedai.navigation.grid_db import UNEXPLORED
    assert n.r.db.get_state("naboo", 5.0, 5.0) == UNEXPLORED


def test_new_mode_two_strikes_and_only_the_faced_cell(tmp_path):
    from jedai.navigation.grid_db import SUSPECT
    n = Navigator(FakeRunner2(tmp_path), dict(NEW_CFG, blame_max_angle_deg=30, two_strikes=True))   # both opt-in (two strikes: off since 16 Nov)
    _route_east(n)
    nxt = n.r.planner.get_planned_path(max_steps=2)[1]
    # facing north, D* wants east: not the cell it pushed into, nothing marked
    n.heading = (0.0, 1.0)
    n._mark_in_front((1.0, 1.0))
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) != SUSPECT
    # facing east: first bump = suspect, second = blocked
    n.heading = (1.0, 0.0)
    n._mark_in_front((1.0, 1.0))
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) == SUSPECT
    n.r.planner.update_start(1.0, 1.0)
    path = n.r.planner.get_planned_path(max_steps=2)
    n._mark_in_front((1.0, 1.0)) if path[1] == nxt else n.mark(nxt[0], nxt[1], BLOCKED)
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) == BLOCKED


def test_one_bump_blocks_and_repeated_failures_make_the_place_dearer(tmp_path):
    """16 Nov (Marc): "the bot needs to recognise if it can't get into a cell ... the more it
    tries the more the weight should increase"."""
    n = Navigator(FakeRunner2(tmp_path), NEW_CFG)
    _route_east(n)
    n.heading = (1.0, 0.0)
    nxt = n.r.planner.get_planned_path(max_steps=2)[1]
    n._apply_penalties()                                                     # (the tick does this)
    n._mark_in_front((1.0, 1.0))
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) == BLOCKED            # first bump: blocked
    pen = n.r.planner._penalty
    first = max(pen.values())
    for k in range(1, 5):                                                    # stuck here again and again
        n._recal_cycles = k
        n._penalise((1.0, 1.0), (nxt[0], nxt[1]))
    assert max(pen.values()) > 5 * first and len(pen) > 40                  # heavier and wider each time
    assert n.r.planner.has_path()                                           # dearer, never shut


def _grind_nav(tmp_path):
    from jedai.navigation.grid_db import UNEXPLORED  # noqa: F401
    n = Navigator(FakeRunner2(tmp_path), NEW_CFG)
    n.r.planner_active = True
    n.lookahead_waypoint = lambda: (20.0, -10.0)        # it wanted to go south-east
    return n


def test_head_on_stop_is_not_a_slide(tmp_path):
    """28 Nov, Coronet run 085313: ran 9 m east then stopped dead on a wall. The grind check
    marked a 10 m strip beside the track (cells it had walked) and sealed the door it came in by."""
    from jedai.navigation.grid_db import UNEXPLORED
    n = _grind_nav(tmp_path)
    track = [(-9.0, 0.0), (-7.0, 0.0), (-5.0, -1.0), (-3.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]
    times = [0.0, 0.5, 1.0, 1.5, 2.5, 4.0, 6.0]
    n._mark_grind_wall(track, times)
    for x in range(-12, 4, 2):
        for z in (-3.0, -1.0, 1.0):
            assert n.r.db.get_state("naboo", float(x), z) == UNEXPLORED


def test_slide_marks_suspect_and_never_a_walked_cell(tmp_path):
    from jedai.navigation.grid_db import SUSPECT, UNEXPLORED
    n = _grind_nav(tmp_path)
    n.mark(-1.0, -1.5, CLEAR)                           # walked here on an earlier run
    track = [(-8.0, 0.0), (-6.0, 0.0), (-4.0, -1.0), (-2.0, 0.0), (0.0, 0.0), (2.0, 0.0)]
    times = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    n._mark_grind_wall(track, times)
    stood = {n._cell_of(x, z) for x, z in track}
    states = {}
    for x, z in track:
        c = n._cell_of(x, z - 1.0)
        states[c] = n.r.db.get_state("naboo", x, z - 1.0)
    assert n.r.db.get_state("naboo", -1.0, -1.5) == CLEAR           # walked memory beats a guess
    for c, s in states.items():
        if c in stood:
            assert s != SUSPECT and s != BLOCKED                    # never a cell it stood in
    assert SUSPECT in states.values()                               # a guess, not a wall
    assert BLOCKED not in states.values()


def test_recently_walked_cell_takes_two_bumps_to_block(tmp_path):
    """28 Nov (Marc): a cell the bot passed recently shouldn't become a wall on one bump
    (it kept overwriting its own walked path); a second bump still blocks it (a player's house).
    29 Nov: off by default (walked_trust_hours 0, bumps are counted instead); still works if set."""
    from jedai.navigation.grid_db import SUSPECT
    n = Navigator(FakeRunner2(tmp_path), dict(NEW_CFG, walked_trust_hours=48))
    _route_east(n)
    n.heading = (1.0, 0.0)
    nxt = n.r.planner.get_planned_path(max_steps=2)[1]
    n.mark(nxt[0], nxt[1], CLEAR)                               # walked through it just now
    n._mark_in_front((1.0, 1.0))
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) == SUSPECT
    n.r.planner.update_start(1.0, 1.0)
    n.r.planner.get_planned_path = lambda max_steps=2: [(1.0, 1.0), nxt]
    n._mark_in_front((1.0, 1.0))
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) == BLOCKED


def test_cell_walked_long_ago_blocks_on_first_bump(tmp_path):
    n = Navigator(FakeRunner2(tmp_path), dict(NEW_CFG, walked_trust_hours=48))
    _route_east(n)
    n.heading = (1.0, 0.0)
    nxt = n.r.planner.get_planned_path(max_steps=2)[1]
    n.mark(nxt[0], nxt[1], CLEAR)
    with n.r.db._tx() as conn:                                  # walked 3 days ago
        conn.execute("UPDATE nav_cells SET updated_at = updated_at - 3*86400")
    n._mark_in_front((1.0, 1.0))
    assert n.r.db.get_state("naboo", nxt[0], nxt[1]) == BLOCKED


# -- a mission's target, worked out from the panel (24 Dec, night) ----------------------------

def _walk_and_read(nav, target, path, wrong=0):
    """He walks `path`; the panel shows the distance in whole metres (`wrong` m off)."""
    for x, z in path:
        nav.observe_target((float(x), float(z)), round(math.hypot(target[0] - x, target[1] - z)) + wrong)


def _bent():
    return [(6 * i, 0) for i in range(12)] + [(66 + 2 * i, 6 * i) for i in range(1, 25)]


def test_a_good_estimate_becomes_a_known_target(nav):
    nav.cfg = dict(nav.cfg, estimate_known_m=8.0)
    nav.heading = (1.0, 0.0)
    nav.estimator.add((-6.0, 0.0), 316, "N", (1.0, 0.0))         # (a first guess: roughly ahead)
    _walk_and_read(nav, (300.0, 80.0), _bent())
    assert nav.known_by_estimate and math.dist(nav.known_target, (300.0, 80.0)) < 4.0
    # and it stays that way as long as the panel agrees
    _walk_and_read(nav, (300.0, 80.0), [(120 + 6 * i, 140) for i in range(8)])
    assert nav.known_target is not None


def test_a_known_target_the_panel_does_not_agree_with_is_dropped(nav, capsys):
    nav.cfg = dict(nav.cfg, estimate_known_m=8.0)
    nav.heading = (1.0, 0.0)
    nav.estimator.add((-6.0, 0.0), 316, "N", (1.0, 0.0))
    _walk_and_read(nav, (300.0, 80.0), _bent())
    assert nav.known_by_estimate
    _walk_and_read(nav, (420.0, -60.0), [(120, 140), (126, 140)])   # the mission's waypoint has jumped (picked up)
    assert nav.known_target is not None                           # two odd readings: could be the OCR
    _walk_and_read(nav, (420.0, -60.0), [(132, 140), (138, 140)])
    assert nav.known_target is None and not nav.known_by_estimate


def test_the_panel_on_this_walk_beats_what_was_said_elsewhere(nav, capsys):
    """25 Dec 08:33, Kaadara: four sights put the mission 33 m from where it was, and 'sure to 1 m'."""
    nav.cfg = dict(nav.cfg, estimate_known_m=8.0)
    nav.heading = (1.0, 0.0)
    true, said = (4978.0, 6808.0), (4958.0, 6781.0)
    for x, z in ((5300, 6700), (5100, 6500), (5200, 6900), (5123, 6664)):
        nav.estimator.add_sight(x, z, math.dist((x, z), said))
    nav.known_target, nav.known_by_estimate = said, True
    walk = [(5123 - 3 * i, 6664 + 2 * (i % 3)) for i in range(8)] + [(5099, 6660 - 4 * i) for i in range(8)] + \
           [(5099 - 4 * i, 6630) for i in range(8)]
    _walk_and_read(nav, true, walk)
    assert nav.known_by_estimate and math.dist(nav.known_target, true) < 5.0
    assert not nav.estimator.sights


def test_a_distance_worked_out_from_the_estimate_is_not_a_reading(nav):
    nav.cfg = dict(nav.cfg, estimate_known_m=8.0)
    nav.known_target, nav.known_by_estimate = (300.0, 80.0), True
    nav.dist_reckoned = True
    _walk_and_read(nav, (300.0, 80.0), _bent())
    assert not nav.estimator.readings
    nav.known_target, nav.known_by_estimate = None, False
    assert nav.observe_target((0.0, 0.0), 310, "N") is False and not nav.estimator.readings


def test_real_coordinates_are_never_dropped_for_a_reading(nav):
    nav.known_target = (300.0, 80.0)
    _walk_and_read(nav, (420.0, -60.0), _bent())
    assert nav.known_target == (300.0, 80.0)


def test_no_estimate_is_known_when_switched_off(nav):
    nav.heading = (1.0, 0.0)
    nav.cfg = dict(nav.cfg, estimate_known_m=0.0)
    nav.estimator.add((-6.0, 0.0), 316, "N", (1.0, 0.0))
    _walk_and_read(nav, (300.0, 80.0), _bent())
    assert nav.known_target is None
