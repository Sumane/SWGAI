"""
The vision map wired into the navigation runner (27 Nov): it takes the planner's hints slot,
maps only while moving straight, and turns itself off instead of stopping a run.
"""

import json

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
    # not moving straight yet: nothing mapped
    nav.heading = None
    r._vision_tick(frame, (0.0, 0.0))
    assert r.vision.frames == 0
    # walking north, steady heading: the room goes into the map and D* gets multipliers
    nav.heading = (0.0, 1.0)
    nav._heading_buffer.clear()
    for _ in range(3):
        nav._heading_buffer.append((0.0, 1.0))
    nav.state = nav.MOVING
    for z in (0.0, 1.0, 2.0):
        fake.pose = ((0.0, z), (0.0, 1.0))
        r._vision_tick(frame, (0.0, z))
    assert r.vision.frames == 3
    assert len(r.vision.layer) > 10
    assert r.planner.hints.multiplier((0, 2)) < 1          # open floor ahead is cheap


def test_vision_error_turns_it_off_not_the_run(tmp_path):
    r = make_vision_runner(tmp_path)

    class Broken:
        def infer(self, frame, camera):
            raise RuntimeError("CUDA error: out of memory")

    r.vision.depth = Broken()
    nav = r.navigator
    nav.heading = (0.0, 1.0)
    for _ in range(3):
        nav._heading_buffer.append((0.0, 1.0))
    nav.state = nav.MOVING
    r._vision_tick(np.full((180, 320, 3), 80, np.uint8), (0.0, 0.0))
    assert r.vision is None and r.planner.hints is None


def test_vision_off_keeps_the_old_behaviour(tmp_path):
    r = make_vision_runner(tmp_path, enabled=False)
    assert r.vision is None and r.depth_hints is not None
