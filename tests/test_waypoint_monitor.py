"""2 Dec: switch the on-screen waypoint monitor back on (Options > Misc) when a waypoint exists
but the HUD shows no rows; put the setting back if the click didn't bring rows."""
import types

import numpy as np

from jedai.harness.skills import hud_monitor as hm


class Keys:
    def __init__(self, game):
        self.game, self.log = game, []

    def combo(self, *k, duration=0.08):
        self.log.append(("combo",) + k)
        if k == ("CTRL", "o"):
            self.game.options = True

    def click(self, x, y, button="left"):
        self.log.append(("click", x, y))
        g = self.game
        if not g.options:
            return
        if abs(x - 300) < 40 and abs(y - 100) < 20:
            g.tab = "misc"
        elif g.tab == "misc" and abs(x - g.box[0]) < 15 and abs(y - g.box[1]) < 15:
            g.monitor_on = not g.monitor_on
        elif abs(x - 2400) < 40 and abs(y - 1350) < 20:
            g.options, g.tab = False, None

    def press(self, k, state=None):
        self.log.append(("press", k))
        if k == "ESC":
            self.game.options, self.game.tab = False, None


class Game:
    def __init__(self, monitor_on, row=True, box=(538, 180), label=True):
        self.monitor_on, self.row, self.box, self.label = monitor_on, row, box, label
        self.options, self.tab = False, None

    def boxes(self):
        if not self.options:
            return []
        b = [("misc", (280, 90, 320, 110)), ("done", (2370, 1340, 2430, 1360))]
        if self.tab == "misc":
            if self.label:
                b.append(("onscreen waypoint monitor", (560, 170, 800, 190)))
            b.append(("show arrows to waypoints onscreen", (560, 210, 860, 230)))
        return b


def _runner(game):
    class Hud:
        waypoint_reader = types.SimpleNamespace(ocr="fake")

        def waypoints(self, frame, stop):
            on = game.monitor_on and game.row and not game.options
            return [types.SimpleNamespace(name="route_goto")] if on else []

    return types.SimpleNamespace(
        keys=Keys(game), hud=Hud(), should_stop=lambda: False,
        screen=types.SimpleNamespace(grab=lambda: np.zeros((1440, 2560, 3), np.uint8)))


def _settings(**h):
    return types.SimpleNamespace(raw={"harness": h})


def _run(game, tmp_path, monkeypatch, h=None, **kw):
    monkeypatch.setattr(hm, "ROOT", tmp_path)
    import jedai.harness.skills.datapad as dp
    monkeypatch.setattr(dp, "ocr_boxes", lambda ocr, img, *a: game.boxes())
    r = _runner(game)
    return hm.ensure_waypoint_monitor(r, _settings(**(h or {})), sleep=lambda s: None, **kw), r


def test_monitor_already_on_does_nothing(tmp_path, monkeypatch):
    g = Game(monitor_on=True)
    res, r = _run(g, tmp_path, monkeypatch)
    assert res["via"] == "already" and r.keys.log == []


def test_monitor_off_is_switched_on_and_verified(tmp_path, monkeypatch):
    g = Game(monitor_on=False)
    res, r = _run(g, tmp_path, monkeypatch)
    assert res == {"ok": True, "via": "toggled_on", "detail": "measured"}
    assert g.monitor_on and not g.options                 # Options closed again with Done


def test_click_falls_back_to_the_label_when_the_measured_spot_is_off(tmp_path, monkeypatch):
    """Different resolution/layout: the measured fraction isn't on the label's line; click just
    left of the label instead (box at label x1 - 1.2 x height)."""
    g = Game(monitor_on=False, box=(536, 180))
    res, r = _run(g, tmp_path, monkeypatch, h={"waypoint_monitor_box": [0.9, 0.9]})
    assert res["ok"] and res["detail"] == "label"


def test_no_rows_after_click_puts_the_setting_back(tmp_path, monkeypatch):
    """The row really isn't there (or the click hit something else): click again so the
    setting is as found, log an anomaly."""
    g = Game(monitor_on=True, row=False)
    res, r = _run(g, tmp_path, monkeypatch)
    assert not res["ok"] and g.monitor_on                 # toggled off, then back on
    assert list((tmp_path / "data" / "live" / "anomalies").glob("*no_rows_after_toggle"))


def test_options_without_misc_tab_closes_and_reports(tmp_path, monkeypatch):
    g = Game(monitor_on=False)
    g.boxes = lambda: []
    res, r = _run(g, tmp_path, monkeypatch)
    assert not res["ok"] and ("press", "ESC") in r.keys.log and not g.options


def test_the_arrows_line_is_never_taken_for_the_monitor():
    boxes = [("show arrows to waypoints onscreen", (0, 0, 10, 10))]
    assert hm.monitor_label(boxes) is None
    assert hm.monitor_label(boxes + [("onscreen waypoint monitor", (1, 1, 2, 2))]) == (1, 1, 2, 2)



# what the OCR made of the tabs on 24 Dec 23:38 (2560x1440), Graphics open
TABS_2338 = [("options", (399, 79, 459, 91)), ("show help", (921, 85, 977, 99)), ("graphics", (520, 106, 562, 114)),
             ("grapnics_", (436, 114, 478, 122)), ("errain", (440, 142, 476, 150)), ("souno", (442, 170, 472, 178)),
             ("combat", (438, 198, 478, 206)), ("chat", (445, 225, 475, 237)), ("chat color", (431, 251, 487, 265)),
             ("alatt", (442, 282, 472, 290)), ("afk", (447, 309, 471, 321)), ("interface", (433, 337, 485, 349)),
             ("conbols", (437, 365, 481, 377)), ("hisc", (446, 394, 470, 402)), ("cancel", (123, 475, 157, 487))]


def test_the_misc_tab_is_found_when_it_reads_hisc():
    shape = (1440, 2560, 3)
    x, y = hm.misc_tab(TABS_2338, shape)
    assert abs(x - 458) <= 3 and abs(y - 398) <= 3
    x, y = hm.misc_tab([t for t in TABS_2338 if t[0] != "hisc"], shape)      # not read at all: below Controls
    assert abs(x - 458) <= 4 and abs(y - 398) <= 5
    assert hm.misc_tab([], shape) is None
    assert hm.misc_tab([("chat", (445, 1225, 475, 1237)), ("combat", (900, 198, 950, 206))], shape) is None


def test_done_is_clicked_even_when_it_reads_wone(tmp_path, monkeypatch):
    """24 Dec 23:50: he ticked the box, closed Options with ESC, and ESC is Cancel: the monitor stayed off."""
    g = Game(monitor_on=False)
    read = g.boxes
    g.boxes = lambda: [("wone", (910, 1174, 936, 1182)) if t == "done" else (t, b) for t, b in read()]
    opened_with = {}

    class ClientKeys(Keys):
        def combo(self, *k, duration=0.08):
            super().combo(*k)
            opened_with["on"] = g.monitor_on

        def click(self, x, y, button="left"):
            if g.options and abs(x - 923) < 20 and abs(y - 1178) < 10:       # Done
                self.log.append(("done",))
                g.options, g.tab = False, None
            else:
                super().click(x, y, button)

        def press(self, k, state=None):
            if k == "ESC" and g.options:                                      # Cancel
                g.monitor_on = opened_with["on"]
            super().press(k, state)
    monkeypatch.setitem(globals(), "Keys", ClientKeys)
    res, r = _run(g, tmp_path, monkeypatch)
    assert res["ok"] and g.monitor_on and not g.options and ("done",) in r.keys.log
