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

    def add_fail(self, a, b, w=1.0, sure=False):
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


def fails(nav):
    return [(a, b, w) for a, b, w in nav.r.planner.evidence.fails]


def test_sliding_blames_the_step_that_failed_and_the_wall(nav):
    """Aimed south-east, came out due south: he never made the first step south-east, and where he
    ended the wall is to the east. The bot used to slide up and down such a wall for minutes."""
    s = math.sqrt(0.5)
    nav.heading = (s, -s)
    assert nav._hop_or_run((0.0, 0.0), (4.0, -4.0)) == "HOP"
    nav._hop_fell_short((0.0, -2.0))
    f = fails(nav)
    assert ((0, 0), (1, -1), 1.0) in f
    assert any(a == (0, -2) and b[0] == 1 and w == 1.0 for a, b, w in f)
    assert len(f) == 2


def test_the_west_door_loop(nav):
    """24 Dec, live: from A=(-129,-4718) one metre south, pushed east to B=(-128,-4718); from B
    south-west 2.8 m, pushed back to A. 25 times. Both planned steps must get dearer."""
    nav.heading = (0.0, -1.0)
    A, B = (-129.0, -4718.0), (-128.0, -4718.0)
    assert nav._hop_or_run(A, (-129.0, -4719.0)) == "HOP"
    assert nav._hop_fell_short(B) is False
    assert ((-129, -4718), (-129, -4719), 0.5) in fails(nav)
    nav.heading = (-math.sqrt(0.5), -math.sqrt(0.5))
    assert nav._hop_or_run(B, (-130.0, -4720.0)) == "HOP"
    assert nav._hop_fell_short(A) is False
    f = fails(nav)
    assert ((-128, -4718), (-129, -4719), 1.0) in f         # the step he planned and never made
    assert ((-129, -4718), (-130, -4719), 1.0) in f         # and the thing he slid along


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


def test_arrow_pins_the_heading_to_its_sector(nav):
    """With the estimator as it really is on a goto: no readings, never confident. This test used to
    fake that part, and so didn't notice that the check never ran live."""
    nav.known_target, nav.target_wx, nav.target_wz = (100.0, 0.0), 100.0, 0.0
    assert not nav.estimator.confident(50.0)
    nav.heading = (0.0, 1.0)                            # it thinks north, the arrow says straight ahead
    nav._check_heading_against_arrow((0.0, 0.0), "N")
    assert nav.heading == (0.0, 1.0)                    # one look could be a misread arrow
    nav._check_heading_against_arrow((0.0, 0.0), "N")
    assert math.degrees(math.atan2(nav.heading[1], nav.heading[0])) == pytest.approx(22.5, abs=1)


def test_the_arrow_also_counts_close_by(nav):
    """24 Dec, Yavin 4: 3 m from the spot he hopped 50-80 deg off for 3 min, and the arrow, which
    said so every time, wasn't looked at within 8 m."""
    ang = lambda: math.degrees(math.atan2(nav.heading[1], nav.heading[0]))
    nav.known_target, nav.target_wx, nav.target_wz = (3.0, 0.0), 3.0, 0.0
    nav.heading = (math.cos(math.radians(79.0)), math.sin(math.radians(79.0)))
    for _ in range(2):
        nav._check_heading_against_arrow((0.0, 0.0), "N")
    assert 35.0 < ang() < 55.0
    nav.heading = (math.cos(math.radians(45.0)), math.sin(math.radians(45.0)))
    for _ in range(4):                                  # this could be the whole metres: leave it
        nav._check_heading_against_arrow((0.0, 0.0), "N")
    assert ang() == pytest.approx(45.0, abs=0.1)


def test_pushed_sideways_is_a_slide_even_if_he_got_forward(nav):
    """24 Dec 16:52, Coronet hall, both ways of the loop between a wall to the north and one to the
    south: half of each hop went the right way, so neither was called a failure."""
    r = math.sqrt(0.5)
    nav.heading = (r, r)
    assert nav._hop_or_run((-84.0, -4686.0), (-82.0, -4684.0)) == "HOP"
    nav._hop_fell_short((-81.0, -4687.0))
    f = fails(nav)
    assert ((-84, -4686), (-83, -4685), 1.0) in f                       # the step he planned
    assert any(a == (-81, -4687) and b[1] == -4686 for a, b, w in f)    # and the wall to the north
    n = len(f)
    nav.heading = (-r, -r)
    assert nav._hop_or_run((-81.0, -4687.0), (-82.0, -4688.0)) == "HOP"
    nav._hop_fell_short((-83.0, -4686.0))
    assert ((-81, -4687), (-82, -4688)) in [(a, b) for a, b, w in fails(nav)[n:]]


def test_a_metre_off_at_the_end_of_a_long_hop_is_no_slide(nav):
    nav.heading = (1.0, 0.0)
    assert nav._hop_or_run((0.0, 0.0), (5.0, 0.0)) == "HOP"
    assert nav._hop_fell_short((5.0, 1.0)) is False and fails(nav) == []


def test_the_same_short_hop_missing_twice_is_a_wall(nav):
    """24 Dec 17:48, Coronet hall: (-96,-4732) to (-97,-4731), north-west along a wall. He came out
    at (-96,-4731) every time, went back south and tried again."""
    r = math.sqrt(0.5)
    nav.heading = (-r, r)
    assert nav._judge_hop((-96.0, -4732.0), (-96.0, -4731.0), 1.42)         # once: rounding
    assert fails(nav) == []
    assert not nav._judge_hop((-96.0, -4732.0), (-96.0, -4731.0), 1.42)
    assert ((-96, -4732), (-97, -4731), 1.0) in fails(nav)
    n = len(fails(nav))
    assert nav._judge_hop((-96.0, -4732.0), (-97.0, -4731.0), 1.42)         # it works after all
    assert nav._judge_hop((-96.0, -4732.0), (-96.0, -4731.0), 1.42) and len(fails(nav)) == n


def test_a_long_hop_that_slides_past_its_cell_twice_is_a_bump(nav):
    """25 Dec, simulator, a closed room: aimed 4 m north-east into a wall cell he slid past it, most of the hop "along",
    and got the same plan again for 11 minutes."""
    r = math.sqrt(0.5)
    nav.heading = (r, r)
    n = len(fails(nav))
    for ends in ((3.0, 2.0), (3.0, 2.0)):                       # aimed at (3, 3), came out one cell below it
        nav._judge_hop((0.0, 0.0), ends, 3 * math.sqrt(2))
    assert [(a, b) for a, b, _w in fails(nav)[n:]] == [((2, 2), (3, 3))]
    nav._judge_hop((0.0, 0.0), (3.0, 3.0), 3 * math.sqrt(2))
    assert len(fails(nav)) == n + 1
