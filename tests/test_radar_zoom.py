"""The radar's own zoom buttons (harness/radar_zoom.py)."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from jedai.harness import radar_zoom as rz


def _world(tmp_path, monkeypatch, start=512, closest=64, deaf=False):
    st = {"r": start, "clicks": []}

    def click(x, y, button="left"):
        st["clicks"].append((x, y))
        if not deaf:
            st["r"] = max(closest, st["r"] // 2) if (x, y) == rz.PLUS else min(1024, st["r"] * 2)
    monkeypatch.setattr(rz, "read_range", lambda ocr, frame: st["r"])
    runner = NS(keys=NS(click=click, release_all=lambda: None), hud=NS(), read_position=lambda: (5110.0, 6665.0),
                facing=lambda f=None: 123.4, screen=NS(grab=lambda: np.zeros((1440, 2560, 3), np.uint8)))
    return runner, NS(raw={"game": {"planet": "naboo"}}, path=lambda n: tmp_path), st


def test_every_range_and_back(tmp_path, monkeypatch):
    runner, settings, st = _world(tmp_path, monkeypatch)
    got = rz.look(runner, settings, sleep=lambda s: None, say=lambda m: None, folder=tmp_path / "r")
    assert got["ranges"] == [512, 256, 128, 64] and got["left_at"] == 512 and st["r"] == 512
    assert sorted(p.name for p in (tmp_path / "r").iterdir()) == ["128m.png", "256m.png", "512m.png", "64m.png", "info.json", "screen.jpg"]


def test_it_can_stay_close(tmp_path, monkeypatch):
    runner, settings, st = _world(tmp_path, monkeypatch)
    assert rz.look(runner, settings, leave=64, sleep=lambda s: None, say=lambda m: None)["left_at"] == 64 and st["r"] == 64


def test_buttons_that_do_nothing(tmp_path, monkeypatch):
    runner, settings, st = _world(tmp_path, monkeypatch, deaf=True)
    got = rz.look(runner, settings, leave=64, sleep=lambda s: None, say=lambda m: None)
    assert got["ranges"] == [512] and got["left_at"] == 512 and len(st["clicks"]) <= 6


@pytest.mark.parametrize("text, metres", [("512 m", 512), ("5l2 m", 512), ("64 m", 64), ("Coronet", None), ("37 m", None)])
def test_the_label(monkeypatch, text, metres):
    monkeypatch.setattr(rz, "ocr_boxes", lambda ocr, img: [(text.lower(), (0, 0, 1, 1))])
    assert rz.read_range(object(), np.zeros((1440, 2560, 3), np.uint8)) == metres


def test_a_missed_read_keeps_clicking(tmp_path, monkeypatch):
    """26 Dec 06:40: zoom_to stopped on the first None read and left the radar at an unknown
    zoom. A miss is the OCR, not the radar: keep going by the last range read."""
    runner, settings, st = _world(tmp_path, monkeypatch, start=32, closest=32)
    seq = iter([32, None, None, 64, 128, 256, 512])
    monkeypatch.setattr(rz, "read_range", lambda ocr, frame: next(seq, 512))
    assert rz.zoom_to(runner, 512, sleep=lambda s: None, say=lambda m: None) == 512
    assert st["clicks"] == [rz.MINUS] * 6          # six clicks out of 32 m, through the two misses


def test_a_label_that_cant_be_read_is_undone(tmp_path, monkeypatch):
    runner, settings, st = _world(tmp_path, monkeypatch, closest=1)
    monkeypatch.setattr(rz, "read_range", lambda ocr, frame: None)
    got = rz.look(runner, settings, sleep=lambda s: None, say=lambda m: None)
    assert got["left_at"] is None and st["r"] == 512
