from types import SimpleNamespace as NS

import numpy as np

from jedai.harness import tour as t

HUD = [("Theed Spaceport", (2300, 380, 2500, 400))]
INV = [("INVENTORY", (400, 200, 600, 225)), ("Cash 1,200", (400, 900, 560, 925)), ("Bank 34,600", (400, 940, 580, 965)),
       ("Stim Pack", (420, 300, 540, 325))]


def _world(tmp_path, monkeypatch, closes_with):
    """closes_with: which key closes the inventory again."""
    st, pressed = {"open": False}, []

    def combo(*k):
        pressed.append("+".join(k))
        if k[-1] == "i":
            st["open"] = not st["open"] if closes_with == "same" or not st["open"] else st["open"]

    def press(k):
        pressed.append(k)
        if closes_with == "ESC":
            st["open"] = False
    runner = NS(keys=NS(combo=combo, press=press, release_all=lambda: None), hud=NS(waypoint_reader=NS(ocr=object())),
                screen=NS(grab=lambda: np.zeros((1440, 2560, 3), np.uint8)))
    monkeypatch.setattr(t, "ocr_boxes", lambda ocr, frame: HUD + (INV if st["open"] else []))
    settings = NS(raw={"harness": {}}, path=lambda n: tmp_path)
    return runner, settings, pressed, st


def test_opens_looks_and_closes(tmp_path, monkeypatch):
    runner, settings, pressed, st = _world(tmp_path, monkeypatch, "same")
    got = t.tour(runner, settings, sleep=lambda s: None, say=lambda m: None)
    assert [g["window"] for g in got] == ["inventory", "character", "skills"]
    assert got[0]["opened"] and got[0]["closed"] and not got[1]["opened"] and not st["open"]
    assert "Bank 34,600" in [ln["text"] for ln in got[0]["lines"]] and (tmp_path / "live" / "tour" / "inventory.jpg").exists()


def test_escape_when_the_key_doesnt_close_it(tmp_path, monkeypatch):
    runner, settings, pressed, st = _world(tmp_path, monkeypatch, "ESC")
    got = t.tour(runner, settings, sleep=lambda s: None, say=lambda m: None)
    assert got[0]["closed"] and "ESC" in pressed


def test_a_window_that_wont_close_ends_the_tour(tmp_path, monkeypatch):
    runner, settings, pressed, st = _world(tmp_path, monkeypatch, "never")
    got = t.tour(runner, settings, sleep=lambda s: None, say=lambda m: None)
    assert len(got) == 1 and got[0]["closed"] is False
