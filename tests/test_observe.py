"""The snapshot a decision is made on (CAPABILITIES 5.1)."""
import json
from types import SimpleNamespace as NS

import numpy as np

from jedai.harness import observe as O
from jedai.harness.state import WorldState


def _frame(health=334, action=430, mind=479):
    f = np.full((1440, 2560, 3), 120, np.uint8)
    for (y, colour), n in zip(O.BAR_ROWS.values(), (health, action, mind)):
        f[y - 2:y + 3, 28:28 + n] = colour
    return f


def _rig(monkeypatch, boxes=(), rows=(), coords=(-4839, 6, 4158), chat=("you have entered theed.",)):
    monkeypatch.setattr(O, "ocr_boxes", lambda ocr, frame: list(boxes))
    monkeypatch.setattr(O, "read_chat_lines", lambda frame, ocr, region: list(chat))
    hud = NS(waypoint_reader=NS(ocr=object()), read_coords=lambda f: coords, waypoints=lambda f, stop: list(rows))
    settings = NS(planet="naboo", raw={"harness": {"screen_regions": {"chat": [0, 0, 1, 1]}}})
    runner = NS(s=settings, hud=hud, screen=NS(grab=_frame), should_stop=lambda: False, mounted=False,
                navigator=NS(heading=(1.0, 0.0)))
    return runner, settings


def test_one_look_at_the_mission_terminal(monkeypatch):
    rows = [NS(name="into the hot zone", distance=189, arrow="NE")]
    boxes = [("target:", (1935, 2, 1975, 12)), ("mission terminal(3m)", (2425, 2, 2535, 14)), ("datapad", (427, 227, 493, 239))]
    runner, settings = _rig(monkeypatch, boxes, rows)
    s = WorldState(":memory:")
    s.set("mission_resume", {"title": "into the hot zone", "leg": "destination"})
    s.set("missions", [{"title": "into te hot zone", "payment": 84, "start_m": 189, "destination_m": 106}])
    o = O.observe(runner, s)
    assert o["pos"] == [-4839.0, 4158.0] and o["height"] == 6.0 and o["facing"] == 90 and not o["dead"]
    assert o["nearest_port"]["port"] == "Theed Spaceport" and o["nearest_port"]["metres"] < 30
    assert o["panel"] == [{"name": "into the hot zone", "metres": 189, "arrow": "NE"}]
    assert o["target"] == {"name": "mission terminal", "metres": 3} and o["windows"] == ["datapad"]
    assert o["bars"] == {"health": 1.0, "action": 1.0, "mind": 1.0}
    assert o["mission"]["phase"] == "picked_up" and o["mission"]["payment"] == 84 and o["unread"] == []
    json.dumps(o)
    text = O.say(o)
    assert "Theed Spaceport" in text and "take it to the destination" in text and "not read" not in text


def test_bars_against_the_longest_seen(monkeypatch):
    runner, _ = _rig(monkeypatch)
    s = WorldState(":memory:")
    O.observe(runner, s)
    runner.screen.grab = lambda: _frame(health=167)
    assert O.observe(runner, s)["bars"] == {"health": 0.5, "action": 1.0, "mind": 1.0}
    assert s.get("bars_full")["health"] == 334


def test_what_cannot_be_read_is_said_and_the_rest_stands(monkeypatch):
    runner, _ = _rig(monkeypatch, coords=(None, None, None))
    runner.hud.waypoints = lambda f, stop: 1 / 0
    runner.screen.grab = lambda: np.full((1440, 2560, 3), 120, np.uint8)      # a window has darkened the screen
    o = O.observe(runner, WorldState(":memory:"))
    assert o["pos"] is None and o["panel"] == [] and {"pos", "height", "panel", "nearest_port"} <= set(o["unread"])
    assert o["bars"] == {"health": None, "action": None, "mind": None} and o["chat"] and o["mission"] is None
    assert "position not read" in O.say(o)


def test_the_clone_window_means_dead(monkeypatch):
    boxes = [("clone activated", (900, 400, 1100, 420)), ("closest cloning facility", (900, 500, 1100, 515)),
             ("pre-designated facility", (900, 560, 1100, 575))]
    runner, _ = _rig(monkeypatch, boxes)
    o = O.observe(runner, WorldState(":memory:"))
    assert o["dead"] and "clone" in o["windows"] and "DEAD" in O.say(o)


def test_a_crashed_client_is_said(tmp_path):
    """25 Dec 03:16: the first live look described the plaza behind Wine's crash box, and not the box."""
    from jedai.harness.observe import open_windows
    boxes = [("The program SWGEmu.exe has encountered a serious", (190, 180, 490, 194)), ("problem and needs to close.", (190, 194, 400, 208))]
    assert open_windows([(t.lower(), b) for t, b in boxes]) == ["crash_box"]
