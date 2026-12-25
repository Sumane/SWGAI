"""tools/legs.py: what a run folder says about a walk."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import legs  # noqa: E402


def _run(folder, events, xs):
    folder.mkdir()
    (folder / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + '\n{"t": 9, "ki')      # (cut off)
    (folder / "ticks.jsonl").write_text("\n".join(json.dumps({"t": i, "pos": [x, 0]}) for i, x in enumerate(xs)))


def test_a_walk_and_the_table(tmp_path):
    _run(tmp_path / "a", [{"t": 0, "kind": "known_way", "used": True, "straight": 90, "new": 9}, {"t": 5, "kind": "stuck"},
                          {"t": 40, "kind": "end", "result": "arrived"}], [0, 50, 40, 90])
    _run(tmp_path / "b", [], [0, 30])
    a, b = legs.walk(tmp_path / "a"), legs.walk(tmp_path / "b")
    assert (a["result"], a["straight"], a["walked"], a["secs"], a["stops"], a["known"], a["new"]) == ("arrived", 90, 110, 40, 1, True, 9)
    assert b["result"] == "cut off" and not b["known"]
    text = legs.table([a, b])
    assert "known ways: 1 of 1 arrived, median 1 stops" in text and "new ground: 0 of 1 arrived" in text
    (tmp_path / "c").mkdir()
    assert legs.walk(tmp_path / "c") is None
