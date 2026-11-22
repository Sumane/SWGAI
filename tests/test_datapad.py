"""22 Nov (note s9): destroy the disabled vehicle's control device via the datapad."""

from jedai.harness.skills.datapad import confirm_says_vehicle, vehicle_item, vehicle_tab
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
