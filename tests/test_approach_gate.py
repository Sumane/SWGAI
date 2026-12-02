"""2 Dec (west door run): the final approach walks the arrow straight at the goal. It took over
while D*'s route went round a wall's end (route short enough, but not straight) and spent ~130 s
face-first on that wall. Approach now needs D* itself to be heading at the goal."""
import types

from jedai.navigation.runner import NavigationRunner


def _runner(path):
    r = NavigationRunner.__new__(NavigationRunner)
    r.planner = types.SimpleNamespace(get_planned_path=lambda max_steps=8: path)
    return r


def test_dstar_going_round_the_wall_end_blocks_the_approach():
    # at (-123, -4723), goal 13 m east; D* goes north first (the 2 Dec route)
    r = _runner([(-123.0, -4721.0), (-123.0, -4717.0), (-122.0, -4713.0), (-119.0, -4711.0)])
    assert not r._dstar_heads_for_goal((-123.0, -4723.0), (-110.0, -4723.0), 35)


def test_dstar_heading_at_the_goal_allows_it():
    r = _runner([(-121.0, -4723.0), (-117.0, -4722.0), (-113.0, -4723.0)])
    assert r._dstar_heads_for_goal((-123.0, -4723.0), (-110.0, -4723.0), 35)


def test_no_route_or_goal_does_not_block():
    assert _runner([])._dstar_heads_for_goal((0.0, 0.0), (10.0, 0.0))
    assert _runner([(5.0, 5.0)])._dstar_heads_for_goal((0.0, 0.0), None)
