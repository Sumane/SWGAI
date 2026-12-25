"""
Offline test setup: stub out Windows-only / GPU libraries so everything can be
imported and tested without the game, a GPU, or Windows.
"""
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _stub(name, **attrs):
    if name in sys.modules:
        return
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules[name] = mod


import os  # noqa: E402

os.environ.setdefault("JEDAI_NO_RECORD", "1")   # tests don't write run recordings into data/

_stub("keyboard", is_pressed=lambda key: False)
_stub("pydirectinput", press=lambda k: None, keyDown=lambda k: None, keyUp=lambda k: None)
try:
    import mss  # noqa: F401  (real one if installed: the Linux backend tests use it)
except ImportError:
    _stub("mss", mss=None)
_stub("easyocr", Reader=None)
_stub("ultralytics", YOLO=None)


# The kill-key check talks to the real keyboard / X server; tests never press it.
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_kill_key(monkeypatch):
    import jedai.control.keys as keys

    class Never:
        def is_pressed(self, key):
            return False

    monkeypatch.setattr(keys, "_key_state", Never())


# Skills write anomaly folders (and step shots) under <ROOT>/data/live/. A test that
# patched only one module's ROOT still wrote into the REAL data/live/anomalies through
# another (find_nearest logs via travel.py's writer): every pytest run left "ghost runs"
# behind - all-black frames, pos (-5491,-22) = the test rig's start, a fixture chat line
# about 'theed (terminal)' (20 Nov 13:03-13:21, 21 Nov 03:03). Point every skill module's
# ROOT at the test's tmp_path so nothing a test does can land in data/.
@pytest.fixture(autouse=True)
def _skills_write_to_tmp(tmp_path, monkeypatch):
    import importlib

    for name in ("boot", "find", "mission", "recover", "travel", "datapad", "navigation"):
        try:
            mod = importlib.import_module(f"jedai.harness.skills.{name}")
        except Exception:  # noqa: BLE001 - a module that won't import here has its own test
            continue
        if hasattr(mod, "ROOT"):
            monkeypatch.setattr(mod, "ROOT", tmp_path)
    # 25 Dec 08:31: since n45 they ask the settings for the folder, so the suite's ghosts were back in data/live
    from jedai.config import Settings
    monkeypatch.setattr(Settings, "live_dir", property(lambda self: tmp_path / "data" / "live"))


# Tests never load the real depth model (it would go on Marc's GPU and slow every driving sim):
# any runner that asks for it gets "not available", which is exactly the "hints off" path.
@pytest.fixture(autouse=True)
def _no_real_depth_model(monkeypatch):
    from jedai.perception import depth_model

    def _off(self):
        self.error = "tests: no depth model"
        return False

    monkeypatch.setattr(depth_model.DepthModel, "load", _off)


# The turn check saves this machine's live turn rate and keys. The simulated characters turn at their
# own rate, so with the live file in reach they were steered with the wrong one: 8 drives failed on
# Marc's PC and none elsewhere (24 Dec). A test finds nothing, or what it saved itself.
@pytest.fixture(autouse=True)
def _no_live_turn_keys(tmp_path, monkeypatch):
    import jedai.control.keys as keys
    monkeypatch.setattr(keys, "_turn_keys_file", lambda settings: tmp_path / "turn_keys.json")
