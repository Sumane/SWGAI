"""The radar's ring as a compass (25 Dec). Pictures: the bottom left corner of five real screens; the number in the name is
the bearing, checked by eye against the triangle on the ring."""
import math
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from jedai.navigation.navigator import Navigator
from jedai.perception.radar import RadarCompass

PICS = sorted((Path(__file__).parent / "data" / "radar").glob("*.png"))


def _screen(pic, h=1440):
    frame = np.zeros((1440, 2560, 3), np.uint8)
    im = cv2.imread(str(pic))
    frame[1270:1440, 0:170] = im
    return frame if h == 1440 else cv2.resize(frame, (int(2560 * h / 1440), h), interpolation=cv2.INTER_AREA)


def _off(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


@pytest.mark.parametrize("pic", PICS, ids=lambda p: p.stem)
def test_reads_the_way_he_faces(pic):
    want = float(pic.stem.split("_")[1])
    assert _off(RadarCompass().read(_screen(pic)), want) < 1.0
    assert _off(RadarCompass().read(_screen(pic, 720)), want) < 3.0          # half size, as the run pictures are


def test_turning_the_ring_turns_the_reading():
    """Turn the picture about the ring's middle by 30 degrees: north moves clockwise, so he faces 30 further left."""
    f = _screen(PICS[0])
    r = RadarCompass()
    m = cv2.getRotationMatrix2D(r.centre, -30.0, 1.0)                        # (cv2: positive = anticlockwise)
    turned = cv2.warpAffine(f, m, (f.shape[1], f.shape[0]))
    assert _off(r.read(turned), r.read(f) - 30.0) < 1.5


def test_no_radar_no_reading_and_the_place_stays():
    r, rng = RadarCompass(), np.random.default_rng(1)
    for f in (np.zeros((1440, 2560, 3), np.uint8), rng.integers(0, 255, (1440, 2560, 3), np.uint8), np.zeros((2, 2, 3), np.uint8), None):
        assert r.read(f) is None
    assert r.centre == (87.5, 1351.0) and r.read(_screen(PICS[0])) is not None


def test_found_a_few_pixels_beside():
    f = np.roll(_screen(PICS[1]), (4, 4), axis=(0, 1))
    r = RadarCompass()
    assert [r.read(f) for _ in range(3)] == [None] * 3                       # three misses are nothing yet
    assert _off(r.read(f), float(PICS[1].stem.split("_")[1])) < 2.5 and r.centre != (87.5, 1351.0)


def test_a_covered_ring_doesnt_move_it():
    """25 Dec, Kaadara: a plant half over the ring moved the centre by 2 px, and later headings came out backwards."""
    r = RadarCompass()
    hidden = _screen(PICS[0])
    hidden[1255:1440, 0:95] = (20, 90, 20)
    assert r.read(hidden) is None and r.centre == (87.5, 1351.0)
    assert r.read(_screen(PICS[1])) is not None
    for _ in range(6):
        r.read(hidden)
    assert r.centre == (87.5, 1351.0) and _off(r.read(_screen(PICS[1])), float(PICS[1].stem.split("_")[1])) < 2.5


def _nav(yaw, rate=60.0):
    """A character who turns `rate` deg/s although the bot thinks 42."""
    st, taps = {"b": yaw}, []

    def tap(key, secs):
        taps.append((key, secs))
        st["b"] = (st["b"] + (1 if key == "RIGHT" else -1) * rate * secs) % 360.0
    n = Navigator.__new__(Navigator)
    n.cfg = {"right_turn_sign": -1}
    n.r = NS(keys=NS(tap=tap, key_up=lambda k: None), mounted=False, rec=None,
             true_heading=lambda: (math.sin(math.radians(st["b"])), math.cos(math.radians(st["b"]))))
    n._heading_buffer, n._idle, n._prev_pos = [], 0.0, None
    n.mounted_ = False
    return n, st, taps


def test_a_turn_ends_where_it_was_meant_to(monkeypatch):
    monkeypatch.setattr(Navigator, "mounted", property(lambda self: False))
    n, st, taps = _nav(10.0)
    n.face(n.r.true_heading())
    n.pivot(1, 90.0)                                        # at 60 deg/s that alone ends at 139
    assert _off(st["b"], 100.0) <= 4.0 and [t[0] for t in taps][:2] == ["RIGHT", "LEFT"]
    assert _off(math.degrees(math.atan2(*n.heading)), st["b"]) < 0.1


def test_without_a_radar_he_reckons_as_before(monkeypatch):
    monkeypatch.setattr(Navigator, "mounted", property(lambda self: False))
    n, st, taps = _nav(0.0)
    n.heading, n.r.true_heading = (0.0, 1.0), lambda: None
    n.pivot(1, 90.0)
    assert len(taps) == 1 and _off(math.degrees(math.atan2(*n.heading)), 90.0) < 0.1
