"""25 Dec, deliver_26: "route_mission" read as "117m". A paid delivery counted as failed, another was given up 3 m from its NPC."""
import types
from pathlib import Path

import cv2
import numpy as np
import pytest

from jedai.harness.skills import deliver as dmod
from jedai.navigation.runner import NavigationRunner
from jedai.perception.hud import Waypoint
from jedai.perception.pixel_font import PixelHud

FIX = Path(__file__).parent / "fixtures"


def screen(name):
    a = np.full((1440, 2560, 3), 40, np.uint8)
    a[290:380, 2290:2560] = cv2.imread(str(FIX / f"{name}.png"))
    return a


def test_the_colour_on_the_real_panels():
    h, a, b = PixelHud(), screen("panel_lost"), screen("panel_done")
    assert [(r.distance, h.is_mission(a, r)) for r in h.rows(a)] == [(242, False), (244, False), (3, True)]
    assert [(r.distance, h.is_mission(b, r)) for r in PixelHud().rows(b)] == [(2, False)]


def rows(*what):
    return [Waypoint(n, d, (0, 0), "N", exact=True, mission=m) for n, d, m in what]


def npc(shown):
    s = dmod.MissionNpc.__new__(dmod.MissionNpc)
    s.sleep = lambda t: None
    s._evidence = lambda *a: None
    s.runner = types.SimpleNamespace(screen=types.SimpleNamespace(grab=lambda: None), should_stop=lambda: False,
                                     hud=types.SimpleNamespace(waypoints=lambda f, stop: rows(*shown)))
    return s


@pytest.mark.parametrize("shown, d", [
    ([("117m", 242, False), ("117m", 244, False), ("Klog Recording! gule Horn", 3, True)], 3),   # it stood there: 3 m
    ([("117m", 233, False)], "gone"),                                                              # paid: only his own is left
    ([("Private business", 233, False)], "gone"),
    ([("117m", 233, None)], 233),                                                                  # colour not known: as before
])
def test_the_mission_on_the_panel_by_its_colour(shown, d):
    s = npc(shown)
    assert s.panel_dist("solo kloo-horn recording!") == d
    if d == "gone":
        s.runner.chat_since = lambda m: ["mission complete! your reward of 66 has been placed in your bank account."]
        out = s._outcome("chemical melts", 2, 0, "destination")
        assert out["result"] == "completed" and out["reward"] == 66


def test_he_walks_after_the_orange_one():
    r = NavigationRunner.__new__(NavigationRunner)
    seen = [{"name": "117m", "distance": 233, "mission": False}, {"name": "Klog gule Horn", "distance": 90, "mission": True}]
    r.scan_for_waypoints = lambda: seen
    r.mission_walk = True
    got = r.choose_waypoint("solo kloo-horn recording!", expect_dist=233)
    assert got["distance"] == 90 and got["name"] == "solo kloo-horn recording!"
    r.mission_walk = False                                              # to a terminal: as before
    assert r.choose_waypoint("117m", expect_dist=233)["distance"] == 233
