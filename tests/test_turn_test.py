"""tools/turn_test.py: turn rate from whole-metre HUD positions (24 Dec)."""
import importlib.util
import math
import random
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("turn_test_tool", Path(__file__).parents[1] / "tools" / "turn_test.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


@pytest.mark.parametrize("rate,v", [(42, 5.4), (100, 5.4), (30, 5.8)])
@pytest.mark.parametrize("cw", [True, False])
def test_recovers_the_turn_rate(rate, v, cw):
    random.seed(3)
    r, t, track = v / math.radians(rate), 0.0, []
    while t < 12:
        t += random.uniform(0.15, 0.45)
        a = math.radians(rate) * t * (-1 if cw else 1)
        p = (t, float(round(-65 + r * math.cos(a))), float(round(-4681 + r * math.sin(a))))
        if not track or p[1:] != track[-1][1:]:
            track.append(p)
    got = M.analyse(track)
    assert got["ok"] and got["clockwise"] is cw
    assert got["turn_deg_s"] == pytest.approx(rate, rel=0.05)
    assert got["speed_m_s"] == pytest.approx(v, rel=0.12)


def test_a_straight_line_is_not_a_circle():
    assert M.analyse([(k * 0.3, 0.0, float(k)) for k in range(30)])["ok"] is False


def test_bend_between_two_runs():
    north = [(0, 0.0, 0.0), (1, 0.0, 5.0), (2, 0.0, 10.0)]
    east = [(5, 0.0, 10.0), (6, 5.0, 10.0), (7, 10.0, 10.0)]
    assert M.bend(north, east) == (90.0, 10.0, 10.0)          # a right turn is +
    assert M.bend(east, north)[0] == -90.0


def test_hop_fit_finds_the_speed_and_the_slow_start():
    rows = [(t, float(round(max(0.0, 5.1 * (t - 0.15))))) for t in (0.2, 0.4, 0.6, 0.8, 1.0, 1.4)]
    v, lost = M.fit_hops(rows)
    assert v == pytest.approx(5.1, rel=0.15) and lost == pytest.approx(0.15, abs=0.12)
    assert M.fit_hops([(0.2, 0.0), (0.4, 0.0)]) == (None, None)


def test_hop_test_runs_against_a_character(monkeypatch):
    class Clock:
        t = 0.0
    monkeypatch.setattr(M.time, "time", lambda: Clock.t)
    monkeypatch.setattr(M.time, "sleep", lambda s: setattr(Clock, "t", Clock.t + s))

    class Keys:
        x, way = 0.0, 1

        def tap(self, k, duration=0.0):
            Clock.t += duration + 0.05
            if k == "FORWARD":
                self.x += self.way * 5.1 * duration
            else:
                self.way = -self.way

    class R:
        cfg, keys = {"standing_turn_deg_s": 43.0}, Keys()
        should_stop = staticmethod(lambda: False)

        def read_position(self):
            Clock.t += 0.1
            return (float(round(self.keys.x)), 0.0)
    got = M.hop_test(R())
    assert got["speed_m_s"] == pytest.approx(5.1, rel=0.12) and len(got["hops"]) == 12
