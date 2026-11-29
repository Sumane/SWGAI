"""
The live vision map (27 Nov 2026): what the navigator calls while driving, once the bake-off has
picked a depth backend (docs/VISION_NAV_PLAN.md step 5). Not wired into runner.py yet.

    vm = VisionMapper.from_settings(settings, d_res=planner.resolution)
    planner.hints = vm.layer                       # replaces DepthHints; same contract
    ...each tick, first person, moving straight with a steady heading:
    changed = vm.tick(frame, pos, heading)         # throttled to vision.interval_s inside
    planner.note_hints(changed)

Settings (config/settings.yaml, `vision:`; every key optional):
    enabled: false
    backend: da2_rel_ground        # the bake-off winner
    interval_s: 0.5
    width: 640                     # model input width
    camera_file: data/vision/camera.json
    scale: 1.0                     # the bake-off's floor scale for this backend (depth / scale)
    hud_mask_boxes: []             # [[x0, y0, x1, y1] screen fractions] the depth must ignore
    refresh_radius_m: 25
    clear_mult / blocked_mult / fit_m: see occupancy.VisionLayer
    occupancy: {...}               # occupancy.DEFAULTS overrides
"""

from __future__ import annotations

import time

import numpy as np

from ..perception.camera import Camera, hud_mask, to_world
from .occupancy import OccupancyGrid, VisionLayer


class VisionMapper:
    def __init__(self, depth, camera: Camera, d_res: float, cfg=None, clock=time.time):
        c = dict(cfg or {})
        self.c = c
        self.depth = depth                 # perception.metric_depth.MetricDepth (or anything with infer)
        self.camera = camera
        # 29 Nov (Marc, run 7): scan votes. Each scan is built in a scratch grid and goes into
        # the map once: +1 for every cell any of its frames saw as wall (a railing seen by one
        # frame and seen under by five is still a wall), -1 for cells it saw only as open.
        # Votes add up over scans; older votes in a new scan's view fade (votes.decay) instead
        # of being wiped, so a misread fades and a real wall grows. The map then holds votes,
        # not per-frame log-odds: wall at >= votes.occ_at, open at <= votes.free_at.
        v = c.get("votes") or {}
        self.voting = bool(v.get("enabled", False))
        occ_cfg = dict(c.get("occupancy") or {})
        self._occ_cfg = dict(occ_cfg)
        if self.voting:
            self.decay = float(v.get("decay", 0.8))
            occ_cfg.update(l_min=float(v.get("min", -3.0)), l_max=float(v.get("max", 4.0)),
                           occ_above=float(v.get("occ_at", 0.9)) - 1e-6,
                           free_below=float(v.get("free_at", -0.9)) + 1e-6)
        self.grid = OccupancyGrid(occ_cfg)
        self.layer = VisionLayer(self.grid, d_res, float(c.get("clear_mult", 1 / 3)),
                                 float(c.get("blocked_mult", 20.0)), float(c.get("fit_m", 1.0)),
                                 wall_tiers=(v.get("wall_tiers") if self.voting else None))
        self._scratch = None
        self._scan_hits = []
        self.interval = float(c.get("interval_s", 0.5))
        self.radius = float(c.get("refresh_radius_m", 25.0))
        self.boxes = c.get("hud_mask_boxes") or []
        self.scale = float(c.get("scale", 1.0) or 1.0)   # bake-off floor scale: depth is divided by it
        self.clock = clock
        self._t = -1e9
        self._mask = None
        self.frames = 0
        self.dropped = 0
        self.last_drop = None
        self.last = {}

    @classmethod
    def from_settings(cls, settings, d_res: float):
        from ..perception.metric_depth import MetricDepth

        c = dict(settings.raw.get("vision", {}) or {})
        cam_file = settings.path("data_dir") / "vision" / "camera.json"
        if c.get("camera_file"):
            from ..config import resolve_path
            cam_file = resolve_path(c["camera_file"])
        cam = Camera.load(cam_file)
        md = MetricDepth(c.get("backend", "da2_rel_ground"), device=c.get("device", "cuda"),
                         input_width=int(c.get("width", 640)), settings=settings)
        return cls(md, cam, d_res, c)

    def preload(self) -> bool:
        """Load the depth model now (before moving), not on the first moving frame: loading
        takes ~1.5 s, and on 27 Nov that froze the loop while the character ran 9 m blind."""
        load = getattr(self.depth, "load", None)
        return bool(load()) if load else True

    def clear(self) -> set:
        """Forget everything seen (Marc, 28 Nov: each scan starts a fresh map). Returns the D*
        cells that had a multiplier, for planner.note_hints."""
        gone = set(self.layer._mult)
        self.grid.tiles.clear()
        self.layer._mult.clear()
        return gone

    def clear_around(self, pos, r=None) -> set:
        """Forget what was seen within r (default: how far it sees) of pos, keep the rest
        (Marc, 28 Nov: a new scan replaces the old view where it looks; the starport is a ring
        far bigger than one view, so walls seen further back still steer D* round it).
        Returns the D* cells whose multiplier changed."""
        r = self.radius if r is None else float(r)
        x, z = pos
        self.grid.forget_disc(x, z, r)
        return self.layer.refresh(x - r, z - r, x + r, z + r)

    def tick(self, frame, pos, heading, now=None) -> set:
        """One depth frame into the map if it's time. Returns D* cells whose multiplier changed."""
        if self.voting and self._scratch is None:
            return set()                              # the voted map only takes whole scans
        now = self.clock() if now is None else now
        if now - self._t < self.interval or pos is None or heading is None:
            return set()
        self._t = now
        try:
            depth = self.depth.infer(frame, self.camera, mask_boxes=self.boxes)
        except TypeError:                          # a depth source without HUD masking (tests)
            depth = self.depth.infer(frame, self.camera)
        if depth is None:
            self.dropped += 1                      # model failed or no floor to scale by
            self.last_drop = getattr(self.depth, "error", None) or "no trusted floor fit"
            return set()
        if self.scale != 1.0:
            depth = depth / self.scale
        h, w = depth.shape
        if self._mask is None or self._mask.shape != (h, w):
            self._mask = hud_mask(h, w, self.boxes)
        cam = self.camera.resized(w, h)
        r, up, fw, _, _ = cam.backproject(depth, step=4, mask=self._mask, max_range=self.radius)
        wx, wz, up = to_world(r, up, fw, pos, heading)
        if self._scratch is not None:                 # inside a voted scan: collect only
            self.last = self._scratch.integrate(wx, wz, up, pos)
            self._scan_hits.append(self._scratch.last_hit)
            self.frames += 1
            return set()
        self.last = self.grid.integrate(wx, wz, up, pos)
        self.frames += 1
        x, z = pos
        return self.layer.refresh(x - self.radius, z - self.radius, x + self.radius, z + self.radius)

    def begin_scan(self):
        """Start collecting one scan's frames (voting maps only)."""
        self._scratch = OccupancyGrid(self._occ_cfg)
        self._scan_hits = []

    def end_scan(self, pos) -> set:
        """Put the collected scan into the map as one vote per cell. Returns changed D* cells."""
        s, self._scratch = self._scratch, None
        if s is None or pos is None:
            return set()
        hits = [h for h in self._scan_hits if len(h)]
        hit = np.unique(np.concatenate(hits), axis=0) if hits else np.zeros((0, 2), np.int64)
        free = s.cells_below(float(s.c["free_below"]))
        if len(free) and len(hit):
            hk = set(map(tuple, hit.tolist()))
            free = np.array([f for f in free.tolist() if tuple(f) not in hk], np.int64).reshape(-1, 2)
        x, z = pos
        self.grid.scale_disc(x, z, self.radius, self.decay)
        self.grid.add_cells(free, -1.0)
        self.grid.add_cells(hit, +1.0)
        self.last = {"hit": int(len(hit)), "free": int(len(free)), "voted": True}
        self._scan_hits = []
        return self.layer.refresh(x - self.radius, z - self.radius, x + self.radius, z + self.radius)
