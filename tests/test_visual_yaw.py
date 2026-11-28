"""
Visual heading (28 Nov): the turn between frames from the pictures, the turn keys as a fallback,
the straight walked track as the anchor. Real-capture numbers are in jedai/perception/visual_yaw.py.
"""
import math

import cv2
import numpy as np

from jedai.perception.camera import Camera
from jedai.perception.visual_yaw import HeadingTracker, TurnSpy, VisualYaw, angle_between, rotate_heading

CAM = Camera(640, 360, 63.3, 1.66, -0.098)          # the game's calibrated camera, pitched ~22 deg down


def _scene(seed=1, w=2400, h=1200):
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur((rng.random((h, w)) * 255).astype(np.uint8), (0, 0), 2)
    for _ in range(400):                                 # corners for ORB
        x, y = int(rng.integers(0, w - 40)), int(rng.integers(0, h - 40))
        cv2.rectangle(img, (x, y), (x + int(rng.integers(8, 40)), y + int(rng.integers(8, 40))),
                      int(rng.integers(0, 255)), -1)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)


def _view(scene, yaw_deg, cam=CAM):
    """Render what a pitched camera turned by yaw (about the world vertical) sees of a scene
    painted on a big cylinder-ish backdrop: a pure-rotation homography of a reference view."""
    K = np.array([[cam.f, 0, cam.cx], [0, cam.f, cam.cy], [0, 0, 1.0]])
    p = cam.pitch_rad
    # world vertical in camera coords (x right, y down, z fwd) for a camera pitched down by p
    up = np.array([0.0, -math.cos(p), -math.sin(p)])
    R, _ = cv2.Rodrigues(up * math.radians(yaw_deg))
    ref = cv2.resize(scene[300:900, 600:1800], (cam.width * 2, cam.height * 2))
    Kref = np.array([[cam.f, 0, cam.width], [0, cam.f, cam.height], [0, 0, 1.0]])
    H = K @ R @ np.linalg.inv(Kref)
    return cv2.warpPerspective(ref, H, (cam.width, cam.height))


def test_rotate_heading_right_is_clockwise_from_north():
    h = rotate_heading((0.0, 1.0), math.radians(90))
    assert abs(h[0] - 1.0) < 1e-9 and abs(h[1]) < 1e-9          # north -> east
    assert abs(math.degrees(angle_between((0.0, 1.0), (1.0, 0.0))) - 90) < 1e-9


def test_visual_yaw_measures_a_turn_of_a_pitched_camera():
    scene = _scene()
    vy = VisualYaw(CAM)
    assert vy.step(_view(scene, 0.0)) is None                  # first frame
    for want in (4.0, 9.0, -6.0):
        vy.reset()
        vy.step(_view(scene, 0.0))
        got = vy.step(_view(scene, want))
        assert got is not None, vy.last
        # _view turns the scene's points anticlockwise (seen from above) about the world
        # vertical by `want`: the scene slides left, i.e. the camera turned right -> + yaw
        assert abs(math.degrees(got) - want) < 0.3, vy.last


def test_blank_frames_give_no_answer():
    vy = VisualYaw(CAM)
    flat = np.full((360, 640, 3), 90, np.uint8)
    vy.step(flat)
    assert vy.step(flat) is None and vy.last["why"] == "few features"


def test_tracker_dead_reckons_a_pivot_and_the_track_re_anchors_it():
    t = HeadingTracker(VisualYaw(CAM), standing_turn_deg_s=40.0)
    flat = np.full((360, 640, 3), 90, np.uint8)               # no texture: the pictures can't tell
    assert t.update(flat, None) is None                       # nothing until the track anchors it
    assert t.update(flat, (0.0, 1.0)) == (0.0, 1.0)           # walked north
    spy_log = []

    class Keys:
        def tap(self, key, duration=0.0):
            spy_log.append((key, duration))

    keys = TurnSpy(Keys(), t)
    keys.tap("RIGHT", 2.25)                                   # 90 deg at 40 deg/s
    h = t.update(flat, None)
    assert t.source == "keys" and t.dead_reckoned
    assert abs(h[0] - 1.0) < 1e-6 and abs(h[1]) < 1e-6        # now facing east
    assert spy_log == [("RIGHT", 2.25)]                       # the key still reached the game
    h = t.update(flat, (0.1, 0.995))                          # track says ~6 deg off: re-anchored
    assert t.source == "track" and not t.dead_reckoned and t.stats["snaps"] == 1


def test_tracker_holds_without_turn_keys_then_lets_go():
    t = HeadingTracker(VisualYaw(CAM), max_blind=2)
    flat = np.full((360, 640, 3), 90, np.uint8)
    t.update(flat, (1.0, 0.0))
    assert t.update(flat) == (1.0, 0.0) and t.source == "held"   # no keys: it can't have turned
    t.update(flat)
    assert t.update(flat) is None                                # blind too long: unknown


def test_turnspy_counts_held_keys_and_passes_everything_through():
    t = HeadingTracker(VisualYaw(CAM), standing_turn_deg_s=40.0)
    now = [0.0]
    calls = []

    class Keys:
        autorun_active = False

        def key_down(self, k):
            calls.append(("down", k))

        def key_up(self, k):
            calls.append(("up", k))

        def press(self, k):
            calls.append(("press", k))

    spy = TurnSpy(Keys(), t, clock=lambda: now[0])
    spy.key_down("LEFT")
    now[0] = 1.5
    spy.key_up("LEFT")
    spy.press("AUTORUN")
    assert abs(t._pending - math.radians(-60)) < 1e-9
    assert calls == [("down", "LEFT"), ("up", "LEFT"), ("press", "AUTORUN")]
    assert spy.autorun_active is False
