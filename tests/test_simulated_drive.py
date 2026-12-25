"""
End-to-end drive in a tiny simulated world: no game, no GPU.

The fake bot turns while LEFT/RIGHT are held and moves while FORWARD is held
(or autorun is on). The fake HUD reports its X/Z and the waypoint arrow as a
RELATIVE bearing, like SWG. A virtual clock makes the run instant.
"""
import math

import numpy as np
import pytest
from types import SimpleNamespace

from jedai.config import load_settings as _load_settings


def legacy_mode(s):
    """The navmesh-free variant these drives were written for: 5 m cells, map
    everything, one bump = wall. The 8 Nov mode (navmesh map, 2 m cells,
    stuck-only, two strikes) is tested at the bottom with a navmesh."""
    s.raw["navigation"].update(cell_size=5.0, map_only_when_stuck=False, two_strikes=False, standing_turn_deg_s=100.0)
    s.raw["planner"].update(resolution_m=5, navmesh_prior=False, search_radius_m=300.0, bound_margin_m=150.0)
    return s


def load_settings(**kw):
    return legacy_mode(_load_settings(**kw))
from jedai.navigation import navigator as nav_mod, runner as runner_mod
from jedai.navigation.runner import NavigationRunner
from jedai.navigation.grid_db import BLOCKED, SUSPECT
from jedai.perception.hud import Waypoint

ARROWS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, d):
        self.t += max(0.0, d)


class World:
    SPEED, TURN = 16.0, math.radians(120)    # m/s, rad/s
    MOUNTED_SPEED = 16.0

    def __init__(self, clock, target, walls=(), right_is_clockwise=True, mounted_lag_s=0.0, slopes=()):
        self.clock, self.target, self.walls = clock, target, walls
        # Hills: (x0, z0, x1, z1, grade), uphill towards +x. Walking straight up a hill
        # is slow; across it, faster (so a zig-zag gains height quicker), as in SWG.
        self.slopes = slopes
        self.y = 0.0
        self.right = -1 if right_is_clockwise else 1     # yaw change when RIGHT is held
        self.x = self.z = 0.0
        self.yaw = math.pi / 2               # facing +Z ("north"), target is east
        self.held, self.autorun, self.last = set(), False, clock.t
        self.dismounts = 0
        self.slide = True      # walking into a wall at an angle slides along it (as in SWG)
        self.mounted_lag_s = mounted_lag_s     # reported coords trail reality while mounted
        self.history = [(clock.t, 0.0, 0.0)]

    def blocked(self, x, z):
        return any(x0 <= x <= x1 and z0 <= z <= z1 for x0, z0, x1, z1 in self.walls)

    def grade(self, x, z):
        for x0, z0, x1, z1, g in self.slopes:
            if x0 <= x <= x1 and z0 <= z <= z1:
                return g
        return 0.0

    def slope_factor(self, x, z, sx, total):
        """Speed factor on a hill: the steeper the climb along the direction of travel, the slower."""
        g = self.grade(x, z)
        if not g or total <= 0:
            return 1.0
        up = max(0.0, sx / (abs(total) + 1e-9))           # cos of the angle to straight uphill (+x)
        return max(0.06, 1.0 - 5.5 * g * up)

    def step(self):
        dt, self.last = self.clock.t - self.last, self.clock.t
        if "RIGHT" in self.held:
            self.yaw += self.right * self.TURN * dt
        if "LEFT" in self.held:
            self.yaw -= self.right * self.TURN * dt
        back = "BACK" in self.held and not ("FORWARD" in self.held or self.autorun)
        if "FORWARD" in self.held or self.autorun or back:
            # Move in <=1 m sub-steps and stop at the first wall. (One big step
            # per key event let the bot tunnel through a 10 m wall during a
            # 3 s hold, which made a wall test pass for the wrong reason.)
            total = self.SPEED * dt * (-0.5 if back else 1.0)   # reversing is slower
            n = max(1, int(math.ceil(total)))
            for _ in range(n):
                sx, sz = math.cos(self.yaw) * total / n, math.sin(self.yaw) * total / n
                f = self.slope_factor(self.x, self.z, sx, total / n)
                sx, sz = sx * f, sz * f
                if not self.blocked(self.x + sx, self.z + sz):
                    self.y += self.grade(self.x, self.z) * sx
                    self.x, self.z = self.x + sx, self.z + sz
                elif self.slide and abs(sx) > 0.2 * abs(total / n) and not self.blocked(self.x + sx, self.z):
                    self.x += sx          # slide along a wall, like the game does
                elif self.slide and abs(sz) > 0.2 * abs(total / n) and not self.blocked(self.x, self.z + sz):
                    self.z += sz
                else:
                    break
        self.history.append((self.clock.t, self.x, self.z))
        self.history = self.history[-400:]

    def reported_position(self):
        """What the HUD shows: on a vehicle, where we were mounted_lag_s ago."""
        lag = self.mounted_lag_s if self.dismounts == 0 else 0.0
        want = self.clock.t - lag
        h = self.history
        for i in range(len(h) - 1, 0, -1):
            t1, x1, z1 = h[i]
            t0, x0, z0 = h[i - 1]
            if t0 <= want <= t1:      # interpolate: movement between steps is a straight line
                f = (want - t0) / (t1 - t0) if t1 > t0 else 1.0
                return x0 + f * (x1 - x0), z0 + f * (z1 - z0)
        return h[0][1], h[0][2]

    def arrow(self):
        bearing = math.atan2(self.target[1] - self.z, self.target[0] - self.x)
        rel = (self.right * (bearing - self.yaw)) % (2 * math.pi)   # measured in the RIGHT direction
        return ARROWS[int((math.degrees(rel) + 22.5) // 45) % 8]

    def dist(self):
        return int(math.hypot(self.target[0] - self.x, self.target[1] - self.z))


class SimKeys:
    def __init__(self, world, clock):
        self.w, self.c, self.autorun_active = world, clock, False

    def _tick(self):
        self.w.step()

    def key_down(self, k): self._tick(); self.w.held.add(k)
    def key_up(self, k): self._tick(); self.w.held.discard(k)

    def tap(self, k, duration=0.0):
        self.key_down(k); self.c.sleep(duration); self.key_up(k); self.c.sleep(0.05)

    def press(self, k, state=None):
        self._tick()
        if k == "AUTORUN":
            self.w.autorun = not self.w.autorun

    def start_autorun(self):
        if not self.autorun_active:
            self.press("AUTORUN"); self.autorun_active = True

    def stop_movement(self):
        if self.autorun_active:
            self.press("AUTORUN"); self.autorun_active = False
        self.key_up("FORWARD")

    def release_all(self):
        self.w.held.clear(); self.w.autorun = False; self.autorun_active = False

    def dismount(self, method="command", command="/dismount", key=""):
        self.stop_movement()
        self.w.dismounts += 1
        self.w.SPEED = 5.1           # on foot: measured live, 24 Dec (was 10.5; hops are timed for it)

    def chat(self, text):
        # remount after a stuck-dismount (F1, /tar spe, /mount)
        if text.strip() == "/mount":
            self.w.mounts = getattr(self.w, "mounts", 0) + 1
            self.w.SPEED = self.w.MOUNTED_SPEED


class SimHud:
    def __init__(self, world, misread_every=0):
        self.w = world
        self.misread_every = misread_every   # every Nth distance gets an extra digit, like the real OCR
        self._n = 0

    def _distance(self):
        d = self.w.dist()
        self._n += 1
        if self.misread_every and self._n % self.misread_every == 0:
            return int("9" + str(d)) if self._n % 2 else int(str(d)[0] + str(d))
        return d

    def read_coords(self, frame):
        x, z = self.w.reported_position()
        return float(round(x)), float(round(self.w.y)), float(round(z))     # the HUD shows whole metres

    def waypoints(self, frame, should_stop=None):
        return iter([Waypoint("Theed Starport", self._distance(), (0, 0), self.w.arrow())])


class SimScreen:
    def __init__(self, world, clock):
        self.w, self.c = world, clock

    def grab(self):
        self.c.sleep(0.05)       # each frame costs time
        self.w.step()
        return np.zeros((2, 2, 3), np.uint8)


WALL = ((140, -60, 150, 60),)
POCKET = ((140, -60, 150, 60), (60, 60, 150, 70), (60, -70, 150, -60))


@pytest.mark.parametrize("walls,clockwise,sign,arrives", [
    ((), True, -1, True),            # X east / Z north world, correct setting
    ((), False, 1, True),            # mirrored world, original setting
    (WALL, True, -1, True),          # wall in the way
    # WRONG setting. v0.20 never arrived like this. Now it still does: until D*
    # takes over the bot follows the arrow, which is screen-relative and doesn't
    # use the setting at all. The setting still matters for D* steering.
    ((), True, 1, True),
], ids=["cw-open", "ccw-open", "cw-wall", "wrong-sign"])
def test_drives_to_waypoint(tmp_path, monkeypatch, walls, clockwise, sign, arrives):
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])                                    # default vehicle, waypoint 0
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    world = World(clock, target=(400.0, 0.0), walls=walls, right_is_clockwise=clockwise)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = sign
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock),
                         screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 900        # give up after 15 sim-minutes

    r.navigate()
    import sqlite3
    done = sqlite3.connect(tmp_path / "nav.db").execute("select completed from nav_runs").fetchall()
    if arrives:
        assert world.dist() <= s.nav["stop_dist"], \
            f"ended {world.dist()}m away at ({world.x:.0f},{world.z:.0f})"
        assert done == [(1,)], "arrival not recorded in nav_runs"
    else:
        assert done == [(0,)]


def test_mounted_bot_dismounts_at_a_wall_and_only_blocks_on_foot(tmp_path, monkeypatch):
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])                     # default vehicle (swoop), waypoint 0
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    world = World(clock, target=(400.0, 0.0), walls=((140, -150, 150, 150),), right_is_clockwise=True)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock),
                         screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 900

    mapped_while_mounted = []
    real_mark = r.navigator.mark
    def spy(wx, wz, state, replan_now=False, **kw):
        ok = real_mark(wx, wz, state, replan_now, **kw)
        if ok and r.mounted and state == BLOCKED:
            mapped_while_mounted.append((wx, wz))
        return ok
    r.navigator.mark = spy

    r.navigate()
    assert world.dismounts == 1
    # Marc, 7 Nov: once past the wall it gets back on instead of walking the rest
    assert getattr(world, "mounts", 0) == 1 and r.mounted and r.current_vehicle == "swoop"
    assert mapped_while_mounted == []
    assert world.dist() <= s.nav["stop_dist"]


@pytest.mark.parametrize("target,misread_every", [((2900.0, 0.0), 0), ((-1500.0, 2600.0), 0),
                                                  ((900.0, -400.0), 7)],
                         ids=["2.9km-east", "3km-north-west", "1km-with-ocr-misreads"])
def test_far_waypoint_is_reached(tmp_path, monkeypatch, target, misread_every):
    """
    Marc's first in-game drive: a waypoint ~2.9 km away, swoop with lagging
    coordinates. v0.20 projected the target once from a single arrow=N reading
    (±22.5° = up to ±1100 m sideways at that range) and D* drove off to that
    point. The trilateration estimate must get the bot there.
    """
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    world = World(clock, target=target, right_is_clockwise=True, mounted_lag_s=0.5)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    r = NavigationRunner(s, hud=SimHud(world, misread_every), keys=SimKeys(world, clock),
                         screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 600
    r.navigate()
    assert world.dist() <= s.nav["stop_dist"], f"ended {world.dist()}m away"
    est = (r.navigator.target_wx, r.navigator.target_wz)
    # whole-metre coordinates (like the HUD) and 0.5 s lag: within ~100 m at 3 km
    # is plenty, the bot homes in on the arrow/distance at the end anyway
    assert math.hypot(est[0] - target[0], est[1] - target[1]) < 100


def _city(seed, n=45):
    import random
    rnd = random.Random(seed)
    walls = []
    for _ in range(n):
        x, z = rnd.uniform(60, 700), rnd.uniform(-250, 250)
        w, h = rnd.uniform(15, 60), rnd.uniform(15, 60)
        if math.hypot(x, z) < 40 or math.hypot(x - 800, z) < 40:
            continue
        walls.append((x, z, x + w, z + h))
    return tuple(walls)


class SlowScreen(SimScreen):
    """~2 s per tick like the real HUD reading (two grabs per tick)."""
    def grab(self):
        self.c.sleep(1.0)
        self.w.step()
        return np.zeros((2, 2, 3), np.uint8)


@pytest.mark.parametrize("seed", range(6))
def test_city_with_slow_vision_does_not_run_off(tmp_path, monkeypatch, seed):
    """
    Marc's second and third in-game drives (Theed): with ~2 s vision ticks the
    old cell-by-cell recalibration overshot, marked clear cells as walls, and
    the bot kept heading away from the waypoint. Buildings, 2 s ticks, coord
    lag and an OCR misread every 6th distance: it must get there without ever
    ending up much further away than it started.
    """
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    world = World(clock, target=(800.0, 0.0), walls=_city(seed), right_is_clockwise=True,
                  mounted_lag_s=0.5)
    worst = [0]
    step = world.step
    def tracked():
        step()
        worst[0] = max(worst[0], world.dist())
    world.step = tracked
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    r = NavigationRunner(s, hud=SimHud(world, misread_every=6), keys=SimKeys(world, clock),
                         screen=SlowScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 900
    r.navigate()
    assert world.dist() <= s.nav["stop_dist"], f"ended {world.dist()}m away"
    assert worst[0] <= 800 + 100, f"got {worst[0]}m away (started 800m)"


def test_run_is_recorded(tmp_path, monkeypatch):
    """Every run leaves a folder with ticks, events, screenshots and a report."""
    monkeypatch.delenv("JEDAI_NO_RECORD", raising=False)
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    world = World(clock, target=(400.0, 0.0), walls=WALL, right_is_clockwise=True)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["paths"]["debug_dir"] = str(tmp_path / "runs")
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock),
                         screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 900
    r.navigate()
    (run,) = list((tmp_path / "runs").iterdir())
    for name in ("ticks.jsonl", "events.jsonl", "console.log", "report.html", "path.png",
                 "distance.png", "summary.txt"):
        assert (run / name).exists(), name
    assert list((run / "shots").glob("*.jpg"))
    kinds = (run / "events.jsonl").read_text()
    assert '"stuck"' in kinds and ('"unstick"' in kinds or '"follow"' in kinds) and '"end"' in kinds


def test_height_misreads_are_logged_with_crops(tmp_path, monkeypatch):
    """Marc, 7 Nov: log height reads (and crops of odd ones) for review; don't feed D*."""
    monkeypatch.delenv("JEDAI_NO_RECORD", raising=False)
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    world = World(clock, target=(300.0, 0.0), right_is_clockwise=True)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["paths"]["debug_dir"] = str(tmp_path / "runs")
    hud = SimHud(world)
    n = {"i": 0}
    real = hud.read_coords

    def coords(frame):
        x, _, z = real(frame)
        n["i"] += 1
        return x, (None if n["i"] % 11 == 0 else 99.0 if n["i"] % 7 == 0 else 10.0), z
    hud.read_coords = coords
    screen = SimScreen(world, clock)
    grab = screen.grab
    screen.grab = lambda: np.pad(grab(), ((0, 98), (0, 98), (0, 0)))     # a frame big enough to crop
    r = NavigationRunner(s, hud=hud, keys=SimKeys(world, clock), screen=screen)
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 600
    r.navigate()
    (run,) = list((tmp_path / "runs").iterdir())
    ev = (run / "events.jsonl").read_text()
    assert '"height_jump"' in ev and '"height_missing"' in ev
    assert list((run / "shots" / "crops").glob("*height*.png"))
    summary = (run / "summary.txt").read_text()
    assert "Height:" in summary and "missing" in summary
    assert world.dist() <= s.nav["stop_dist"]            # navigation unaffected


@pytest.mark.parametrize("walls", [
    ((140, -150, 150, 150),),                                           # 300 m wall
    pytest.param(((140, -100, 150, 100), (40, 100, 150, 110), (40, -110, 150, -100)),
                 marks=pytest.mark.xfail(reason="KNOWN: deep dead ends take longer than 15 min",
                                         strict=False)),
], ids=["300m-wall", "dead-end-pocket"])
def test_long_wall_and_pocket_with_slow_vision(tmp_path, monkeypatch, walls):
    """
    In-game (Theed): stuck 31 times within 20 m, D* steering straight back into
    the same wall after every unstick. Wall-following (angled into the wall so
    the game slides the bot along it) gets round; v0.20 logic and the first
    unstick version both failed these in 15 minutes.
    """
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    world = World(clock, target=(400.0, 0.0), walls=walls, right_is_clockwise=True)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.nav["no_progress_s"] = 1500       # at his real 5.1 m/s the way round 300 m takes 20 min at 2 s a look
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock),
                         screen=SlowScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 1500
    r.navigate()
    assert world.dist() <= s.nav["stop_dist"], f"ended {world.dist()}m away"


def test_on_foot_arrives_within_10m(tmp_path, monkeypatch):
    """Marc: running, it called success at 45 m. On foot it must get within stop_dist_on_foot."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["1", "0"])                                   # running, waypoint 0
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    world = World(clock, target=(300.0, 0.0), right_is_clockwise=True)
    world.SPEED = _load_settings(local_file="none.yaml").load_vehicles()["running"]["max"]   # on foot, as configured
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SlowScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 600
    r.navigate()
    assert world.dist() <= s.nav["stop_dist_on_foot"], f"ended {world.dist()}m away"


def test_gives_up_when_trapped(tmp_path, monkeypatch):
    """7 Nov: wedged in a corner it tried 77 times in 15 min. Boxed in, it must give up."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    box = ((-20, -20, 20, -4), (-20, 4, 20, 20), (-20, -20, -4, 20), (4, -20, 20, 20))   # 8 m pen, thick walls
    world = World(clock, target=(300.0, 0.0), walls=box, right_is_clockwise=True)
    world.SPEED = _load_settings(local_file="none.yaml").load_vehicles()["running"]["max"]   # on foot, as configured
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1
    s.raw["navigation"]["default_vehicle"] = "running"
    s.raw["harness"]["mount_key"] = ""
    s.raw["navigation"]["area_layers"] = True        # 29 Nov: off by default; the old path still works
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.should_stop = lambda: clock.t > 1000 + 3600
    t0 = clock.t
    r.navigate(target_name="Theed Starport")
    assert r._end_reason == "trapped"
    assert clock.t - t0 < 2400, f"took {clock.t - t0:.0f}s to give up"
    # Marc, 7 Nov: boxed in -> flagged for review and mapped on its own layer first
    areas = r.db.areas()
    assert len(areas) == 1 and areas[0]["status"] == "pending_review"
    assert "trapped on its own layer too" in areas[0]["notes"]
    layer = r.db.get_cells_in_region(f"naboo@area{areas[0]['id']}", -60, 60, -60, 60)
    assert layer, "nothing mapped on the area layer"


def test_duplicate_coordinate_read_is_ignored(tmp_path):
    """7 Nov: z read from the x digits ((-5028, -5028)) got accepted and stopped a good run."""
    clock = Clock()
    world = World(clock, target=(300.0, 0.0))
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    hud = SimHud(world)
    r = NavigationRunner(s, hud=hud, keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    seq = iter([(-5028.0, 5.0, 3053.0)] + [(-5028.0, 5.0, -5028.0)] * 6)
    hud.read_coords = lambda frame: next(seq)
    for _ in range(7):
        r.update_coords(None)
    assert r.player[::2] == (-5028.0, 3053.0)


def test_stops_when_killed(tmp_path, monkeypatch):
    """7 Nov: killed by nightspiders while it kept steering. The chat says so: stop."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    world = World(clock, target=(2000.0, 0.0), right_is_clockwise=True)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 900
    t0 = clock.t
    base = ["you have entered theed"]
    r.chat_lines = lambda frame=None: base + (["you were slain by a nightspider aggressor. requesting clone activation..."]
                                              if clock.t - t0 > 60 else [])
    assert r.navigate(target_name="Theed Starport") == "dead"
    assert clock.t - t0 < 90



# ---------------------------------------------------------------------------
# 8 Nov mode: the navmesh is the map, 2 m cells, map only when stuck, two strikes
# ---------------------------------------------------------------------------

def _new_mode_run(tmp_path, monkeypatch, world, navmesh_walls, minutes=15, screen_cls=None):
    clock = world.clock
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    s = _load_settings(local_file="none.yaml")             # the real (new) settings
    s.raw["navigation"]["standing_turn_deg_s"] = 100.0     # the simulator turns as fast standing as moving
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1

    def navmesh(wx, wz):                                    # what the navmesh says is walkable
        return 0.0 if any(x0 <= wx <= x1 and z0 <= wz <= z1 for x0, z0, x1, z1 in navmesh_walls) else 1.0
    monkeypatch.setattr(runner_mod.NavigationRunner, "_navmesh_prior", lambda self, p: navmesh)
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock),
                         screen=(screen_cls or SimScreen)(world, clock))
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 60 * minutes
    r.navigate()
    return s


def test_new_mode_navmesh_wall_driven_round_without_bumping(tmp_path, monkeypatch):
    walls = ((140, -150, 150, 150),)
    world = World(Clock(), target=(400.0, 0.0), walls=walls, right_is_clockwise=True)
    s = _new_mode_run(tmp_path, monkeypatch, world, navmesh_walls=walls)
    assert world.dist() <= s.nav["stop_dist"], f"ended {world.dist()}m away"


@pytest.mark.parametrize("seed", range(3))
def test_new_mode_city_with_navmesh(tmp_path, monkeypatch, seed):
    walls = _city(seed)
    world = World(Clock(), target=(800.0, 0.0), walls=walls, right_is_clockwise=True, mounted_lag_s=0.5)
    s = _new_mode_run(tmp_path, monkeypatch, world, navmesh_walls=walls, screen_cls=SlowScreen)
    assert world.dist() <= s.nav["stop_dist"], f"ended {world.dist()}m away"


def test_new_mode_wall_missing_from_navmesh(tmp_path, monkeypatch):
    """The navmesh is wrong here (a wall it doesn't know): bumps must teach the map."""
    world = World(Clock(), target=(400.0, 0.0), walls=((140, -60, 150, 60),), right_is_clockwise=True)
    s = _new_mode_run(tmp_path, monkeypatch, world, navmesh_walls=())
    assert world.dist() <= s.nav["stop_dist"], f"ended {world.dist()}m away"


def test_pocket_on_foot_is_sealed_and_left_the_way_it_came(tmp_path, monkeypatch, capsys):
    """16 Nov (Marc): 26 bumps inside a 6 m box, 'failed to get out of a hole'. A dead end the
    navmesh doesn't know, entered on foot: after a few bumps the pocket is closed as a whole and
    the bot walks back out along its own track, then round."""
    pocket = ((136, -22, 144, 22), (100, 14, 144, 22), (100, -22, 144, -14))      # open to the west only, 36 m deep
    world = World(Clock(), target=(400.0, 0.0), walls=pocket, right_is_clockwise=True)
    world.SPEED = _load_settings(local_file="none.yaml").load_vehicles()["running"]["max"]   # on foot, as configured
    clock = world.clock
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    s = _load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1
    s.raw["navigation"]["default_vehicle"] = "running"
    s.raw["navigation"]["standing_turn_deg_s"] = 100.0
    s.raw["harness"]["mount_key"] = ""
    monkeypatch.setattr(runner_mod.NavigationRunner, "_navmesh_prior", lambda self, p: (lambda wx, wz: 1.0))
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.should_stop = lambda: clock.t > 1000 + 60 * 20
    r.navigate()
    out = capsys.readouterr().out
    key = [ln for ln in out.splitlines() if any(w in ln for w in ("BACKTRACK", "Backed out", "off-limits", "trapped", "AREA", "no route"))]
    assert world.dist() <= s.nav.get("stop_dist_on_foot", 10) + 2, f"ended {world.dist()}m away ({r._end_reason})\n" + "\n".join(key[:60])
    assert "trapped" not in out


# ---------------------------------------------------------------------------
# 20 Nov (Marc): walking up a hill is slow, and slow was read as stuck. The
# grinding check (< 8 m in 6 s) and the stop check (< 10% of max speed) marked
# the hillside blocked, and D* routed away from the only way up.
# ---------------------------------------------------------------------------

def _hill_run(tmp_path, monkeypatch, grade, minutes=25):
    hill = ((80, -400, 220, 400, grade),)        # a long hillside: going round it is a big detour
    world = World(Clock(), target=(300.0, 0.0), right_is_clockwise=True, slopes=hill)
    world.SPEED = _load_settings(local_file="none.yaml").load_vehicles()["running"]["max"]   # on foot, as configured
    clock = world.clock
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    s = _load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1
    s.raw["navigation"]["default_vehicle"] = "running"
    s.raw["navigation"]["standing_turn_deg_s"] = 100.0
    s.raw["harness"]["mount_key"] = ""
    monkeypatch.setattr(runner_mod.NavigationRunner, "_navmesh_prior", lambda self, p: (lambda wx, wz: 1.0))
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SlowScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.should_stop = lambda: clock.t > 1000 + 60 * minutes
    walls_marked = []
    real_mark = r.navigator.mark
    def spy(wx, wz, state, replan_now=False, **kw):
        ok = real_mark(wx, wz, state, replan_now, **kw)
        if ok and state in (BLOCKED, SUSPECT) and 80 <= wx <= 220:
            walls_marked.append((round(wx), round(wz), state))
        return ok
    r.navigator.mark = spy
    t0 = clock.t
    r.navigate()
    return s, r, world, walls_marked, clock.t - t0


@pytest.mark.parametrize("grade", [0.16, 0.17], ids=["steep", "steeper"])
def test_slow_climb_is_not_a_wall(tmp_path, monkeypatch, grade):
    s, r, world, walls_marked, took = _hill_run(tmp_path, monkeypatch, grade)
    assert world.dist() <= s.nav.get("stop_dist_on_foot", 10) + 2, f"ended {world.dist()}m away ({r._end_reason})"
    assert not walls_marked, f"hillside marked as wall: {walls_marked[:10]}"
    assert world.y > 15, "never climbed the hill"


def test_slow_hillside_is_remembered_as_slow_not_blocked(tmp_path, monkeypatch):
    s, r, world, walls_marked, took = _hill_run(tmp_path, monkeypatch, 0.16)
    from jedai.navigation.grid_db import NavDatabase
    db = NavDatabase(str(tmp_path / "nav.db"))
    slow = db.get_slow_in_region("naboo", 80, 220, -400, 400, r.planner.resolution) if r.planner else []
    assert slow, "the slow hillside wasn't recorded"
    assert all(c["ratio"] < 0.6 for c in slow)


def test_hill_and_real_wall_still_detects_the_wall(tmp_path, monkeypatch):
    """Slow on a hill must not hide a real wall: pushing into one makes no progress."""
    hill = ((80, -400, 220, 400, 0.16),)
    wall = ((150, -60, 160, 60),)                    # a wall on the hillside, the navmesh doesn't know it
    world = World(Clock(), target=(300.0, 0.0), walls=wall, right_is_clockwise=True, slopes=hill)
    world.SPEED = _load_settings(local_file="none.yaml").load_vehicles()["running"]["max"]   # on foot, as configured
    clock = world.clock
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    s = _load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1
    s.raw["navigation"]["default_vehicle"] = "running"
    s.raw["navigation"]["standing_turn_deg_s"] = 100.0
    s.raw["harness"]["mount_key"] = ""
    monkeypatch.setattr(runner_mod.NavigationRunner, "_navmesh_prior", lambda self, p: (lambda wx, wz: 1.0))
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SlowScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.should_stop = lambda: clock.t > 1000 + 60 * 30
    r.navigate()
    assert world.dist() <= s.nav.get("stop_dist_on_foot", 10) + 2, f"ended {world.dist()}m away ({r._end_reason})"


def test_trapped_keeps_the_main_map_by_default(tmp_path, monkeypatch):
    """29 Nov (Marc: keep what it learns): boxed in ends the leg on the main map. No area layer,
    nothing deleted, so the next leg starts from everything this one learned."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    answers = iter(["", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    box = ((-20, -20, 20, -4), (-20, 4, 20, 20), (-20, -20, -4, 20), (4, -20, 20, 20))
    world = World(clock, target=(300.0, 0.0), walls=box, right_is_clockwise=True)
    world.SPEED = _load_settings(local_file="none.yaml").load_vehicles()["running"]["max"]
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["right_turn_sign"] = -1
    s.raw["navigation"]["default_vehicle"] = "running"
    s.raw["harness"]["mount_key"] = ""
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.should_stop = lambda: clock.t > 1000 + 3600
    r.navigate(target_name="Theed Starport")
    assert r._end_reason == "trapped"
    assert r.db.areas() == []
    assert r.db.get_cells_in_region("naboo", -60, 60, -60, 60), "the main map kept what it learned"


def _open_field(tmp_path, monkeypatch, screen_cls, dist, yaw):
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    world = World(clock, target=(dist, 0.0))
    world.SPEED = world.MOUNTED_SPEED = 5.1
    world.TURN, world.yaw, world.dismounts = math.radians(42), yaw, 1
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"].update(turn_check=False, standing_turn_deg_s=42.0)
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=screen_cls(world, clock))
    r.apply_vehicle("running")
    r.mounted = False
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 120
    events, ev = [], nav_mod.Navigator._ev
    monkeypatch.setattr(nav_mod.Navigator, "_ev", lambda self, k, **kw: (events.append(k), ev(self, k, **kw))[1])
    res = r.navigate(target_name="Theed Starport", expect_dist=dist, target_xz=(dist, 0.0), stop_dist=3.0)
    return res, world, events


def test_he_turns_before_he_runs(tmp_path, monkeypatch):
    """24 Dec, Coronet: FORWARD went down before the first look at the route, so every walk that began
    facing the wrong way began with 4 m the wrong way."""
    res, world, _ = _open_field(tmp_path, monkeypatch, SlowScreen, 25.0, math.pi)      # facing away from it
    assert res == "arrived" and min(x for _t, x, _z in world.history) > -1.0


@pytest.mark.parametrize("dist,yaw", [(14.0, 0.9), (25.0, 3.2), (40.0, 1.7), (40.0, 4.8), (70.0, 0.1), (70.0, 3.2)])
def test_no_bumps_in_an_open_field(tmp_path, monkeypatch, dist, yaw):
    """24 Dec: 24 of 96 runs over empty ground had one. He stopped to look round, and the standing still
    counted as running without getting anywhere. Every one was saved as a wall."""
    res, _w, events = _open_field(tmp_path, monkeypatch, SlowScreen, dist, yaw)
    assert res == "arrived" and not {"stuck", "move_fail", "circling"} & set(events)


def test_a_walk_ends_when_he_is_suddenly_somewhere_else(tmp_path, monkeypatch):
    """24 Dec 23:46: the shuttle took him while he was walking. The walk went on, 7.6 km from its goal."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    world = World(clock, target=(200.0, 0.0), right_is_clockwise=True)
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["vision"]["enabled"] = False
    s.raw["navigation"]["turn_check"] = False
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.mounted = False
    flown = []

    def stop():
        if clock.t > 1020 and not flown:
            flown.append(clock.t)
            world.x, world.z = 5371.0, 2752.0
            world.history = [(clock.t, world.x, world.z)] if hasattr(world, "history") else []
        return clock.t > 1000 + 600
    r.should_stop = stop
    res = r.navigate(target_name="Theed Starport", expect_dist=200.0, target_xz=(200.0, 0.0), stop_dist=3.0)
    assert flown and res == "elsewhere" and clock.t - flown[0] < 30


def test_an_unreadable_panel_doesnt_stop_him(tmp_path, monkeypatch, capsys):
    """25 Dec 08:39, Kaadara: a mission (no coordinates), and against a bright wall the panel can't be read. He stood
    there waiting for it, 15 s at a time, still facing that wall, and after the fourth time gave up."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    world = World(clock, target=(150.0, 100.0), walls=[(60.0, 70.0, -40.0, 75.0)], right_is_clockwise=True)
    world.dismounts, world.SPEED = 1, 5.4

    blind = []                  # from when he has a rough idea of the place

    class Hud(SimHud):
        def waypoints(self, frame, should_stop=None):
            if r.navigator.est_locked:
                blind.append(clock.t)
                if clock.t < blind[0] + 50 and self.w.dist() > 45:
                    return iter([])
            return super().waypoints(frame, should_stop)

    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"]["estimate_known_m"] = 0            # it never becomes good enough to count as known
    r = NavigationRunner(s, hud=Hud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.apply_vehicle("running")
    r.mounted = False
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 600
    res = r.navigate(target_name="Theed Starport", expect_dist=180)
    assert res == "arrived", res
    assert blind and "Lost for" not in capsys.readouterr().out


def test_a_panel_read_as_1_all_the_time_is_not_an_arrival(tmp_path, monkeypatch):
    """25 Dec 09:34, Kaadara: 33 m, 24 m, 23 m all read as "1"; the eighth was believed: "arrived", 18 m short."""
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    world = World(clock, target=(150.0, 100.0), walls=[(60.0, 70.0, -40.0, 75.0)], right_is_clockwise=True)
    world.dismounts, world.SPEED = 1, 5.4

    class Hud(SimHud):
        def _distance(self):
            d = self.w.dist()
            return 1 if 12 <= d < 60 and r.navigator.known_target is not None else d

    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    r = NavigationRunner(s, hud=Hud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.apply_vehicle("running")
    r.mounted = False
    r.vel_tracker._clock = clock.time
    r.should_stop = lambda: clock.t > 1000 + 600
    res = r.navigate(target_name="Theed Starport", expect_dist=180, stop_dist=10.0)
    assert res == "arrived" and world.dist() <= 12


def test_a_name_with_a_letter_misread_is_still_that_name(tmp_path, monkeypatch):
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    clock = Clock()
    world = World(clock, target=(50.0, 0.0))
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    rows = [{"name": "ecret Passcodes", "distance": 19}, {"name": "route_npc", "distance": 40}, {"name": None, "distance": 7}]
    monkeypatch.setattr(r, "scan_for_waypoints", lambda: rows)
    assert r.choose_waypoint("secret passcodes") == {"name": "secret passcodes", "distance": 19}
    assert r.choose_waypoint("hand-canry yital") is None


def test_the_chat_is_read_beside_the_driving(tmp_path):
    """25 Dec: every 6 s he ran on for 1.2 to 1.8 s without looking, because the chat was being read."""
    import threading
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    clock = Clock()
    world = World(clock, target=(50.0, 0.0))
    r = NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=SimScreen(world, clock))
    r.hud.waypoint_reader = SimpleNamespace(ocr=object())
    go, seen = threading.Event(), [["hello there"], ["hello there", "you have been slain by a krahb"]]
    r.chat_lines = lambda frame=None: go.wait(5) and seen.pop(0)
    r._clone_window_up = lambda frame: True
    r._chat_t = -1e9
    assert r._chat_watch("a picture") is None and r._chat_job.is_alive()      # came straight back
    assert r._chat_watch("a picture") is None
    go.set()
    r._chat_job.join(5)
    assert r._chat_watch("a picture") is None and r._chat_job is None         # the first look: what was there before
    r._chat_t = -1e9
    r._chat_watch("a picture")
    r._chat_job.join(5)
    assert r._chat_watch("a picture") == "dead"
