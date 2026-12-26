"""26 Dec, deliver_29: "Iki" stood 2 m in front of him and he saw nobody."""
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from jedai.harness.skills import datapad, deliver as dmod
from jedai.perception import name_tags

FIX = Path(__file__).parent / "fixtures"


def screen(name, x, y):
    f = np.zeros((1440, 2560, 3), np.uint8)
    im = cv2.imread(str(FIX / name))
    f[y:y + im.shape[0], x:x + im.shape[1]] = im
    return f


def test_names_are_found_and_water_is_not():
    boxes = name_tags.find(screen("tag_iki.png", 820, 560))
    assert len(boxes) == 1 and abs(boxes[0][0] - 899) <= 2 and abs(boxes[0][3] - 626) <= 2
    assert name_tags.find(screen("tag_none_water.png", 1000, 0)) == []
    assert len(name_tags.find(screen("tag_trooper.png", 1660, 520))) == 1
    assert name_tags.find(np.zeros((720, 1280, 3), np.uint8)) == []


@pytest.mark.parametrize("pic, at, read, tags", [
    ("tag_iki.png", (820, 560), "Iki", [("iki", (905, 626))]),
    ("tag_iki.png", (820, 560), "", [("", (905, 626))]),              # not read: still somebody to click on
    ("tag_trooper.png", (1660, 520), "RK-404", []),                   # soldiers are left alone
])
def test_who_the_text_finder_overlooked(monkeypatch, pic, at, read, tags):
    s = dmod.MissionNpc.__new__(dmod.MissionNpc)
    s._ocr, s._evidence = (lambda: object()), (lambda *a: None)
    s.runner = NS(screen=NS(grab=lambda: screen(pic, *at)))
    whole = []

    def ocr(_o, img, *a):
        if img.shape[1] > 1000:                                      # the whole view: overlooked
            whole.append(1)
            return []
        return [(read.lower(), (0, 0, 9, 9))] if read else []
    monkeypatch.setattr(datapad, "ocr_boxes", ocr)
    got = s._read_tags()
    assert whole and [n for n, _ in got] == [n for n, _ in tags]
    assert all(abs(a[0] - b[0]) <= 3 and abs(a[1] - b[1]) <= 3 for (_n, a), (_m, b) in zip(got, tags))


def test_a_soldier_in_the_target_bar_is_never_talked_to():
    s = dmod.MissionNpc.__new__(dmod.MissionNpc)
    for name, ok in (("rk-404", False), ("tk 421", False), ("iki", True), ("ko-stafe kaubeshie", True), ("igouby sm1su", True)):
        s._target = lambda label, n=name: (n, 3)
        assert bool(s._pick("x", 3, 20)) is ok, name
