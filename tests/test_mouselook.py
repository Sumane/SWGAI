"""25 Dec: turning with the mouse, 25 degrees in 0.15 s instead of 0.6, and the keys again if that fails."""
import numpy as np
import pytest

from jedai.navigation import mouselook as ml


class Game:
    """What the live test showed: ALT switches the mode, the mouse turns him only in mouse-look, after a dead zone."""

    def __init__(self, look=False, deg_px=0.12, dead=90, alt=True, radar=True):
        self.look, self.deg_px, self.dead, self.alt, self.radar = look, deg_px, dead, alt, radar
        self.bearing, self.keys, self.screen, self.presses, self.moves = 350.0, self, self, 0, []

    def press(self, key):
        assert key == "alt"
        self.presses += 1
        if self.alt:
            self.look = not self.look

    def mouse_turn(self, px):
        self.moves.append(px)
        if self.look:
            self.bearing = (self.bearing + np.sign(px) * max(0, abs(px) - self.dead) * self.deg_px) % 360

    def facing(self):
        return self.bearing if self.radar else None

    def grab(self):
        f = np.full((1440, 2560, 3), 90, np.uint8)
        f[1422:1440, 0:176] = (150, 140, 40)                    # the boxes under the radar, always there
        if not self.look:
            f[1270:1420, 160:172] = (255, 255, 40)              # the radar's frame: only with the pointer
        return f


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ml.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(ml.time, "time", lambda: clock.__setitem__(0, clock[0] + 0.02) or clock[0])


def test_on_for_the_walk_and_the_pointer_back_after():
    g = Game()
    m = ml.MouseLook(g, {})
    assert m.start() and g.look and m.on
    before = g.bearing
    assert m.turn(-120.0) == pytest.approx(-120.0, abs=4.0)
    assert (g.bearing - before) % 360 == pytest.approx(240.0, abs=4.0)
    m.stop()
    assert not g.look and not m.on


@pytest.mark.parametrize("deg_px,dead", [(0.06, 90), (0.2, 40), (0.12, 200)])
def test_other_slider_settings_are_learned(deg_px, dead):
    g = Game(deg_px=deg_px, dead=dead)
    m = ml.MouseLook(g, {})
    assert m.start()
    for deg in (45, -90, 30, 150, -60):
        assert m.turn(deg) == pytest.approx(deg, abs=9.0)
    n = len(g.moves)
    m.turn(70.0)
    assert len(g.moves) - n <= 2


@pytest.mark.parametrize("game", [Game(alt=False), Game(radar=False), Game(deg_px=0.0)])
def test_where_it_doesnt_work_the_keys_stay(game):
    m = ml.MouseLook(game, {})
    assert not m.start() and not m.on
    assert not game.look                                # and the pointer is back


def test_somebody_switched_the_mode_on_the_way():
    g = Game()
    m = ml.MouseLook(g, {})
    assert m.start()
    g.look = False                                      # (a window, or ALT pressed by hand)
    for _ in range(2):
        assert abs(m.turn(60.0)) < 5
    assert m.on and g.look and m.turn(60.0) == pytest.approx(60.0, abs=4.0)


def test_a_late_switch_is_waited_for():
    """25 Dec, deliver_20: on a busy PC the mode changed after more than 0.4 s; he pressed ALT again and it ended up wrong."""
    g = Game()
    real, due = g.press, []

    def press(k):
        due.append(ml.time.time() + 1.1)                        # the client gets round to it a second later
    grab0 = g.grab

    def grab():
        while due and ml.time.time() >= due[0]:
            due.pop(0)
            real("alt")
        return grab0()
    g.press, g.grab = press, grab
    m = ml.MouseLook(g, {})
    assert m._mode(True) and g.look and not due and g.presses == 1
