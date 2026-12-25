"""Turns on the spot, checked on the radar (navigation/turning.py), and the short walks that use it."""
import math

from jedai.navigation.route import RouteFollower
from jedai.navigation.turning import turn_by, wrap


class Body:
    """Turns at its own rate, whatever the settings think, and walks where it faces."""

    def __init__(self, bearing=0.0, rate=42.0, swapped=False, seen=True, pos=(0.0, 0.0), speed=5.0):
        self.b, self.rate, self.swapped, self.seen = bearing, rate, swapped, seen
        self.pos, self.speed, self.taps, self.t = list(pos), speed, [], 0.0

    def tap(self, key, secs):
        self.taps.append((key, round(secs, 2)))
        self.t += secs
        if key in ("LEFT", "RIGHT"):
            sign = (1 if key == "RIGHT" else -1) * (-1 if self.swapped else 1)
            self.b = (self.b + sign * self.rate * secs) % 360
        else:
            d = self.speed * secs * (1 if key == "FORWARD" else -0.5)
            self.pos[0] += d * math.sin(math.radians(self.b))
            self.pos[1] += d * math.cos(math.radians(self.b))

    def facing(self):
        return self.b if self.seen else None

    def read(self):
        return round(self.pos[0]), round(self.pos[1])

    def sleep(self, s):
        self.t += s

    def clock(self):
        return self.t


def test_a_slow_turn_is_made_up():
    me = Body(bearing=350, rate=28)                       # two thirds of what the settings say
    got = turn_by(me, 60, rate=42, facing=me.facing, sleep=me.sleep)
    assert abs(got - 60) <= 6 and abs(wrap(me.b - 50)) <= 6 and len(me.taps) in (2, 3)


def test_a_turn_too_far_is_taken_back():
    me = Body(rate=63)
    turn_by(me, -90, rate=42, facing=me.facing, sleep=me.sleep)
    assert abs(wrap(me.b + 90)) <= 6 and me.taps[0][0] == "LEFT" and me.taps[1][0] == "RIGHT"


def test_six_times_sixty_is_once_round():
    me = Body(rate=30)
    seen = []
    for _ in range(6):
        seen.append(me.b)
        turn_by(me, 60, rate=42, facing=me.facing, sleep=me.sleep)
    gaps = sorted(seen) + [min(seen) + 360]
    assert max(b - a for a, b in zip(gaps, gaps[1:])) < 75


def test_without_a_radar_it_is_one_timed_turn():
    me = Body(seen=False)
    assert turn_by(me, 60, rate=42, facing=me.facing, sleep=me.sleep) is None and me.taps == [("RIGHT", 1.43)]
    me = Body()
    assert turn_by(me, -60, rate=42) is None and me.taps == [("LEFT", 1.43)]


def test_keys_the_wrong_way_round_are_left_to_turn_check():
    me = Body(swapped=True)
    assert turn_by(me, 60, rate=42, facing=me.facing, sleep=me.sleep) == -60 and len(me.taps) == 1


def test_half_a_turn():
    me = Body(rate=44)
    assert abs(turn_by(me, 180, rate=42, facing=me.facing, sleep=me.sleep) - 180) < 10


def walk(me, pts, **kw):
    f = RouteFollower(me.read, me, turn_rate_deg_s=42, sleep=me.sleep, clock=me.clock, **kw)
    return f.follow(pts), f


def test_a_recorded_walk_goes_straight_off_the_right_way():
    pts = [(0, 0), (0, -6), (0, -12), (8, -12), (16, -12)]
    me = Body(bearing=20, rate=30)
    (how, _), f = walk(me, pts, facing_fn=me.facing, facing_tol_deg=6)
    assert how == "arrived"
    assert max(p[1] for p in f.track) <= 0                   # not one step the wrong way first
    blind = Body(bearing=20, rate=30)
    (how, _), g = walk(blind, pts)
    assert how == "arrived" and me.t < blind.t and max(p[1] for p in g.track) > 0
