import time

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


def test_clone_window_check_is_rate_limited(tmp_path):
    """22 Nov (note s13.2): _clone_window_up is one full-frame OCR pass; v10's stale
    "slain" lines fired it on 109 consecutive chat passes. At most one pass per
    60 s, answer cached."""
    r = make_runner(tmp_path)

    class _Ocr:
        calls = 0

        def readtext(self, img, detail=1, paragraph=False):
            _Ocr.calls += 1
            return []

    class _Reader:
        ocr = _Ocr()

    class _Hud:
        waypoint_reader = _Reader()

    r.hud = _Hud()
    frame = np.zeros((4, 4, 3), np.uint8)
    assert r._clone_window_up(frame) is False      # full pass: no window
    assert r._clone_window_up(frame) is False      # cached: no second OCR pass
    assert _Ocr.calls == 1
    r._clone_check_t -= 61.0                       # after the limit: a new pass
    assert r._clone_window_up(frame) is False
    assert _Ocr.calls == 2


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


# ---------------------------------------------------------------------------
# 22 Nov (note s9): a disabled vehicle is gone for good - never assume a
# mount worked, and never press the key of a vehicle that never comes out.
# ---------------------------------------------------------------------------

def test_mount_reply_classification(tmp_path):
    r = make_runner(tmp_path)
    assert r._classify_mount_reply(["You will wait... 15 seconds"]) == "countdown"
    assert r._classify_mount_reply(["Your speeder is disabled"]) == "disabled"
    assert r._classify_mount_reply(["You can only unpack vehicles while Outside and not in Combat."]) == "indoor"
    assert r._classify_mount_reply([]) == "no_reply"
    assert r._classify_mount_reply(["You are already on a vehicle"]) == "other"


def test_mount_speed_check_flips_to_foot_and_disables_the_vehicle(tmp_path):
    """A 'mounted' bot moving at foot pace for 10 s straight is ON FOOT (v6 rode
    in this state for 4.5 min until a krahb killed it). No chat reply to the
    mount attempt -> the vehicle never came out -> disabled, permanently."""
    r = make_runner(tmp_path)
    r.mounted, r.last_mount_reply = True, None
    assert r._mount_speed_check(5.2) is False             # first slow reading: start the clock
    assert r._slow_since is not None
    r._slow_since = time.time() - 11.0                    # 11 s straight at foot pace
    assert r._mount_speed_check(5.2) is True
    assert r.mounted is False and r.current_vehicle == "running"
    assert r.vehicle_disabled is not None                 # no reply -> gone for good

    r2 = make_runner(tmp_path)
    r2.mounted, r2.last_mount_reply = True, None
    r2._slow_since = time.time() - 99.0
    assert r2._mount_speed_check(12.0) is False           # above the foot max: a real vehicle
    assert r2.mounted is True and r2.vehicle_disabled is None


def test_mount_speed_check_does_not_disable_a_refused_indoor_mount(tmp_path):
    """'indoor' is not 'disabled': F1 was refused because we are inside; the bot
    goes on foot, but the vehicle may still work outdoors."""
    r = make_runner(tmp_path)
    r.mounted, r.last_mount_reply = True, "indoor"
    r._slow_since = time.time() - 99.0
    assert r._mount_speed_check(5.0) is True
    assert r.mounted is False and r.current_vehicle == "running"
    assert r.vehicle_disabled is None


def test_can_mount_and_store_refuse_a_disabled_vehicle(tmp_path):
    r = make_runner(tmp_path)
    assert r.can_mount() is True
    r.vehicle_disabled = 123.0
    assert r.can_mount() is False
    pressed = []
    r.keys.press = pressed.append
    r.store_vehicle()
    assert pressed == []                                  # nothing to put away: it never came out


def test_mount_skips_a_disabled_vehicle(tmp_path):
    """Note s9: a disabled vehicle is gone for good - mount() must not press its key."""
    r = make_runner(tmp_path)
    r.vehicle_disabled = 123.0
    pressed = []
    r.keys.press = pressed.append
    r.mount()
    assert pressed == []
    assert r.mounted is False and r.current_vehicle == "running"
