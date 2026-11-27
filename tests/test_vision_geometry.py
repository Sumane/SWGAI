"""
Vision navigation geometry (27 Nov): camera calibration solvers, back-projection and the
occupancy grid, on a synthetic first-person scene (a room with a 2.5 m doorway), no models.
"""

import math

import numpy as np
import pytest

from jedai.navigation.occupancy import FREE, OCC, UNKNOWN, OccupancyGrid, VisionLayer
from jedai.perception.camera import (Camera, bearing_from_heading, heading_from_bearing,
                                     solve_eye_height, solve_hfov_from_spin, to_world,
                                     yaw_from_matches)


# ---------------------------------------------------------------------------- synthetic scene
def render_depth(cam: Camera, pos, heading, walls, wall_h=3.0):
    """
    Ray-cast a depth image (metres along the optical axis): flat floor at height 0 plus
    vertical wall segments [(x0, z0, x1, z1)], camera cam.eye_height_m above pos.
    """
    h, w = cam.height, cam.width
    vs, us = np.mgrid[0:h, 0:w].astype(np.float64)
    n = math.hypot(*heading)
    hx, hz = heading[0] / n, heading[1] / n
    rx, rz = hz, -hx
    p = cam.pitch_rad
    # camera-frame ray (x right, y down, z fwd), pitched down by p, into world (x, up, z)
    xc, yc, zc = (us - cam.cx) / cam.f, (vs - cam.cy) / cam.f, np.ones_like(us)
    fwd = zc * math.cos(p) - yc * math.sin(p)
    down = zc * math.sin(p) + yc * math.cos(p)
    dx = hx * fwd + rx * xc
    dz = hz * fwd + rz * xc
    dy = -down
    t_best = np.full((h, w), np.inf)
    # floor
    with np.errstate(divide="ignore", invalid="ignore"):
        tf = np.where(dy < -1e-9, cam.eye_height_m / -dy, np.inf)
    t_best = np.minimum(t_best, tf)
    ox, oz = pos
    for x0, z0, x1, z1 in walls:
        ex, ez = x1 - x0, z1 - z0
        den = dx * ez - dz * ex
        with np.errstate(divide="ignore", invalid="ignore"):
            t = ((x0 - ox) * ez - (z0 - oz) * ex) / den
            s = ((x0 - ox) * dz - (z0 - oz) * dx) / den
            y = cam.eye_height_m + dy * t
        hit = (np.abs(den) > 1e-12) & (t > 0) & (s >= 0) & (s <= 1) & (y >= 0) & (y <= wall_h)
        t_best = np.where(hit & (t < t_best), t, t_best)
    return t_best * zc                                            # z_cam == t for unit zc


ROOM = [
    (-10, 10, -1.25, 10), (1.25, 10, 10, 10),      # wall ahead with a 2.5 m doorway at x=0
    (-10, -5, -10, 10), (10, -5, 10, 10),          # side walls
    (-10, 30, 10, 30),                             # far wall beyond the door
]


def build_grid(cam, poses):
    g = OccupancyGrid()
    for pos, head in poses:
        d = render_depth(cam, pos, head, ROOM)
        r, up, fw, _, _ = cam.backproject(d, step=2, max_range=25)
        wx, wz, up = to_world(r, up, fw, pos, head)
        g.integrate(wx, wz, up, pos)
    return g


# ---------------------------------------------------------------------------- tests
def test_ground_depth_matches_backprojection():
    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.6, horizon_frac=0.45)
    v = np.array([120.0, 150.0, 179.0])
    z = cam.ground_depth(v)
    depth = np.full((180, 320), np.nan)
    depth[v.astype(int), 160] = z
    _, up, _, _, _ = cam.backproject(depth, step=1)
    assert np.allclose(up, 0.0, atol=1e-6)


def test_heading_bearing_round_trip():
    for b in (0, 45, 90, 200, 359):
        assert bearing_from_heading(*heading_from_bearing(b)) == pytest.approx(b % 360, abs=1e-9)


def test_wall_ahead_lands_at_the_right_place():
    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.7)
    d = render_depth(cam, (0, 0), (0, 1), ROOM)
    r, up, fw, _, _ = cam.backproject(d, step=2)
    wx, wz, up = to_world(r, up, fw, (0, 0), (0, 1))
    wall = (up > 0.5) & (np.abs(wx) > 3) & (np.abs(wx) < 9)
    assert wall.sum() > 50
    assert np.median(wz[wall]) == pytest.approx(10.0, abs=0.05)


def test_world_transform_turns_right_clockwise():
    # facing east (1, 0): something to the right is to the south
    wx, wz, _ = to_world(np.array([2.0]), np.array([0.0]), np.array([0.0]), (0, 0), (1, 0))
    assert (wx[0], wz[0]) == pytest.approx((0.0, -2.0))


def test_doorway_stays_open_walls_close():
    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.7)
    poses = [((0, 0), (0, 1)), ((0, 3), (0, 1)), ((-2, 2), (0.2, 1)), ((2, 2), (-0.2, 1))]
    g = build_grid(cam, poses)
    assert g.state_at(0.1, 10.0) == FREE           # in the doorway
    assert g.state_at(0.1, 15.0) == FREE           # seen through it
    assert g.state_at(-5.2, 10.0) == OCC           # wall either side
    assert g.state_at(5.2, 10.0) == OCC
    assert g.state_at(0.1, 5.0) == FREE            # room floor
    assert g.state_at(-6.0, 20.0) == UNKNOWN       # behind the wall: never seen


def test_d_star_layer_keeps_the_doorway_passable():
    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.7)
    g = build_grid(cam, [((0, -2), (0, 1)), ((0, 0), (0, 1)), ((0, 4), (0, 1))])
    layer = VisionLayer(g, d_res=2.0)
    changed = layer.refresh(-10, -4, 10, 16)
    assert changed
    # D* cells: x index -1 is [-2, 0), 0 is [0, 2); z index 5 is [10, 12) (the wall line)
    assert layer.multiplier((-1, 5)) < 1 or layer.multiplier((0, 5)) < 1, "door closed at 2 m"
    assert layer.multiplier((-3, 4)) > 1 or layer.multiplier((-3, 5)) > 1     # wall at x -6..-4
    assert layer.multiplier((0, 2)) < 1                                       # open floor
    assert layer.refresh(-10, -4, 10, 16) == set()                            # nothing new


def test_one_bad_frame_does_not_wall_off_a_seen_corridor():
    g = OccupancyGrid()
    # ten frames of open floor ahead
    xs = np.linspace(-1, 1, 21)
    for _ in range(10):
        zz, xx = np.meshgrid(np.linspace(1, 10, 40), xs)
        g.integrate(xx.ravel(), zz.ravel(), np.zeros(xx.size), (0, 0))
    assert g.state_at(0.1, 5.1) == FREE
    # one frame with a phantom wall at z=5
    g.integrate(xs, np.full(xs.size, 5.1), np.full(xs.size, 1.0), (0, 0))
    assert g.state_at(0.1, 5.1) != OCC


def _spin_matches(hfov, width=640, height=360, steps=24, seed=0):
    rng = np.random.default_rng(seed)
    cam = Camera(width, height, hfov)
    az = rng.uniform(-math.pi, math.pi, 3000)                  # landmarks around the camera
    el = rng.uniform(-0.3, 0.3, 3000)
    d = rng.uniform(5, 40, 3000)
    X, Y, Z = d * np.sin(az), d * np.tan(el), d * np.cos(az)   # level, Y up

    def project(yaw):
        c, s = math.cos(yaw), math.sin(yaw)
        xc = c * X - s * Z
        zc = s * X + c * Z
        ok = zc > 0.5
        u = cam.cx + cam.f * xc / zc
        v = cam.cy - cam.f * Y / zc
        ok &= (u >= 0) & (u < width) & (v >= 0) & (v < height)
        return u, ok

    yaws = [i * 2 * math.pi / steps for i in range(steps)] + [2 * math.pi]
    pairs = []
    for a, b in zip(yaws[:-1], yaws[1:]):
        ua, oa = project(a)
        ub, ob = project(b)
        both = oa & ob
        pairs.append((ua[both] + rng.normal(0, 0.5, both.sum()), ub[both] + rng.normal(0, 0.5, both.sum())))
    return pairs


def test_fov_from_a_spin():
    for true in (55.0, 70.0, 90.0):
        est = solve_hfov_from_spin(_spin_matches(true), 640)
        assert est == pytest.approx(true, abs=0.5)


def test_yaw_sign_turning_right_is_positive():
    pairs = _spin_matches(70.0)
    cx, f = 320, 320 / math.tan(math.radians(35))
    assert yaw_from_matches(*pairs[0], f, cx) == pytest.approx(math.radians(15), abs=math.radians(0.3))


def test_eye_height_and_horizon_from_a_walk():
    cam = Camera(640, 360, 70.0, eye_height_m=1.55, horizon_frac=0.46)
    rng = np.random.default_rng(1)
    matches = []
    for _ in range(200):
        gz = rng.uniform(4, 20)                                # ground point ahead (horizontal)
        step = rng.uniform(1.5, 3.0)

        def row(dist):
            ang = math.atan2(cam.eye_height_m, dist)          # below horizontal
            return cam.cy + cam.f * math.tan(ang - cam.pitch_rad)

        matches.append((row(gz) + rng.normal(0, 0.3), row(gz - step) + rng.normal(0, 0.3), step))
    hh, vh, res = solve_eye_height(matches, cam.f, cam.height)
    assert hh == pytest.approx(1.55, abs=0.05)
    assert vh == pytest.approx(0.46 * 360, abs=2.0)
    assert res < 0.05


def test_eye_height_chain_survives_whole_metre_hud():
    from jedai.perception.camera import solve_eye_height_chain

    cam = Camera(640, 360, 70.0, eye_height_m=1.62, horizon_frac=0.47)
    rng = np.random.default_rng(2)

    def row(dist):
        return cam.cy + cam.f * math.tan(math.atan2(cam.eye_height_m, dist) - cam.pitch_rad)

    run, true_total = [], 0.0
    for _ in range(10):
        step = rng.uniform(2.2, 3.2)                 # HUD would read 2 or 3: up to 30% off
        true_total += step
        g = rng.uniform(4, 20, 60)
        run.append((np.array([row(x) for x in g]) + rng.normal(0, 0.3, 60),
                    np.array([row(x - step) for x in g]) + rng.normal(0, 0.3, 60)))
    hud_total = float(round(100 + true_total) - 100)  # whole metres at both ends only
    hh, vh, sp = solve_eye_height_chain([run], [hud_total], cam.f, cam.height)
    assert hh == pytest.approx(1.62, rel=0.04)
    assert vh == pytest.approx(0.47 * 360, abs=2.0)


def test_relative_depth_fitted_to_the_floor_becomes_metric():
    from jedai.perception.metric_depth import fit_relative_to_ground

    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.7, horizon_frac=0.48)
    d = render_depth(cam, (0, 0), (0, 1), ROOM)
    rel = 2.5 / np.where(np.isfinite(d), d, 1e6) + 0.07       # affine inverse depth, unknown a, b
    depth, ab = fit_relative_to_ground(rel, cam)
    assert ab[0] == pytest.approx(2.5, rel=0.05)
    sel = np.isfinite(d) & (d < 15)                            # walls and floor within 15 m
    assert np.median(np.abs(depth[sel] / d[sel] - 1)) < 0.03
    assert np.quantile(np.abs(depth[sel] / d[sel] - 1), 0.95) < 0.10


class _RenderDepth:
    """Stands in for a depth model: 'frame' is the pose, depth is rendered from ROOM."""

    def __init__(self, cam):
        self.cam = cam

    def infer(self, frame, camera):
        pos, head = frame
        return render_depth(self.cam, pos, head, ROOM)


def test_vision_map_steers_d_star_through_the_doorway(tmp_path):
    from jedai.navigation.dstar_lite import DStarLite
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.vision_map import VisionMapper

    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.7)
    vm = VisionMapper(_RenderDepth(cam), cam, d_res=2.0, cfg={"interval_s": 0})
    for t, (pos, head) in enumerate([((0, 0), (0, 1)), ((0, 2), (0, 1)), ((-1, 3), (0.3, 1)), ((1, 3), (-0.3, 1))]):
        vm.tick((pos, head), pos, head, now=float(t))
    assert vm.frames == 4 and len(vm.layer) > 20

    db = NavDatabase(str(tmp_path / "nav.db"), resolution=2)

    def plan(hints):
        p = DStarLite(db, "test", resolution=2, bound_margin_m=30)
        p.hints = hints
        p.set_goal(7, 19)
        p.set_start(0, 1)
        p.initialise()
        return p.get_planned_path(80)

    def crossing(path):                       # x where the path crosses the wall line z = 10
        return [x for x, z in path if 9 <= z <= 11]

    blind = crossing(plan(None))
    seen = crossing(plan(vm.layer))
    assert seen and all(abs(x) <= 2.0 for x in seen), f"vision path crosses the wall at {seen}"
    assert any(abs(x) > 2.0 for x in blind), "test is too easy: the blind path already used the door"


def test_fov_from_a_spin_with_blank_wall_steps():
    pairs = _spin_matches(70.0)
    for i in (5, 6, 7, 8, 9):                       # five steps facing a blank wall: no matches
        pairs[i] = None
    assert solve_hfov_from_spin(pairs, 640) == pytest.approx(70.0, abs=0.7)


def test_floor_fit_is_held_when_a_wall_hides_the_floor():
    from jedai.perception.metric_depth import fit_relative_to_ground

    cam = Camera(320, 180, hfov_deg=70, eye_height_m=1.7, horizon_frac=0.48)
    far = render_depth(cam, (0, 0), (0, 1), ROOM)
    rel = 2.5 / np.where(np.isfinite(far), far, 1e6) + 0.07
    _, ab = fit_relative_to_ground(rel, cam)
    # nose against the wall: the whole picture is wall 0.6 m away, no floor at all
    near = np.full((180, 320), 0.6)
    rel_near = 2.5 / near + 0.07
    d0, ab0 = fit_relative_to_ground(rel_near, cam)
    assert ab0 is None or np.median(d0) > 2.0          # alone, the fit is lost or nonsense
    d1, ab1 = fit_relative_to_ground(rel_near, cam, prev=ab)
    assert ab1 == ab
    assert np.median(d1) == pytest.approx(0.6, rel=0.05)


def test_floor_fit_ignores_hud_panels_over_the_floor():
    from jedai.perception.camera import hud_mask
    from jedai.perception.metric_depth import fit_relative_to_ground

    cam = Camera(320, 180, hfov_deg=63.3, eye_height_m=1.66, horizon_frac=-0.098)   # the game's pitch
    d = render_depth(cam, (0, 0), (0, 1), [(-30, 60, 30, 60)])
    rel = 2.5 / np.where(np.isfinite(d), d, 1e6) + 0.07
    box = [0.21, 0.80, 0.74, 1.0]                     # the chat window, over the floor band
    rel[int(0.80 * 180):, int(0.21 * 320):int(0.74 * 320)] = 0.9    # a flat panel: not floor
    dep, ab = fit_relative_to_ground(rel, cam, mask=hud_mask(180, 320, [box]))
    assert ab == pytest.approx((2.5, 0.07), rel=0.05)
