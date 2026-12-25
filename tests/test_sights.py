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


# -- 25 Dec: the panel read exactly (perception/pixel_font.py) --------------------------------------------------------
def looker(target, at, faces, dist=None, fp=True):
    """A runner that sees one exact row: metres and the arrow in degrees."""
    from jedai.navigation.navigator import Navigator  # noqa: F401  (the real one isn't needed)
    from jedai.navigation.runner import NavigationRunner as R
    from jedai.perception.hud import Waypoint
    r = R.__new__(R)
    r.s, r.cfg = None, {"fuzzy_threshold": 0.5, "estimate_known_m": 8.0, "estimate_confident_m": 25.0, "scan_steps": 4,
                        "scan_turn_time": 0.5, "scan_settle": 0.2}
    r.at, r.faces, r.turns, r._fp = list(at), faces, [], fp
    r.target_name, r.last_valid_dist, r.player, r.mounted, r.rejected_dists = "secret passcodes", 0, (*at[:1], 0, at[1]), False, 0
    from jedai.navigation.reading_filter import DistanceGate
    r.dist_gate, r.waypoints_out, r.should_stop = DistanceGate(clock=lambda: 0.0), (), lambda: False
    r.rec, r.screen = NS(event=lambda *a, **k: None), NS(grab=lambda: "frame")

    def rows(frame, stop=None):
        dx, dz = target[0] - r.at[0], target[1] - r.at[1]
        back = 0.0 if r._fp else 10.0                     # the camera, behind him
        cx, cz = r.at[0] - back * math.sin(math.radians(r.faces)), r.at[1] - back * math.cos(math.radians(r.faces))
        deg = (math.degrees(math.atan2(target[0] - cx, target[1] - cz)) - r.faces) % 360
        return [Waypoint("Secret Passcodes", dist or round(math.hypot(dx, dz)), (0, 0), "N", deg=deg, exact=True)]
    r.hud = NS(waypoints=rows, facing=lambda f: r.faces)
    r.update_coords = lambda f: (r.at[0], 0, r.at[1])
    r.facing = lambda f=None: r.faces

    def pivot(side, deg):
        r.turns.append(side * deg)
        r.faces = (r.faces + side * deg) % 360
    r.navigator = NS(known_target=None, known_by_estimate=False, face=lambda h: None, pivot=pivot)
    r.keys = NS(tap=lambda *a, **k: r.turns.append(a))
    return r


def test_one_look_says_where_the_waypoint_is():
    """deliver_11, Kaadara: it was at (4922,6754), 74 m off. He was sent to the shuttleport."""
    for faces in (0, 100, 224, 316):
        r = looker((4922.0, 6754.5), (4987.0, 6790.0), faces)
        look = r._place_by_look()
        got = r._place_by_sights([look], look[2], look)
        assert math.dist(got, (4922, 6754.5)) < 2.0 and not r.turns
        r = looker((4922.0, 6754.5), (4987.0, 6790.0), faces, fp=False)         # from behind him the arrow is a bit out
        look = r._place_by_look()
        assert math.dist(r._place_by_sights([look], look[2], look), (4922, 6754.5)) < 7.0 and len(r.turns) <= 2


def test_what_was_known_before_only_counts_if_it_fits():
    r = looker((4922.0, 6754.5), (4987.0, 6790.0), 224)
    look = r._place_by_look()
    old = [(5087.0, 6585.0, 249, None), (4999.0, 6779.0, 36, None)]             # where the mission was before he logged in again
    assert math.dist(r._place_by_sights([*old, look], look[2], look), (4922, 6754.5)) < 2.0


def test_an_exact_row_needs_no_turning_round_and_no_repair():
    r = looker((4922.0, 6754.5), (4987.0, 6790.0), 224)
    assert r.scan_for_waypoints() == [{"name": "Secret Passcodes", "distance": 74}] and not r.turns
    r.dist_gate.reset(774)                                                       # the list had been misread
    assert r.target_status("frame")[1] == 74 and r.dist_gate.last == 74 and r.last_row_exact
    assert not r._panel_misread(1, 74)


def test_the_arrow_stands_in_for_the_compass():
    """The second client has no ring round its radar: 23 wrong headings on one leg."""
    r = looker((200.0, 100.0), (100.0, 100.0), 30)
    r.navigator.known_target = (200.0, 100.0)
    r.target_status("frame")
    h = r._heading_by_panel((100.0, 100.0))
    assert abs(math.degrees(math.atan2(*h)) - 30) < 1.0
    assert r._heading_by_panel((190.0, 100.0)) is None                           # too near: the camera isn't where he is
    r.navigator.known_target = (300.0, 100.0)
    assert r._heading_by_panel((100.0, 100.0)) is None                           # another waypoint's row


def test_the_only_row_that_isnt_his_own_is_the_mission():
    """25 Dec, deliver_17: 'private party invitation' was read as 'Priuate Knwtarim Danty' and "not found"."""
    from jedai.navigation.runner import NavigationRunner as R
    r = R.__new__(R)
    r.cfg = {"fuzzy_threshold": 0.5}
    rows = [{"name": "route Mssiom", "distance": 30}, {"name": "Priuate Knwtarim Danty", "distance": 9}]
    r.scan_for_waypoints = lambda: rows
    assert r.choose_waypoint("private party invitation")["distance"] == 9
    rows.append({"name": "Secret Passcodes", "distance": 400})                  # two it could be: no guessing
    assert r.choose_waypoint("private party invitation") is None
    rows[:] = rows[:1]
    assert r.choose_waypoint("private party invitation") is None                # only his own
