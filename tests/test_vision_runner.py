"""
The vision map wired into the navigation runner (27 Nov): it takes the planner's hints slot,
maps only while moving straight, and turns itself off instead of stopping a run.
"""

import json
import math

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
    return NavigationRunner(s, hud=FakeHud(), screen=FakeScreen())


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
    assert r.planner.hints.multiplier((0, 6)) < 1          # open floor ahead is cheap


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
