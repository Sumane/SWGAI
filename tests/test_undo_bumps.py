"""tools/undo_bumps.py takes a run's bumps back out, and nothing else (24 Dec)."""
import importlib.util
from pathlib import Path

import pytest

from jedai.navigation.grid_db import NavDatabase
from jedai.navigation.move_evidence import MoveEvidence

SPEC = importlib.util.spec_from_file_location("undo_bumps", Path(__file__).parents[1] / "tools" / "undo_bumps.py")


def test_undo_takes_off_only_what_the_run_added(tmp_path):
    m = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(m)
    path = str(tmp_path / "nav.db")
    ev = MoveEvidence(NavDatabase(path, resolution=1), "corellia", 1)
    ev.add_pass((0, 0), (1, 0), 2.0)
    ev.add_fail((0, 0), (1, 0), 1.0)        # an older, real bump
    ev.add_fail((0, 0), (1, 0), 0.5)        # the bad run's
    moves = [((0, 0), (1, 0), 0.5)]
    fresh = lambda: MoveEvidence(NavDatabase(path, resolution=1), "corellia", 1).tally((0, 0), (1, 0))  # noqa: E731
    m.undo(path, "corellia", 1, moves, apply=False)
    assert fresh() == pytest.approx((1.5, 2.0))
    m.undo(path, "corellia", 1, moves, apply=True)
    assert fresh() == pytest.approx((1.0, 2.0))


def test_only_from_when_the_heading_went_wrong(tmp_path):
    m = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(m)
    ev = '{"t": %s, "kind": "move_fail", "frm": [%d, 0], "to": [%d, 0], "weight": 1.0}'
    (tmp_path / "events.jsonl").write_text("\n".join([ev % (150.0, 1, 2), ev % (219.1, 5, 6)]))
    assert m.bumps(tmp_path, 197.0) == [((5, 0), (6, 0), 1.0)]
    assert len(m.bumps(tmp_path)) == 2
