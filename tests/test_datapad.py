"""22 Nov (note s9): destroy the disabled vehicle's control device via the datapad."""

from jedai.harness.skills.datapad import _destroy_text, confirm_says_vehicle, vehicle_item, vehicle_tab
from jedai.harness.state import WorldState


class _Settings:
    raw = {"harness": {"datapad_keys": ["CTRL", "d"]}}


class _Runner:
    def __init__(self):
        self.hud = None


class _Keys:
    def __init__(self):
        self.pressed, self.combos, self.clicks = [], [], []

    def press(self, k):
        self.pressed.append(k)

    def combo(self, *a):
        self.combos.append(a)

    def click(self, *a):
        self.clicks.append(a)


def _skill():
    from jedai.harness.skills.datapad import DestroyVehicle
    r = _Runner()
    r.keys = _Keys()
    return DestroyVehicle(r, _Settings())


REGION = (1000, 500, 1900, 1200)      # x0, y0, x1, y1 at 2560x1440


def test_vehicle_tab_finds_vehicles_intangibles_data():
    boxes = [("Vehicles", (1010, 505, 1090, 525)),
             ("Waypoints", (1100, 505, 1200, 525)),
             ("Data", (1210, 505, 1260, 525))]
    assert vehicle_tab(boxes, REGION, 1440) is not None
    # a label in the grid (below the tab row) is not a tab
    boxes = [("Vehicles", (1010, 700, 1090, 720))]
    assert vehicle_tab(boxes, REGION, 1440) is None
    assert vehicle_tab([], REGION, 1440) is None


def test_vehicle_item_matches_the_control_device():
    boxes = [("swoop", (1050, 800, 1110, 830)),
             ("badge_coronet", (1200, 800, 1350, 830)),
             ("Ithorian Clotheset", (1050, 900, 1250, 930)),
             ("Speederbike", (1400, 800, 1520, 830))]
    out = vehicle_item(boxes, REGION, ["swoop", "speeder"])
    labels = [t for t, _ in out]
    assert "swoop" in labels and "Speederbike" in labels
    assert "Ithorian Clotheset" not in labels
    # tab-row text is not an item
    assert vehicle_item([("swoop", (1050, 510, 1110, 530))], REGION, ["swoop"]) == []
    assert vehicle_item(boxes, REGION, ["jalath"]) == []


def test_confirm_says_vehicle():
    assert confirm_says_vehicle("Really destroy swoop?", ["swoop"])
    assert confirm_says_vehicle("really destroy Speederbike?", ["swoop", "speeder"])
    assert not confirm_says_vehicle("Really destroy badge_coronet?", ["swoop"])
    assert not confirm_says_vehicle("", ["swoop"])


def test_destroy_vehicle_survives_the_radial_zoom_write():
    """22 Nov (note s13.1): the radial OCR dump was written with json(...) - calling
    the module - so every run died at the first radial. Stub the frames and the OCR,
    run the whole radial branch, and the dump file must be valid JSON."""
    import json as _json
    import numpy as np

    from jedai.harness.skills.datapad import DestroyVehicle

    # swoop at (1050..1110, 800..830) -> centre (1080, 815); the "Destroy" radial
    # option is read at full-frame centre (1190, 855): 110 right / 40 down, in range.
    PAD = [("datapad", (1000, 500, 1060, 520)),
           ("Vehicles", (1010, 505, 1090, 525)),
           ("swoop", (1050, 800, 1110, 830))]
    CONFIRM = [("really destroy swoop?", (1150, 900, 1450, 925)),
               ("yes", (1300, 930, 1360, 950)),
               ("no", (1180, 930, 1240, 950))]
    CLEAN = [("datapad", (1000, 500, 1060, 520))]

    class _Ocr:
        def readtext(self, img, detail=1, paragraph=False):
            # only the radial's zoom crop (520x520 at 2x -> 1040x1040) has text
            if img.shape[:2] == (1040, 1040):
                box = [[710, 580], [770, 580], [770, 620], [710, 620]]
                return [(box, "Destroy", 0.9)]
            return []

    class _Skill(DestroyVehicle):
        _LOOKS = {"pad": PAD, "radial": [], "confirm": CONFIRM, "after_yes": CLEAN, "close": CLEAN, "escape": []}

        def _look(self, label="look"):
            return np.zeros((1440, 2560, 3), np.uint8), self._LOOKS.get(label, [])

    r = _Runner()
    r.keys = _Keys()
    r.hud = type("H", (), {"waypoint_reader": type("W", (), {"ocr": _Ocr()})})()
    sk = _Skill(r, _Settings(), sleep=lambda s: None)
    res = sk.run(None, force=True)
    assert res.status == "ok" and res.data.get("destroyed") == "swoop"
    dumps = sorted(sk._dir().glob("*_radial_zoom.json"))
    assert dumps, "no radial zoom dump was written"
    zoom = _json.loads(dumps[-1].read_text())
    assert any(t == "destroy" for t, _ in zoom)


def test_destroy_text_reads_the_easyocr_variants():
    """22 Nov 18:02 (anomaly 20261122_175118): the radial's 'Destroy' option was read as
    '2) destoy' - no 'r' - so the plain stem list missed it and the blind spot-click
    fallback took over."""
    assert _destroy_text("Destroy")
    assert _destroy_text("2) destoy")          # the real misread, from the anomaly zoom
    assert _destroy_text("destory")
    assert not _destroy_text("Drive")
    assert not _destroy_text("Vehicle Control Centre")
    assert not _destroy_text("Disposed")


def test_destroy_vehicle_accepts_an_immediate_dispose_without_a_dialog():
    """22 Nov 18:02 (anomaly 20261122_175118): the dispose applied with NO confirm dialog -
    the row just grew a 'Disposed' button, visible only in the zoom crop. The run must
    report ok instead of confirm_mismatch, and it must click the OCR'd option (which this
    radial opened ABOVE the row: dy negative) rather than the blind spot."""
    import numpy as np
    from jedai.harness.skills.datapad import DestroyVehicle

    # swoop row at (1050..1110, 800..830) -> centre (1080, 815); zoom crop = 820..1340, 555..1075 @2x
    PAD = [("datapad", (1000, 500, 1060, 520)),
           ("Vehicles", (1010, 505, 1090, 525)),
           ("swoop", (1050, 800, 1110, 830))]

    class _Ocr:
        def readtext(self, img, detail=1, paragraph=False):
            if img.shape[:2] == (1040, 1040):
                return [([[660, 400], [740, 400], [740, 440], [660, 440]], "2) destoy", 0.7),   # full-frame centre (1170, 765): dx +90, dy -50
                        ([[620, 630], [700, 630], [700, 670], [620, 670]], "Disposed", 0.8)]     # full-frame centre (1150, 880)
            return []

    class _Skill(DestroyVehicle):
        _LOOKS = {"pad": PAD, "radial": [], "confirm": [], "after_yes": [], "close": [], "escape": []}

        def _look(self, label="look"):
            return np.zeros((1440, 2560, 3), np.uint8), self._LOOKS.get(label, [])

    r = _Runner()
    r.keys = _Keys()
    r.hud = type("H", (), {"waypoint_reader": type("W", (), {"ocr": _Ocr()})})()
    sk = _Skill(r, _Settings(), sleep=lambda s: None)
    res = sk.run(None, force=True)
    assert res.status == "ok" and res.data.get("destroyed") == "swoop"
    assert res.data.get("immediate") is True
    # the OCR'd option was clicked (centre 1170,765), not the blind +82/+58 spot
    assert (1170, 765) in [tuple(c) for c in r.keys.clicks]
    assert (1080 + 82, 815 + 58) not in [tuple(c) for c in r.keys.clicks]


def test_destroy_vehicle_accepts_the_chat_line_when_the_row_stays_listed():
    """22 Nov 20:1x (anomaly 20261122_195520): after Yes the server chat read
    'you have destroyed speederbike swoop' while the disposed row stayed listed -
    the skill failed still_listed on the list check. The chat line is the
    authority: ok with confirmed_by='chat', no 'Disposed' marker needed."""
    import numpy as np
    from jedai.harness.skills.datapad import DestroyVehicle

    PAD = [("datapad", (1000, 500, 1060, 520)),
           ("Vehicles", (1010, 505, 1090, 525)),
           ("swoop", (1050, 800, 1110, 830))]
    CONFIRM = [("really destroy swoop?", (1150, 900, 1450, 925)),
               ("yes", (1300, 930, 1360, 950)),
               ("no", (1180, 930, 1240, 950))]
    # the row is STILL listed after Yes, but the chat confirms the destroy
    AFTER = [("datapad", (1000, 500, 1060, 520)),
             ("swoop", (1050, 800, 1110, 830)),
             ("you have destroyed swoop (vehicle control device)", (1065, 239, 1331, 253))]

    class _Ocr:
        def readtext(self, img, detail=1, paragraph=False):
            return []   # no 'Disposed' button anywhere: the chat line must carry it

    class _Skill(DestroyVehicle):
        _LOOKS = {"pad": PAD, "radial": [], "confirm": CONFIRM,
                  "after_yes": AFTER, "close": [], "escape": []}

        def _look(self, label="look"):
            return np.zeros((1440, 2560, 3), np.uint8), self._LOOKS.get(label, [])

    r = _Runner()
    r.keys = _Keys()
    r.hud = type("H", (), {"waypoint_reader": type("W", (), {"ocr": _Ocr()})})()
    sk = _Skill(r, _Settings(), sleep=lambda s: None)
    res = sk.run(None, force=True)
    assert res.status == "ok" and res.data.get("destroyed") == "swoop"
    assert res.data.get("confirmed_by") == "chat"


def test_destroy_vehicle_reads_the_disposed_marker_anywhere_in_the_grid():
    """22 Nov 20:1x (anomaly 20261122_195520): the 'Disposed!' button sits inside
    the grid, far from the clicked row (19:55: bottom-right corner; the row zoom
    misses it). No chat line was read this time, so the whole-grid zoom must
    find the marker and the run must report ok, not still_listed."""
    import numpy as np
    from jedai.harness.skills.datapad import DestroyVehicle

    PAD = [("datapad", (1000, 500, 1060, 520)),
           ("Vehicles", (1010, 505, 1090, 525)),
           ("swoop", (1050, 800, 1110, 830))]
    CONFIRM = [("really destroy swoop?", (1150, 900, 1450, 925)),
               ("yes", (1300, 930, 1360, 950)),
               ("no", (1180, 930, 1240, 950))]
    AFTER = [("datapad", (1000, 500, 1060, 520)),
             ("swoop", (1050, 800, 1110, 830))]   # row still listed, no chat line

    class _Ocr:
        def readtext(self, img, detail=1, paragraph=False):
            h, w = img.shape[:2]
            if w >= 1500 and h >= 1000:  # the whole-grid zoom (~1800x1211), not the 1040x1040 row zoom
                return [([[1700, 1150], [1780, 1150], [1780, 1190], [1700, 1190]], "Disposed", 0.8)]
            return []

    class _Skill(DestroyVehicle):
        _LOOKS = {"pad": PAD, "radial": [], "confirm": CONFIRM,
                  "after_yes": AFTER, "close": [], "escape": []}

        def _look(self, label="look"):
            return np.zeros((1440, 2560, 3), np.uint8), self._LOOKS.get(label, [])

    r = _Runner()
    r.keys = _Keys()
    r.hud = type("H", (), {"waypoint_reader": type("W", (), {"ocr": _Ocr()})})()
    sk = _Skill(r, _Settings(), sleep=lambda s: None)
    res = sk.run(None, force=True)
    assert res.status == "ok" and res.data.get("destroyed") == "swoop"
    assert res.data.get("confirmed_by") is None


def test_destroy_vehicle_still_fails_when_neither_chat_nor_marker_confirms():
    """22 Nov 20:1x: 'still listed' with NO chat line and NO 'Disposed' marker
    anywhere (row zoom or grid zoom) is a real failure - the device may be
    intact and the run must back out."""
    import numpy as np
    from jedai.harness.skills.datapad import DestroyVehicle

    PAD = [("datapad", (1000, 500, 1060, 520)),
           ("Vehicles", (1010, 505, 1090, 525)),
           ("swoop", (1050, 800, 1110, 830))]
    CONFIRM = [("really destroy swoop?", (1150, 900, 1450, 925)),
               ("yes", (1300, 930, 1360, 950)),
               ("no", (1180, 930, 1240, 950))]
    AFTER = [("datapad", (1000, 500, 1060, 520)),
             ("swoop", (1050, 800, 1110, 830))]

    class _Ocr:
        def readtext(self, img, detail=1, paragraph=False):
            return []

    class _Skill(DestroyVehicle):
        _LOOKS = {"pad": PAD, "radial": [], "confirm": CONFIRM,
                  "after_yes": AFTER, "close": [], "escape": []}

        def _look(self, label="look"):
            return np.zeros((1440, 2560, 3), np.uint8), self._LOOKS.get(label, [])

    r = _Runner()
    r.keys = _Keys()
    r.hud = type("H", (), {"waypoint_reader": type("W", (), {"ocr": _Ocr()})})()
    sk = _Skill(r, _Settings(), sleep=lambda s: None)
    res = sk.run(None, force=True)
    assert res.status == "failed" and res.reason == "still_listed"
    assert "still_listed" in sk.anomalies


def test_preconditions_refuse_without_the_disabled_flag():
    sk = _skill()
    s = WorldState(":memory:")
    assert sk.preconditions(s) == "vehicle_not_disabled"
    s.set("vehicle_disabled", {"since": 123.0})
    assert sk.preconditions(s) is None
    s.set("mounted", True)
    assert sk.preconditions(s) == "mounted"
    s.set("mounted", False)
    assert sk.preconditions(s, force=True) is None
    s2 = WorldState(":memory:")
    assert sk.preconditions(s2, force=True) is None


# --- 25 Dec: a delivery stopped before its first step, four tries in a row -------------------------
CONFIRM = [("really destroy badge_", (1143, 699, 1283, 717)), ("theed", (1287, 701, 1329, 715)),
           ("falls", (1333, 701, 1365, 715)), ("bottom", (1369, 701, 1419, 715)),
           ("badge_theed_falls", (2345, 309, 2439, 323)), ("no", (1197, 724, 1211, 736))]
PREFIXES = ["badge_", "route_", "bot_"]


def test_the_box_names_what_goes_not_the_label():
    """The icon of badge_theed_falls_bottom was found by its second line, "bott"."""
    from jedai.harness.skills.datapad import asked_name, is_own_name
    assert asked_name(CONFIRM) == "badge_ theed falls bottom"
    assert is_own_name(asked_name(CONFIRM), PREFIXES)


def test_a_waypoint_of_someone_else_is_never_own():
    from jedai.harness.skills.datapad import asked_name, is_own_name
    for name in ("Bottom of the falls", "botanical garden", "Routes", "Badges here", "", "home"):
        assert not is_own_name(name, PREFIXES), name
    assert asked_name([("really destroy bottom", (1143, 699, 1283, 717)), ("falls ?", (1287, 701, 1329, 715))]) == "bottom falls"
    assert not is_own_name("bot_goal_1", PREFIXES, keep=["bot_goal_1"])


def test_an_anomaly_takes_only_this_runs_pictures(tmp_path):
    """25 Dec: 150 pictures since 7 November went along every time, 60 MB on a disk with 2 GB left."""
    import os
    import time
    from jedai.harness.skills.datapad import step_files
    for name, age in (("01_old.jpg", 40 * 86400), ("02_now.jpg", 5), ("reads.txt", 5)):
        (tmp_path / name).write_text("x")
        os.utime(tmp_path / name, (time.time() - age,) * 2)
    assert [f.name for f in step_files(tmp_path)] == ["02_now.jpg"]


def test_an_anomaly_only_takes_this_runs_pictures(tmp_path):
    """25 Dec 14:20: "03_blocked3.jpg" in the folder was half an hour old and from another street."""
    import os
    import time
    from jedai.harness.skills.datapad import step_files
    now = time.time()
    for name, age in (("01_name_tags.jpg", 110), ("03_blocked3.jpg", 1700), ("07_npc_follow.png", 100),
                      ("01_find_panel0.jpg", 85), ("01_look0.png", 83), ("02_look0.png", 80), ("14_not_reached.jpg", 1)):
        (tmp_path / name).write_text("x")
        os.utime(tmp_path / name, (now - age, now - age))
    assert [f.name for f in step_files(tmp_path)] == ["01_find_panel0.jpg", "01_look0.png", "02_look0.png", "14_not_reached.jpg"]
    assert step_files(tmp_path / "nothing") == []
