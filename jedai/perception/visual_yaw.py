"""
Visual heading: how far the camera turned between two frames, from the pictures alone (28 Nov).

Why: the vision map needs the camera's world heading for every depth frame. Until now that came
only from the walked track (5 m in a straight line), so vision was off after every turn, bump
and unstick: live runs on 28 Nov used 14-23% of the frames they could have, and walked blind
into the next wall. A heading that carries through turns keeps vision on.

How: ORB features matched between consecutive frames. For a camera that only turns about the
vertical axis, every pixel's azimuth (its bearing in the level frame, which needs the camera's
pitch) changes by exactly the turn, whatever its row. So the turn is the median azimuth change
of the matches. Walking forward also spreads the azimuths outwards (parallax, about
sin(bearing) x step / distance), so the turn is the intercept of a robust fit of azimuth change
against sin(bearing); near-floor points (the bottom of the frame, most parallax) are left out.
Pure geometry and OpenCV: nothing trained, works the same on a real robot camera.

    vy = VisualYaw(camera, mask_boxes=hud_boxes)
    yaw = vy.step(frame_bgr)        # radians turned since the previous frame (+ = right), or None

Validated on the 28 Nov captures: spin (0.3 s key steps) and the brown-wall walk (no turning).
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .camera import Camera, hud_mask


class VisualYaw:
    def __init__(self, camera: Camera, width: int = 640, mask_boxes=None, n_features: int = 1500,
                 min_matches: int = 25, near_rows_frac: float = 0.80, max_spread_deg: float = 3.0,
                 yaw_scale: float = 1.0):
        self.base = camera
        self.width = int(width)
        self.boxes = mask_boxes or []
        self.orb = cv2.ORB_create(n_features, fastThreshold=10)
        self.bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        self.ratio = 0.8              # Lowe's ratio test: dark tiled floors gave crossCheck pairs
                                      # that were mostly wrong (live run 120409)
        self.min_matches = int(min_matches)
        self.near_rows_frac = float(near_rows_frac)   # rows below this fraction: near floor, skipped
        self.max_spread = math.radians(max_spread_deg)
        # Measured turn x yaw_scale = true turn. From a spin's loop closure: the camera.json FOV
        # was solved for a level camera, so with the real 22.5 deg pitch turns read 8.8% large
        # (28 Nov spin: 382 deg summed over 29 steps that really turned 351). See settings.
        self.yaw_scale = float(yaw_scale)
        self._cam = None
        self._mask = None
        self._prev = None                             # (keypoints, descriptors) of the last frame
        self.last = {}                                 # diagnostics of the last step

    # -- helpers ----------------------------------------------------------------
    def _prep(self, frame_bgr):
        h0, w0 = frame_bgr.shape[:2]
        w = self.width
        h = int(round(h0 * w / w0))
        gray = cv2.cvtColor(cv2.resize(frame_bgr, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if self._cam is None or (self._cam.width, self._cam.height) != (w, h):
            self._cam = self.base.resized(w, h)
            m = hud_mask(h, w, self.boxes).astype(np.uint8) * 255
            m[int(self.near_rows_frac * h):, :] = 0
            self._mask = m
        kp, des = self.orb.detectAndCompute(gray, self._mask)
        return kp, des

    def azimuth(self, u, v):
        """Bearing of pixels in the level frame (radians, + = right of the camera's facing)."""
        c = self._cam
        x = (np.asarray(u, np.float64) - c.cx) / c.f
        y = (np.asarray(v, np.float64) - c.cy) / c.f
        p = c.pitch_rad
        return np.arctan2(x, math.cos(p) - y * math.sin(p))

    def yaw_between(self, a, b):
        """Turn from frame-features a to b, or None (too few / inconsistent matches)."""
        (kp1, d1), (kp2, d2) = a, b
        if d1 is None or d2 is None or len(kp1) < self.min_matches or len(kp2) < self.min_matches:
            self.last = {"ok": False, "why": "few features"}
            return None
        m = [p[0] for p in self.bf.knnMatch(d1, d2, k=2)
             if len(p) == 2 and p[0].distance < self.ratio * p[1].distance]
        if len(m) < self.min_matches:
            self.last = {"ok": False, "why": "few matches", "matches": len(m)}
            return None
        p1 = np.float32([kp1[x.queryIdx].pt for x in m])
        p2 = np.float32([kp2[x.trainIdx].pt for x in m])
        # geometric check: a fundamental matrix (any motion) throws out wrong matches
        F, inl = cv2.findFundamentalMat(p1, p2, cv2.FM_RANSAC, 1.5, 0.99)
        if inl is not None:
            keep = inl.ravel().astype(bool)
            if keep.sum() >= self.min_matches:
                p1, p2 = p1[keep], p2[keep]
        a1 = self.azimuth(p1[:, 0], p1[:, 1])
        a2 = self.azimuth(p2[:, 0], p2[:, 1])
        d = (a1 - a2 + math.pi) % (2 * math.pi) - math.pi
        # d = turn + parallax. Walking forward moves a point at bearing a outwards by about
        # (step / distance) * sin(a): fit d = yaw + k*sin(a) robustly; the intercept is the turn.
        # (A plain median drifted 19 deg left over the 15 m brown-wall walk; this: under 1 deg.)
        sa = np.sin((a1 + a2) / 2)
        keep = np.ones(len(d), bool)
        c = np.array([float(np.median(d)), 0.0])
        for _ in range(3):
            if keep.sum() < self.min_matches:
                break
            A = np.c_[np.ones(int(keep.sum())), sa[keep]]
            c, *_ = np.linalg.lstsq(A, d[keep], rcond=None)
            r = d - (c[0] + c[1] * sa)
            mad = float(np.median(np.abs(r[keep]))) + 1e-9
            keep = np.abs(r) < 3 * 1.4826 * mad
        r = d - (c[0] + c[1] * sa)
        q1, q3 = np.percentile(r[keep] if keep.sum() else r, [25, 75])
        spread = float(q3 - q1)
        yaw = float(c[0]) * self.yaw_scale
        self.last = {"ok": spread <= self.max_spread, "matches": int(len(d)), "inliers": int(keep.sum()),
                     "yaw_deg": round(math.degrees(yaw), 2), "iqr_deg": round(math.degrees(spread), 2)}
        if spread > self.max_spread or keep.sum() < self.min_matches:
            self.last["why"] = "inconsistent"
            return None
        return yaw

    # -- streaming ----------------------------------------------------------------
    def step(self, frame_bgr):
        """Turn since the previous frame given here (radians, + = right), or None if it can't
        tell (first frame, too little overlap, blank wall). Always keeps this frame as the new
        reference."""
        cur = self._prep(frame_bgr)
        prev, self._prev = self._prev, cur
        if prev is None:
            self.last = {"ok": False, "why": "first frame"}
            return None
        return self.yaw_between(prev, cur)

    def reset(self):
        self._prev = None


def rotate_heading(heading, yaw_rad):
    """Turn a unit (x, z) heading by yaw (+ = right, i.e. clockwise seen from above with north
    up; the same 'right' as camera.to_world)."""
    hx, hz = heading
    rx, rz = hz, -hx                                        # right of the heading (to_world)
    c, s = math.cos(yaw_rad), math.sin(yaw_rad)
    x, z = hx * c + rx * s, hz * c + rz * s
    n = math.hypot(x, z) or 1.0
    return (x / n, z / n)


def angle_between(a, b):
    """Signed angle from heading a to heading b (radians, + = b is to the right of a)."""
    ax, az = a
    bx, bz = b
    rx, rz = az, -ax
    return math.atan2(bx * rx + bz * rz, bx * ax + bz * az)


class HeadingTracker:
    """
    The camera's world heading, carried through turns (28 Nov).

    - Each frame: the visual turn since the last frame (VisualYaw) rotates the heading.
    - Turn keys held between frames (pivots, unsticks) are logged by TurnSpy. If the pictures
      can't tell (a 150 deg pivot leaves no overlap, a blank wall), the keys' turn is used,
      dead-reckoned at the standing turn rate (calibrated: 40.85 deg/s).
    - The walked straight track (runner._vision_heading, 5 m straight) is the absolute anchor: it
      starts the heading, re-snaps it after dead-reckoning, and nudges slow drift out.
    - No turn keys and no visual answer: the character can't have turned (first person, no
      mouse), so the heading is kept, for up to `max_blind` frames.
    """

    def __init__(self, yaw: VisualYaw, standing_turn_deg_s: float = 40.85, max_blind: int = 6,
                 snap_deg: float = 20.0, nudge: float = 0.2, disagree_deg: float = 25.0):
        self.yaw = yaw
        self.rate = math.radians(float(standing_turn_deg_s))
        self.max_blind = int(max_blind)
        self.snap = math.radians(snap_deg)
        self.nudge = float(nudge)
        self.disagree = math.radians(disagree_deg)
        self.heading = None
        self.source = None            # "track" | "visual" | "keys" | "held"
        self.dead_reckoned = False    # since the last track anchor, some turn came from keys only
        self._pending = 0.0           # radians of key turning since the last frame (+ = right)
        self._blind = 0
        self.stats = {"frames": 0, "visual": 0, "keys": 0, "held": 0, "lost": 0, "snaps": 0}

    def note_turn(self, side: int, secs: float):
        """side +1 = RIGHT key, -1 = LEFT; held for secs."""
        if secs and secs > 0:
            self._pending += side * secs * self.rate

    def update(self, frame_bgr, track_heading=None):
        """Feed every frame (any state). Returns the heading (unit x, z) or None."""
        self.stats["frames"] += 1
        pending, self._pending = self._pending, 0.0
        y = self.yaw.step(frame_bgr) if frame_bgr is not None else None
        if self.heading is None:
            if track_heading is not None:
                self.heading, self.source, self.dead_reckoned, self._blind = track_heading, "track", False, 0
            return self.heading
        if y is not None and abs(pending) > math.radians(40) and abs(y - pending) > self.disagree:
            y = None                                      # big pivot, little overlap: trust the keys
        if y is not None:
            self.heading, self.source, self._blind = rotate_heading(self.heading, y), "visual", 0
            self.stats["visual"] += 1
        elif abs(pending) > 1e-6:
            self.heading, self.source, self._blind = rotate_heading(self.heading, pending), "keys", 0
            self.dead_reckoned = True
            self.stats["keys"] += 1
        else:
            self._blind += 1
            self.source = "held"
            self.stats["held"] += 1
            if self._blind > self.max_blind:
                self.heading, self.source = None, None
                self.stats["lost"] += 1
                return None
        if track_heading is not None:
            err = angle_between(self.heading, track_heading)
            if self.dead_reckoned or abs(err) > self.snap:
                self.heading, self.source, self.dead_reckoned = track_heading, "track", False
                self.stats["snaps"] += 1
            else:
                self.heading = rotate_heading(self.heading, self.nudge * err)
        return self.heading


class TurnSpy:
    """Wraps the key client: passes everything through, and tells the HeadingTracker how long
    the turn keys were held (taps and key_down/key_up holds)."""

    TURN = {"RIGHT": 1, "LEFT": -1}

    def __init__(self, keys, tracker: HeadingTracker, clock=None):
        import time as _t
        object.__setattr__(self, "_keys", keys)
        object.__setattr__(self, "_tracker", tracker)
        object.__setattr__(self, "_clock", clock or _t.time)
        object.__setattr__(self, "_down", {})

    def __getattr__(self, name):
        return getattr(self._keys, name)

    def __setattr__(self, name, value):
        setattr(self._keys, name, value)

    def tap(self, key, duration=0.0, *a, **k):
        side = self.TURN.get(key)
        if side:
            self._tracker.note_turn(side, float(duration or 0.0))
        return self._keys.tap(key, duration, *a, **k)

    def key_down(self, key, *a, **k):
        if key in self.TURN and key not in self._down:
            self._down[key] = self._clock()
        return self._keys.key_down(key, *a, **k)

    def key_up(self, key, *a, **k):
        t0 = self._down.pop(key, None)
        if t0 is not None:
            self._tracker.note_turn(self.TURN[key], self._clock() - t0)
        return self._keys.key_up(key, *a, **k)

    def release_all(self, *a, **k):
        now = self._clock()
        for key, t0 in list(self._down.items()):
            self._tracker.note_turn(self.TURN[key], now - t0)
        self._down.clear()
        return self._keys.release_all(*a, **k)
