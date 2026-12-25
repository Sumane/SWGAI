"""The distance, the arrow and the coordinates read off the pixels (25 Dec: "24m" had been read as 1, "74m" as 774)."""
import json
import math
import random
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import pytest

from jedai.navigation.target_estimator import Exact, TargetEstimator
from jedai.perception.hud import CoordinateReader, HudReader, Waypoint, WaypointReader
from jedai.perception.pixel_font import FONT, PixelHud, sector

FIX = Path(__file__).parent / "fixtures"
PLACES = {"hud_c1": (290, 2300), "hud_c2": (650, 2300), "hud_774": (290, 2300)}


def screen(name, fill=(40, 60, 50)):
    a = np.full((1440, 2560, 3), fill, np.uint8)
    y, x = PLACES[name]
    p, c = cv2.imread(str(FIX / f"{name}_panel.png")), cv2.imread(str(FIX / f"{name}_coords.png"))
    a[y:y + p.shape[0], x:x + p.shape[1]] = p
    a[1400:1440, :200] = c
    return a


@pytest.mark.parametrize("name, xyz, rows", [
    ("hud_c1", (5238, -192, 6712), [(318, "S"), (28, "NE")]),          # straight off the screen, two waypoints
    ("hud_c2", (-278, 28, -4620), [(48, "NW")]),                       # the second client: another layout
    ("hud_774", (4987, -192, 6790), [(74, "W")]),                      # deliver_11: this was read as 774 m
])
def test_the_real_screens(name, xyz, rows):
    p, a = PixelHud(), screen(name)
    assert p.coords(a) == xyz
    assert [(r.distance, sector(r.deg)) for r in p.rows(a)] == rows
    assert [(r.distance, sector(r.deg)) for r in p.rows(a)] == rows     # and again, from the strip it knows now
    assert p.unsure == 0


def draw(a, font, x, y, text, colour, pitch):
    for ch in text:
        if ch == "-":
            a[y + 4:y + 6, x:x + 4] = colour
            x += 6
            continue
        t = np.array([[c == "#" for c in row] for row in font[ch]])
        a[y:y + 8, x:x + t.shape[1]][t] = colour
        x += pitch


def test_never_a_wrong_number():
    """Any number on any scene: right, or nothing."""
    font, p, r, rng = json.loads(FONT.read_text()), PixelHud(), random.Random(3), np.random.default_rng(3)
    a, none = np.zeros((1440, 2560, 3), np.uint8), Counter()
    for _ in range(250):
        base = rng.integers(0, 256, 3)
        a[1380:, :260] = np.clip(base + rng.integers(-40, 40, (60, 260, 3)), 0, 255)
        a[300:330, 2440:] = np.clip(base + rng.integers(-40, 40, (30, 120, 3)), 0, 255) * r.uniform(0.2, 0.7)   # (the panel darkens it)
        want = []
        for dx in p.BOXES:
            q = a[1427:1440, 5 + dx:55 + dx]
            q[:] = (q * 0.25 + np.array([90, 80, 0]) * 0.75).astype(np.uint8)
            q[[0, -1], 1:-1] = q[1:-1, [0, -1]] = (230, 230, 90)
            v = r.choice([r.randint(-7999, 7999), r.randint(-99, 99)])
            want.append(v)
            wide = 8 * len(str(abs(v))) - 2 + 6 * (v < 0)
            draw(a, font["coords"], 5 + dx + round((49 - wide) / 2), 1430, str(v), (245, 245, 235), 8)
        d = r.choice([r.randint(0, 99), r.randint(100, 999), r.randint(1000, 15999)])
        draw(a, font["distance"], 2521 - 7 * len(str(d)), 309, str(d), (0, 255, 100), 7)
        t = np.array([[c == "#" for c in row] for row in font["m"]])
        a[309:317, 2521:2528][t] = (0, 255, 100)
        got, rows = p.coords(a), p.rows(a)
        assert got is None or list(got) == want
        assert not rows or [w.distance for w in rows] == [d]
        none["coords"] += got is None
        none["panel"] += not rows
    assert none["coords"] <= 10 and none["panel"] <= 25, none


def test_another_size_or_no_hud():
    p = PixelHud()
    assert p.coords(np.zeros((720, 1280, 3), np.uint8)) is None and p.rows(np.zeros((720, 1280, 3), np.uint8)) == []
    assert p.coords(np.zeros((1440, 2560, 3), np.uint8)) is None and p.rows(np.zeros((1440, 2560, 3), np.uint8)) == []


class OldReader(WaypointReader):
    """The models as they were: slow, and wrong about the digits."""

    def __init__(self, rows):
        self.reads, self._names, self.pixels, self.rows, self.calls = Counter(), [], PixelHud(), rows, 0

    def waypoints_by_model(self, frame, should_stop=lambda: False):
        self.calls += 1
        yield from self.rows

    def arrow_direction(self, crop):
        raise AssertionError("not needed")


def test_the_panel_says_74_whatever_the_model_reads():
    old = OldReader([Waypoint("Secret Passcodes", 774, (2430, 313), "NW", (2310, 301, 2558, 326))])
    a = screen("hud_774")
    for _ in range(6):
        (w,) = list(old.waypoints(a))
        assert (w.name, w.distance, w.arrow, w.exact) == ("Secret Passcodes", 74, "W", True) and 285 < w.deg < 300
    assert old.calls == old.NAME_READS                  # then the name is known by its look and no model runs
    assert old.reads["misread"] == 3 and old.reads["exact"] == 3


def test_a_row_the_pixels_dont_give_is_read_the_old_way():
    other = Waypoint("somewhere", 300, (2430, 700), "N", (2310, 690, 2558, 712))
    old = OldReader([Waypoint("Secret Passcodes", 74, (2430, 313), "W", (2310, 301, 2558, 326)), other])
    rows = list(old.waypoints(screen("hud_774")))
    assert [w.distance for w in rows] == [74, 300] and not rows[1].exact
    blank = OldReader([other])
    assert list(blank.waypoints(np.zeros((1440, 2560, 3), np.uint8))) == [other]


def test_coordinates_fall_back_to_the_models():
    c = CoordinateReader(None, None, None)
    c.pixels, c.read_by_model = PixelHud(), lambda frame: (1.0, 2.0, 3.0)
    assert c.read(screen("hud_c1")) == (5238, -192, 6712)
    assert c.read(np.zeros((1440, 2560, 3), np.uint8)) == (1.0, 2.0, 3.0)
    assert HudReader(c, OldReader([])).reads()["coords"] == {"exact": 1, "model": 1}


def test_one_exact_look_is_a_place():
    e = TargetEstimator(dist_sigma_m=1.5)
    e.add_sight(4987.0, 6790.0, 74, Exact(math.atan2(6754.5 - 6790, 4922 - 4987)))
    est = e.solve()
    assert math.dist(est, (4922, 6754.5)) < 1.0 and 5.0 < e.sigma_m < 12.0
    # 3 degrees out, and walking on makes it right
    e = TargetEstimator(dist_sigma_m=1.5)
    tx, tz = 4922.0, 6754.5
    for i in range(12):
        x, z = 4987.0 - 3 * i, 6790.0 + 6 * i
        off = math.radians(3.0 if i % 3 == 0 else -1.0)
        e.add((x, z), round(math.dist((x, z), (tx, tz))), bearing=Exact(math.atan2(tz - z, tx - x) + off))
    assert math.dist(e.solve(), (tx, tz)) < 2.0 and e.sigma_m < 3.0


TARGETS = [3, 4, 24, 153, 124, 6, 1, 5, 168, 77, 9, 20, 8, 0, None, None, None, None]


def _bars():
    img = cv2.imread(str(FIX / "target_bars.png"))
    for i, want in enumerate(TARGETS):
        frame = np.zeros((1440, 2560, 3), np.uint8)
        frame[:20, 2560 - img.shape[1]:] = img[20 * i:20 * (i + 1)]
        yield want, frame


def test_the_target_bar_is_read_to_the_metre():
    """25 Dec: the text reader missed 59 of 294 ("( 3m)" -> "( 30)", "(4m)" -> "( 4)", "(153m)" -> "( 1530)")."""
    hud = PixelHud()
    assert [hud.target(f) for _w, f in _bars()] == TARGETS
    assert hud.target(np.full((1440, 2560, 3), 255, np.uint8)) is None and hud.target(np.zeros((720, 1280, 3), np.uint8)) is None


def test_the_exact_distance_beats_the_text():
    from jedai.navigation.places import parse_target
    assert parse_target("target: missjon terminal( 30)") is None
    assert parse_target("target: missjon terminal( 30)", 3) == ("missjon terminal", 3)
    assert parse_target("target: 3 junk dealer( 8m)", 4) == ("junk dealer", 4)
    assert parse_target("", 12) == ("?", 12) and parse_target("target: mission terminal (2m)") == ("mission terminal", 2)
