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
