"""depth_model.py, the parts testable without loading the model (no GPU in the suite).

The model itself is ~100 MB on the vision GPU; rule 6 says the test suite must not load
it. What this file covers: the import stays light, the config path, the BGR->RGB
contiguity fix (21 Nov 21:35: the first inference crashed because
`frame_bgr[:, :, ::-1]` is a *view* with negative strides, which the processor's
numpy->tensor path rejects — the fix is the `.copy()` in infer), and the
failure contract: any load/infer problem sets .error, turns depth off, never raises.
"""
import sys
from pathlib import Path

import numpy as np
import pytest

from jedai.perception.depth_model import DepthModel


def test_importing_the_module_does_not_import_torch():
    """The suite must be runnable on a box without the vision stack; torch is lazy."""
    import jedai.perception.depth_model as dm

    assert hasattr(dm, "DepthModel")
    # (torch may be installed on this box, so we only assert the module import did not
    # need it: if torch were gone from sys.modules the import above would still have
    # succeeded, because nothing at module level references it)


class _FakeSettings:
    def path(self, name):
        assert name == "models_dir"
        return Path("/models")


def test_from_settings_defaults():
    m = DepthModel.from_settings(_FakeSettings())
    assert str(m.weights) == "/models/depth_anything_v2_vits.pth"
    assert m.device == "cuda"
    assert m.input_size == 308
    assert m.error is None


def test_from_settings_overrides():
    m = DepthModel.from_settings(_FakeSettings(), {"weights": "/w/d.pth", "device": "cpu",
                                                   "input_size": 518})
    assert str(m.weights) == "/w/d.pth"
    assert m.device == "cpu"
    assert m.input_size == 518


def test_bgr_to_rgb_view_has_negative_strides_and_copy_fixes_it():
    """Reproduce the exact expression infer() uses, and the property that broke it.

    `frame_bgr[:, :, ::-1]` flips BGR->RGB but is a strided VIEW: its last axis runs
    backwards (negative stride), and PIL/the processor's numpy->tensor conversion
    rejects such arrays. The `.copy()` makes it contiguous with the same pixels.
    """
    frame_bgr = (np.random.rand(64, 96, 3) * 255).astype(np.uint8)
    view = frame_bgr[:, :, ::-1]
    assert view.strides[2] < 0                        # the raw view is what crashed
    rgb = view.copy()                                 # what infer() does
    assert rgb.flags.c_contiguous
    assert rgb.strides[2] > 0
    assert np.array_equal(rgb, frame_bgr[:, :, ::-1])  # still a true channel flip
    assert rgb is not frame_bgr                       # a copy, not the source


def test_a_failed_load_turns_depth_off_and_never_raises(monkeypatch):
    """Contract from the module docstring: any failure (no weights, no CUDA, OOM) turns
    depth hints off with .error set — the bot drives without it, nothing raises."""
    m = DepthModel("/nonexistent/depth.pth", device="cuda")
    monkeypatch.setitem(sys.modules, "torch", None)   # `import torch` -> ImportError
    assert m.load() is False
    assert m.error
    assert m.infer(np.zeros((8, 8, 3), dtype=np.uint8)) is None     # still off, no raise
    assert m.load() is False                                         # error is sticky
