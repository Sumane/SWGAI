"""The client crashes in the middle of something (25 Dec 02:47, Theed): notice it, don't learn from it, start it again."""
import sqlite3
from types import SimpleNamespace as NS

import numpy as np
from test_boot import SPLASH, WORLD, B, Runner, Settings
from test_chain_resume import _loop_rig, _paid
from test_simulated_drive import Clock, SimHud, SimKeys, SimScreen, World

from jedai.config import load_settings
from jedai.harness.skill import Result, Skill
from jedai.harness.skills import boot as boot_mod
from jedai.navigation import navigator as nav_mod
from jedai.navigation import runner as runner_mod
from jedai.perception.screen import Screen

BOX = B(("the program swgemu.exe has encountered a serious", [190, 180, 490, 194]), ("problem and needs to close.", [190, 194, 400, 208]),
        ("show details", [370, 412, 440, 428]), ("close", [488, 412, 520, 428]))


def test_still_for_counts_only_the_same_picture():
    s, rng = Screen(1), np.random.default_rng(0)
    a, b = (rng.integers(0, 255, (1440, 2560, 3), np.uint8) for _ in range(2))
    for t in (0.0, 5.0, 9.0):
        s.note(a, now=t)
    assert s.still_for() == 9.0
    s.note(b, now=10.0)
    assert s.still_for() == 0.0


def test_a_frozen_game_ends_the_walk_and_leaves_no_bumps(tmp_path, monkeypatch):
    clock = Clock()
    for mod in (nav_mod, runner_mod):
        monkeypatch.setattr(mod.time, "time", clock.time)
        monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    from jedai.navigation import move_evidence
    monkeypatch.setattr(move_evidence.time, "time", clock.time)
    world = World(clock, target=(300.0, 0.0), right_is_clockwise=True)
    world.SPEED = 5.4

    class Freezes(SimScreen):
        def still_for(self):
            return max(0.0, clock.t - 1030.0)

    step = world.step

    def stepped():
        if clock.t < 1030.0:
            return step()
        world.last = clock.t
        return None
    world.step = stepped
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["nav_db"] = str(tmp_path / "nav.db")
    s.raw["navigation"].update(right_turn_sign=-1, default_vehicle="running", turn_check=False)
    s.raw["harness"]["mount_key"] = ""
    for k in ("vision", "depth_hints"):
        s.raw.setdefault(k, {})["enabled"] = False
    r = runner_mod.NavigationRunner(s, hud=SimHud(world), keys=SimKeys(world, clock), screen=Freezes(world, clock))
    r.vel_tracker._clock = clock.time
    r.apply_vehicle("running")
    r.should_stop = lambda: clock.t > 1000 + 900
    assert r.navigate(target_name="Theed Starport", expect_dist=300, target_xz=(300.0, 0.0), stop_dist=3.0) == "game_frozen"
    assert clock.t < 1030 + 60
    assert sqlite3.connect(tmp_path / "nav.db").execute("select coalesce(sum(fails), 0) from nav_moves").fetchone()[0] == 0


def _boot(monkeypatch, tmp_path, screens, pids):
    clock = iter(range(0, 100_000, 1)).__next__
    sk = boot_mod.BootToGame(Runner(), Settings(), sleep=lambda s: None, clock=clock)
    frame, seq, launched = np.zeros((1440, 2560, 3), np.uint8), iter(screens), []
    monkeypatch.setattr(sk, "_look", lambda label="": (frame, next(seq)))
    monkeypatch.setattr(sk, "_dir", lambda: tmp_path)
    monkeypatch.setattr(sk, "_anomaly", lambda *a, **k: None)
    monkeypatch.setattr(sk, "_display_up", lambda: True)
    monkeypatch.setattr(sk, "_running", lambda pattern: bool(pids) or pattern != "SWGEmu.exe")
    monkeypatch.setattr(sk, "_client_pids", lambda: list(pids))
    monkeypatch.setattr(sk, "_controller_pids", lambda: [])
    monkeypatch.setattr(sk, "_hud_reads", lambda: True)
    monkeypatch.setattr(sk, "_launch_game", lambda: (launched.append(1), pids.append(99)))
    sk.runner.screen = NS(grab=lambda: frame)
    return sk, launched


def test_boot_closes_the_dead_client_and_starts_a_new_one(monkeypatch, tmp_path):
    """The dead client's last picture shows coordinates: read first, they'd say "in the world"."""
    pids = [42]
    sk, launched = _boot(monkeypatch, tmp_path, [WORLD + BOX, SPLASH, WORLD, WORLD, WORLD], pids)
    click = sk.runner.keys.click
    sk.runner.keys.click = lambda x, y, button="left": (click(x, y), pids.clear())
    monkeypatch.setattr("jedai.perception.mouse_mode.ensure_pointer_mode", lambda *a: True)
    res = sk.run(NS())
    assert res.ok and launched == [1] and sk.runner.keys.calls[0] == ("click", 504, 420)
    assert res.data["seen"][0] == "crashed"


def test_boot_kills_a_client_whose_box_wont_close(monkeypatch, tmp_path):
    pids, killed = [42], []
    sk, launched = _boot(monkeypatch, tmp_path, [WORLD + BOX, WORLD, WORLD, WORLD], pids)
    monkeypatch.setattr("os.kill", lambda pid, sig: (killed.append(pid), pids.clear()))
    monkeypatch.setattr("jedai.perception.mouse_mode.ensure_pointer_mode", lambda *a: True)
    assert sk.run(NS()).ok and killed == [42] and launched == [1]


def test_the_kill_key_works_again_on_the_new_display():
    import time

    from jedai.platform_io import LatchedKeyState
    made = []

    class Inner:
        def __init__(self):
            made.append(self)

        def is_pressed(self, k):
            if len(made) == 1:
                raise ConnectionError("display gone")
            return True
    st = LatchedKeyState(Inner, ["F8"], poll_s=0.02)
    t0 = time.time()
    while not st.is_pressed("F8") and time.time() - t0 < 5:
        time.sleep(0.05)
    assert st.is_pressed("F8") and len(made) == 2


def test_boot_gives_up_on_a_client_that_keeps_crashing(monkeypatch, tmp_path):
    pids = [42]
    sk, launched = _boot(monkeypatch, tmp_path, [WORLD + BOX] * 9, pids)
    click = sk.runner.keys.click
    sk.runner.keys.click = lambda x, y, button="left": (click(x, y), pids.clear())
    res = sk.run(NS())
    assert not res.ok and res.reason == "client_wont_stay_up" and len(launched) == 2


def test_the_delivery_goes_on_after_a_crash(tmp_path):
    """One crash on the way to the customer: booted again, the same mission carried on with, and paid."""
    title = "Inheritance Notification"
    chain, calls, state = _loop_rig(tmp_path, [Result("ok", "picked_up"), Result("failed", "game_frozen"), _paid(90)], held=(title,))
    boots = []
    chain.registry.register(NS(name="boot", preconditions=lambda *a, **k: None, runner=NS(screen=None),
                               run=lambda state, **a: boots.append(1) or Result("ok")))
    res = chain.deliver_many(1)
    assert res.ok and boots == [1] and res.data["tries"] == 2
    assert [c[0] for c in calls].count("take_mission") == 1


def test_a_client_that_wont_come_back_ends_the_run(tmp_path):
    chain, calls, state = _loop_rig(tmp_path, [Result("failed", "game_frozen")] * 5, held=("Inheritance Notification",))
    chain.escalate = lambda *a, **k: None
    chain.registry.register(NS(name="boot", preconditions=lambda *a, **k: None, runner=NS(screen=None),
                               run=lambda state, **a: Result("failed", "timeout")))
    res = chain.deliver_many(3)
    assert not res.ok and res.reason == "game_crashed" and res.data["tries"] == 1


def _deaf_rig(tmp_path, looks, boot=Result("ok")):
    title = "Inheritance Notification"
    chain, calls, state = _loop_rig(tmp_path, [Result("ok", "picked_up"), _paid(90)], held=(title,))
    chain.escalate = lambda *a, **k: None
    boots, left = [], list(looks)
    chain.registry.register(NS(name="boot", preconditions=lambda *a, **k: None, runner=NS(screen=None),
                               run=lambda state, **a: boots.append(a) or boot))

    class Clean(Skill):
        name = "clean_waypoints"
        runner = NS(keys=NS(tap=lambda *a, **k: None))

        def run(self, state, **a):
            return left.pop(0) if left else Result("ok", "", {})
    chain.registry._skills["clean_waypoints"] = Clean()
    return chain, boots, left


def test_a_game_that_takes_no_clicks_is_started_afresh(tmp_path, monkeypatch):
    """25 Dec 07:09 and 09:51: the picture went on, but the datapad took no click and no key, until a new start."""
    monkeypatch.setattr("jedai.harness.chain.time.sleep", lambda s: None)
    deaf = Result("failed", "anomaly", {"anomalies": ["could_not_close"]})
    chain, boots, left = _deaf_rig(tmp_path, [deaf, deaf])
    res = chain.clean_waypoints("start of the run")
    assert res.ok and boots == [{"restart": True}] and not left


def test_one_bad_look_or_another_failure_is_no_reason_to_restart(tmp_path, monkeypatch):
    monkeypatch.setattr("jedai.harness.chain.time.sleep", lambda s: None)
    deaf = Result("failed", "anomaly", {"anomalies": ["could_not_close"]})
    other = Result("failed", "anomaly", {"anomalies": ["confirm_mismatch"]})
    chain, boots, left = _deaf_rig(tmp_path, [deaf, other, deaf])
    assert chain.clean_waypoints("start of the run").ok and boots == []


def test_a_restart_closes_our_game_first(monkeypatch, tmp_path):
    pids, killed = [42], []
    sk, launched = _boot(monkeypatch, tmp_path, [WORLD] * 9, pids)
    monkeypatch.setattr("os.kill", lambda pid, sig: (killed.append(pid), pids.clear()))
    monkeypatch.setattr("jedai.perception.mouse_mode.ensure_pointer_mode", lambda *a: True)
    assert sk.run(NS(), restart=True).ok and killed == [42] and launched == [1]
