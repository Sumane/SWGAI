"""25 Dec: running along a wall pushing into it (navigation/wall_feel.py, off by default)."""
import math

from jedai.navigation.wall_feel import Wall


def go(wall, points, heading, t0=0.0, step=0.25):
    h, said = (math.sin(math.radians(heading)), math.cos(math.radians(heading))), []
    for i, p in enumerate(points):
        said.append(wall.add((round(p[0]), round(p[1])), h, t0 + i * step))
    return said


def test_held_while_he_slides_and_free_where_the_wall_ends():
    w = Wall((0.0, 1.0), (1.0, 0.0))                       # a wall to the north, he runs east, facing 65 degrees
    said = go(w, [(x, 0.0) for x in range(12)], 65.0)
    assert True in said and False not in said and abs(w.n[1] - 1.0) < 0.05
    assert w.held and all(p[1] == 0.0 for p in w.held)
    held = len(w.held)
    on = [(11 + 0.9 * i, 0.42 * i) for i in range(1, 12)]   # past the end of it: where he faces is where he goes
    said = go(w, on, 65.0, t0=5.0)
    assert said[-1] is False and w.free >= 2
    assert max(p[0] for p in w.held) <= 14 and len(w.held) - held <= 9


def test_nothing_is_said_while_he_turns():
    w = Wall((0.0, 1.0), (1.0, 0.0))
    for i in range(10):
        a = math.radians(20.0 + 12.0 * i)
        assert w.add((i, 0), (math.sin(a), math.cos(a)), 0.25 * i) is None
    assert not w.held


# -- 26 Dec: one hand on the wall till he is out (Hand) -------------------------------------------------------------------
import math

import jedai.navigation.wall_feel as wf


class _Room:
    """He, the mouse and the clock, in a world given by hit(x, z). Slides along walls like the game."""

    def __init__(self, monkeypatch, hit, at, yaw):
        self.hit, self.x, self.z, self.yaw, self.t, self.fwd, self.r = hit, at[0], at[1], yaw, 1000.0, False, self
        self.keys = self.mouse_look = self
        self.cfg, self.track = {"right_turn_sign": -1}, [at]
        monkeypatch.setattr(wf.time, "time", lambda: self.t)
        monkeypatch.setattr(wf.time, "sleep", self._run)

    def _run(self, secs):
        self.t += secs
        left = 5.4 * secs if self.fwd else 0.0
        while left > 0:
            for deg in (0, 15, -15, 30, -30, 45, -45, 60, -60, 75, -75):
                a, st = self.yaw + math.radians(deg), min(left, 0.2) * math.cos(math.radians(deg))
                p = (self.x + st * math.cos(a), self.z + st * math.sin(a))
                if not self.hit(*p):
                    self.x, self.z = p
                    break
            left -= 0.2
        self.track.append((self.x, self.z))

    def turn(self, deg):
        self.yaw -= math.radians(deg)
        self._run(0.2)
    nudge = turn

    def key_down(self, k):
        self.fwd = True

    def key_up(self, k):
        self.fwd = False

    def stop_movement(self):
        self.fwd = False

    def read_position(self):
        return float(round(self.x)), float(round(self.z))

    def true_heading(self):
        return math.cos(self.yaw), math.sin(self.yaw)

    def should_stop(self):
        return False

    @staticmethod
    def _rot(v, deg):
        a = math.radians(deg)
        return v[0] * math.cos(a) - v[1] * math.sin(a), v[0] * math.sin(a) + v[1] * math.cos(a)

    def _nothing(self, *a, **k):
        return None
    face = _record_passes = _blame_step = note_idle = _ev = _nothing


def _go(room, side, goal, legs=60):
    hand = wf.Hand(room.read_position(), room.true_heading(), side, goal, room.t)
    for _ in range(legs):
        _here, over = hand.leg(room, room.read_position())
        if over:
            return over
    return None


def test_out_of_a_yard_whose_door_is_on_the_far_side(monkeypatch):
    """Bestine: he wants west, the only door is in the east. Along the wall and through it, whichever hand he takes."""
    def hit(x, z):
        return 38 < max(abs(x), abs(z)) < 41 and not (x > 0 and abs(z - 10) < 3)
    for side in (1, -1):
        room = _Room(monkeypatch, hit, (-36.0, 5.0), math.pi)
        assert _go(room, side, (-300.0, 0.0)) == "free"
        assert room.x < -40 and max(p[0] for p in room.track) > 41 and room.t - 1000 < 150


def test_once_round_a_closed_room_is_enough(monkeypatch):
    room = _Room(monkeypatch, lambda x, z: max(abs(x), abs(z)) > 20, (-18.0, 0.0), math.pi)
    assert _go(room, 1, (-300.0, 0.0)) == "round"
    assert room.t - 1000 < 90


def test_no_wall_to_be_felt(monkeypatch):
    room = _Room(monkeypatch, lambda x, z: False, (0.0, 0.0), 0.0)
    assert _go(room, 1, (300.0, 0.0), legs=8) in ("free", "lost")
