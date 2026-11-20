"""Slow ground (hills, 20 Nov): stored per cell, priced by D*, never a wall; and undoing bad wall marks."""
import time

from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import BLOCKED, CLEAR, SUSPECT, NavDatabase


def test_slow_cells_are_stored_and_averaged(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=2)
    db.mark_slow("naboo", 10.0, 10.0, 0.2, height=5.0)
    db.mark_slow("naboo", 10.5, 10.5, 0.4, height=6.0)          # same 2 m cell
    cells = db.get_slow_in_region("naboo", 0, 20, 0, 20)
    assert len(cells) == 1
    assert abs(cells[0]["ratio"] - 0.3) < 1e-6 and cells[0]["samples"] == 2 and cells[0]["height"] == 6.0


def test_dstar_prices_slow_ground_but_never_as_a_wall(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=5)
    p = DStarLite(db, "naboo", resolution=5)
    assert p.slow_cost(1.0) == 0.0
    assert abs(p.slow_cost(0.5) - p.cost_clear) < 1e-9          # twice as slow: one extra cell's worth
    assert p.slow_cost(0.01) == p.cost_slow_max                 # capped: a hill is never a wall
    assert p.cost_slow_max < p.cost_suspect


def test_dstar_goes_round_a_slow_patch_when_round_is_cheaper(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=5)
    for z in (-5.0, 0.0, 5.0):                                  # a short, very slow patch in the way
        db.mark_slow("naboo", 50.0, z, 0.05)
    p = DStarLite(db, "naboo", resolution=5)
    p.set_goal(100.0, 0.0)
    p.set_start(0.0, 0.0)
    p.initialise()
    path = p.get_planned_path(max_steps=40)
    assert path, "no path"
    assert not any(abs(x - 50.0) < 3 and abs(z) <= 7 for x, z in path), "walked straight through the slow patch"


def test_walls_marked_between_and_forget(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=5)
    db.mark_blocked("naboo", 0.0, 0.0)
    t_mid = time.time() + 0.01
    time.sleep(0.02)
    db._set_state("naboo", 20.0, 0.0, SUSPECT)
    db.mark_blocked("naboo", 40.0, 0.0)
    db.mark_clear("naboo", 60.0, 0.0)
    recent = db.walls_marked_between(t_mid, time.time() + 1, "naboo")
    spots = {(c["cx"], c["cz"]) for c in recent if c["resolution"] == 5}
    assert spots == {(4, 0), (8, 0)}                             # the two later marks, not the CLEAR one
    db.forget_cells(recent)
    assert db.get_state("naboo", 20.0, 0.0) != SUSPECT
    assert db.get_state("naboo", 60.0, 0.0) == CLEAR
    assert db.get_state("naboo", 0.0, 0.0) == BLOCKED            # older than --since: kept


def test_forget_slow_between(tmp_path):
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=2)
    db.mark_slow("naboo", 0.0, 0.0, 0.5)
    t = time.time() + 0.01
    time.sleep(0.02)
    db.mark_slow("naboo", 10.0, 0.0, 0.5)
    assert db.forget_slow_between(t, time.time() + 1, "naboo", dry_run=True) == 1
    assert len(db.get_slow_in_region("naboo", -5, 15, -5, 5)) == 2
    assert db.forget_slow_between(t, time.time() + 1, "naboo") == 1
    assert len(db.get_slow_in_region("naboo", -5, 15, -5, 5)) == 1
