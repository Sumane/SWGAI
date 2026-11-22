"""
Depth Anything V2 (Small) on the vision GPU: frame in, relative inverse depth out.

Two ways to load it, tried in this order:
  1. the original repo, as scripts/depth_check.py expects: the depth_anything_v2 package in
     tools/experiments/depth/ and <models_dir>/depth_anything_v2_vits.pth;
  2. Hugging Face transformers: depth-anything/Depth-Anything-V2-Small-hf (downloads once,
     ~100 MB; needs `pip install transformers`).
About 100 MB on the GPU either way. Loaded lazily, and any failure (no weights, no CUDA, out of
memory) turns depth hints off for the run with one printed line instead of stopping the bot.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class DepthModel:
    HF_ID = "depth-anything/Depth-Anything-V2-Small-hf"

    def __init__(self, weights: Path, device: str = "cuda", input_size: int = 308, hf_id: str | None = None):
        self.weights = Path(weights)
        self.hf_id = hf_id or self.HF_ID
        self._hf = None                       # (processor, model) when loaded through transformers
        self.device = device
        self.input_size = int(input_size)     # 518 is the model's native size; 308 is ~3x faster
        self._m = None
        self.error = None

    @classmethod
    def from_settings(cls, settings, cfg=None):
        cfg = cfg or {}
        w = cfg.get("weights") or (settings.path("models_dir") / "depth_anything_v2_vits.pth")
        return cls(Path(w), device=str(cfg.get("device", "cuda")), input_size=int(cfg.get("input_size", 308)),
                   hf_id=cfg.get("hf_model"))

    def load(self) -> bool:
        if self._m is not None or self._hf is not None:
            return True
        if self.error is not None:
            return False
        try:
            import torch
            dev = self.device if (self.device != "cuda" or torch.cuda.is_available()) else "cpu"
            self._dev = dev
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            print(f"[depth] depth hints off for this run: {self.error}")
            return False
        repo_err = None
        try:                                   # 1. the original repo + .pth
            pkg = ROOT / "tools" / "experiments" / "depth"
            if str(pkg) not in sys.path:
                sys.path.insert(0, str(pkg))
            from depth_anything_v2.dpt import DepthAnythingV2

            if not self.weights.exists():
                raise FileNotFoundError(f"no depth weights at {self.weights}")
            m = DepthAnythingV2(encoder="vits", features=64, out_channels=[48, 96, 192, 384])
            m.load_state_dict(torch.load(str(self.weights), map_location="cpu"))
            self._m = m.to(dev).eval()
            print(f"[depth] Depth Anything V2 Small (repo) on {dev}, input {self.input_size} px")
            return True
        except Exception as e:  # noqa: BLE001
            repo_err = f"{type(e).__name__}: {e}"
        try:                                   # 2. transformers
            from transformers import AutoImageProcessor, AutoModelForDepthEstimation

            proc = AutoImageProcessor.from_pretrained(self.hf_id)
            model = AutoModelForDepthEstimation.from_pretrained(self.hf_id).to(dev).eval()
            self._hf = (proc, model)
            print(f"[depth] {self.hf_id} (transformers) on {dev}, input {self.input_size} px")
            return True
        except Exception as e:  # noqa: BLE001 - depth is optional; the bot drives without it
            self.error = f"repo: {repo_err}; transformers: {type(e).__name__}: {e}"
            print(f"[depth] depth hints off for this run ({self.error})")
            return False

    def infer(self, frame_bgr):
        """BGR frame -> relative inverse depth (H x W float, bigger = nearer), or None."""
        if not self.load():
            return None
        try:
            import torch

            with torch.no_grad():
                if self._m is not None:
                    return self._m.infer_image(frame_bgr, self.input_size)
                import numpy as np
                proc, model = self._hf
                rgb = frame_bgr[:, :, ::-1].copy()      # contiguous: the processor's numpy->tensor path rejects negative strides
                inputs = proc(images=rgb, return_tensors="pt",
                              size={"height": self.input_size, "width": self.input_size})
                out = model(pixel_values=inputs["pixel_values"].to(self._dev)).predicted_depth
                out = torch.nn.functional.interpolate(out[:, None], size=frame_bgr.shape[:2],
                                                      mode="bilinear", align_corners=False)[0, 0]
                return out.float().cpu().numpy().astype(np.float32)
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            self._m = self._hf = None
            print(f"[depth] depth hints off for this run: {self.error}")
            return None
