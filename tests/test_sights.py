"""25 Dec: a mission's waypoint has no coordinates, but the terminal says how far it is and which way."""
import math
from types import SimpleNamespace as NS

from jedai.harness.skills.navigation import spread_out
from jedai.navigation.target_estimator import TargetEstimator


def test_two_circles_and_a_direction_are_a_place():
    """Theed, "into the hot zone": 189 m to the E of the terminal, 200 m from the shuttle. It was at (-4659, 4097)."""
    r = NS(read_position=lambda: (-4799.0, 4240.0), mounted=False, cfg={"estimate_known_m": 8.0})
    from jedai.navigation.runner import NavigationRunner as R
    got = R._place_by_sights(r, [(-4838, 4158, 189, "e")], 200)
    assert math.dist(got, (-4659, 4097)) < 1.0                  # what he had found out after 15 minutes of walking
    assert R._place_by_sights(r, [(-4838, 4158, 189, "e")], None) is None
    r.read_position = lambda: (-4830.0, 4160.0)                 # still at the terminal: not sure enough
    assert R._place_by_sights(r, [(-4838, 4158, 189, "e")], 183) is None


def test_the_direction_decides_between_the_two_crossings():
    target = (100.0, 40.0)
    for way, want in (("e", target), ("w", None)):
        e = TargetEstimator()
        e.add_sight(0, 0, round(math.dist((0, 0), target)), way)
        e.add((0.0, 80.0), round(math.dist((0, 80), target)))
        got = e.solve()
        assert (math.dist(got, target) < 5.0) == (want is not None)


def test_one_spot_is_not_enough_and_nothing_changes_without_sights():
    e = TargetEstimator()
    e.add_sight(0, 0, 189, "e")
    e.add((3.0, 0.0), 186)                                      # still at the terminal: a direction, no more
    e.solve()
    assert e.sigma_m > 25
    e = TargetEstimator()
    e.add((0.0, 0.0), 100, "N", (1.0, 0.0))
    e.add((50.0, 0.0), 60, "N", (1.0, 0.0))
    e.solve()
    assert e.rms is None                                       # as before: three readings at least


def test_what_a_walk_read_is_kept_for_the_next_try():
    r = [(float(x), 0.0, 100.0 - x, None) for x in range(0, 60, 5)] + [(30.0, 40.0, 81.0, None)]
    s = spread_out([q[:3] for q in r])
    assert len(s) == 4 and (0.0, 0.0, 100.0) in s and (30.0, 40.0, 81.0) in s and (55.0, 0.0, 45.0) in s
    assert spread_out([(0, 0, 5), (1, 0, 5)]) == [(0.0, 0.0, 5.0)]


def test_the_compass_uses_a_place_he_worked_out_himself():
    """14 looks round were skipped: "no waypoint position", with the target known to 2 m."""
    from jedai.navigation.runner import NavigationRunner as R
    rows = []
    r = NS(true_heading=lambda: None, _wp_cands=[], _wp_xz=None, last_valid_dist=150, _yaw=NS(rate=0.73), read_position=lambda: (0.0, 0.0),
           navigator=NS(target_wx=150.0, target_wz=0.0, estimator=NS(sigma_m=2.0)),
           hud=NS(waypoints=lambda *a: rows), screen=NS(grab=lambda: None), should_stop=lambda: False)
    assert R._compass(r)[1] == "no waypoint row matches a known position"      # it got as far as the panel
    r.navigator.estimator.sigma_m = 40.0
    assert R._compass(r)[1] == "no waypoint position"
