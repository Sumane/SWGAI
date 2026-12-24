"""
Stuck or not, judged on the time really spent driving (24 Dec audit). Of 71 stucks on 2 Dec, 42 came
with under 2 of the last 6 s driven, 8 while it ran freely in a circle; all were saved as walls.
"""
import math

import pytest

from jedai.config import load_settings
from jedai.navigation import navigator as nav_mod
from test_navigator import FakeRunner


class Bot:
    """Feeds _drive_tick a made-up walk: whole-metre positions, uneven ticks."""

    def __init__(self, nav, monkeypatch):
        self.nav, self.t = nav, 1000.0
        nav.r.max_speed, nav.r.mounted = 5.4, False
        nav.r.player = [0, 0, 0]
        nav._drive_last = None
        nav.last_waypoint = (0.0, 1000.0)
        monkeypatch.setattr(nav_mod.time, "time", lambda: self.t)
        self.x = self.z = self.y = 0.0

    def go(self, secs, v=5.4, ang=0.0, turn=0.0, climb=0.0, dt=0.4):
        """Drive for secs at v m/s, bearing ang (0 = +z), turning turn deg/s. First verdict or None."""
        end, a = self.t + secs, math.radians(ang)
        k = 0
        while self.t < end - 1e-9:
            step = dt * (0.7 if k % 2 else 1.3)
            k += 1
            self.t += step
            a += math.radians(turn) * step
            self.x += v * step * math.sin(a)
            self.z += v * step * math.cos(a)
            self.y += climb * step
            self.nav.r.player = [round(self.x), round(self.y), round(self.z)]
            verdict = self.nav._drive_tick((float(round(self.x)), float(round(self.z))), self.t, True)
            if verdict:
                return verdict
        return None

    def pivot(self, deg):
        self.t += deg / 42.0
        self.nav.note_idle(deg / 42.0 + 0.6)


@pytest.fixture
def bot(tmp_path, monkeypatch):
    nav = nav_mod.Navigator(FakeRunner(tmp_path), load_settings(local_file="none.yaml").nav)
    return Bot(nav, monkeypatch)


def test_turning_on_the_spot_is_not_being_stuck(bot):
    for _ in range(8):                             # half of all the time spent turning
        assert bot.go(2.0) is None
        bot.pivot(100)


def test_a_scan_is_not_being_stuck(bot):
    assert bot.go(3.0) is None
    bot.t += 9.0
    bot.nav.note_idle(9.0 + 0.6)
    assert bot.go(3.0) is None


def test_running_into_something_is(bot):
    assert bot.go(4.0) is None
    t0 = bot.t
    assert bot.go(6.0, v=0.0) == "stopped"
    assert bot.t - t0 <= 2.6


def test_turning_into_a_wall_is(bot):
    assert bot.go(3.0) is None
    bot.pivot(90)
    assert bot.go(6.0, v=0.0) == "stopped"


def test_turning_again_and_again_against_a_wall_is_still_caught(bot):
    got = None
    for _ in range(5):
        got = got or bot.go(1.2, v=0.0)
        bot.pivot(60)
    assert got == "stopped"


@pytest.mark.parametrize("v,climb", [(1.0, 0.0), (1.4, 0.0), (1.0, -0.5), (0.8, 0.5), (0.6, 0.6)])
@pytest.mark.parametrize("dt", [0.15, 0.4, 1.0])
def test_slow_ground_is_not_a_wall(bot, v, climb, dt):
    """Marc: walking slowly up a hill was read as a blocked cell. Flat and downhill still were."""
    assert bot.go(4.0, dt=dt) is None
    assert bot.go(14.0, v=v, climb=climb, dt=dt) is None


def test_running_round_in_circles_is_told_apart_from_a_wall(bot):
    assert bot.go(20.0, v=3.6, turn=100.0) == "circling"


def test_shuffling_along_something_is_grinding(bot):
    got = None
    for k in range(12):
        got = got or bot.go(1.0, v=1.6, ang=90 if k % 2 else 270)
    assert got in ("grinding", "stopped")


@pytest.mark.parametrize("metres,slow", [(4.0, False), (1.2, True)])
def test_hopping_is_not_slow_ground(bot, metres, slow):
    """24 Dec 18:30: 0.8 s of running every 2.7 s read as 25% speed. 78 cells of flat floor in Keren
    and Coronet were filed as slow ground, and he set off on a hillside zig-zag in the hall."""
    nav, seen = bot.nav, []
    nav.last_waypoint = (200.0, 0.0)
    for k in range(12):
        t, pos = 1000.0 + 2.7 * k, (round(metres * k, 0), 0.0)
        nav._driven = 0.8
        nav._note_motion(pos, t)
        seen.append(nav._slow_progress(t))
        nav._drive_tick(pos, t, True)
    assert any(seen) is slow
