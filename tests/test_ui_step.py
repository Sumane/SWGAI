"""tools/ui_step.py: one hand-driven click/key at a time, scaled from the saved picture (24 Dec)."""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

SPEC = importlib.util.spec_from_file_location("ui_step", Path(__file__).parents[1] / "tools" / "ui_step.py")


@pytest.fixture
def ui(monkeypatch, tmp_path):
    m = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(m)
    import jedai.config as config
    from jedai.control.keys import KeyClient
    from jedai.perception.screen import Screen

    m.sent, m.procs = [], {"run_controller.py"}
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(Screen, "grab", lambda self: np.zeros((1440, 2560, 3), np.uint8))
    monkeypatch.setattr(KeyClient, "send", lambda self, payload, **k: m.sent.append(payload))
    monkeypatch.setattr("jedai.perception.mouse_mode.pointer_mode", lambda f: True)
    monkeypatch.setattr(m, "running", lambda p: any(x in p for x in m.procs))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    return m


def test_click_is_scaled_to_the_screen_and_a_picture_saved(ui, tmp_path, capsys):
    ui.main(["click", "640", "360"])
    assert [(s["cmd"], s["x"], s["y"]) for s in ui.sent] == [("CLICK", 1280, 720)]
    path = Path(capsys.readouterr().out.strip())
    assert path.exists() and tmp_path in path.parents
    import cv2
    assert cv2.imread(str(path)).shape[:2] == (720, 1280)


def test_shot_sends_nothing(ui):
    ui.main(["shot"])
    assert ui.sent == []


def test_refuses_off_picture_clicks_and_a_running_bot(ui):
    with pytest.raises(SystemExit):
        ui.main(["click", "2000", "360"])
    ui.procs = {"run_controller.py", "find_entrance.py"}
    with pytest.raises(SystemExit):
        ui.main(["key", "ENTER"])
    assert ui.sent == []


WORDS = [("select next option", (0, 0, 40, 20)), ("Next", (2400, 1400, 2500, 1420))]


def test_run_does_a_sequence_and_prefers_the_exact_word(ui, monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "read_words", lambda img: WORDS)
    ui.main(["run", "text:next", "type:Some Name", "wait:1", "key:ENTER"])
    assert [s["cmd"] for s in ui.sent] == ["CLICK", "TYPE", "PRESS"]
    assert (ui.sent[0]["x"], ui.sent[0]["y"]) == (2450, 1410)
    assert (tmp_path / "data/live/ui_step/steps.txt").read_text().splitlines()[0] == "text:next"


def test_run_stops_at_text_that_is_not_there(ui, monkeypatch):
    monkeypatch.setattr(ui, "read_words", lambda img: WORDS)
    with pytest.raises(SystemExit, match="not on the screen"):
        ui.main(["run", "text:create", "key:ENTER"])
    assert ui.sent == []


def test_a_bad_step_means_nothing_is_sent(ui):
    with pytest.raises(SystemExit):
        ui.main(["run", "key:ENTER", "clik:1,2"])
    assert ui.sent == []


def test_hold_keeps_a_key_down(ui, monkeypatch):
    monkeypatch.setattr(ui, "read_words", lambda img: WORDS)
    ui.main(["run", "hold:RIGHT,2"])
    assert (ui.sent[0]["cmd"], ui.sent[0]["key"], ui.sent[0]["duration"]) == ("TAP", "RIGHT", 2.0)
    with pytest.raises(SystemExit):
        ui.main(["run", "hold:RIGHT,60"])


def test_combo_holds_the_keys_together(ui, monkeypatch):
    monkeypatch.setattr(ui, "read_words", lambda img: WORDS)
    ui.main(["run", "combo:CTRL,o"])
    assert (ui.sent[0]["cmd"], ui.sent[0]["keys"]) == ("TAP_MULTI", ["CTRL", "o"])
