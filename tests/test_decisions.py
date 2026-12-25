"""The decision log (25 Dec, ROLES A3): what could have been chosen, what was, and how it went."""
import json
import sys
from pathlib import Path

from test_chain_resume import FakeSettings, make_chain

from jedai.harness.log import SkillLog
from jedai.harness.skill import Result
from jedai.harness.state import WorldState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import decisions  # noqa: E402

ROWS = [{"title": "Inheritance Notification", "payment": 73, "start_m": 195, "start_dir": "w", "creator": "a"},
        {"title": "Into the hot zone", "payment": 756, "start_m": 184, "start_dir": "w", "creator": "b"}]


def test_a_decision_is_two_lines_and_reads_back(tmp_path):
    t = {"now": 100.0}
    log = SkillLog(tmp_path, clock=lambda: t["now"])
    d = log.decide("which_port", ["Theed Shuttleport A", "Keren Starport"], 1, WorldState(":memory:"), why="pickup 2 km away")
    lost = log.decide("which_port", ["Theed Shuttleport A", "Keren Starport"], 0, WorldState(":memory:"))
    t["now"] = 160.0
    d.end(True, left_m=120)
    d.end(False, "too late")                                  # the first word counts
    assert lost.ended is False
    got = decisions.read(tmp_path)
    assert [g["name"] for g in got] == ["which_port"] * 2
    assert got[0]["outcome"]["ok"] and got[0]["outcome"]["secs"] == 60 and got[0]["outcome"]["left_m"] == 120
    assert got[1]["outcome"] is None
    assert decisions.label(got[0]) == "Keren Starport"
    assert "Keren Starport" in decisions.table(got)


def test_a_half_written_line_doesnt_matter(tmp_path):
    log = SkillLog(tmp_path)
    log.decide("x", ["a"], 0, WorldState(":memory:"))
    with open(log.session_dir / "decisions.jsonl", "a") as f:
        f.write('{"t": 1, "type": "outc')
    assert len(decisions.read(tmp_path)) == 1


def _deliveries(tmp_path, npc, count=1):
    chain, calls, state = make_chain(tmp_path, npc_queue=npc, held=("Inheritance Notification",))
    chain.registry.get("take_mission").fn = lambda s, **a: Result("ok", "", {"mission": dict(ROWS[0], destination_m=40,
                                                                                             destination_dir="e"), "missions": ROWS})
    chain.mission = lambda dry_run=False: chain.step("take_mission", "take one")
    FakeSettings.path = lambda self, n: tmp_path
    res = chain.deliver_many(count)
    return res, decisions.read(tmp_path / "logs"), calls


def test_which_mission_ends_with_what_it_paid(tmp_path):
    res, ds, _ = _deliveries(tmp_path, [Result("ok", "picked_up"), Result("ok", "completed", {"reward": 73})])
    assert res.ok
    m = [d for d in ds if d["name"] == "which_mission"]
    assert len(m) == 1 and m[0]["choice"] == 0 and len(m[0]["options"]) == 2
    assert m[0]["outcome"]["ok"] and m[0]["outcome"]["credits"] == 73


def test_a_mission_that_needed_a_second_go_is_still_one_decision(tmp_path):
    """Fails once, is picked up again from where it was, and is delivered."""
    res, ds, _ = _deliveries(tmp_path, [Result("ok", "picked_up"), Result("failed", "outcome_unclear"),
                                        Result("ok", "completed", {"reward": 73})])
    assert res.ok
    m = [d for d in ds if d["name"] == "which_mission"]
    assert len(m) == 1 and m[0]["outcome"]["ok"] and m[0]["outcome"]["credits"] == 73
    after = [d for d in ds if d["name"] == "after_a_failed_delivery"]
    assert len(after) == 1 and decisions.label(after[0]) == "the same mission again" and after[0]["outcome"]["ok"]


def test_a_log_that_cant_be_written_costs_nothing(tmp_path):
    log = SkillLog(tmp_path)
    (log.session_dir / "decisions.jsonl").mkdir()               # (as good as a full disk)
    log.decide("x", ["a"], 0, WorldState(":memory:")).end(True)
