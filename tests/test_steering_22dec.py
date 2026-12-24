"""22 Dec: three steering faults behind the 2 Dec Coronet bumps.
1. evidence mode never writes BLOCKED, so the corner-cutting guard passed everything;
2. with 1 m cells the aim was always half a cell north-east of the route;
3. the rolling speed is ~0 after a turn on the spot, so "just turned" was filed as a bump."""
import types

from jedai.navigation import navigator as nav_mod
from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import NavDatabase
from jedai.navigation.move_evidence import MoveEvidence
from jedai.navigation.navigator import Navigator


def _nav(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=1)
    pl = DStarLite(db, "corellia", resolution=1)
    pl.evidence = MoveEvidence(db, "corellia", 1)
    n = Navigator.__new__(Navigator)
    n.cfg = {"steer_lookahead_cells": 4}
    n.cell = 1.0
    n.r = types.SimpleNamespace(planner=pl, max_speed=0, db=db, planet="corellia")
    n._evidence = lambda: pl.evidence
    return n, pl


def _walk(pl, cells):
    for a, b in zip(cells, cells[1:]):
        pl.evidence.add_pass(a, b)


def test_steering_goes_round_the_door_frame_with_the_route(tmp_path):
    n, pl = _nav(tmp_path)
    down = [(0, z) for z in range(8, -1, -1)]                # down the wall ...
    out = [(x, 0) for x in range(0, -12, -1)]                # ... then out of the door, west
    _walk(pl, [(0, 9)] + down + out[1:])
    for z in range(1, 9):                                    # the wall beside it has been bumped
        for a in ((0, z), (0, z + 1)):
            pl.evidence.add_fail(a, (-1, z))
    pl.set_goal(-10.5, 0.5); pl.set_start(0.5, 3.5); pl.initialise()
    assert n.lookahead_waypoint()[0] == 0.0                  # straight down, not across the frame
    pl.update_start(0.5, 0.5)
    assert n.lookahead_waypoint() == (-4.0, 0.0)             # in the doorway: full look-ahead again


def test_open_unknown_ground_keeps_the_full_lookahead(tmp_path):
    n, pl = _nav(tmp_path)
    pl.set_goal(30.5, 0.5); pl.set_start(0.5, 0.5); pl.initialise()
    assert n.lookahead_waypoint() == (4.0, 0.0)              # cell to cell: no half-cell offset


def test_a_turn_gets_grace_but_turning_again_and_again_does_not(tmp_path, monkeypatch):
    n, _pl = _nav(tmp_path)
    t = [100.0]
    monkeypatch.setattr(nav_mod.time, "time", lambda: t[0])
    keys = types.SimpleNamespace(key_up=lambda k: None, tap=lambda k, d: None)
    n.r.keys, n.r.turn_rate_deg_s, n.heading = keys, 100.0, None
    n.cfg = {**n.cfg, "drive_clock": False}                  # the driving clock (24 Dec) replaces the grace
    n._ev = lambda *a, **k: None
    n.pivot(1, 90)
    assert n._no_stuck_until == 101.5
    t[0] = 102.0
    n.pivot(1, 90)
    assert n._no_stuck_until == 101.5                        # no second grace within 4 s
