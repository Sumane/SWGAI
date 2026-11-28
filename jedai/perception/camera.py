"""
First-person camera geometry for vision navigation (27 Nov 2026).

Everything here is pure numpy and model-free. It answers three questions:

  1. Where in the world is the thing this pixel sees, given a depth in metres?
     (back-projection, with the bot's HUD position and heading as the pose)
  2. What is the game camera's field of view?  Solved from a 360 degree spin:
     the yaw between consecutive frames, measured from matched features, depends
     on the focal length; the one focal length that makes the spin add up to
     exactly 360 degrees is the true one. No ground truth needed.
  3. How high is the eye, and where is the horizon row?  Solved from a straight
     walk of known length (HUD): a ground point seen at row v is
     eye_height * f / (v - horizon) metres ahead, so its row change over a known
     step pins both down.

Conventions (match the rest of the repo):
  * world: x = east, z = north, metres; heading = unit (x, z) the camera looks along
  * "right" is clockwise of the heading: (hz, -hx)  (right_turn_sign -1, measured 27 Oct)
  * image: u = column (right +), v = row (down +); depth = distance along the optical axis
  * level camera (first person, mouse not pitched); a small pitch is absorbed by the
    horizon row: pitch_deg = atan((horizon_row - cy) / f) ... looking down puts the horizon
    above the image centre.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np


@dataclass
class Camera:
    width: int                 # pixels of the image the depth map belongs to
    height: int
    hfov_deg: float = 60.0     # horizontal field of view (calibrate: scripts/vision_calibrate.py spin)
    eye_height_m: float = 1.7  # eye above the ground (calibrate: ... walk)
    horizon_frac: float = 0.5  # horizon row / height; 0.5 = level camera

    # -- intrinsics -----------------------------------------------------------
    @property
    def f(self) -> float:
        return (self.width / 2) / math.tan(math.radians(self.hfov_deg) / 2)

    @property
    def cx(self) -> float:
        return self.width / 2

    @property
    def cy(self) -> float:
        return self.height / 2

    @property
    def horizon_row(self) -> float:
        return self.horizon_frac * self.height

    @property
    def pitch_rad(self) -> float:
        """+ = looking down (horizon above the image centre)."""
        return math.atan((self.cy - self.horizon_row) / self.f)

    def resized(self, width: int, height: int) -> "Camera":
        """Same camera, another image size (FOV and fractions are size-free)."""
        return Camera(width, height, self.hfov_deg, self.eye_height_m, self.horizon_frac)

    # -- geometry ---------------------------------------------------------------
    def ground_depth(self, v) -> np.ndarray:
        """Optical-axis depth of flat ground seen at row v (inf at/above the horizon)."""
        v = np.asarray(v, dtype=np.float64)
        p = self.pitch_rad
        alpha = np.arctan((v - self.cy) / self.f)          # below the optical axis
        ang = alpha + p                                    # below horizontal
        with np.errstate(divide="ignore", invalid="ignore"):
            rng = np.where(ang > 1e-6, self.eye_height_m / np.sin(ang), np.inf)
        return rng * np.cos(alpha)

    def backproject(self, depth: np.ndarray, step: int = 4, mask: np.ndarray | None = None,
                    max_range: float = 40.0, min_range: float = 0.3):
        """
        depth (H x W, metres along the optical axis) -> level-frame points, every `step` px.
        Returns (right, up, forward, rows, cols): up = height above the ground plane at the eye's
        feet. Pixels with mask False (HUD, chat...) or depth outside the range are dropped.
        """
        h, w = depth.shape
        if (w, h) != (self.width, self.height):
            return self.resized(w, h).backproject(depth, step, mask, max_range, min_range)
        vs, us = np.mgrid[0:h:step, 0:w:step]
        z = depth[vs, us].astype(np.float64)
        ok = np.isfinite(z) & (z > min_range)
        if mask is not None:
            ok &= mask[vs, us].astype(bool)
        vs, us, z = vs[ok], us[ok], z[ok]
        x_cam = (us - self.cx) / self.f * z
        y_cam = (vs - self.cy) / self.f * z               # down
        p = self.pitch_rad
        fwd = z * math.cos(p) - y_cam * math.sin(p)
        down = z * math.sin(p) + y_cam * math.cos(p)
        up = self.eye_height_m - down
        ok = (fwd > min_range) & (fwd < max_range)
        return x_cam[ok], up[ok], fwd[ok], vs[ok], us[ok]

    # -- persistence --------------------------------------------------------------
    def save(self, path: Path, **extra):
        d = asdict(self)
        d.update(extra)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(d, indent=2))

    @classmethod
    def load(cls, path: Path, width: int | None = None, height: int | None = None) -> "Camera":
        d = json.loads(Path(path).read_text())
        cam = cls(int(d["width"]), int(d["height"]), float(d["hfov_deg"]),
                  float(d["eye_height_m"]), float(d.get("horizon_frac", 0.5)))
        return cam.resized(width, height) if width and height else cam


def to_world(right, up, fwd, pos_xz, heading_xz):
    """Level-frame points -> world (x, z, up). heading: unit (x, z) the camera looks along."""
    hx, hz = heading_xz
    n = math.hypot(hx, hz) or 1.0
    hx, hz = hx / n, hz / n
    rx, rz = hz, -hx                                       # clockwise 90 deg = right
    wx = pos_xz[0] + hx * fwd + rx * right
    wz = pos_xz[1] + hz * fwd + rz * right
    return wx, wz, up


def heading_from_bearing(deg_cw_from_north: float):
    """Compass bearing -> unit (x, z)."""
    r = math.radians(deg_cw_from_north)
    return math.sin(r), math.cos(r)


def bearing_from_heading(hx: float, hz: float) -> float:
    return math.degrees(math.atan2(hx, hz)) % 360.0


# =============================================================================
# Calibration: field of view from a spin
# =============================================================================

def yaw_from_matches(u1, u2, f: float, cx: float) -> float:
    """
    Yaw (radians, + = turned right) between two frames of a camera turning on the spot,
    from matched pixel columns. For a level camera a pixel's azimuth is atan2(u - cx, f)
    whatever its row, so the turn is the median azimuth change of the matches.
    Turning right moves the scene left: u2 < u1.
    """
    u1 = np.asarray(u1, np.float64)
    u2 = np.asarray(u2, np.float64)
    if u1.size == 0:
        return float("nan")
    return float(np.median(np.arctan2(u1 - cx, f) - np.arctan2(u2 - cx, f)))


def solve_hfov_from_spin(pairs, width: int, total_deg: float = 360.0,
                         lo_deg: float = 20.0, hi_deg: float = 150.0) -> float:
    """
    pairs: [(u_prev, u_next), ...] matched columns for consecutive frames of a spin that turns
    exactly `total_deg` in all (close the loop by matching the last frame back to the first).
    A pair may be None (no matches, e.g. facing a blank wall): it counts as a typical step, which
    holds because every step is the same key-hold. Keep those few: each one adds its spread.
    The summed yaw shrinks as the FOV grows, so bisect on the FOV. Returns hfov in degrees.
    """
    cx = width / 2
    target = math.radians(total_deg)

    def total(hfov):
        f = cx / math.tan(math.radians(hfov) / 2)
        yaws = [None if p is None else yaw_from_matches(p[0], p[1], f, cx) for p in pairs]
        known = [y for y in yaws if y is not None]
        fill = float(np.median(known)) if known else 0.0      # a step with no matches (blank wall):
        return sum(fill if y is None else y for y in yaws)     # same key-hold, so the typical step

    a, b = lo_deg, hi_deg
    ta, tb = total(a), total(b)
    if not (min(ta, tb) <= target <= max(ta, tb)):
        raise ValueError(f"spin doesn't fit {total_deg} deg for any FOV in {lo_deg}-{hi_deg} "
                         f"(sums {math.degrees(ta):.0f}..{math.degrees(tb):.0f} deg): "
                         "missed the loop closure or matches are bad")
    for _ in range(60):
        m = (a + b) / 2
        tm = total(m)
        if (tm - target) * (ta - target) > 0:
            a, ta = m, tm
        else:
            b = m
    return (a + b) / 2


# =============================================================================
# Calibration: eye height and horizon from a straight walk
# =============================================================================

def solve_eye_height(matches, f: float, height: int, rows=None):
    """
    matches: [(v_before, v_after, step_m), ...] for ground points tracked while walking
    straight ahead step_m metres (HUD). Ground at row v is H*f/(v - vh) ahead, so
        step = H*f*(1/(v1 - vh) - 1/(v2 - vh)).
    Grid-search the horizon row vh; for each, H is a closed-form least-squares fit.
    Returns (eye_height_m, horizon_row, median_rel_residual).
    """
    m = np.asarray(matches, np.float64)
    if m.ndim != 2 or len(m) < 8:
        raise ValueError("need at least 8 tracked ground points")
    v1, v2, d = m[:, 0], m[:, 1], m[:, 2]
    cy = height / 2
    rows = rows if rows is not None else np.arange(int(0.25 * height), int(0.75 * height), 0.5)
    best = None
    for vh in rows:
        ok = (v1 - vh > 2) & (v2 - vh > 2)
        if ok.sum() < 8:
            continue
        p = math.atan((cy - vh) / f)                           # pitch implied by this horizon
        a1 = np.arctan((v1[ok] - cy) / f) + p                  # ray angle below horizontal
        a2 = np.arctan((v2[ok] - cy) / f) + p
        g = 1.0 / np.tan(a1) - 1.0 / np.tan(a2)               # ground distance per metre of eye height
        good = g > 1e-6
        if good.sum() < 8:
            continue
        g, dd = g[good], d[ok][good]
        hh = np.median(dd / g)                                 # robust H for this horizon
        res = np.median(np.abs(hh * g - dd) / np.maximum(dd, 1e-6))
        if best is None or res < best[2]:
            best = (float(hh), float(vh), float(res))
    if best is None:
        raise ValueError("no horizon row fits the matches")
    return best


def solve_eye_height_chain(pair_rows, run_lengths_m, f: float, height: int, rows=None):
    """
    Like solve_eye_height, but robust to coarse HUD positions (whole metres: a 2.5 m step reads
    2 or 3, a 20% error per step). Uses two facts:
      * all matches of one frame pair share the same (unknown) step, so the horizon row is the
        one that makes each pair's per-match ratios agree;
      * the steps of an unbroken run of pairs add up to the HUD distance between the run's ends,
        where rounding is only a metre in tens.
    pair_rows: list of runs; each run is a list of (v_before, v_after) arrays, one per consecutive
    pair. run_lengths_m: HUD distance from the first to the last frame of each run.
    Returns (eye_height_m, horizon_row, median within-pair spread).
    """
    cy = height / 2
    # the horizon can be well above the frame: the game's first-person camera is often pitched
    # down (27 Nov: ~37 deg, horizon ~0.1 frame-heights above the top edge)
    rows = rows if rows is not None else np.arange(-1.0 * height, 0.75 * height, 0.5)
    best = None
    for vh in rows:
        p = math.atan((cy - vh) / f)
        spreads, sums, ok_all = [], [], True
        for run in pair_rows:
            tot = 0.0
            for v1, v2 in run:
                v1, v2 = np.asarray(v1, np.float64), np.asarray(v2, np.float64)
                ok = (v1 - vh > 2) & (v2 - vh > 2)
                if ok.sum() < 5:
                    ok_all = False
                    break
                a1 = np.arctan((v1[ok] - cy) / f) + p
                a2 = np.arctan((v2[ok] - cy) / f) + p
                g = 1.0 / np.tan(a1) - 1.0 / np.tan(a2)
                g = g[g > 1e-6]
                if g.size < 5:
                    ok_all = False
                    break
                gm = float(np.median(g))
                spreads.append(float(np.median(np.abs(g / gm - 1.0))))
                tot += gm
            if not ok_all:
                break
            sums.append(tot)
        if not ok_all or not spreads:
            continue
        sp = float(np.median(spreads))
        if best is None or sp < best[2]:
            best = (float(np.sum(run_lengths_m) / np.sum(sums)), float(vh), sp)
    if best is None:
        raise ValueError("no horizon row fits the matches")
    return best


# =============================================================================
# Screen masks: what the depth must ignore
# =============================================================================

def hud_mask(height: int, width: int, boxes=None) -> np.ndarray:
    """True = use this pixel. boxes: [[x0, y0, x1, y1] fractions] to blank out (HUD left on)."""
    m = np.ones((height, width), bool)
    for x0, y0, x1, y1 in boxes or []:
        m[int(y0 * height):int(y1 * height), int(x0 * width):int(x1 * width)] = False
    return m


def apply_first_person_pitch(keys, vision_cfg, sleep=None):
    """After zooming into first person: set the camera pitch the calibration was done with
    (vision.pitch: reset / up_s / down_s; keys CAM_RESET / CAM_UP / CAM_DOWN). 28 Nov: the
    default first-person view looks 22.5 deg down, mostly floor. Returns what it did."""
    import time as _t
    sleep = sleep or _t.sleep
    p = dict((vision_cfg or {}).get("pitch", {}) or {})
    done = []
    if p.get("reset"):
        keys.tap("CAM_RESET", 0.1)
        sleep(0.4)
        done.append("reset")
    floor = float(p.get("floor_s", 0) or 0)
    if floor > 0:
        # 28 Nov: Numpad 5 doesn't reset the first-person pitch and the pitch persists between
        # zooms, so "up 0.45 s" after every zoom stacked up until the camera looked at the
        # ceiling. Hold DOWN long enough to hit the camera's lower limit: a fixed start, every time.
        keys.tap("CAM_DOWN", floor)
        sleep(0.3)
        done.append(f"CAM_DOWN {floor:g}s (to the limit)")
    for key, secs in (("CAM_UP", float(p.get("up_s", 0) or 0)), ("CAM_DOWN", float(p.get("down_s", 0) or 0))):
        if secs > 0:
            keys.tap(key, secs)
            sleep(0.3)
            done.append(f"{key} {secs:g}s")
    return done
