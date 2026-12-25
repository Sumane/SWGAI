"""Two characters on one PC: each bot knows its own controller and its own game (jedai/procs.py)."""
import os
from pathlib import Path

import pytest

from jedai import procs


@pytest.fixture
def proc(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    root.mkdir()
    monkeypatch.setattr(procs, "PROC", root)

    def add(pid, args, comm="python", env=None, cwd=None):
        p = root / str(pid)
        p.mkdir()
        (p / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
        (p / "comm").write_text(comm[:15] + "\n")
        (p / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in (env or {}).items()))
        if cwd:
            os.symlink(cwd, p / "cwd")
    return add


def test_a_controller_is_ours_if_it_runs_our_script(proc, tmp_path):
    one, two = tmp_path / "SWGAI", tmp_path / "SWGAI-2"
    for r in (one, two):
        (r / "scripts").mkdir(parents=True)
    proc(10, ["/usr/bin/python3", str(two / "scripts" / "run_controller.py")])
    assert procs.controllers(one) == [] and procs.controllers(two) == [10]
    proc(11, ["python3", "-u", "scripts/run_controller.py"], cwd=one)                    # started by hand, in the repo
    proc(12, ["vim", str(one / "scripts" / "run_controller.py")], comm="vim")
    proc(13, ["bash", "-c", f"python {one}/scripts/run_controller.py"], comm="bash")
    assert procs.controllers(one) == [11] and procs.controllers(two) == [10]
    proc(14, ["python3", str(one / "scripts" / "go.py"), "deliver"])
    assert procs.scripts("go.py", one) == [14] and procs.scripts("go.py", two) == []


def test_a_game_is_ours_if_it_is_on_our_display(proc):
    exe = "Z:\\mnt\\storage\\Swgemu\\SWGEmu.exe"
    proc(20, [exe], comm="SWGEmu.exe", env={"DISPLAY": ":2"})
    proc(21, ["Z:\\mnt\\nvme\\Swgemu-2\\SWGEmu.exe"], comm="SWGEmu.exe", env={"DISPLAY": ":3.0", "X": "1"})
    proc(22, ["tail", "-f", "SWGEmu.exe.log"], comm="tail", env={"DISPLAY": ":2"})
    assert procs.clients(":2") == [20] and procs.clients(":3") == [21] and procs.clients(":4") == []


def test_one_game_that_doesnt_say_where_it_is_counts(proc):
    proc(30, ["SWGEmu.exe"], comm="SWGEmu.exe")
    assert procs.clients(":2") == [30]
    proc(31, ["SWGEmu.exe"], comm="SWGEmu.exe", env={"DISPLAY": ":3"})          # but never when there is a choice
    assert procs.clients(":2") == [] and procs.clients(":3") == [31]


def test_nothing_looks_for_a_bots_programs_by_name_alone():
    root = Path(__file__).resolve().parents[1]
    for f in [*root.glob("jedai/**/*.py"), *root.glob("scripts/*.py"), *root.glob("tools/*.py")]:
        assert "pgrep" not in f.read_text(errors="replace"), f


def test_a_datapad_that_doesnt_react_is_not_an_empty_one(monkeypatch, tmp_path):
    import numpy as np
    from types import SimpleNamespace as NS

    from jedai.harness.skills import datapad as dp
    pad = [("datapad", (430, 220, 520, 236)), ("waypoints", (670, 255, 720, 270)), ("data", (738, 255, 762, 270)),
           ("only show waypoints on current planet", (690, 865, 890, 880)), ("change view", (1020, 975, 1090, 990))]
    clicks = []
    runner = NS(keys=NS(click=lambda *a, **k: clicks.append(a), combo=lambda *a, **k: None, release_all=lambda: None),
                hud=NS(waypoint_reader=NS(ocr=object())), screen=NS(grab=lambda: np.zeros((1440, 2560, 3), np.uint8)))
    sk = dp.HeldMissions(runner, NS(raw={"harness": {}}), sleep=lambda s: None)
    frame = np.zeros((1440, 2560, 3), np.uint8)
    monkeypatch.setattr(sk, "_look", lambda label="": (frame, pad))
    monkeypatch.setattr(sk, "_close", lambda h: None)
    monkeypatch.setattr(sk, "_dir", lambda: tmp_path)
    monkeypatch.setattr(sk, "_anomaly", lambda *a, **k: None)
    monkeypatch.setattr(dp, "datapad_region", lambda boxes, shape: (420, 220, 1470, 1000))
    res = sk.run(None)
    assert not res.ok and res.reason == "data_tab_wont_open" and len(clicks) == 3
