"""
Depth image -> "how far is it clear?" per direction, for the third-person view with the HUD on.

depth_grid.py does the full robot pipeline (depth -> 3D points -> occupancy) but needs first
person with the HUD hidden: its scale comes from a patch of ground right in front of the eye,
and in third person that patch is the player's own back. This module asks a smaller question
that survives third person:

  For each direction across the screen, where does the ground stop?

  1. Depth Anything gives *relative inverse depth* (bigger = nearer, no scale).
  2. Walking up a column of the image from the bottom, ground gets steadily further away, so
     inverse depth keeps falling with height. A wall, rock or tree is roughly one distance from
     top to bottom, so inverse depth stops falling. The first row where it stops falling (for a
     few rows running) is the foot of the obstacle.
  3. Where that foot sits on screen gives its distance by plain geometry, with no depth scale:
     ground seen `v - horizon` pixels below the horizon is cam_height * f / (v - horizon) away.
     cam_height and the horizon row are settings (calibrate with scripts/depth_check.py
     --columns); errors there just stretch the distances, and these are only hints.
  4. No foot before the horizon: clear as far as we trust it (max_range_m).

Masked out: the player (centre), and anything outside rows/cols (chat, minimap, waypoint panel).
Pure numpy; the model runs elsewhere (perception/depth_model.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass
class Ray:
    angle_deg: float          # direction relative to straight ahead, + = right
    clear_m: float            # ground seen clear up to here
    blocked_at_m: float | None  # obstacle foot, or None if clear all the way


DEFAULTS = {
    "hfov_deg": 60.0,          # horizontal field of view of the game camera
    "horizon_frac": 0.42,      # horizon row as a fraction of the image height (third person, default pitch)
    "cam_height_m": 2.6,       # camera height above the ground (third person sits above the head)
    "rows": [0.30, 0.78],      # analysed rows (fractions): above the chat window
    "cols": [0.12, 0.88],      # analysed columns: clear of the minimap and the waypoint panel
    "player_mask": [0.43, 0.38, 0.57, 0.80],   # x0, y0, x1, y1 fractions: the character
    "sectors": 21,             # directions across the analysed columns
    "flat_frac": 0.35,         # "stopped falling": slope below this share of the ground's slope
    "min_run_px": 4,           # ... for this many analysed rows running
    "min_range_m": 2.0,        # nearer than this is under the player: ignored
    "max_range_m": 30.0,       # beyond this depth is too noisy to trust
}


def _cfg(cfg):
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (cfg or {}).items() if k in DEFAULTS})
    return out


def ground_distance(v_px: float, horizon_px: float, f_px: float, cam_height_m: float) -> float:
    """Distance to the ground seen at image row v (rows below the horizon only)."""
    dv = v_px - horizon_px
    return math.inf if dv <= 0 else cam_height_m * f_px / dv


def column_rays(rel: np.ndarray, cfg=None) -> list[Ray]:
    """
    rel: relative inverse depth, H x W (any resolution; rows/cols are fractions).
    Returns one Ray per sector, left to right. Empty list if no ground is visible at all
    (facing a wall point blank, or a black frame) - the caller just skips that frame.
    """
    c = _cfg(cfg)
    rel = np.asarray(rel, dtype=np.float64)
    h, w = rel.shape
    if h < 20 or w < 20 or not np.isfinite(rel).all() or float(rel.max() - rel.min()) < 1e-6:
        return []
    f = (w / 2) / math.tan(math.radians(c["hfov_deg"]) / 2)
    cx = w / 2
    vh = c["horizon_frac"] * h
    r0 = max(int(c["rows"][0] * h), int(vh) + 1)
    r1 = int(c["rows"][1] * h)
    c0, c1 = int(c["cols"][0] * w), int(c["cols"][1] * w)
    if r1 - r0 < 3 * c["min_run_px"] or c1 - c0 < c["sectors"]:
        return []
    mx0, my0, mx1, my1 = c["player_mask"]
    mx0, mx1, my0 = int(mx0 * w), int(mx1 * w), int(my0 * h)

    edges = np.linspace(c0, c1, int(c["sectors"]) + 1).astype(int)
    profiles, bottoms, centres = [], [], []
    for s in range(len(edges) - 1):
        a, b = edges[s], max(edges[s + 1], edges[s] + 1)
        prof = np.median(rel[r0:r1, a:b], axis=1)              # one value per analysed row
        bottom = r1
        if a < mx1 and b > mx0:                                 # this sector looks over the player
            bottom = min(r1, max(my0, r0 + 3 * c["min_run_px"]))
        profiles.append(prof)
        bottoms.append(bottom)
        centres.append((a + b) / 2)

    # the ground's own slope (inverse depth per row, growing downwards), from the bottom
    # quarter of the unmasked sectors: what "still ground" looks like in this frame
    slopes = []
    for prof, bottom in zip(profiles, bottoms):
        n = bottom - r0
        lo = max(0, n - max(6, n // 4))
        seg = prof[lo:n]
        if seg.size >= 4:
            slopes.append(np.median(np.diff(seg)))
    if not slopes:
        return []
    g = float(np.median(slopes))
    if g <= 0:
        return []                                                # nothing looks like ground

    rays = []
    run_need = int(c["min_run_px"])
    for prof, bottom, uc in zip(profiles, bottoms, centres):
        angle = math.degrees(math.atan((uc - cx) / f))
        n = bottom - r0
        d = np.diff(prof[:n])                                    # d[i] = prof[i+1] - prof[i]
        foot = None
        run = 0
        for i in range(len(d) - 1, -1, -1):                      # from the bottom row upwards
            if d[i] < c["flat_frac"] * g:
                run += 1
                if run >= run_need:
                    foot = r0 + i + run                          # lowest row of the flat run
                    break
            else:
                run = 0
        top_row = r0                                             # highest row we looked at
        far = min(c["max_range_m"], ground_distance(top_row, vh, f, c["cam_height_m"]))
        near = ground_distance(r0 + n, vh, f, c["cam_height_m"])
        if foot is None:
            rays.append(Ray(angle, far, None))
            continue
        dist = ground_distance(foot, vh, f, c["cam_height_m"])
        if dist < c["min_range_m"] or dist < near - 1e-6:
            continue                                             # under the player / unusable
        if dist > c["max_range_m"]:
            rays.append(Ray(angle, c["max_range_m"], None))
        else:
            rays.append(Ray(angle, dist, dist))
    return rays
