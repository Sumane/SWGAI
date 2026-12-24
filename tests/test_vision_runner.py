"""
The vision map wired into the navigation runner (27 Nov): it takes the planner's hints slot,
maps only while moving straight, and turns itself off instead of stopping a run.
"""

import json
import math

import pytest
import time

import numpy as np

from jedai.config import load_settings
from jedai.navigation.runner import NavigationRunner
from test_runner_and_perception import FakeHud, FakeScreen
from test_vision_geometry import ROOM, render_depth


class FakeDepth:
    """Stands in for the depth model: renders the synthetic room from the pose it's given."""

    def __init__(self):
        self.pose = None
        self.last_ms = 1.0

    def infer(self, frame, camera):
        return render_depth(camera.resized(320, 180), *self.pose, ROOM)


def make_vision_runner(tmp_path, enabled=True):
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["paths"]["command_file"] = str(tmp_path / "cmd.json")
    s.raw["paths"]["data_dir"] = str(tmp_path)
    (tmp_path / "vision").mkdir()
    (tmp_path / "vision" / "camera.json").write_text(json.dumps(
        {"width": 320, "height": 180, "hfov_deg": 70.0, "eye_height_m": 1.7, "horizon_frac": 0.5}))
    s.raw["vision"] = {"enabled": enabled, "backend": "da2_rel_ground", "interval_s": 0}
    s.raw.setdefault("depth_hints", {})["enabled"] = True
    r = NavigationRunner(s, hud=FakeHud(), screen=FakeScreen())
    r._fp = True                                        # as after its first look round
    return r


def test_vision_takes_the_hints_slot_and_maps_while_moving(tmp_path):
    r = make_vision_runner(tmp_path)
    assert r.vision is not None and r.depth_hints is None
    assert r.planner.hints is r.vision.layer
    fake = FakeDepth()
    r.vision.depth = fake
    nav = r.navigator
    frame = np.full((180, 320, 3), 80, np.uint8)
    # not moving: nothing mapped
    nav.state = nav.RECALIBRATING
    r._vision_tick(frame, (0.0, 0.0))
    assert r.vision.frames == 0
    # walking north in whole-metre HUD steps: mapping starts once 5 m of straight track is in,
    # whatever the navigator's own tick-to-tick heading says (28 Nov: it jitters 15-35 deg)
    nav.state = nav.MOVING
    nav.heading = None
    for z in range(0, 9):
        fake.pose = ((0.0, float(z)), (0.0, 1.0))
        r._vision_tick(frame, (0.0, float(z)))
    assert r.vision.frames == 4                              # z = 5, 6, 7, 8
    assert len(r.vision.layer) > 10
    res = r.planner.resolution                               # 12-14 m ahead, whatever the cell size
    assert r.planner.hints.multiplier((0, int(12 // res))) < 1   # open floor ahead is cheap


def test_vision_heading_needs_a_straight_track(tmp_path):
    r = make_vision_runner(tmp_path)
    # straight with whole-metre wobble: accepted, close to north
    for p in [(0, 0), (1, 1), (0, 2), (1, 3), (0, 4), (1, 5)]:
        h = r._vision_heading((float(p[0]), float(p[1])))
    assert h is not None and h[1] > 0.98
    # a sharp turn: no trustworthy facing
    r._vision_track.clear()
    for p in [(0, 0), (0, 2), (0, 4), (1, 5), (3, 5)]:              # the 5 m window spans the corner
        h = r._vision_heading((float(p[0]), float(p[1])))
    assert h is None


def test_vision_error_turns_it_off_not_the_run(tmp_path):
    r = make_vision_runner(tmp_path)

    class Broken:
        def infer(self, frame, camera):
            raise RuntimeError("CUDA error: out of memory")

    r.vision.depth = Broken()
    nav = r.navigator
    nav.state = nav.MOVING
    for z in range(0, 7):
        r._vision_tick(np.full((180, 320, 3), 80, np.uint8), (0.0, float(z)))
    assert r.vision is None and r.planner.hints is None


def test_vision_off_keeps_the_old_behaviour(tmp_path):
    r = make_vision_runner(tmp_path, enabled=False)
    assert r.vision is None and r.depth_hints is not None


def test_vision_keeps_mapping_after_a_pivot(tmp_path):
    """28 Nov: vision used to go blind after every turn until 5 m of fresh straight track (14-23%
    of the moving time in live runs). The heading tracker carries the heading through a pivot
    (here dead-reckoned from the turn key: the test frames are blank)."""
    r = make_vision_runner(tmp_path)
    assert r._yaw is not None
    from jedai.perception.visual_yaw import TurnSpy
    assert isinstance(r.keys, TurnSpy) and r.navigator.r.keys is r.keys
    fake = FakeDepth()
    r.vision.depth = fake
    nav = r.navigator
    nav.state = nav.MOVING
    frame = np.full((180, 320, 3), 80, np.uint8)
    for z in range(0, 6):                                    # 5 m north anchors the heading
        fake.pose = ((0.0, float(z)), (0.0, 1.0))
        r._vision_tick(frame, (0.0, float(z)))
    before = r.vision.frames
    assert before >= 1
    nav.state = nav.RECALIBRATING                            # stuck: pivot right 90 deg
    r._vision_tick(frame, (0.0, 5.0))
    r.keys.tap("RIGHT", math.radians(90) / r._yaw.rate)          # held for 90 deg
    nav.state = nav.MOVING
    for x in range(1, 3):                                    # 2 m east: no 5 m track yet
        fake.pose = ((float(x), 5.0), (1.0, 0.0))
        r._vision_tick(frame, (float(x), 5.0))
    assert r.vision.frames >= before + 2                     # still mapping
    h = r._yaw.heading
    assert abs(h[0] - 1.0) < 1e-6 and r._yaw.source in ("keys", "held")


def test_visual_heading_can_be_switched_off(tmp_path):
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["paths"]["command_file"] = str(tmp_path / "cmd.json")
    s.raw["paths"]["data_dir"] = str(tmp_path)
    (tmp_path / "vision").mkdir()
    (tmp_path / "vision" / "camera.json").write_text(json.dumps(
        {"width": 320, "height": 180, "hfov_deg": 70.0, "eye_height_m": 1.7, "horizon_frac": 0.5}))
    s.raw["vision"] = {"enabled": True, "backend": "da2_rel_ground", "interval_s": 0, "visual_heading": False}
    r = NavigationRunner(s, hud=FakeHud(), screen=FakeScreen())
    assert r.vision is not None and r._yaw is None
    from jedai.perception.visual_yaw import TurnSpy
    assert not isinstance(r.keys, TurnSpy)


# -- look before moving: compass + 360 scan (28 Nov) ------------------------------------------

class SimWorld:
    """The character's true facing, turned by the keys at a fixed rate, and the waypoint arrow
    it would show (8 sectors, relative bearing to the waypoint)."""

    def __init__(self, heading_deg, wp_xz, pos, rate_deg_s):
        self.h = math.radians(heading_deg)       # compass bearing, clockwise from north (+z)
        self.wp, self.pos, self.rate = wp_xz, pos, math.radians(rate_deg_s)
        self.down = {}

    def now_h(self):
        h = self.h
        for key, t0 in self.down.items():
            h += (1 if key == "RIGHT" else -1) * self.rate * (time.time() - t0)
        return h

    def settle(self, key):
        t0 = self.down.pop(key, None)
        if t0 is not None:
            self.h += (1 if key == "RIGHT" else -1) * self.rate * (time.time() - t0)

    def arrow(self):
        b = math.atan2(self.wp[0] - self.pos[0], self.wp[1] - self.pos[1])     # bearing to waypoint
        rel = (b - self.now_h() + math.pi) % (2 * math.pi) - math.pi
        names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
        return names[int(round(math.degrees(rel) / 45.0)) % 8]


class SimKeys:
    def __init__(self, world):
        self.w = world
        self.autorun_active = False

    def key_down(self, k):
        if k in ("LEFT", "RIGHT"):
            self.w.down[k] = time.time()

    def key_up(self, k):
        self.w.settle(k)

    def tap(self, k, duration=0.0):
        if k in ("LEFT", "RIGHT"):
            self.w.h += (1 if k == "RIGHT" else -1) * self.w.rate * duration

    def stop_movement(self):
        pass

    def release_all(self):
        pass


def _scan_runner(tmp_path, world, rate_deg_s):
    r = make_vision_runner(tmp_path)
    r.vision.depth = FakeDepth()
    from jedai.perception.visual_yaw import TurnSpy
    r._yaw.rate = math.radians(rate_deg_s)
    r.keys = TurnSpy(SimKeys(world), r._yaw)
    r.navigator.r.keys = r.keys
    r.read_position = lambda: world.pos
    from jedai.perception.hud import Waypoint
    world.rows = lambda: [Waypoint("tav", 300, (0, 0), "SE"),                 # someone else's row
                          Waypoint("route_goto", 50, (0, 0), world.arrow())]  # 50 m: the waypoint
    r.hud = type("H", (), {"waypoints": lambda self, frame, stop=None: world.rows()})()
    r.screen = type("S", (), {"grab": staticmethod(lambda: np.full((180, 320, 3), 80, np.uint8))})()
    r._wp_xz = world.wp
    r._scans = []

    class Rec:
        def __init__(self):
            self.events = []

        def event(self, kind, frame=None, **f):
            self.events.append((kind, f))
    r.rec = Rec()
    r._fp = True                            # as after its first look round
    return r


def test_compass_finds_the_facing_from_the_waypoint_arrow(tmp_path):
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    h, width = r._compass()
    assert h is not None, width
    true = (math.sin(world.h), math.cos(world.h))
    from jedai.perception.visual_yaw import angle_between
    assert abs(math.degrees(angle_between(h, true))) < 8.0       # timing jitter at 360 deg/s
    assert 30 < width < 60


def test_compass_reads_past_a_misread_arrow(tmp_path):
    """24 Dec, Keren: 'N sector 7 deg wide'. One wrong reading inside N ended it, 5 looks in 9."""
    from jedai.perception.hud import Waypoint
    from jedai.perception.visual_yaw import angle_between
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=180.0)
    r = _scan_runner(tmp_path, world, 180.0)
    n = {"N": 0}

    def rows():
        a = world.arrow()
        if a == "N":
            n["N"] += 1
            if n["N"] == 3:
                a = "SW"
        return [Waypoint("route_goto", 50, (0, 0), a)]
    world.rows = rows
    h, width = r._compass()
    assert h is not None, width
    assert abs(math.degrees(angle_between(h, (math.sin(world.h), math.cos(world.h))))) < 8.0


def test_compass_when_the_first_look_misread_the_distance(tmp_path):
    """24 Dec, Yavin 4: 7 m read as 77 on the first look, then every true 7 was somebody else's row."""
    from jedai.perception.hud import Waypoint
    from jedai.perception.visual_yaw import angle_between
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 7.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    n = {"looks": 0}

    def rows():
        n["looks"] += 1
        return [Waypoint("route_port", 77 if n["looks"] == 1 or n["looks"] % 7 == 0 else 7, (0, 0), world.arrow())]
    world.rows = rows
    h, width = r._compass()
    assert h is not None, width
    assert abs(math.degrees(angle_between(h, (math.sin(world.h), math.cos(world.h))))) < 8.0


def test_the_arrow_comes_from_the_right_row(tmp_path):
    """24 Dec 18:05, Coronet: two rows for the terminal, one for the pad, all named route_port."""
    from jedai.perception.hud import Waypoint
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    r.target_name, r.last_valid_dist, r.player = "route_port", 60.0, (-61.0, 28.0, -4700.0)
    r.navigator.known_target = (-40.5, -4726.5)                             # the pad, 33 m
    row = lambda d, a: Waypoint("route_port", d, (0, 0), a)
    world.rows = lambda: [row(60, "SW"), row(60, "SW"), row(33, "N")]
    assert r.target_status(None)[0] == "N"
    world.rows = lambda: [row(34, "SW"), row(33, "N")]                      # as far to both: can't tell
    assert r.target_status(None)[0] is None
    world.rows = lambda: [row(34, "N"), row(33, "N")]                       # can't tell, but it's the same
    assert r.target_status(None)[0] == "N"
    world.rows = lambda: [row(60, "SW"), row(330, "N")]                     # the right one misread
    assert r.target_status(None)[0] is None
    world.rows = lambda: [row(330, "N")]                                    # the only one, misread
    assert r.target_status(None)[0] == "N"


def test_the_other_waypoints_arrow_is_not_his(tmp_path):
    """24 Dec 21:14, Coronet: on the way to the shuttle only the terminal's row was read for a moment.
    It pointed behind him, he believed it, and turned round. Five times, on ground he knows."""
    from jedai.perception.hud import Waypoint
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    row = lambda d, a: Waypoint("route_port", d, (0, 0), a)
    r.target_name, r.last_valid_dist, r.player = "route_port", 10.0, (-77.0, 28.0, -4726.0)
    r.navigator.known_target = (-67.5, -4728.5)                             # the shuttle, 10 m on
    world.rows = lambda: [row(15, "SW")]
    assert r.target_status(None)[0] == "SW"                                 # the only waypoint there is
    r.note_waypoint(-92.0, -4726.0)                                         # but there's the terminal's, 15 m back
    r.note_waypoint(-92.0, -4726.0)
    r.note_waypoint(-68.0, -4728.0)                                         # and his own
    assert len(r.waypoints_out) == 2
    assert r.target_status(None)[0] is None
    world.rows = lambda: [row(15, "SW"), row(10, "NE")]
    assert r.target_status(None)[0] == "NE"
    world.rows = lambda: [row(10, "NE")]
    assert r.target_status(None)[0] == "NE"
    r.player = (-80.0, 28.0, -4727.0)                                       # 12.6 and 12: whose row is it?
    world.rows = lambda: [row(12, "S")]
    assert r.target_status(None)[0] is None
    world.rows = lambda: [row(12, "N"), row(13, "N")]
    assert r.target_status(None)[0] == "N"


def test_a_failed_compass_look_still_counts_its_turn(tmp_path):
    """24 Dec, Keren: the look failed, he had turned 133 deg, and nobody told the navigator."""
    from jedai.perception.hud import Waypoint
    from jedai.perception.visual_yaw import angle_between
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    r.navigator.turn_rate = lambda standing=False: 360.0
    r.navigator.heading = (math.sin(world.h), math.cos(world.h))
    world.rows = lambda: [Waypoint("route_goto", 50, (0, 0), "SE")]          # the arrow never moves
    h, why = r._compass(max_s=0.4)
    assert h is None
    assert abs(math.degrees(angle_between(r.navigator.heading, (math.sin(world.h), math.cos(world.h))))) < 12.0


def test_scan_maps_all_round_before_moving(tmp_path):
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    fake = r.vision.depth
    seen_h = {}                                     # depth runs after the spin: keep each facing

    def grab():
        f = np.full((180, 320, 3), 80, np.uint8)
        seen_h[id(f)] = world.now_h()
        return f
    r.screen = type("S", (), {"grab": staticmethod(grab)})()

    class Follow:                                   # render the room from the true facing
        last_ms = 1.0

        def infer(self, frame, camera):
            h = seen_h[id(frame)]
            return render_depth(camera.resized(320, 180), world.pos, (math.sin(h), math.cos(h)), ROOM)
    r.vision.depth = Follow()
    assert fake is not None
    assert r._scan("start") is True
    kinds = [k for k, _ in r.rec.events]
    assert "scan" in kinds
    ev = dict(r.rec.events[kinds.index("scan")][1])
    assert ev["frames"] == 15                       # 24 deg steps
    assert ev["cells"] > 20
    assert abs(ev["loop_error_deg"] - 4.0) < 2      # one spin, stopped 4 deg past the start


def test_the_camera_goes_first_person_only_to_look_round(tmp_path):
    """24 Dec: 12 s of zooming and tilting before every walk, on ground he knew too."""
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    calls = []
    r._vision_first_person = lambda on: calls.append(on) or setattr(r, "_fp", on)
    r._fp = False
    r._vision_tick(np.full((180, 320, 3), 80, np.uint8), (0.0, 0.0))
    assert calls == [] and r.vision.frames == 0                 # third person: nothing it could map
    r._scan("start", (0.0, 0.0))
    assert calls == [True]
    r._scan("step", (0.0, 0.0))
    assert calls == [True]                                      # once is enough


def test_no_compass_and_no_heading_maps_nothing(tmp_path):
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    world.rows = lambda: []                                    # no waypoint row on screen
    assert r._scan("start") is False
    assert r.vision.frames == 0 and r.rec.events[0][0] == "scan_skipped"


def test_compass_refuses_an_arrow_for_a_waypoint_elsewhere(tmp_path):
    from jedai.perception.hud import Waypoint
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    world.rows = lambda: [Waypoint("route_goto", 300, (0, 0), world.arrow())]   # a waypoint 300 m away
    h, why = r._compass()
    assert h is None and "matches" in why


def test_compass_uses_whichever_known_position_the_waypoint_row_matches(tmp_path):
    """28 Nov find_entrance: the in-game waypoint sat on a ring point, not on the goal."""
    world = SimWorld(heading_deg=100.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    r._wp_cands = [(300.0, 300.0), (0.0, 50.0)]        # the goal (far), then the leg's target
    r._wp_xz = r._wp_cands[0]
    h, width = r._compass()
    assert h is not None, width
    assert r._wp_xz == (0.0, 50.0)


def test_scan_time_does_not_count_against_no_progress(tmp_path):
    """28 Nov 18:14: the start scan ate 35 s of the 45 s no-progress budget."""
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    r._np_t = 1000.0
    import time as _t
    real = r._scan_once
    r._scan_once = lambda why, pos=None: (_t.sleep(0.2), real(why, pos))[1]
    r._scan("start")
    assert r._np_t >= 1000.2


def test_first_bump_scans_once_per_spot(tmp_path):
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    r.vision_cfg = dict(r.vision_cfg, scan={"on_stuck": True, "after_stucks": 0, "stuck_gap_m": 4, "min_gap_m": 8})
    calls = []
    r._scan = lambda why, pos=None: (calls.append((why, pos)), r._scans.append(pos))
    r.navigator._recal_cycles = 0
    r._maybe_scan_on_stuck((0.0, 0.0))             # first bump: look round
    r._maybe_scan_on_stuck((2.0, 0.0))             # 2 m on: already seen from here
    r._maybe_scan_on_stuck((5.0, 0.0))             # 5 m on (inside min_gap 8, past stuck_gap 4): look again
    assert [c[1] for c in calls] == [(0.0, 0.0), (5.0, 0.0)]


@pytest.mark.parametrize("mode,match", [("spin", True), ("steps", True), ("spin", False)])
def test_scan_loop_closure_takes_out_the_drift(tmp_path, mode, match):
    """28 Nov: the visual turn reads long (6% here) and the real turn rate isn't quite the
    calibrated one (6% faster here). Matching the last frame to the first gives the true end
    heading; the error is spread back over the turn."""
    from jedai.perception.visual_yaw import angle_between
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0 * 1.06)
    r = _scan_runner(tmp_path, world, 360.0)
    r.vision_cfg = dict(r.vision_cfg, scan={"mode": mode})
    true_h = {}

    def grab():
        f = np.full((180, 320, 3), 80, np.uint8)
        true_h[id(f)] = world.now_h()
        return f
    r.screen = type("S", (), {"grab": staticmethod(grab)})()
    vy = r._yaw.yaw
    state = {"prev": None}

    def step(frame):                                  # reads every turn 6 % long
        h, p = true_h[id(frame)], state["prev"]
        state["prev"] = h
        return None if p is None else 1.06 * (((h - p) + math.pi) % (2 * math.pi) - math.pi)
    vy.step = step
    vy.reset = lambda: state.update(prev=None)
    vy._prep = lambda f: f
    vy.yaw_between = ((lambda a, b: ((true_h[id(b)] - true_h[id(a)]) + math.pi) % (2 * math.pi) - math.pi)
                      if match else (lambda a, b: None))     # no match: the spin's key time decides
    seen = []
    r.vision.tick = lambda frame, p, h, now=None: (seen.append((true_h[id(frame)], h)), set())[1]
    assert r._scan("start") is True
    ev = dict(r.rec.events[[k for k, _ in r.rec.events].index("scan")][1])
    errs = [math.degrees(angle_between(h, (math.sin(th), math.cos(th)))) for th, h in seen]
    assert len(errs) == 15                                        # 24 deg steps
    if not match:                                                 # spin, views don't match:
        assert ev["fixed_by"] == "key time" and ev["fix_deg"] == 0.0     # keys only, and
        assert ev["visual_turn_deg"] > 1.1 * ev["key_turn_deg"]  # the logs show the visual reads long
        return
    assert abs(ev["fix_deg"]) > 10                                # the error was there ...
    assert ev["fixed_by"] == "loop closure"
    assert max(errs) - min(errs) < 3.0                            # ... and gone (compass offset aside)


@pytest.mark.parametrize("fresh", ["all", "local"])
def test_each_scan_starts_a_fresh_map(tmp_path, fresh):
    """Marc, 28 Nov: a new scan replaces the old map, so small errors can't pile up."""
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    seen_h = {}                                    # the facing when each frame was grabbed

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
    r.vision.depth = Follow()
    r.vision_cfg = dict(r.vision_cfg, scan={"fresh_map": fresh})
    assert r._scan("start") is True
    first = set(r.vision.layer._mult)
    world.pos = (30.0, 10.0)                       # elsewhere, still 50 m from the waypoint
    noted = []
    r.planner.note_hints = lambda cells: noted.append(set(cells))
    assert r._scan("stuck") is True
    second = set(r.vision.layer._mult)
    assert first and second and first != second
    reach = r.vision.radius + 3.0                  # what the second scan can see, plus a cell
    def d2(c):
        return math.hypot(c[0] * r.db.res - 30.0, c[1] * r.db.res - 10.0)
    old_only = {c for c in first if d2(c) >= reach}
    assert old_only
    if fresh == "all":
        assert all(d2(c) < reach for c in second)
        assert not (old_only & second)             # the first scan's far side is gone
    else:
        assert old_only <= second                  # out of the new view: kept
    assert first - second <= set().union(*noted, set())   # D* was told what's gone


def test_forget_disc_only_clears_inside():
    from jedai.navigation.occupancy import OccupancyGrid
    g = OccupancyGrid()
    xs = np.array([0.0, 4.0, 9.0, -30.0])
    zs = np.zeros(4)
    g._add(*g.cell(xs, zs), 2.0)
    g.forget_disc(0.0, 0.0, 5.0)
    l = g.logodds(*g.cell(xs, zs))
    assert list(l) == [0.0, 0.0, 2.0, 2.0]


def test_progress_along_the_route_counts(tmp_path):
    """28 Nov 21:26: 46 m from the door with the starport ring between; every detour round it
    was stopped for getting no closer. Following D*'s route (its cost falling, the bot moving)
    is progress; bumping and replanning on one spot isn't."""
    r = make_vision_runner(tmp_path)
    r.planner_active = True
    r.navigator.cell = 2.0
    r._np_cost, r._np_at = None, None
    cost = {"v": 50.0}
    r.planner.path_cost = lambda: cost["v"]
    steps = [(50.0, (0, 0), False),      # baseline
             (44.0, (2, 0), False),      # cheaper, but hardly moved
             (44.0, (6, 0), True),       # cheaper and moved 6 m: progress
             (60.0, (7, 0), False),      # saw a wall: new baseline, no progress
             (56.0, (12, 0), False),     # only 8 cost-metres down... (needs 5 below 60 -> 50)
             (54.0, (13, 0), True),      # ... now 12 below the new baseline, 7 m from (6, 0)
             (48.0, (14, 0), False)]     # cheaper again but 1 m from the last progress
    for v, pos, want in steps:
        cost["v"] = v / 2.0               # path_cost is per cell; x cell (2 m) = cost-metres
        assert r._route_progress(pos) is want, (v, pos)


def test_look_then_move_leash(tmp_path):
    """Marc, 28 Nov: scan, plan, move to the edge of what it saw, scan again."""
    r = make_vision_runner(tmp_path)
    r.vision_cfg = dict(r.vision_cfg, scan={"step_mode": True, "step_m": 8, "edge_ahead_m": 4})
    r.navigator.state = r.navigator.MOVING
    r._scans = [(0.0, 0.0)]
    calls = []
    r._scan = lambda why, pos=None: (calls.append((why, pos)), r._scans.append(pos), True)[2]
    g = r.vision.grid
    xs = np.arange(-2.0, 7.0, 0.25)
    g._add(*g.cell(xs, np.zeros_like(xs)), -2.0)            # seen floor out to x = 7 along z = 0
    r.planner.get_planned_path = lambda max_steps=6: [(x, 0.0) for x in (5.0, 6.0, 7.5, 9.0)]
    assert r._look_then_move((2.0, 0.0)) is False            # under 3 m from the scan: walk on
    r.planner.get_planned_path = lambda max_steps=6: [(x, 0.0) for x in (5.0, 6.0)]
    assert r._look_then_move((4.0, 0.0)) is False            # route ahead is all seen
    r.planner.get_planned_path = lambda max_steps=6: [(x, 0.0) for x in (5.0, 6.0, 7.5)]
    assert r._look_then_move((4.0, 0.0)) is True             # route runs off the seen floor
    assert calls[-1][0] == "edge"
    r.planner.get_planned_path = lambda max_steps=6: []
    assert r._look_then_move((12.5, 0.0)) is True            # 8.5 m from the last scan (4, 0)
    assert calls[-1][0] == "step"
    r._scan = lambda why, pos=None: False                    # a scan that fails (no compass) ...
    assert r._look_then_move((21.0, 0.0)) is False
    assert r._look_then_move((22.0, 0.0)) is False           # ... isn't retried until 3 m on
    r.vision_cfg["scan"]["step_mode"] = False
    assert r._look_then_move((40.0, 0.0)) is False


def test_scan_notices_that_the_turn_keys_do_not_turn(tmp_path):
    """24 Dec: default key bindings, RIGHT was a sidestep. The view never moved."""
    world = SimWorld(heading_deg=10.0, wp_xz=(0.0, 50.0), pos=(0.0, 0.0), rate_deg_s=360.0)
    r = _scan_runner(tmp_path, world, 360.0)
    r.vision_cfg = dict(r.vision_cfg, scan={"mode": "spin"})
    vy = r._yaw.yaw
    vy.step, vy.reset = (lambda frame: 0.0), (lambda: None)
    vy._prep, vy.yaw_between = (lambda f: f), (lambda a, b: 0.0)
    mapped = []
    r.vision.tick = lambda *a, **k: (mapped.append(1), set())[1]
    assert r._scan("start") is False
    assert r._turn_dead and not mapped
    assert "turn_keys_dead" in [k for k, _ in r.rec.events]


class Client(SimKeys):
    """The game's side of the turn keys: which pair turns him, whether ALT (mouse-look) makes
    every pair sidestep, and which way round that starts."""

    def __init__(self, world, turning_pair=("left", "right"), looking=False):
        super().__init__(world)
        self.pair, self.looking, self.alts, self.turn_keys = turning_pair, looking, 0, {}

    def set_turn_keys(self, left, right):
        self.turn_keys = {"LEFT": left, "RIGHT": right}

    def tap(self, k, duration=0.0):
        name = self.turn_keys.get(k, k.lower())
        if name in self.pair and not self.looking:
            super().tap(k, duration)
        else:                                      # sidestep, 4.5 m/s
            self.w.pos = (self.w.pos[0] + (4.5 if k == "RIGHT" else -4.5) * duration, self.w.pos[1])

    def press(self, k, state=None):
        if k == "ALT":
            self.alts += 1
            self.looking = not self.looking


def _turn_runner(tmp_path, monkeypatch, facing, rate=42.0, **client):
    monkeypatch.setattr("jedai.navigation.runner.time.sleep", lambda s: None)
    world = SimWorld(heading_deg=facing, wp_xz=(0.0, 400.0), pos=(0.0, 0.0), rate_deg_s=rate)
    r = _scan_runner(tmp_path, world, 42.0)
    r.s.raw["paths"]["harness_dir"] = str(tmp_path / "harness")
    r.keys = Client(world, **client)
    r.target_status = lambda frame: (world.arrow(), 400, (0, 0))
    r.cfg["standing_turn_deg_s"] = r.cfg["running_turn_deg_s"] = 42.0
    r.mounted = False
    return r, world


@pytest.mark.parametrize("facing", [0.0, 20.0, 100.0, 205.0, 340.0])
@pytest.mark.parametrize("pair,looking,alts,rate", [
    (("left", "right"), False, 0, 42.0),           # the old character
    (("num1", "num3"), False, 0, 84.0),            # 24 Dec: a new one, arrows sidestep, twice as fast
    (("num4", "num6"), False, 0, 42.0),            # its camera keys
    (("left", "right"), True, 1, 30.0),            # mouse-look
    (("num1", "num3"), True, 1, 130.0)])           # both
def test_turn_check_finds_the_keys_and_the_rate(tmp_path, monkeypatch, facing, pair, looking, alts, rate):
    """Marc, 24 Dec: left 90 must swing the waypoint arrow 90 to the right, from any facing. And
    "90 deg" needs the rate of these keys: num1 at the old 42 deg/s turned him 180."""
    from jedai.control.keys import load_turn_cal
    r, world = _turn_runner(tmp_path, monkeypatch, facing, rate, turning_pair=pair, looking=looking)
    assert r.turn_check() is True
    assert r.keys.alts == alts and r.keys.looking is False
    assert abs(world.pos[0]) < 0.01                # every sidestep was walked back
    cal = load_turn_cal(r.s)                       # for the other skills
    assert (cal["LEFT"], cal["RIGHT"]) == pair
    assert cal["deg_s"] == pytest.approx(rate, rel=0.12)
    assert r.cfg["standing_turn_deg_s"] == r.cfg["running_turn_deg_s"] == cal["deg_s"]
    before = world.h
    assert r.turn_check() is True and world.h == before                    # once per process
    r._turn_ok = False                             # the next process only makes Marc's turn
    assert r.turn_check() is True
    assert math.degrees(before - world.h) == pytest.approx(90, abs=12)


def test_turn_check_measures_again_when_the_saved_rate_is_wrong(tmp_path, monkeypatch):
    from jedai.control.keys import load_turn_cal, save_turn_keys
    r, _w = _turn_runner(tmp_path, monkeypatch, 10.0, 84.0, turning_pair=("num1", "num3"))
    save_turn_keys(r.s, {"LEFT": "num1", "RIGHT": "num3"}, deg_s=42.0)
    r.keys.set_turn_keys("num1", "num3")
    assert r.turn_check() is True
    assert load_turn_cal(r.s)["deg_s"] == pytest.approx(84.0, rel=0.12)


def test_turn_check_gives_up_and_leaves_things_as_they_were(tmp_path, monkeypatch):
    from jedai.control.keys import load_turn_keys
    r, _world = _turn_runner(tmp_path, monkeypatch, 0.0, turning_pair=("q", "e"))
    assert r.turn_check() is False
    assert r.keys.alts == 2 and r.keys.looking is False and r.keys.turn_keys == {}
    assert load_turn_keys(r.s) == {} and r.cfg["standing_turn_deg_s"] == 42.0


def test_turn_check_without_an_arrow_does_not_block_the_run(tmp_path, monkeypatch):
    r, _world = _turn_runner(tmp_path, monkeypatch, 0.0)
    r.target_status = lambda frame: (None, None, None)
    assert r.turn_check() is None and r.keys.alts == 0 and r.keys.turn_keys == {}


@pytest.mark.parametrize("facing", [0.0, 37.0, 80.0, 151.0, 222.0, 300.0, 359.0])
@pytest.mark.parametrize("pos", [(0.0, 0.0), (120.0, 330.0)])
def test_heading_by_edge(tmp_path, monkeypatch, facing, pos):
    """24 Dec: 5 deg at a time until the arrow jumps says which way he faces, without a scan."""
    r, world = _turn_runner(tmp_path, monkeypatch, facing)
    world.pos = pos
    r.navigator.known_target = (0.0, 400.0)
    assert r._heading_by_edge() is True
    h = math.degrees(math.atan2(r.navigator.heading[0], r.navigator.heading[1]))     # clockwise from north
    assert abs((h - math.degrees(world.h) + 180) % 360 - 180) <= 4.0


def test_one_misread_arrow_does_not_cost_a_scan(tmp_path, monkeypatch):
    """24 Dec 21:46, Mos Eisley: the quick look at the arrow failed once, on ground he knew: 20 s scan."""
    r, _world = _turn_runner(tmp_path, monkeypatch, 80.0)
    r.navigator.known_target = (0.0, 400.0)
    edge, calls = r._heading_by_edge, []
    r._heading_by_edge = lambda: (calls.append(1), len(calls) > 1 and edge())[1]
    r._compass = lambda *a, **k: pytest.fail("not needed")
    assert r._which_way() is True and len(calls) == 2
    r._heading_by_edge = lambda: False
    assert r._which_way(compass=False) is False
    r._compass = lambda *a, **k: ((0.6, 0.8), 45.0)
    assert r._which_way() is True and r.navigator.heading == (0.6, 0.8)


def test_no_scans_on_ground_he_has_walked(tmp_path, monkeypatch):
    r, _world = _turn_runner(tmp_path, monkeypatch, 0.0)
    walked = {(0, z) for z in range(0, 30)}

    class Ev:
        def lived_in(self, n):
            return 3.0 if n in walked else 0.0
    path = [(0.5, z + 0.5) for z in range(0, 13)]
    r.planner.evidence, r.planner_active = Ev(), True
    monkeypatch.setattr(r.planner, "get_planned_path", lambda max_steps=0: path[:max_steps + 1])
    monkeypatch.setattr(r.navigator, "_node", lambda x, z: (int(x), int(z)))
    assert r._route_walked((0.0, 0.0)) is True
    walked.discard((0, 9))
    assert r._route_walked((0.0, 0.0)) is True                  # a metre beside his track is known ground
    walked -= {(0, 8), (0, 10)}
    assert r._route_walked((0.0, 0.0)) is False                 # further off it isn't: look
