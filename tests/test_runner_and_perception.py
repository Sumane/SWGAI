import numpy as np

from jedai.config import load_settings
from jedai.navigation.runner import NavigationRunner
from jedai.perception.hud import Waypoint
from jedai.perception.screen import safe_crop
from jedai.perception.text import assemble_digits, fuzzy_match, parse_distance


def test_text_helpers():
    assert assemble_digits([(30, "4"), (10, "-"), (20, "1")]) == "-14"
    assert assemble_digits([]) is None
    assert parse_distance("0123m") == 123 and parse_distance("99999") is None
    assert fuzzy_match("Theed Starport", "theed starport.") and not fuzzy_match("Theed", None)


def test_safe_crop():
    img = np.zeros((10, 10, 3), np.uint8)
    assert safe_crop(img, -5, -5, 4, 4).shape == (4, 4, 3)
    assert safe_crop(img, 20, 20, 30, 30) is None


def test_predict_falls_back_to_cpu_when_the_gpu_fails():
    """22 Nov: the bot's YOLO models share the 3060's VRAM with llama-server; under
    contention predict raises (CUDA OOM) and the HUD reader used to swallow it as 'no
    detection' - boot then timed out after 300 s of all-None reads (anomaly
    20261122_110212_boot_timeout)."""
    from jedai.perception.hud import _predict

    class StubModel:
        def __init__(self):
            self.device = "cuda"
            self.calls = 0

        def predict(self, image, **kw):
            self.calls += 1
            if self.device == "cuda":
                raise RuntimeError("CUDA error: out of memory")
            return "ok"

        def to(self, device):
            self.device = device
            return self

    m = StubModel()
    assert _predict(m, None) == "ok"
    assert m.device == "cpu"                    # fell back, and stays there for the run
    assert m.calls == 2                         # one failed GPU attempt + one CPU retry
    assert _predict(m, None) == "ok"
    assert m.calls == 3                         # afterwards: straight to CPU


def test_predict_records_a_cpu_fallback_event():
    """22 Nov: a model dropping to CPU must leave a `hud_cpu_fallback` event (model name +
    error) so go.py's end summary and the journal see the degraded run (AGENTS.md rule 9)."""
    from jedai.perception.hud import _predict, CPU_FALLBACKS, cpu_fallbacks

    class StubModel:
        ckpt_name = "/models/coords.pt"

        def __init__(self):
            self.device = "cuda"

        def predict(self, image, **kw):
            if self.device == "cuda":
                raise RuntimeError("CUDA error: out of memory")
            return "ok"

        def to(self, device):
            self.device = device
            return self

    before = len(CPU_FALLBACKS)
    assert _predict(StubModel(), None) == "ok"
    ev = CPU_FALLBACKS[before]
    assert ev["model"] == "coords.pt"           # the weights' basename, so runs are greppable
    assert "out of memory" in ev["error"]
    assert ev["time"] > 0
    # an already-on-CPU model fails nothing, records nothing
    m = StubModel()
    m.device = "cpu"
    assert _predict(m, None) == "ok"
    assert len(CPU_FALLBACKS) == before + 1
    assert cpu_fallbacks()[-1] == ev            # the accessor hands out the events


class FakeHud:
    def __init__(self):
        self.coords = [(100.0, 5.0, 200.0), (400.0, 5.0, 200.0), (None, None, None)]
        self.wps = [Waypoint("Theed", 120, (0, 0), "N"), Waypoint("Theed", 900, (0, 9), "S"),
                    Waypoint("Moenia", 50, (0, 5), "E")]

    def read_coords(self, frame):
        return self.coords.pop(0)

    def waypoints(self, frame, should_stop=None):
        return iter(self.wps)


class FakeScreen:
    def grab(self):
        return np.zeros((4, 4, 3), np.uint8)


def make_runner(tmp_path):
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["paths"]["command_file"] = str(tmp_path / "cmd.json")
    return NavigationRunner(s, hud=FakeHud(), screen=FakeScreen())


def test_coordinate_jump_filter(tmp_path):
    r = make_runner(tmp_path)
    assert r.update_coords(None)[0] == 100.0
    assert r.update_coords(None)[0] == 100.0     # 300m jump rejected
    assert r.update_coords(None)[0] == 100.0     # failed read keeps last


def test_target_status_prefers_consistent_distance(tmp_path):
    r = make_runner(tmp_path)
    r.target_name, r.last_valid_dist = "Theed", 130
    arrow, dist, _ = r.target_status(None)
    assert (arrow, dist) == ("N", 120)


def test_status_line_without_coords(tmp_path):
    """The original crashed formatting Pos when coords weren't read."""
    r = make_runner(tmp_path)
    line = r.status_line("N", 120, 3.0, 0.2, None, None)
    assert "Pos:(?,?)" in line


def test_set_base_planet_makes_the_corrected_planet_the_base(tmp_path):
    """21 Nov: settings said naboo for a character standing on Corellia; the corrected planet
    must become the base planet (it keeps the navmesh prior, which a plain layer would lose)."""
    r = make_runner(tmp_path)
    old = r.base_planet
    assert r.planet == old
    r.set_base_planet("corellia", (0.0, 0.0))
    assert r.planet == "corellia" and r.base_planet == "corellia"
    assert r.planner_active is False
