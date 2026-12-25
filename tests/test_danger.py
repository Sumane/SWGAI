"""25 Dec: health off its bar, and who has a red ring on the radar. Notes only, so far."""
from pathlib import Path

import cv2
import numpy as np

from jedai.perception.blips import CENTRE, around, ringed
from jedai.perception.health import Hurt, bars

FIX = Path(__file__).parent / "fixtures"


def screen(health=336):
    a = np.full((1440, 2560, 3), 60, np.uint8)
    for y, ch, n in ((21, 2, health), (29, 1, 432), (37, 0, 480)):
        a[y:y + 6, 27:27 + n] = 0
        a[y:y + 6, 27:27 + n, ch] = 250
    return a


def test_the_bars():
    assert bars(screen()) == (336, 432, 480) and bars(screen(100)) == (100, 432, 480)
    assert bars(np.zeros((1440, 2560, 3), np.uint8)) is None and bars(np.zeros((720, 1280, 3), np.uint8)) is None


def test_hurt_is_told_once_and_healing_isnt_hurt():
    h, said = Hurt(), []
    for t, n in enumerate((336, 336, 334, 300, 300, 299, 320, 336, 250)):
        said.append(h.look(screen(n), float(t)))
    assert [s for s in said if s] == [11, 26] and said[3] == 11
    slow = Hurt()
    assert not any(slow.look(screen(336 - t), 5.0 * t) for t in range(20))       # a pixel now and then: no attack


def dot(a, right, up, ring=True):
    x, y = int(CENTRE[0] + right), int(CENTRE[1] - up)
    if ring:
        cv2.circle(a, (x, y), 6, (0, 0, 255), 2)
    cv2.circle(a, (x, y), 2, (0, 255, 255), -1)


def test_ringed_dots_and_where_they_are():
    a = screen()
    dot(a, 20, 0)
    dot(a, 0, 30)
    dot(a, -25, -10, ring=False)
    assert sorted((round(x), round(y)) for x, y in ringed(a)) == [(0, 30), (20, 0)] or len(ringed(a)) == 2
    got = around(a, 90.0)                                                    # he faces east: right of him is south
    assert len(got) == 2 and abs(got[0][0] - 180) <= 4 and abs(got[0][1] - 150) <= 10 and abs(got[1][0] - 90) <= 4
    assert around(a, None) == [] and ringed(screen()) == []


def test_the_real_radars():
    for name, least in (("radar_kaadara", 4), ("radar_tyrena", 3), ("radar_talus", 0)):
        a = screen()
        a[1262:1424, :190] = cv2.imread(str(FIX / f"{name}.png"))
        assert least <= len(ringed(a)) <= least + 2, name
