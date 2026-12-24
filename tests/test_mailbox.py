"""tools/mailbox.py: the agent <-> Claude mailbox (24 Dec)."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("mailbox_tool", Path(__file__).parents[1] / "tools" / "mailbox.py")


@pytest.fixture
def m():
    mod = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(mod)
    return mod


@pytest.fixture
def box(tmp_path):
    (tmp_path / "to_agent").mkdir()
    return tmp_path


def test_messages_come_once_each_and_in_order(m, box):
    (box / "to_agent" / "002.md").write_text("second\nEND\n")
    (box / "to_agent" / "001.md").write_text("first\nEND\n")
    assert "first" in m.wait(box, 0)[1]
    assert "second" in m.wait(box, 0)[1]
    assert m.wait(box, 0) == (m.TIMEOUT, None)


def test_a_half_written_message_waits(m, box):
    (box / "to_agent" / "001.md").write_text("fir")
    assert m.wait(box, 0)[0] == m.TIMEOUT
    (box / "to_agent" / "001.md").write_text("first\nEND")
    assert m.wait(box, 0)[0] == 0


def test_stop_wins(m, box):
    (box / "to_agent" / "001.md").write_text("first\nEND")
    (box / "STOP").write_text("")
    assert m.wait(box, 0) == (m.STOPPED, None)


def test_send_numbers_up_and_ends_properly(m, box):
    assert m.send(box, "hello").name == "001.md"
    p = m.send(box, "again\nEND\n")
    assert p.name == "002.md" and m.complete(p) and p.read_text().count("END") == 1
