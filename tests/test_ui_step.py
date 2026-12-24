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
    ui.procs = {"run_controller.py", "find_entrance"}
    with pytest.raises(SystemExit):
        ui.main(["key", "ENTER"])
    assert ui.sent == []
