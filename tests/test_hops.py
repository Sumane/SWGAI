"""24 Dec: indoors he stops, turns to face the next point, runs exactly that far and looks again;
and he knows which way he faces from his own turns, corrected by the track and the arrow."""
import math
import time

import pytest

from jedai.navigation import navigator as nav_mod
from jedai.navigation.navigator import Navigator


class Evidence:
    def __init__(self):
        self.fails = []

    def lived_in(self, n):
        return 0.0

    def add_fail(self, a, b, w=1.0):
        self.fails.append((a, b, w))
        return True

    def tally(self, a, b):
        return 1.0, 0.0


class Planner:
    resolution = 1.0

    def __init__(self):
        self.evidence = Evidence()

    def evidence_changed(self, n):
        pass


class Keys:
    def __init__(self):
        self.taps = []

    def tap(self, k, d=0.0):
        self.taps.append((k, round(d, 2)))

    def key_up(self, k):
        pass

    key_down = key_up


class Runner:
    def __init__(self):
        self.planner, self.keys, self.planner_active, self.max_speed = Planner(), Keys(), True, 5.8
        self.mounted = False


@pytest.fixture
def nav(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(nav_mod.time, "time", lambda: clock["t"])
    monkeypatch.setattr(nav_mod.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    from jedai.config import load_settings
    n = Navigator(Runner(), dict(load_settings(local_file="none.yaml").nav))
    n._node = lambda x, z: (math.floor(x), math.floor(z))
    n.heading = (1.0, 0.0)
    return n


def hop(n, pos, wp, go=1.0, side=0.0):
    """One hop towards wp: `go` = how much of it he really covers, `side` = metres sideways."""
    out = n._hop_or_run(pos, wp)
    assert out == "HOP"
    if n.hop_turn:
        n.pivot(n.hop_turn)
    d = n.hop_speed() * (n.hop_secs - n.hop_lost() - n._hop_more)
    h = n.heading
    new = (pos[0] + go * d * h[0] - side * h[1], pos[1] + go * d * h[1] + side * h[0])
    return (float(round(new[0])), float(round(new[1])))


def test_turns_first_then_goes_exactly_that_far(nav):
    p = hop(nav, (0.0, 0.0), (0.0, 4.0))
    (key, secs), = nav.r.keys.taps
    assert key == "LEFT" and secs == pytest.approx(90 / nav.turn_rate(True), abs=0.02)
    assert p == (0.0, 4.0) and nav._hop_fell_short(p) is False


def test_far_and_straight_ahead_he_just_runs(nav):
    assert nav._hop_or_run((0.0, 0.0), (12.0, 1.0)) in (0, 1, -1)
    assert nav._hop_or_run((0.0, 0.0), (0.0, 12.0)) == "PIVOT"


def test_a_long_hop_that_goes_nowhere_is_a_bump_at_once(nav):
    p = hop(nav, (0.0, 0.0), (5.0, 0.0), go=0.1)
    assert nav._hop_fell_short(p) is True


def test_one_metre_hops_into_a_wall_add_up(nav):
    hits = []
    for _ in range(5):
        hop(nav, (0.0, 0.0), (1.0, 0.0), go=0.0)
        hits.append(nav._hop_fell_short((0.0, 0.0)))
        if hits[-1]:
            break
    assert hits[-1] and 2 <= len(hits) <= 5


def test_he_learns_how_long_he_takes_to_get_going(nav):
    """The first 0.4 s of FORWARD move him nowhere (settings think 0.2). No bumps, and it learns."""
    x = 0.0
    for _ in range(25):
        assert nav._hop_or_run((float(round(x)), 0.0), (float(round(x)) + 4.0, 0.0)) == "HOP"
        x += nav.hop_speed() * max(0.0, nav.hop_secs - 0.4)
        assert nav._hop_fell_short((float(round(x)), 0.0)) is False
    assert nav.hop_lost() == pytest.approx(0.4, abs=0.08)


def test_sliding_along_a_wall_is_a_failed_move_into_the_wall(nav):
    """Aimed south-east, came out due south: the wall is to the east. The bot used to slide up and
    down such a wall for minutes, learning nothing, because it was moving."""
    s = math.sqrt(0.5)
    nav.heading = (s, -s)
    assert nav._hop_or_run((0.0, 0.0), (3.0, -3.0)) == "HOP"
    assert nav._hop_fell_short((0.0, -3.0)) is False
    f = nav.r.planner.evidence.fails
    assert f and all(b[0] - a[0] == 1 and b[1] == a[1] for a, b, _w in f)       # all due east
    assert {a[1] for a, _b, _w in f} == {-1, -2, -3} and sum(w for *_x, w in f) <= 2.0


def test_a_hop_that_only_comes_up_a_little_short_blames_nothing(nav):
    p = hop(nav, (0.0, 0.0), (5.0, 0.0), go=0.7)
    assert nav._hop_fell_short(p) is False and nav.r.planner.evidence.fails == []


def test_heading_survives_a_zigzag_of_short_hops(nav):
    """The settings' turn rate is 6% off and positions are whole metres. The old heading needed 3 m
    in a straight line to correct itself, and was 31 deg out after a dozen of these."""
    true, x, z = 0.0, 0.3, 0.2
    pos, worst = (0.0, 0.0), 0.0
    nav.update_heading(pos)
    for k in range(60):
        wp = (pos[0] + (2.0 if k % 3 else 0.0), pos[1] + (2.0 if k % 2 else -1.0))
        nav._hop_or_run(pos, wp)
        before = len(nav.r.keys.taps)
        if nav.hop_turn:
            nav.pivot(nav.hop_turn)
            key, secs = nav.r.keys.taps[before]
            true += (-1 if key == "RIGHT" else 1) * secs * nav.turn_rate(True) * 1.06
        d = nav.hop_speed() * nav._driven
        x += d * math.cos(math.radians(true))
        z += d * math.sin(math.radians(true))
        pos = (float(round(x)), float(round(z)))
        nav.update_heading(pos)
        nav._driven = nav._hop = None
        err = (math.degrees(math.atan2(nav.heading[1], nav.heading[0])) - true + 180) % 360 - 180
        worst = max(worst, abs(err))
    assert worst < 25


def test_arrow_gives_the_first_heading_when_the_target_is_known(nav):
    nav.heading, nav.known_target = None, (100.0, 0.0)
    nav._heading_from_arrow((0.0, 0.0), "E")            # it's to his right, so he faces north
    assert nav.heading[1] == pytest.approx(1.0, abs=0.01)


def test_arrow_pins_the_heading_to_its_sector(nav, monkeypatch):
    nav.known_target, nav.target_wx, nav.target_wz = (100.0, 0.0), 100.0, 0.0
    monkeypatch.setattr(nav.estimator, "confident", lambda s: True)
    nav.heading = (0.0, 1.0)                            # it thinks north, the arrow says straight ahead
    nav._check_heading_against_arrow((0.0, 0.0), "N")
    assert nav.heading == (0.0, 1.0)                    # one look could be a misread arrow
    nav._check_heading_against_arrow((0.0, 0.0), "N")
    assert math.degrees(math.atan2(nav.heading[1], nav.heading[0])) == pytest.approx(22.5, abs=1)
