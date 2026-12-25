"""25 Dec: a stop to turn takes as long as running 15 m, so on ground he knows he goes for few stops, not few metres."""
import math
from types import SimpleNamespace as NS

import pytest

from jedai.navigation import navigator as nav_mod
from jedai.navigation.dstar_lite import CLEAR, UNEXPLORED


class Evidence:
    twin_wall = ()

    def __init__(self, track, bumps=()):
        self.track, self.bumps = set(track), set(bumps)

    def lived_in(self, n):
        return 2.0 if n in self.track else 0.0

    def failed(self, n):
        return n in self.bumps

    def near_failed(self, n, r):
        return float(any(math.dist(n, b) <= r for b in self.bumps))


class Planner:
    resolution, cost_clear, known_way = 1.0, 1.0, True
    _slow = {}

    def __init__(self, path, bumps=()):
        self.path, self.evidence = path, Evidence(path, bumps)

    def _state(self, n):
        return CLEAR if n in self.evidence.track else UNEXPLORED

    def _edge_cost(self, a, b):
        return math.dist(a, b) * (1.0 if self.evidence.lived_in(b) else 8.0)

    def get_planned_path(self, max_steps=20):
        return [(x + 0.5, z + 0.5) for x, z in self.path[:max_steps + 1]]


@pytest.fixture
def nav():
    from jedai.config import load_settings

    def make(path, bumps=(), heading=(1.0, 0.0)):
        r = NS(planner=Planner(path, bumps), planner_active=True, mounted=False, max_speed=5.8, keys=NS())
        n = nav_mod.Navigator(r, dict(load_settings(local_file="none.yaml").nav))
        n.heading, n.r = heading, r
        n._evidence = lambda: r.planner.evidence
        return n
    return make


def zigzag(n):
    return [(i, i % 2) for i in range(n)]


def test_a_zigzag_he_once_walked_is_run_in_one_go(nav):
    n = nav(zigzag(21))
    x, z = n.lookahead_waypoint()
    assert x == 20 and z in (0, 1)


def test_but_not_through_a_wall_beside_it(nav):
    # an L: 12 m east, 12 m north; cutting the corner leads over ground he never walked, 2 m from bumps
    path = [(i, 0) for i in range(13)] + [(12, i) for i in range(1, 13)]
    n = nav(path, bumps=[(9, 3), (8, 4), (7, 5)])
    x, z = n.lookahead_waypoint()
    assert z == 0 and x >= 11


def test_the_corner_of_an_l_is_where_he_turns(nav):
    path = [(i, 0) for i in range(9)] + [(8, i) for i in range(1, 9)]
    x, z = nav(path).lookahead_waypoint()
    assert (x, z) in ((6, 0), (7, 0), (8, 0), (8, 1), (8, 2))


def test_new_ground_is_done_the_old_way(nav):
    n = nav(zigzag(21))
    n.r.planner.known_way = None
    n._line_clear = lambda a, b: b[0] <= 3.5
    assert n.lookahead_waypoint()[0] == 3


def test_a_gentle_corner_in_the_open_is_run_round(nav):
    # 6 m east, then bearing off by 27 degrees: no stop there, and from 2 m before it straight for the next one
    path = [(i, 0) for i in range(7)] + [(6 + i, (i + 1) // 2) for i in range(1, 21)]
    n = nav(path)
    n.cfg = dict(n.cfg, cut_beside=0, turn_costs_m=0.01, turn_costs_deg_m=0.0)
    n.r.mouse_look = NS(on=True)
    x, z = n.lookahead_waypoint()
    if n._run_on:                                       # (it may well see that one straight line does it)
        assert n._hop_or_run((0.0, 0.0), (x, z)) in (0, 1, -1)
    else:
        assert x > 6
    n = nav(path, bumps=[(7, -1)])
    n.cfg = dict(n.cfg, cut_beside=0, turn_costs_m=0.01, turn_costs_deg_m=0.0)
    n.r.mouse_look = NS(on=True)
    n.lookahead_waypoint()
    assert not n._run_on or n._node(*n.lookahead_waypoint())[0] < 5       # beside a bump he stops and turns


def test_with_the_mouse_he_turns_further_while_running(nav):
    n = nav(zigzag(5))
    far = (10.0 * math.cos(math.radians(40)), 10.0 * math.sin(math.radians(40)))
    assert n._hop_or_run((0.0, 0.0), far) == "PIVOT"
    n.r.mouse_look = NS(on=True)
    assert n._hop_or_run((0.0, 0.0), far) in (1, -1)
