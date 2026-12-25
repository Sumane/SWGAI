"""25 Dec, deliver_20: the chat line was open and took his keys; the PC was busy and they came late."""
import types
from pathlib import Path

import cv2
import numpy as np

from jedai.harness import chain as chmod
from jedai.perception import chat_box

FIX = Path(__file__).parent / "fixtures"


def _screen(open_, at=643):
    f = np.full((1440, 2560, 3), (102, 78, 0), np.uint8)
    if open_:
        f[1409:1422, at:at + 2] = (40, 255, 200)
    return f


def test_the_cursor_is_seen_and_nothing_else():
    assert chat_box.cursor(_screen(True)) and chat_box.cursor(_screen(True, 752)) and not chat_box.cursor(_screen(False))
    real = cv2.imread(str(FIX / "chat_lines.png"))           # off his screen: with a command half typed, empty, shut
    got = []
    for i in range(len(real) // 40):
        f = _screen(False)
        f[1396:1436, 540:900] = real[40 * i:40 * (i + 1)]
        got.append(chat_box.cursor(f))
    assert got == [True, True, False]
    grass = _screen(False)
    grass[1400:1430, 700:760] = (60, 230, 200)                # something yellow behind the glass
    assert not chat_box.cursor(grass) and not chat_box.cursor(np.zeros((720, 1280, 3), np.uint8)) and not chat_box.cursor(None)


def test_an_open_line_is_closed_and_a_closed_one_left_alone():
    state = {"open": True, "n": 0}
    keys = types.SimpleNamespace(press=lambda k: state.update(open=not state["open"], pressed=k))

    def grab():
        state["n"] += 1
        return _screen(state["open"] and state["n"] % 3 == 0)      # it blinks
    assert chat_box.close(grab, keys, sleep=lambda s: None, log=lambda t: None) is True
    assert state["pressed"] == "ENTER" and not state["open"]
    state.pop("pressed")
    assert chat_box.close(grab, keys, sleep=lambda s: None) is False and "pressed" not in state
    stuck = types.SimpleNamespace(press=lambda k: None)
    state["open"] = True
    assert chat_box.close(grab, stuck, sleep=lambda s: None, log=lambda t: None) is None


def test_a_run_waits_for_a_quiet_pc(monkeypatch):
    loads = iter([14.0, 12.0, 3.0])
    monkeypatch.setattr(chmod.os, "getloadavg", lambda: (next(loads), 0, 0), raising=False)
    monkeypatch.setattr(chmod.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(chmod, "stop_file", lambda: False)
    said = []
    ch = types.SimpleNamespace(say=said.append)
    assert chmod.Chain.wait_for_a_quiet_pc(ch, sleep=lambda s: None) == 30.0 and len(said) == 1
