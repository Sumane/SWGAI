"""
Metric depth backends for the vision bake-off and the vision map (27 Nov 2026).

Every backend answers one call:
    depth = backend.infer(frame_bgr, camera)    # H x W float32, metres along the optical axis

Backends (all off-the-shelf, nothing trained on SWG - the same pipeline should work on a real
robot camera; Marc, 21 Nov):

  da2_rel_ground       Depth Anything V2 Small, *relative* inverse depth (the model the bot
                       already runs, perception/depth_model.py), turned metric by fitting it to
                       the floor in front of the eye: with a calibrated camera the floor's true
                       depth at every row is known geometry (camera.ground_depth).
                       Cheapest; fails when there's no floor in view (wall point blank).
  da2_metric_indoor_s  Depth Anything V2 metric, fine-tuned on Hypersim (indoor), Small (25M).
  da2_metric_outdoor_s ... on Virtual KITTI (outdoor), Small.
  da2_metric_indoor_b  ... indoor, Base (98M).
  da2_metric_outdoor_b ... outdoor, Base.
  depth_pro            Apple Depth Pro: metric, estimates its own focal length too (a cross-check
                       on the FOV calibration). Big (~1.9 GB fp16): bake-off only, between runs.

Loading is lazy; `unload()` frees the GPU so the bake-off can go through them one at a time.
GPU: whatever CUDA_VISIBLE_DEVICES jedai/__init__.py picked (the 3060).
"""

from __future__ import annotations

import time

import numpy as np

HF_IDS = {
    "da2_metric_indoor_s": "depth-anything/Depth-Anything-V2-Metric-Indoor-Small-hf",
    "da2_metric_outdoor_s": "depth-anything/Depth-Anything-V2-Metric-Outdoor-Small-hf",
    "da2_metric_indoor_b": "depth-anything/Depth-Anything-V2-Metric-Indoor-Base-hf",
    "da2_metric_outdoor_b": "depth-anything/Depth-Anything-V2-Metric-Outdoor-Base-hf",
    "depth_pro": "apple/DepthPro-hf",
}
BACKENDS = ["da2_rel_ground", *HF_IDS]


def ground_band(camera, h: int, w: int, rows=(0.30, 0.95), cols=(0.30, 0.70)):
    """Pixels assumed to be floor: below the horizon (rows = fractions of the space between the
    horizon and the bottom edge), central columns. Returns (vs, us) index arrays."""
    vh = camera.resized(w, h).horizon_row
    r0 = int(vh + rows[0] * (h - vh))
    r1 = int(vh + rows[1] * (h - vh))
    c0, c1 = int(cols[0] * w), int(cols[1] * w)
    vs, us = np.mgrid[max(r0, 0):max(r1, r0 + 1), c0:c1]
    return vs.ravel(), us.ravel()


def fit_relative_to_ground(rel: np.ndarray, camera, min_px: int = 200, min_floor_share: float = 0.5,
                           prev=None, mask: np.ndarray | None = None):
    """
    rel (relative inverse depth, bigger = nearer) -> metric depth, by fitting
        rel = a / z + b
    on the floor band, where z is known from the calibrated camera. Robust: two passes dropping
    the worst 25% (a crate on the floor). Returns (depth, (a, b)) or (None, None).
    """
    h, w = rel.shape
    cam = camera.resized(w, h)
    vs, us = ground_band(cam, h, w)
    if mask is not None:                       # HUD left on (live): its panels aren't floor
        keep = mask[vs, us]
        vs, us = vs[keep], us[keep]
    z = cam.ground_depth(vs.astype(np.float64))
    ok = np.isfinite(z) & (z > 0.3) & (z < 30)
    if ok.sum() < min_px:
        if prev is None:
            return None, None
        a, b = prev
        with np.errstate(divide="ignore", invalid="ignore"):
            d = a / (rel.astype(np.float64) - b)
        d[~np.isfinite(d) | (d <= 0)] = np.inf
        return d.astype(np.float32), (a, b)
    x = 1.0 / z[ok]
    y = rel[vs[ok], us[ok]].astype(np.float64)
    keep = np.ones(x.size, bool)
    sol = None
    for _ in range(3):
        A = np.stack([x[keep], np.ones(keep.sum())], 1)
        sol, *_ = np.linalg.lstsq(A, y[keep], rcond=None)
        res = np.abs(sol[0] * x + sol[1] - y)
        keep = res <= np.quantile(res, 0.75)
    a, b = float(sol[0]), float(sol[1])
    # 27 Nov: right up against a wall the "floor band" is wall, and a fit to it is nonsense
    # (16 m at a pillar the eye was touching). Trust a fit only when at least half the band
    # behaves like floor; otherwise reuse the previous frame's fit (prev = (a, b)) if there is one.
    share = float(np.mean(np.abs(a * x + b - y) <= 0.10 * np.abs(y))) if a > 0 else 0.0
    if a <= 0 or share < min_floor_share:
        if prev is None:
            return None, None
        a, b = prev
    with np.errstate(divide="ignore", invalid="ignore"):
        d = a / (rel.astype(np.float64) - b)
    d[~np.isfinite(d) | (d <= 0)] = np.inf          # at/behind the fitted "infinity": sky, far
    return d.astype(np.float32), (a, b)


class MetricDepth:
    def __init__(self, name: str, device: str = "cuda", input_width: int = 640, settings=None):
        if name not in BACKENDS:
            raise ValueError(f"unknown depth backend {name!r}; one of {BACKENDS}")
        self.name, self.device, self.input_width = name, device, int(input_width)
        self.settings = settings
        self._m = None
        self.error = None
        self.last_ms = None
        self.last_focal_px = None         # depth_pro: its own focal estimate at input size
        self._fit = None                  # da2_rel_ground: last good floor fit (a, b) and when
        self._fit_t = 0.0
        self.fit_hold_s = 3.0             # reuse a floor fit this long when the floor is hidden

    # -- loading -------------------------------------------------------------------
    def load(self) -> bool:
        if self._m is not None:
            return True
        if self.error:
            return False
        try:
            import torch

            dev = self.device if (self.device != "cuda" or torch.cuda.is_available()) else "cpu"
            self._dev = dev
            if self.name == "da2_rel_ground":
                from .depth_model import DepthModel

                if self.settings is None:
                    from ..config import settings as s
                    self.settings = s
                cfg = dict(self.settings.raw.get("depth_hints", {}) or {})
                cfg.update(device=dev, input_size=518)
                m = DepthModel.from_settings(self.settings, cfg)
                if not m.load():
                    raise RuntimeError(m.error)
                self._m = m
            elif self.name == "depth_pro":
                from transformers import DepthProForDepthEstimation, DepthProImageProcessor

                dtype = torch.float16 if dev == "cuda" else torch.float32
                proc = DepthProImageProcessor.from_pretrained(HF_IDS[self.name])
                model = DepthProForDepthEstimation.from_pretrained(HF_IDS[self.name], torch_dtype=dtype)
                self._m = (proc, model.to(dev).eval(), dtype)
            else:
                from transformers import AutoImageProcessor, AutoModelForDepthEstimation

                proc = AutoImageProcessor.from_pretrained(HF_IDS[self.name])
                model = AutoModelForDepthEstimation.from_pretrained(HF_IDS[self.name])
                self._m = (proc, model.to(dev).eval(), None)
            return True
        except Exception as e:  # noqa: BLE001 - report and let the caller skip this backend
            self.error = f"{type(e).__name__}: {e}"
            return False

    def unload(self):
        self._m = None
        try:
            import gc

            import torch

            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    # -- inference -----------------------------------------------------------------
    def infer(self, frame_bgr: np.ndarray, camera, mask_boxes=None) -> np.ndarray | None:
        """Metric depth at the input size (frame shrunk to input_width wide first), or None."""
        if not self.load():
            return None
        import cv2
        import torch

        h0, w0 = frame_bgr.shape[:2]
        w = min(self.input_width, w0)
        h = int(round(h0 * w / w0))
        small = cv2.resize(frame_bgr, (w, h), interpolation=cv2.INTER_AREA) if w != w0 else frame_bgr
        t0 = time.time()
        try:
            with torch.no_grad():
                if self.name == "da2_rel_ground":
                    rel = self._m.infer(small)
                    prev = self._fit if (self._fit and time.time() - self._fit_t <= self.fit_hold_s) else None
                    mask = None
                    if mask_boxes:
                        from .camera import hud_mask
                        mask = hud_mask(rel.shape[0], rel.shape[1], mask_boxes)
                    depth, ab = fit_relative_to_ground(rel, camera, prev=prev, mask=mask)
                    if ab is not None and ab != prev:
                        self._fit, self._fit_t = ab, time.time()      # a fresh, trusted fit
                elif self.name == "depth_pro":
                    proc, model, dtype = self._m
                    rgb = small[:, :, ::-1].copy()
                    inputs = proc(images=rgb, return_tensors="pt").to(self._dev)
                    inputs["pixel_values"] = inputs["pixel_values"].to(dtype)
                    out = model(**inputs)
                    post = proc.post_process_depth_estimation(out, target_sizes=[(h, w)])[0]
                    depth = post["predicted_depth"].float().cpu().numpy()
                    fl = post.get("focal_length")
                    self.last_focal_px = float(fl) if fl is not None else None
                else:
                    proc, model, _ = self._m
                    rgb = small[:, :, ::-1].copy()
                    inputs = proc(images=rgb, return_tensors="pt").to(self._dev)
                    pred = model(**inputs).predicted_depth
                    pred = torch.nn.functional.interpolate(pred[:, None], size=(h, w), mode="bilinear",
                                                           align_corners=False)[0, 0]
                    depth = pred.float().cpu().numpy()
            if self._dev == "cuda":
                torch.cuda.synchronize()
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            return None
        self.last_ms = (time.time() - t0) * 1000
        return None if depth is None else depth.astype(np.float32)
