"""
scripts/find_entrance.py (28 Nov): walk round a building to find its way in. Simulated building:
a 30 m square round the goal with one 4 m door; the fake navigation goes straight and, like D*
with contact marks, tries a couple of metres either side when it bumps a wall.
"""
import importlib.util
import sys
import types
from pathlib import Path

import pytest

W = 15.0
ROOT = Path(__file__).resolve().parents[1]


def _door_ok(side, x, z):
    on = {"E": abs(x - W) < 0.3, "W": abs(x + W) < 0.3, "N": abs(z - W) < 0.3, "S": abs(z + W) < 0.3}[side]
    along = abs(z) if side in "EW" else abs(x)
    return on and along < 2.0


def _blocked(door, x0, z0, x1, z1):
    n = 400
    prev_in = abs(x0) < W and abs(z0) < W
    for i in range(1, n + 1):
        t = i / n
        x, z = x0 + (x1 - x0) * t, z0 + (z1 - z0) * t
        inside = abs(x) < W and abs(z) < W
        if inside != prev_in:
            if _door_ok(door, x, z):
                prev_in = inside
                continue
            t2 = (i - 1) / n
            return (x0 + (x1 - x0) * t2, z0 + (z1 - z0) * t2)
    return None


def _fake_runner(start, door):
    class FakeRunner:
        def __init__(self, settings):
            self.cfg = {"no_progress_s": 900, "no_progress_m": 5}
            self.pos = start
            self.rec = types.SimpleNamespace(dir="sim")
            self.calls = 0

        def apply_vehicle(self, k):
            pass

        def read_position(self):
            return self.pos

        def should_stop(self):
            return False

        def shutdown(self):
            pass

        def navigate(self, name, target_xz=None, stop_dist=4):
            self.calls += 1
            (x0, z0), (x1, z1) = self.pos, target_xz
            hit = _blocked(door, x0, z0, x1, z1)
            if hit is None:
                self.pos = (x1, z1)
                return "arrived"
            hx, hz = hit
            for off in (2, -2, 4, -4):
                for s in ((hx, hz + off), (hx + off, hz)):
                    if _blocked(door, x0, z0, *s) is None and _blocked(door, *s, x1, z1) is None:
                        self.pos = (x1, z1)
                        return "arrived"
            self.pos = hit
            return "no_progress"
    return FakeRunner


@pytest.mark.parametrize("start,door", [((-40.0, 3.0), "E"), ((-40.0, 3.0), "N"),
                                        ((0.0, -40.0), "N"), ((30.0, 30.0), "W")])
def test_walks_round_the_building_and_finds_the_door(tmp_path, monkeypatch, start, door):
    spec = importlib.util.spec_from_file_location("find_entrance", ROOT / "scripts" / "find_entrance.py")
    fe = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec.loader.exec_module(fe)
    import jedai.config as C
    import jedai.navigation.runner as R
    monkeypatch.setattr(R, "NavigationRunner", _fake_runner(start, door))
    monkeypatch.setitem(C.settings.raw.setdefault("paths", {}), "debug_dir", str(tmp_path))
    monkeypatch.setattr("jedai.procs.controllers", lambda *a, **k: [1])             # never start a real one from a test
    monkeypatch.setattr(fe.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started a controller")))
    monkeypatch.setattr(fe.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["find_entrance.py", "0", "0", "--stop", "3", "--mode", "ring"])
    fe.main()
    import json
    out = json.loads(next(tmp_path.glob("*_find_entrance.json")).read_text())
    assert out["result"] == "arrived"
    assert out["legs"][-1]["kind"].startswith("probe") and len(out["legs"]) < 40


def test_a_leg_that_passes_the_goal_ends_the_search(tmp_path, monkeypatch):
    """28 Nov 17:31: a ring leg went 5.0 m from the terminal, inside the 6 m stop, and walked on."""
    spec = importlib.util.spec_from_file_location("find_entrance", ROOT / "scripts" / "find_entrance.py")
    fe = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec.loader.exec_module(fe)
    import json

    import jedai.config as C
    import jedai.navigation.runner as R
    Base = _fake_runner((-40.0, 3.0), "E")

    class PassesBy(Base):
        def navigate(self, name, target_xz=None, stop_dist=4):
            if self.calls == 1:                       # the first ring leg: passes the goal
                self.calls += 1
                self.pos = (0.5, 4.0)
                return "arrived_goal"
            return super().navigate(name, target_xz, stop_dist)
    monkeypatch.setattr(R, "NavigationRunner", PassesBy)
    monkeypatch.setitem(C.settings.raw.setdefault("paths", {}), "debug_dir", str(tmp_path))
    monkeypatch.setattr("jedai.procs.controllers", lambda *a, **k: [1])             # never start a real one from a test
    monkeypatch.setattr(fe.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started a controller")))
    monkeypatch.setattr(fe.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["find_entrance.py", "0", "0", "--stop", "6", "--mode", "ring"])
    fe.main()
    out = json.loads(next(tmp_path.glob("*_find_entrance.json")).read_text())
    assert out["result"] == "arrived" and len(out["legs"]) == 2
    assert out["legs"][-1]["kind"] == "ring" and "reached the goal" in out["legs"][-1]["note"]


def _load_fe(monkeypatch, tmp_path, runner_cls, argv):
    spec = importlib.util.spec_from_file_location("find_entrance", ROOT / "scripts" / "find_entrance.py")
    fe = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec.loader.exec_module(fe)
    import jedai.config as C
    import jedai.navigation.runner as R
    monkeypatch.setattr(R, "NavigationRunner", runner_cls)
    monkeypatch.setitem(C.settings.raw.setdefault("paths", {}), "debug_dir", str(tmp_path))
    monkeypatch.setattr("jedai.procs.controllers", lambda *a, **k: [1])             # never start a real one from a test
    monkeypatch.setattr(fe.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started a controller")))
    monkeypatch.setattr(fe.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["find_entrance.py", *argv])
    fe.main()
    import json
    return json.loads(next(tmp_path.glob("*_find_entrance.json")).read_text())


def test_direct_mode_is_the_default_and_only_drives_at_the_goal(tmp_path, monkeypatch):
    """29 Nov: runs 7-8, the ring legs walked the bot away from the goal. Direct = probes only."""
    out = _load_fe(monkeypatch, tmp_path, _fake_runner((-40.0, 3.0), "W"), ["0", "0", "--stop", "3"])
    assert out["result"] == "arrived" and len(out["legs"]) == 1


def test_direct_mode_keeps_trying_then_gives_up(tmp_path, monkeypatch):
    out = _load_fe(monkeypatch, tmp_path, _fake_runner((-40.0, 3.0), "E"),
                   ["0", "0", "--stop", "3", "--max-legs", "4", "--direct-s", "200"])
    assert out["result"] == "gave up"
    assert len(out["legs"]) == 4 and all(l["kind"] == "probe" for l in out["legs"])
    assert [l["leg"] for l in out["legs"]] == [0, 1, 2, 3]


def test_cleans_the_bots_waypoints_before_setting_its_own(tmp_path, monkeypatch):
    """2 Dec (Marc): find_entrance runs piled up route_goto waypoints. It cleans first."""
    import json

    from jedai.harness.skills import datapad
    order = []
    Base = _fake_runner((-40.0, 3.0), "E")

    class WithKeys(Base):
        def __init__(self, settings):
            super().__init__(settings)
            self.keys = types.SimpleNamespace(chat=lambda line: order.append(("chat", line)))
            self.hud = types.SimpleNamespace(waypoints=lambda f, s: [types.SimpleNamespace(name="route_goto")])
            self.screen = types.SimpleNamespace(grab=lambda: None)

    def fake_clean(self, state, **k):
        order.append(("clean",))
        return datapad.Result("ok", "cleaned", {"deleted": ["route_goto"]})
    monkeypatch.setattr(datapad.CleanWaypoints, "run", fake_clean)
    _load_fe(monkeypatch, tmp_path, WithKeys, ["0", "0", "--stop", "3"])
    assert order[0] == ("clean",)
    assert order[1][0] == "chat" and order[1][1].startswith("/waypoint 0 0 route_goto")
    out = json.loads(next(tmp_path.glob("*_find_entrance.json")).read_text())
    assert out["cleaned"]["deleted"] == ["route_goto"] and out["waypoint_row_seen"] is True
