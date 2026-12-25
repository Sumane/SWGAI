"""25 Dec, deliver_22: hit, down, up again with 27 s of peace, bumped on, dead. Now he runs (navigation/flee.py)."""
import math

import numpy as np
import pytest
import test_simulated_drive as sd

from jedai.config import load_settings
from jedai.harness.skill import Result
from jedai.navigation import navigator as nav_mod, runner as runner_mod
from jedai.navigation.flee import Alarm, Dangers, way_back
from jedai.navigation.grid_db import NavDatabase

from test_chain_resume import make_chain


def test_the_way_back_leaves_the_bumping_out():
    out = [(0, z) for z in range(100)]
    bumping = [(x, 99 + (x % 2)) for x in (1, 2, 3, 2, 1, 0, 1, 2, 3, 4, 3, 2)] * 5
    way = way_back(out + bumping, far_m=60)
    assert way[0] == (2.0, 99.0) and way[-1][0] == 0 and 59 <= math.dist(way[0], way[-1]) <= 62
    assert sum(math.dist(a, b) for a, b in zip(way, way[1:])) < 66
    assert all(math.dist(a, b) < 1.5 for a, b in zip(way, way[1:]))            # only where he stood
    # round a corner: along his track, not across
    way = way_back([(x, 0) for x in range(50)] + [(49, z) for z in range(50)], far_m=60)
    assert min(math.dist(p, (49, 0)) for p in way) < 1.5
    assert way_back([(0, 0), (1, 0), (2, 0)]) == [] and way_back([]) == []
    assert way_back([(0, 0), (30, 0)] + [(30, z) for z in range(30)], far_m=80)[-1] == (30.0, 0.0)   # a shuttle's jump is no way


def test_two_knocks_or_a_hard_one():
    a = Alarm()
    assert not a.hit(6, 0.0) and a.hit(6, 10.0) and not Alarm().hit(6, 0.0) and Alarm().hit(20, 0.0)
    b = Alarm()
    assert not b.hit(6, 0.0) and not b.hit(6, 30.0)


def test_dangers_are_kept_and_cost_most_where_it_happened(tmp_path):
    db = NavDatabase(str(tmp_path / "n.db"), resolution=1)
    d = Dangers(db, "naboo")
    d.add(100.5, 50.5)
    d = Dangers(db, "naboo")
    c = d.cells(1.0, 8.0, 30.0)
    assert d.places == [(100.5, 50.5)] and Dangers(db, "talus").places == [] and d.near(100.5, 60.5) == 10
    assert c[(100, 50)] == 8.0 and 3.5 < c[(115, 50)] < 4.5 and (131, 50) not in c
    d.add(100.5, 50.5)
    assert d.cells(1.0, 8.0, 30.0) == c


def _walk(tmp_path, monkeypatch, spot, hit, minutes=6, reach=22.0, up_after=7.0, clone=False, setup=None):
    """He walks 200 m east; somebody at `spot` takes `hit` of his health every 3 s within `reach` m."""
    clock = sd.Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    w = sd.World(clock, target=(200.0, 0.0), right_is_clockwise=True)
    w.SPEED, w.TURN, w.yaw = 5.4, math.radians(42.0), 0.3
    st = {"hp": 336.0, "t": clock.t, "down": None, "downs": 0, "log": []}

    class Screen(sd.SimScreen):
        def grab(self):
            super().grab()
            if st["down"] is not None:
                w.held.clear()                                         # he lies there
                if clock.t - st["down"] > up_after and not clone:
                    st.update(down=None, hp=12.0, t=clock.t + 20.0)        # (deliver_22: 27 s of peace)
            elif clock.t - st["t"] > 3.0:
                st["t"] = clock.t
                if math.dist((w.x, w.z), spot) < reach:
                    st["hp"] -= hit
                    if st["hp"] <= 0:
                        st.update(hp=0.0, down=clock.t, downs=st["downs"] + 1)
            st["log"].append((clock.t, w.x, w.z, st["hp"]))
            a = np.zeros((1440, 2560, 3), np.uint8)
            for y, ch, n in ((21, 2, int(st["hp"])), (29, 1, 432), (37, 0, 480)):
                a[y:y + 6, 27:27 + n, ch] = 250
            return a

    class Hud(sd.SimHud):
        def facing(self, frame):
            return (90.0 - math.degrees(w.yaw)) % 360.0

    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"], s.raw["paths"]["debug_dir"] = str(tmp_path / "nav.db"), str(tmp_path / "dbg")
    s.raw["navigation"].update(right_turn_sign=-1, turn_check=False)
    for k in ("vision", "depth_hints"):
        s.raw.setdefault(k, {})["enabled"] = False
    r = runner_mod.NavigationRunner(s, hud=Hud(w), keys=sd.SimKeys(w, clock), screen=Screen(w, clock))
    r.apply_vehicle("running")
    r.mounted = False
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 60 * minutes
    r._clone_window_up = lambda frame, wait=None, sure=False: clone and st["down"] is not None
    if setup:
        setup(r)
    out = r.navigate(target_name="x", target_xz=(200.0, 0.0), stop_dist=4.0)
    return out, w, st, r, clock


def test_hit_on_the_way_he_runs_back_and_lives(tmp_path, monkeypatch):
    out, w, st, r, clock = _walk(tmp_path, monkeypatch, (110.0, 0.0), 40)
    assert out == "attacked" and st["hp"] > 100 and st["downs"] == 0, (out, st["hp"], w.x, w.z)
    assert math.dist((w.x, w.z), (110.0, 0.0)) > 45 and r.attacked_at is not None
    assert r.dangers.near(*r.attacked_at) < 1


def test_down_he_waits_and_runs_when_he_stands_again(tmp_path, monkeypatch):
    out, w, st, r, clock = _walk(tmp_path, monkeypatch, (110.0, 0.0), 400)     # one blow
    assert out == "attacked" and st["downs"] == 1 and st["hp"] > 0
    assert math.dist((w.x, w.z), (110.0, 0.0)) > 45


def test_down_with_the_clone_window_up_is_dead(tmp_path, monkeypatch):
    out, w, st, r, clock = _walk(tmp_path, monkeypatch, (110.0, 0.0), 400, clone=True)
    assert out == "dead" and clock.t < 1000 + 90 and r.attacked_at is not None


def test_nobody_hits_him_nothing_changes_and_the_place_is_walked_round_next_time(tmp_path, monkeypatch):
    out, w, st, r, _ = _walk(tmp_path, monkeypatch, (110.0, 400.0), 40)
    assert out == "arrived" and r.attacked_at is None
    (tmp_path / "b").mkdir()

    def been_hit(r):
        r.dangers.add(100.0, 0.0)
        r.planner.set_danger(r._danger_cells())
    out, w, st, r, _ = _walk(tmp_path / "b", monkeypatch, (110.0, 400.0), 40, setup=been_hit)
    off = [abs(z) for _t, x, z, _h in st["log"] if 90 < x < 110]
    assert out == "arrived" and min(off) > 20, min(off)                          # a price: he still gets there


def test_a_goal_near_where_he_was_attacked_is_given_up_on_the_way(tmp_path, monkeypatch):
    """deliver_25: (5397,6657) is 39 m from (5376,6690). He knew after a minute, and went."""
    def setup(on):
        def f(r):
            r.dangers.add(190.0, 40.0)
            r.danger_goals = on
        return f
    out, w, st, r, clock = _walk(tmp_path, monkeypatch, (500.0, 400.0), 40, setup=setup(True))
    assert out == "danger_at_goal" and r.attacked_at == (190.0, 40.0) and w.x < 60
    (tmp_path / "b").mkdir()
    out, *_ = _walk(tmp_path / "b", monkeypatch, (500.0, 400.0), 40, setup=setup(False))       # a terminal: he needs it
    assert out == "arrived"


def test_on_the_way_back_the_mouse_turns_him():
    from jedai.navigation.route import RouteFollower
    at, turned = {"x": 0.0, "z": 0.0, "h": 90.0}, []

    class Keys:
        def tap(self, k, secs=0.0):
            assert k == "FORWARD", "a key turned him"
            at["x"] += 5 * secs * math.sin(math.radians(at["h"]))
            at["z"] += 5 * secs * math.cos(math.radians(at["h"]))

    def mouse(right):
        turned.append(right)
        at["h"] += right
        return True
    f = RouteFollower(lambda: (at["x"], at["z"]), Keys(), facing_fn=lambda: at["h"] % 360, facing_tol_deg=10.0, turn_fn=mouse,
                      sleep=lambda s: None)
    out, _ = f.follow([(0, 0), (-10, 0), (-20, 0), (-20, 20)])
    assert out == "arrived" and abs(abs(turned[0]) - 180) < 1 and len(turned) <= 5


HELD = ("Inheritance Notification",)


@pytest.mark.parametrize("to, again", [((30.0, 0.0), False), ((300.0, 0.0), True)])
def test_a_mission_that_goes_where_he_was_attacked_is_dropped(tmp_path, monkeypatch, to, again):
    chain, calls, state = make_chain(tmp_path, held=HELD, npc_queue=[Result("ok", "completed", {"reward": 60})])
    said = []
    monkeypatch.setattr(chain, "say", said.append)
    tries = []

    def deliver(resume=None, **kw):
        tries.append(resume)
        state.set("mission_resume", {"title": HELD[0], "leg": "pickup"})
        if len(tries) == 1:
            return Result("stuck", "attacked", {"attacked_at": (0.0, 0.0), "target": to})
        return Result("ok", "completed", {"reward": 60})
    monkeypatch.setattr(chain, "deliver", deliver)
    monkeypatch.setattr(chain, "is_dead", lambda: False)
    chain.settings.path = lambda n: tmp_path
    res = chain.deliver_many(1)
    assert res.ok and len(tries) == 2 and (tries[1] is not None) == again, (tries, said)


def test_missions_turned_down_in_time_are_no_failures(tmp_path, monkeypatch):
    chain, calls, state = make_chain(tmp_path, held=HELD, npc_queue=[])
    n = {"n": 0}

    def deliver(resume=None, **kw):
        n["n"] += 1
        if n["n"] <= 5:
            return Result("stuck", "danger_at_goal", {"attacked_at": (0.0, 0.0), "target": (30.0, 0.0)})
        return Result("ok", "completed", {"reward": 60})
    monkeypatch.setattr(chain, "deliver", deliver)
    monkeypatch.setattr(chain, "is_dead", lambda: False)
    chain.settings.path = lambda n: tmp_path
    res = chain.deliver_many(1)
    assert res.ok and n["n"] == 6


def test_killed_the_next_run_does_not_go_back_there(tmp_path, monkeypatch):
    chain, calls, state = make_chain(tmp_path, held=HELD, npc_queue=[])

    def deliver(resume=None, **kw):
        state.set("mission_resume", {"title": HELD[0], "leg": "pickup"})
        return Result("failed", "dead", {})
    monkeypatch.setattr(chain, "deliver", deliver)
    chain.settings.path = lambda n: tmp_path
    chain.deliver_many(5)
    assert state.get("mission_resume") is None
