"""Harness v0: world points, state, skills, log, System 2, supervisor. No game needed."""

import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

from jedai.data import load_world_points
from jedai.harness.log import SkillLog
from jedai.harness.skill import Result, Skill, SkillRegistry
from jedai.harness.skills import default_registry
from jedai.harness.skills.navigation import Dismount, Mount, NavigateTo, _sync_mount
from jedai.harness.state import WorldState
from jedai.harness.supervisor import Supervisor
from jedai.harness.system2 import BadgeCollector, Decision

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


# --- world points ------------------------------------------------------------

def test_world_points_content():
    wp = load_world_points()
    for p in ["corellia", "dantooine", "dathomir", "endor", "lok", "naboo", "rori", "talus", "tatooine", "yavin4"]:
        assert any(t["kind"] == "starport" for t in wp[p]["travel"]), p
    cor = {t["name"]: t for t in wp["corellia"]["travel"]}
    assert cor["Coronet Starport"] == {"name": "Coronet Starport", "x": -66.76, "z": -4711.33,
                                       "height": 28.0, "kind": "starport", "interplanetary": True}
    assert cor["Coronet Shuttle A"]["kind"] == "shuttleport"
    bv = {b["key"]: b for b in wp["corellia"]["badges"]}["badge_bela_vistal_fountain"]
    assert (bv["x"], bv["z"], bv["badge_id"], bv["radius"]) == (6767, -5617, 81, 30)
    assert all(b["radius"] > 0 and isinstance(b["badge_id"], int) for p in wp.values() for b in p["badges"])
    assert "tutorial" not in wp


def test_extract_is_reproducible(tmp_path):
    src = ROOT / "data/core3/planet_manager.lua"
    if not src.exists():
        pytest.skip("planet_manager.lua not downloaded")
    out = tmp_path / "wp.json"
    subprocess.run([sys.executable, "scripts/extract_world_points.py", "--src", str(src), "--out", str(out)],
                   cwd=ROOT, check=True, capture_output=True)
    assert json.loads(out.read_text()) == load_world_points()


# --- state -------------------------------------------------------------------

def test_state_roundtrip_and_persistence(tmp_path):
    db = tmp_path / "s.db"
    s = WorldState(db)
    for k, v in {"a": "x", "b": 3, "c": 1.5, "d": [1, 2], "e": {"k": 1}}.items():
        s.set(k, v)
        assert s.get(k) == v
    assert s.get("missing", 7) == 7
    assert s.position() is None
    s.set_position("naboo", 1.0, 2.0)
    s.add_badge("b1")
    s.add_badge("b1")
    s.close()
    s = WorldState(db)
    assert s.position() == ("naboo", 1.0, 2.0)
    assert s.badges() == {"b1"} and s.has_badge("b1") and not s.has_badge("b2")
    assert s.snapshot()["d"] == [1, 2]


def test_recent_failures_window():
    clk = Clock()
    s = WorldState(":memory:", clock=clk)
    s.record_failure("navigate_to", "b1", "stuck")
    s.record_failure("navigate_to", "b2", "stuck")
    clk.t += 4000
    s.record_failure("navigate_to", "b1", "stuck")
    assert s.recent_failures("navigate_to", "b1") == 1
    assert s.recent_failures("navigate_to", "b1", within_s=10000) == 2
    assert s.recent_failures("mount", "b1") == 0


# --- skills ------------------------------------------------------------------

def test_boot_reads_the_entered_city_from_the_chat():
    """22 Nov: after a crash mid-flight the saved planet is stale; the login chat re-sends
    'You have entered <city>' and that line tells go.py where the character woke up. The
    OCR splits chat lines across boxes, so the reader joins them."""
    from jedai.harness.skills.boot import BootToGame
    # one box, plain
    assert BootToGame._entered_city([("You have entered Coronet.", (100, 1300, 300, 20))]) == "Coronet"
    # split across boxes on the same line
    assert BootToGame._entered_city([("You have", (100, 1300, 90, 20)),
                                     ("entered Coronet.", (200, 1302, 160, 20))]) == "Coronet"
    # a multi-word city
    assert BootToGame._entered_city([("You have entered Bela", (100, 1300, 220, 20)),
                                     ("Vistal", (330, 1300, 60, 20))]) == "Bela Vistal"
    # other chat lines: nothing
    assert BootToGame._entered_city([("Payment of 500 credits.", (100, 1300, 200, 20))]) is None
    assert BootToGame._entered_city([]) is None


class FakeKeys:
    def __init__(self):
        self.typed, self.pressed, self.dismounts, self.combos = [], [], [], []

    def type_text(self, t):
        self.typed.append(t)

    def chat(self, t):
        self.typed.append(t)

    def press(self, k):
        self.pressed.append(k)

    def dismount(self, *a):
        self.dismounts.append(a)

    def combo(self, *a):
        self.combos.append(a)


class _FakeWaypoint:
    def __init__(self, name, distance):
        self.name, self.distance, self.center, self.arrow, self.box = name, distance, (0, 0), None, None


class _FakeHud:
    """The waypoint row appears once /waypoint has been typed `panel_wp_after` times:
    1 = the command works on the first try (the live behaviour), 2 = the first
    attempt silently fails (21 Nov 03:07), high = the command never takes effect."""

    def __init__(self, runner):
        self.runner = runner

    def waypoints(self, frame, should_stop=lambda: False):
        wp_chats = [t for t in self.runner.keys.typed if t.startswith("/waypoint")]
        if len(wp_chats) < self.runner.panel_wp_after:
            return []
        return [_FakeWaypoint("Waypoint", 100 + 10 * len(wp_chats))]


class _FakeScreen:
    def grab(self):
        return object()


class FakeRunner:
    def __init__(self, outcome="arrived", pos=(10.0, 20.0), panel_wp_after=1):
        self.keys = FakeKeys()
        self.outcome, self.pos = outcome, pos
        self.navigated = []
        self.mounted, self.current_vehicle = True, "swoop"
        self.walk_to = None
        self.chats = []            # successive chat_lines() results; last one repeats
        self.mounts = 0
        self.dismounts = 0
        self.panel_wp_after = panel_wp_after
        self.screen = _FakeScreen()
        self.hud = _FakeHud(self)

    def navigate(self, target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
        self.navigated.append(target_name)
        self.expect, self.target_xz, self.stop = expect_dist, target_xz, stop_dist
        if self.walk_to is not None and stop_dist is not None:
            self.pos = self.walk_to
        return self.outcome

    def read_position(self):
        return self.pos

    def chat_lines(self):
        if not self.chats:
            return []
        return self.chats.pop(0) if len(self.chats) > 1 else self.chats[0]

    def chat_mark(self):
        return ("ocr", self.chat_lines())

    def chat_since(self, mark):
        from jedai.perception.chat import new_lines
        return new_lines(mark[1], self.chat_lines())

    def mount(self):
        self.mounts += 1
        self.keys.press(FakeSettings.raw["harness"]["mount_key"])
        for c in FakeSettings.raw["harness"]["mount_commands"]:
            self.keys.chat(c)
        self.apply_vehicle("swoop")

    def dismount(self):
        self.dismounts += 1
        self.keys.dismount("command", "/dismount", "")
        self.store_vehicle()
        self.apply_vehicle("running")

    def should_stop(self):
        return False

    def store_vehicle(self):
        self.keys.press("STORE")

    def apply_vehicle(self, key):
        self.current_vehicle = key
        self.mounted = key not in ("walking", "running")


class FakeSettings:
    planet = "naboo"
    raw = {"harness": {"waypoint_command": "/waypoint {x:.0f} {z:.0f} {label}",
                       "waypoint_settle_s": 0, "mount_key": "F9", "mount_settle_s": 0,
                       "mount_commands": ["/tar spe", "/mount"], "mount_command_gap_s": 0}}
    nav = {"default_vehicle": "swoop", "foot_vehicle": "running", "dismount_method": "command",
           "dismount_command": "/dismount", "dismount_settle_secs": 0}


@pytest.mark.parametrize("outcome,status,reason", [
    ("arrived", "ok", ""), ("no_waypoint", "failed", "no_waypoint"),
    ("stopped", "stuck", "stopped"), ("crashed: ValueError: x", "failed", "crashed")])
def test_navigate_to_outcomes(outcome, status, reason):
    r = FakeRunner(outcome)
    s = WorldState(":memory:")
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=-5000.4, z=4200.6, label="badge_a")
    # the row is on the panel (panel_wp_after=1): one /waypoint, confirmed, no
    # vehicle dance - 21 Nov: the command works mounted or on foot
    assert r.keys.typed == ["/waypoint -5000 4201 badge_a"]
    assert r.dismounts == 0 and r.mounts == 0
    assert r.navigated == ["badge_a"]
    assert (res.status, res.reason) == (status, reason)
    assert res.data.get("confirmed_via") == "panel"
    assert s.position() == ("naboo", 10.0, 20.0)
    assert s.get("mounted") is True


def test_navigate_to_passes_expected_distance():
    r, s = FakeRunner(), WorldState(":memory:")
    s.set_position("naboo", 0.0, 0.0)
    NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=300.0, z=400.0, label="b")
    assert r.expect == 500.0 and r.target_xz == (300.0, 400.0)


def test_navigate_to_retries_when_the_row_never_appears_on_the_panel():
    """21 Nov: the command works mounted or on foot (the 03:07 row survived the
    client death), but the HUD panel window can be closed (fresh login). When the
    panel never shows a row, /waypoint is sent a second time before giving up -
    no vehicle dance in between."""
    r = FakeRunner(panel_wp_after=2)      # the first attempt's row never appears
    s = WorldState(":memory:")
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=100.0, z=0.0, label="b")
    wps = [t for t in r.keys.typed if t.startswith("/waypoint")]
    assert wps == ["/waypoint 100 0 b", "/waypoint 100 0 b"]
    assert r.dismounts == 0 and r.mounts == 0
    assert r.navigated == ["b"] and res.status == "ok"
    assert res.data.get("confirmed_via") == "panel"
    assert s.get("mounted") is True


class _NavDatapad(NavigateTo):
    """The datapad says what the test says: (labels, ok) for _datapad_rows."""
    def __init__(self, *a, dp=(), dp_ok=True, **k):
        super().__init__(*a, **k)
        self.dp, self.dp_ok, self.dp_calls = list(dp), dp_ok, 0

    def _datapad_rows(self, h):
        self.dp_calls += 1
        return self.dp, self.dp_ok


def test_navigate_to_confirms_via_datapad_when_the_panel_is_closed():
    """21 Nov (the actual case): the HUD waypoint window is closed after a fresh
    login, the panel stays empty, but the datapad's Waypoints tab shows the row.
    Confirmed on the first /waypoint - no second send."""
    r = FakeRunner(panel_wp_after=99)     # the panel never shows a row
    s = WorldState(":memory:")
    res = _NavDatapad(r, FakeSettings(), sleep=lambda _: None, dp=["route_b"]).run(s, x=100.0, z=0.0, label="b")
    wps = [t for t in r.keys.typed if t.startswith("/waypoint")]
    assert wps == ["/waypoint 100 0 b"]
    assert r.navigated == ["b"] and res.status == "ok"
    assert res.data.get("confirmed_via") == "datapad"
    assert s.get("mounted") is True


def test_navigate_to_fails_named_when_no_row_ever_appears():
    """If neither attempt produces a row (panel and datapad), fail
    'waypoint_not_set' before driving: a named reason that says the command, not
    the drive, is the problem. The FakeRunner's hud has no ocr reader, so the
    datapad check reports unreadable."""
    r = FakeRunner(panel_wp_after=99)
    s = WorldState(":memory:")
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=100.0, z=0.0, label="b")
    assert (res.status, res.reason) == ("failed", "waypoint_not_set")
    assert r.navigated == []                       # no wasted drive
    assert len([t for t in r.keys.typed if t.startswith("/waypoint")]) == 2
    assert s.get("mounted") is True                # left mounted, as found


def test_navigate_to_fails_when_the_datapad_shows_no_row_either():
    """The datapad was read fine and shows no bot waypoint: the command really
    didn't take. Two /waypoint attempts, then waypoint_not_set."""
    r = FakeRunner(panel_wp_after=99)
    s = WorldState(":memory:")
    res = _NavDatapad(r, FakeSettings(), sleep=lambda _: None, dp=[], dp_ok=True).run(
        s, x=100.0, z=0.0, label="b")
    assert (res.status, res.reason) == ("failed", "waypoint_not_set")
    assert r.navigated == []
    assert len([t for t in r.keys.typed if t.startswith("/waypoint")]) == 2


def test_walk_in_accepts_arrived_when_the_game_consumed_the_waypoint():
    """21 Nov (Keren door, run 010047): the game consumes the route waypoint on arrival.
    The first drive arrived 7 m from the door (stop 4 m); the walk-in's second drive
    rescanned the panel and found nothing -> no_waypoint although the bot was within
    walking distance. Accept the first drive's arrival: the travel skill's RouteFollower
    (or a blind walk) closes the last metres."""
    class TwoPhaseRunner(FakeRunner):
        def __init__(self):
            super().__init__(outcome="arrived", pos=(1445.0, 2769.0))
            self.outcomes = ["arrived", "no_waypoint"]

        def navigate(self, target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
            self.navigated.append(target_name)
            self.expect, self.target_xz, self.stop = expect_dist, target_xz, stop_dist
            return self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
    r = TwoPhaseRunner()
    s = WorldState(":memory:")
    s.set_position("naboo", 1445.0, 2769.0)
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=1438.0, z=2770.0, label="door", stop=4.0)
    assert res.ok and res.data["outcome"] == "arrived" and res.data["dist_to_target"] == 7.1
    assert r.navigated == ["door", "door"] and r.stop == 4.0
    # a real second-drive failure (stuck) is still a failure
    class StuckWalkIn(FakeRunner):
        def __init__(self):
            super().__init__(outcome="arrived", pos=(1445.0, 2769.0))
            self.outcomes = ["arrived", "stuck"]

        def navigate(self, target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
            self.navigated.append(target_name)
            self.stop = stop_dist
            return self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
    r2 = StuckWalkIn()
    s2 = WorldState(":memory:")
    s2.set_position("naboo", 1445.0, 2769.0)
    res2 = NavigateTo(r2, FakeSettings(), sleep=lambda _: None).run(s2, x=1438.0, z=2770.0, label="door", stop=4.0)
    assert not res2.ok and res2.status == "stuck"


OLD = ["you have earned the theed falls badge", "you have entered theed"]
NEW = OLD + ["you have earned the amidala's beach badge"]


def _badge_run(chats, walk_to=(300.0, 395.0)):
    r, s = FakeRunner(pos=(300.0, 360.0)), WorldState(":memory:")      # stopped 40 m out
    r.walk_to, r.chats = walk_to, chats
    s.set_position("naboo", 0.0, 0.0)
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=300.0, z=400.0, label="b", radius=10)
    return r, s, res


def test_badge_walk_in_and_confirm():
    r, s, res = _badge_run([OLD, NEW])
    assert (res.status, res.reason) == ("ok", "badge_confirmed") and "beach" in res.data["badge_message"]
    assert r.keys.dismounts and r.stop == 6.0 and s.get("mounted") is False
    # no vehicle dance around /waypoint anymore (21 Nov): only the walk-in's store
    assert r.keys.pressed == ["STORE"]
    assert res.data["dist_to_target"] == 5.0


def test_badge_old_message_is_not_confirmation():
    r, s, res = _badge_run([OLD, OLD, OLD])
    assert (res.status, res.reason) == ("failed", "no_badge_message")
    assert r.stop == 3.0                                     # went right onto the spot first


def test_badge_confirmed_on_second_look():
    r, s, res = _badge_run([OLD, OLD, NEW])
    assert res.ok and r.stop == 3.0


def test_badge_without_verification():
    st = FakeSettings()
    st.raw = {"harness": dict(FakeSettings.raw["harness"], verify_badges=False)}
    r, s = FakeRunner(pos=(300.0, 360.0)), WorldState(":memory:")
    r.walk_to = (300.0, 380.0)
    s.set_position("naboo", 0.0, 0.0)
    res = NavigateTo(r, st, sleep=lambda _: None).run(s, x=300.0, z=400.0, label="b", radius=10)
    assert (res.status, res.reason) == ("stuck", "outside_radius")


def test_choose_waypoint_by_distance():
    from jedai.navigation.runner import NavigationRunner
    r = NavigationRunner.__new__(NavigationRunner)
    r.scan_for_waypoints = lambda: [{"name": "Waupoint", "distance": 888}, {"name": "New waupoint", "distance": 446},
                                    {"name": "Theed", "distance": 8983}]
    assert r.choose_waypoint("badge_x", expect_dist=445.3)["distance"] == 446
    assert r.choose_waypoint("badge_x", expect_dist=2000) is None
    assert r.choose_waypoint("Theed")["distance"] == 8983


def test_mount_dismount():
    r, s, st = FakeRunner(), WorldState(":memory:"), FakeSettings()
    s.set("mounted", True)
    m, d = Mount(r, st, sleep=lambda _: None), Dismount(r, st, sleep=lambda _: None)
    assert m.preconditions(s) == "already mounted" and d.preconditions(s) is None
    assert d.run(s).ok and s.get("mounted") is False and r.current_vehicle == "running"
    assert r.keys.pressed == ["STORE"]
    assert d.preconditions(s) == "not mounted"
    r.keys.typed.clear()
    r.keys.pressed.clear()
    assert m.run(s).ok and s.get("mounted") is True and r.keys.pressed == ["F9"] and r.mounts == 1
    assert r.keys.typed == ["/tar spe", "/mount"]
    st2 = FakeSettings()
    st2.raw = {"harness": dict(FakeSettings.raw["harness"], mount_key="")}
    assert Mount(r, st2, sleep=lambda _: None).run(s).reason == "no_mount_key"


def test_mount_refuses_a_disabled_vehicle():
    """22 Nov (note s9): a disabled vehicle is gone for good. The precondition
    stops the skill (the chain then walks on foot), and the flag syncs both ways
    through _sync_mount so no run ever presses the key again."""
    r = FakeRunner()
    r.vehicle_disabled = 123.0
    s = WorldState(":memory:")
    s.set("vehicle_disabled", {"since": 123.0})
    assert Mount(r, FakeSettings(), sleep=lambda _: None).preconditions(s) == "vehicle_disabled"

    r2 = FakeRunner()
    s2 = WorldState(":memory:")
    s2.set("vehicle_disabled", {"since": 77.0})
    _sync_mount(r2, s2)
    assert r2.vehicle_disabled == 77.0                    # state -> runner

    r3 = FakeRunner()
    r3.vehicle_disabled = 99.0
    s3 = WorldState(":memory:")
    _sync_mount(r3, s3)
    assert s3.get("vehicle_disabled") == {"since": 99.0}  # runner -> state


def test_registry():
    reg = default_registry(FakeRunner(), WorldState(":memory:"), FakeSettings())
    assert reg.names() == ["abort_missions", "boot", "clean_waypoints", "close_in", "converse", "destroy_vehicle", "dismount", "find_nearest", "follow_waypoint", "frog", "held_missions", "level_route", "mission_npc", "mount", "navigate_to", "recover_from_death", "take_mission", "tend", "travel_to"]
    with pytest.raises(ValueError):
        reg.register(Mount(None, None))
    with pytest.raises(KeyError):
        reg.get("nope")


# --- log ---------------------------------------------------------------------

class OkSkill(Skill):
    name = "ok_skill"

    def run(self, state, **a):
        state.set("ran", True)
        return Result("ok", data={"n": 1})


class BoomSkill(Skill):
    name = "boom"

    def run(self, state, **a):
        raise RuntimeError("bang")


class Picky(Skill):
    name = "picky"
    ran = False

    def preconditions(self, state, **a):
        return "not today"

    def run(self, state, **a):
        self.ran = True
        return Result("ok")


def _lines(log):
    return [json.loads(x) for x in (log.session_dir / "skills.jsonl").read_text().splitlines()]


def test_log_records_everything(tmp_path):
    s = WorldState(":memory:")
    log = SkillLog(tmp_path, clock=Clock())
    assert log.run_logged(OkSkill(), s, "test", label="L").ok
    assert _lines(log)[0]["state_after"]["ran"] is True          # flushed mid-session
    p = Picky()
    r = log.run_logged(p, s, "test")
    assert r.reason == "precondition: not today" and not p.ran
    r = log.run_logged(BoomSkill(), s, "test", label="X")
    assert r.reason == "exception" and "bang" in r.data["traceback"]
    lines = _lines(log)
    assert [l["skill"] for l in lines] == ["ok_skill", "picky", "boom"]
    assert {"t", "args", "decided_by", "state_before", "state_after", "status", "reason", "data",
            "duration_s"} <= set(lines[0])
    assert s.recent_failures("boom", "X") == 1 and s.recent_failures("picky", "picky") == 1


# --- System 2 ----------------------------------------------------------------

WP = {"naboo": {"travel": [], "badges": [
    {"key": "near", "badge_id": 1, "x": 10, "z": 0, "radius": 30},
    {"key": "mid", "badge_id": 2, "x": 100, "z": 0, "radius": 30},
    {"key": "far", "badge_id": 3, "x": 1000, "z": 0, "radius": 30}]},
    "tatooine": {"travel": [], "badges": [{"key": "tat", "badge_id": 4, "x": 1, "z": 1, "radius": 30}]}}


def test_badge_collector_mounts_first():
    s = WorldState(":memory:")
    s.set_position("naboo", 0, 0)
    s.set("mounted", False)
    bc = BadgeCollector(WP, can_mount=True)
    assert bc.decide(s).skill == "navigate_to"            # 10 m away: just walk (Marc, 7 Nov)
    s.set_position("naboo", -1000, 0)
    assert bc.decide(s).skill == "mount"
    s.set("mounted", True)
    assert bc.decide(s).skill == "navigate_to"
    s.set("mounted", False)
    s.record_failure("mount", "mount", "x")
    s.record_failure("mount", "mount", "x")
    assert bc.decide(s).skill == "navigate_to"            # mounting keeps failing: go on foot
    assert BadgeCollector(WP).decide(s).skill == "navigate_to"


def test_badge_collector_order_and_skips():
    s = WorldState(":memory:")
    bc = BadgeCollector(WP, skip_keys={"mid"})
    assert bc.decide(s) is None                                   # no position yet
    s.set_position("naboo", 0, 0)
    d = bc.decide(s)
    assert d.args == {"x": 10, "z": 0, "label": "near", "radius": 30} and "10 m" in d.why
    bc.on_result(d, Result("ok"), s)
    assert bc.decide(s).args["label"] == "far"                    # mid skipped
    s.record_failure("navigate_to", "far", "stuck")
    assert bc.decide(s).args["label"] == "far"                    # 1 failure: still tried
    s.record_failure("navigate_to", "far", "stuck")
    assert bc.decide(s) is None                                   # 2 failures: given up
    bc.on_result(Decision("navigate_to", {"label": "x"}, ""), Result("stuck"), s)
    assert not s.has_badge("x")


# --- supervisor --------------------------------------------------------------

class Scripted:
    name = "scripted"

    def __init__(self, n):
        self.n, self.seen = n, []

    def decide(self, state):
        if self.n == 0:
            return None
        self.n -= 1
        return Decision("fake", {"label": f"d{self.n}"}, "test")

    def on_result(self, d, r, s):
        self.seen.append(r.status)


class Fake(Skill):
    name = "fake"

    def __init__(self, statuses, clock=None):
        self.statuses, self.clock = list(statuses), clock

    def run(self, state, **a):
        if self.clock:
            self.clock.t += 120
        st = self.statuses.pop(0) if self.statuses else "ok"
        if st == "raise":
            raise KeyboardInterrupt
        return Result(st)


def _sup(tmp_path, statuses, n=5, clock=None, **kw):
    reg = SkillRegistry()
    clock = clock or Clock()
    reg.register(Fake(statuses, clock))
    s = WorldState(":memory:")
    log = SkillLog(tmp_path, clock=clock)
    return Supervisor(reg, s, log, Scripted(n), planet="naboo", clock=clock, **kw), s, log


def test_supervisor_done_and_position(tmp_path):
    sup, s, log = _sup(tmp_path, [], n=3, read_position=lambda: (5.0, 6.0))
    assert sup.run() == "done" and sup.steps == 3
    assert s.position() == ("naboo", 5.0, 6.0)
    assert _lines(log)[-1] == {**_lines(log)[-1], "type": "session_end", "reason": "done"}


def test_supervisor_limits(tmp_path):
    calls = iter([False, True])
    sup, *_ = _sup(tmp_path / "a", [], stop_check=lambda: next(calls))
    assert sup.run() == "killed" and sup.steps == 1
    sup, *_ = _sup(tmp_path / "b", [], max_steps=2)
    assert sup.run() == "max_steps" and sup.steps == 2
    sup, *_ = _sup(tmp_path / "c", [], max_minutes=5)            # each step takes 2 min
    assert sup.run() == "max_minutes" and sup.steps == 3


def test_supervisor_failures(tmp_path):
    sup, *_ = _sup(tmp_path / "a", ["stuck", "failed", "stuck"])
    assert sup.run() == "too_many_failures"
    sup, *_ = _sup(tmp_path / "b", ["stuck", "stuck", "ok", "stuck"], n=4)
    assert sup.run() == "done"


def test_supervisor_logs_end_on_crash(tmp_path):
    sup, s, log = _sup(tmp_path, ["raise"])
    with pytest.raises(KeyboardInterrupt):
        sup.run()
    assert _lines(log)[-1]["type"] == "session_end"


def test_run_harness_help():
    r = subprocess.run([sys.executable, "scripts/run_harness.py", "--help"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0 and "--max-steps" in r.stdout


def test_new_badge_lines_tolerates_ocr_wobble():
    from jedai.perception.chat import new_badge_lines
    before = ["you have earned the theed falls badge", "chat"]
    after = ["you have earned the theed fal1s badge", "chat", "you already have the beach badge."]
    assert new_badge_lines(before, after) == ["you already have the beach badge."]


def test_supervisor_stops_on_skill_exception(tmp_path):
    sup, *_ = _sup(tmp_path, ["ok"], n=3)
    class Boom(Skill):
        name = "fake"
        def run(self, state, **a):
            raise RuntimeError("bug")
    sup.registry = SkillRegistry()
    sup.registry.register(Boom())
    assert sup.run() == "skill_exception" and sup.steps == 1


def test_navigate_to_syncs_mount_state_when_the_run_crashes():
    r, s = FakeRunner(), WorldState(":memory:")
    s.set("mounted", True)
    def crash(**kw):
        r.mounted = False                    # navigator dismounted, then crashed
        raise RuntimeError("db")
    r.navigate = crash
    with pytest.raises(RuntimeError):
        NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=1.0, z=1.0, label="b")
    assert s.get("mounted") is False


def test_problem_area_registry(tmp_path):
    from jedai.navigation.grid_db import NavDatabase
    db = NavDatabase(str(tmp_path / "n.db"))
    aid = db.add_area("naboo", -4897, 4016, 120, height=10, note="boxed in\n")
    assert db.find_area("naboo", -4850, 4050)["id"] == aid
    assert db.find_area("naboo", -4700, 4016) is None and db.find_area("tatooine", -4897, 4016) is None
    db.note_area(aid, "again", visit=True)
    db.set_area_status(aid, "multi_level")
    a = db.areas("naboo")[0]
    assert a["visits"] == 2 and a["status"] == "multi_level" and "again" in a["notes"] and a["cy"] == 10
    db.set_area_status(aid, "dismissed")
    assert db.find_area("naboo", -4897, 4016) is None


def test_chat_classify_combat_lines():
    from jedai.perception.chat import classify, new_lines
    before = ["you stand up.", "you have entered theed"]
    after = before + ["you have been poisoned!", "you have been incapacitated by a nightspider aggressor."]
    assert classify(new_lines(before, after)) == "down"
    assert classify(["you were slain by a nightspider aggressor. requesting clone activation..."]) == "dead"
    assert classify(["you're stunned!"]) == "attacked"
    assert classify(["you have entered theed"]) is None


def test_supervisor_stops_when_dead(tmp_path):
    sup, *_ = _sup(tmp_path, ["failed"], n=3)
    class Dies(Skill):
        name = "fake"
        def run(self, state, **a):
            return Result("failed", "dead")
    sup.registry = SkillRegistry()
    sup.registry.register(Dies())
    assert sup.run() == "dead" and sup.steps == 1



def test_chatlog_reads_new_messages(tmp_path):
    from jedai.perception.chatlog import ChatLog, find_chatlog
    p = tmp_path / "profiles" / "Sumane" / "Core3" / "1_chatlog.txt"
    p.parent.mkdir(parents=True)
    p.write_text("\ufeffLogging In [Sat Nov 07 09:26:05 2026] \n")
    assert find_chatlog(str(tmp_path / "profiles/*/Core3/*_chatlog.txt")) == str(p)
    log = ChatLog(str(p))
    assert not log.logging_active()
    mark = log.mark()
    with open(p, "a") as f:
        f.write("[Spatial]  Chat logging ON\n[Combat]  Chat logging ON\n")
        f.write("[Spatial]  You have been incapacitated by a nightspider aggressor.\n")
        f.write("[Combat]  You have been incapacitated by a nightspider aggressor.\n[Spatial]  You st")
    assert log.logging_active()
    assert log.since(mark)[:2] == ["chat logging on", "you have been incapacitated by a nightspider aggressor."]
    new = log.read_new()
    assert new == ["chat logging on", "you have been incapacitated by a nightspider aggressor."]
    with open(p, "a") as f:
        f.write("and up.\n")
    assert log.read_new() == ["you stand up."]           # the half-written line, completed
    with open(p, "a") as f:
        f.write("Logging In [Sun Nov 08 10:00:00 2026] \n")
    assert not log.logging_active()                        # a new session: off again


def test_datapad_waypoint_selection():
    from jedai.harness.skills.datapad import datapad_region, waypoint_labels
    boxes = [("datapad", (570, 230, 640, 246)),
             ("badge_amidal", (850, 330, 910, 344)), ("3563", (840, 330, 870, 344)),
             ("badge-theed f", (920, 330, 985, 344)), ("route_1", (990, 400, 1030, 414)),
             ("badge_amidalas_sandy_beach", (580, 270, 700, 284)),       # details pane: not an icon
             ("badge_amidalas_sandy_beach", (1000, 500, 1120, 514)),     # hover tooltip...
             ("waypoint", (1000, 517, 1050, 531)),                        # ...with "Waypoint" under it
             ("only show waypoints on current planet", (700, 1000, 900, 1014)),
             ("badge_far_away", (2400, 330, 2480, 344))]               # outside the window
    region = datapad_region(boxes, (1440, 2560, 3))
    got = waypoint_labels(boxes, region, ["badge_", "route_"], keep=["badge_theed_falls_bottom"])
    assert [g[0] for g in got] == ["badge_amidal", "route_1"]
    assert got[0][1] == (880, 330 - int(1.6 * 14))                    # icon just above the label


def test_badge_collector_cleans_datapad_after_trips():
    s = WorldState(":memory:")
    s.set("planet", "naboo")
    s.set_position("naboo", 0, 0)
    bc = BadgeCollector(WP, clean_every=2)
    nav = bc.decide(s)
    assert nav.skill == "navigate_to"
    bc.on_result(nav, Result("failed", "stuck"), s)
    assert bc.decide(s).skill == "navigate_to"          # 1 trip: not yet
    bc.on_result(nav, Result("ok"), s)
    clean = bc.decide(s)
    assert clean.skill == "clean_waypoints"
    bc.on_result(clean, Result("failed", "anomaly"), s)  # failure doesn't block the badges
    assert bc.decide(s).skill == "navigate_to"
    # two clean-up failures recently: stop trying for a while
    s.record_failure("clean_waypoints", "clean_waypoints", "anomaly")
    s.record_failure("clean_waypoints", "clean_waypoints", "anomaly")
    s.set("waypoint_trips", 5)
    assert bc.decide(s).skill == "navigate_to"
    assert BadgeCollector(WP, clean_every=0).decide(s).skill == "navigate_to"


def test_clean_waypoints_escapes_and_logs_when_label_returns(tmp_path, monkeypatch):
    import numpy as np
    from jedai.harness.skills import datapad as dp

    monkeypatch.setattr(dp.CleanWaypoints, "_dir", staticmethod(lambda: tmp_path / "datapad"))
    grid = [("datapad", (570, 230, 640, 246)), ("bot_test", (900, 400, 960, 412))]
    confirm = [("really destroy bot_test ?", (1191, 701, 1349, 715))]
    gone = []                                   # Yes "works" but the label stays: a loop

    class Keys:
        def __init__(self):
            self.pressed, self.clicks = [], []
        def combo(self, *k): pass
        def click(self, x, y, b="left"): self.clicks.append((x, y, b))
        def press(self, k): self.pressed.append(k)

    class OCR:
        pass

    seq = iter([grid, grid, [], confirm, grid,      # (Waypoints tab look) 1st try: after Yes, still listed
                grid])                              # then the "came back" check
    class Runner:
        keys = Keys()
        class hud:
            class waypoint_reader:
                ocr = OCR()
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)

    c = dp.CleanWaypoints(Runner, FakeSettings(), sleep=lambda _: None)
    looks = {"n": 0}
    def fake_look(label="look"):
        looks["n"] += 1
        if label in ("escape", "close"):
            return Runner.screen.grab(), (grid if Runner.keys.pressed == [] else [])
        return Runner.screen.grab(), next(seq, [])
    c._look = fake_look
    c._zoom_ocr = lambda *a, **k: [("4) destroy", (680, 440, 740, 452))]
    res = c.run(WorldState(":memory:"))
    assert not res.ok and res.reason == "anomaly"
    assert "still_listed" in res.data["anomalies"]
    assert (tmp_path / "anomalies" / "index.jsonl").exists()
    # never more than one Yes for the same waypoint
    yes_clicks = [cl for cl in Runner.keys.clicks if cl == (1330, 730, "left")]
    assert len(yes_clicks) == 1


def test_waypoint_labels_skips_the_tab_row():
    """21 Nov (01:47): the 'Waypoints' tab at the top of the window was right-clicked as an icon
    label - a panel name mis-read by the panel OCR ("waypoint") matches it, and a right-click on
    the tab opens no radial, so the fallback click hit an unrelated icon (anomaly 20261121_014723).
    Tabs sit in the top 8% of the region (measured 4%); the first icon-label row starts at ~11%."""
    from jedai.harness.skills.datapad import datapad_region, waypoint_labels
    boxes = [("datapad", (570, 230, 640, 246)),
             ("waypoints", (810, 257, 920, 275)),     # the tab: inside the grid zone, in the band
             ("route_test", (900, 400, 960, 414))]    # a real icon label below the band
    region = datapad_region(boxes, (1440, 2560, 3))
    got = waypoint_labels(boxes, region, ["route_"], keep=[], names=["waypoint"])
    assert [g[0] for g in got] == ["route_test"]       # the tab must not be returned


def test_clean_waypoints_removes_unreadable_panel_row_via_cross(tmp_path, monkeypatch):
    """21 Nov: the 'New Waypoint' grid micro-label OCRs as garbage ('ym z'), so the grid loop
    never targets its icon, but the HUD panel reader still finds the row; the ✕ at the row's
    right edge (drawn while the datapad is open) removes it, and the chain's panel check passes."""
    import numpy as np
    from jedai.harness.skills import datapad as dp
    from jedai.perception.hud import Waypoint

    monkeypatch.setattr(dp.CleanWaypoints, "_dir", staticmethod(lambda: tmp_path / "datapad"))
    grid = [("datapad", (570, 230, 640, 246)), ("ym z", (900, 400, 960, 412))]

    class Keys:
        def __init__(self):
            self.clicks, self.pressed = [], []
        def combo(self, *k): pass
        def click(self, x, y, b="left"): self.clicks.append((x, y, b))
        def press(self, k): self.pressed.append(k)

    row = [Waypoint("New Waypoint", 24, (2470, 441), "NW", box=(2388, 431, 2553, 452))]
    reads = iter([row, [], []])
    class Runner:
        keys = Keys()
        should_stop = staticmethod(lambda: False)
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
        class hud:
            class waypoint_reader:
                ocr = object()
            @staticmethod
            def waypoints(frame, should_stop): return next(reads)

    def fake_look(label="look"):
        boxes = grid if label != "escape" else []
        return np.zeros((1440, 2560, 3), np.uint8), boxes

    st = FakeSettings()
    st.raw = {"harness": {**FakeSettings.raw["harness"], "panel_cross_deletes": True}}      # (off since 24 Dec)
    c = dp.CleanWaypoints(Runner, st, sleep=lambda _: None)
    c._look = fake_look
    res = c.run(WorldState(":memory:"), extra=["New Waypoint"])
    assert res.ok, (res.status, res.reason)
    # the ✕: half a row height in from the row's right edge, at its vertical middle
    assert (2553 - max(6, int(0.5 * 21)), (431 + 452) // 2, "left") in Runner.keys.clicks
    assert not (tmp_path / "anomalies").exists()


def test_clean_waypoints_panel_cross_no_effect_is_an_anomaly(tmp_path, monkeypatch):
    """The ✕ click landed but the row survived: one anomaly, not a retry loop (the chain turns
    and retries the whole clean with a different background)."""
    import numpy as np
    from jedai.harness.skills import datapad as dp
    from jedai.perception.hud import Waypoint

    monkeypatch.setattr(dp.CleanWaypoints, "_dir", staticmethod(lambda: tmp_path / "datapad"))
    grid = [("datapad", (570, 230, 640, 246))]
    row = [Waypoint("New Waypoint", 24, (2470, 441), "NW", box=(2388, 431, 2553, 452))]
    reads = iter([row, row])
    class Keys:
        def __init__(self):
            self.clicks, self.pressed = [], []
        def combo(self, *k): pass
        def click(self, x, y, b="left"): self.clicks.append((x, y, b))
        def press(self, k): self.pressed.append(k)

    class Runner:
        keys = Keys()
        should_stop = staticmethod(lambda: False)
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
        class hud:
            class waypoint_reader:
                ocr = object()
            @staticmethod
            def waypoints(frame, should_stop): return next(reads)

    def fake_look(label="look"):
        return np.zeros((1440, 2560, 3), np.uint8), (grid if label != "escape" else [])

    st = FakeSettings()
    st.raw = {"harness": {**FakeSettings.raw["harness"], "panel_cross_deletes": True}}      # (off since 24 Dec)
    c = dp.CleanWaypoints(Runner, st, sleep=lambda _: None)
    c._look = fake_look
    res = c.run(WorldState(":memory:"), extra=["New Waypoint"])
    assert not res.ok and res.reason == "anomaly"
    assert "panel_cross_no_effect" in res.data["anomalies"]
    # exactly one ✕ click (at the row's right edge), then it stops - the tab click isn't a ✕
    assert [cl for cl in Runner.keys.clicks if cl[0] > 2500] == [(2543, 441, "left")]


def test_clean_waypoints_reads_wrapped_label_enlarged(tmp_path, monkeypatch):
    """26 Dec, Dee'ja Peak: the grid label of a wrapped waypoint ("route_walk_" / "door") is small
    blue-on-blue text; the native read came back "ute wa" + "door", no prefix match, and clean saw an
    empty panel (five waypoints_not_cleaned escalations). The enlarged re-read of the grid - n73's cure
    for the frog window - must find the label and delete it."""
    import numpy as np
    from jedai.harness.skills import datapad as dp

    monkeypatch.setattr(dp.CleanWaypoints, "_dir", staticmethod(lambda: tmp_path / "datapad"))
    misread = [("datapad", (570, 230, 640, 246)), ("ute wa", (820, 324, 854, 332)),
               ("door", (825, 335, 851, 347)), ("waypoints", (665, 257, 721, 269))]
    enlarged = [("route_walk_", (820, 324, 882, 332)), ("door", (825, 335, 851, 347))]

    class Keys:
        def __init__(self):
            self.clicks, self.pressed = [], []
        def combo(self, *k): pass
        def click(self, x, y, b="left"): self.clicks.append((x, y, b))
        def press(self, k): self.pressed.append(k)

    class Runner:
        keys = Keys()
        class hud:
            class waypoint_reader:
                ocr = type("OCR", (), {"readtext": staticmethod(lambda *a, **k: [])})()
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)

    c = dp.CleanWaypoints(Runner, FakeSettings(), sleep=lambda _: None)
    looks = iter([misread, misread, [], [("really destroy route_walk_door ?", (1191, 701, 1349, 715))],
                  [], misread])          # grid, tab, radial, confirm, after_yes, grid
    c._look = lambda label="look": (Runner.screen.grab(), next(looks, []))

    rect_calls = {"n": 0}
    def fake_zoom(*a, **k):
        if k.get("rect") is not None:               # the label retry over the grid
            rect_calls["n"] += 1
            return enlarged if rect_calls["n"] == 1 else []
        return [("4) destroy", (900, 372, 960, 384))]   # the radial menu round the click
    c._zoom_ocr = fake_zoom
    res = c.run(WorldState(":memory:"))
    assert res.ok, (res.status, res.reason)
    assert "route_walk_" in res.data["deleted"]


def test_ensure_chatlog_turns_it_back_on(tmp_path):
    """/logChat answered OFF (it was on, the toggle switched it off): type it again."""
    from jedai.navigation.runner import NavigationRunner
    r = NavigationRunner.__new__(NavigationRunner)
    r.s = FakeSettings()
    r.s.raw = {"harness": {"chatlog_watch": True}}
    r._chatlog_state_path = lambda: tmp_path / "state.json"
    r.chatlog = object()
    answers = iter(["off", "on"])
    typed = []
    r._toggle_logchat = lambda: typed.append(1) or next(answers)
    assert r.ensure_chatlog(force=True) is True and len(typed) == 2
    # fresh check: trusted, nothing typed
    assert r.ensure_chatlog() is True and len(typed) == 2


def test_vehicle_wait_reads_countdown(monkeypatch):
    from jedai.navigation import runner as rmod
    r = rmod.NavigationRunner.__new__(rmod.NavigationRunner)
    r.chatlog = None
    r.chat_lines = lambda: ["hello"]
    r.chat_since = lambda mark: ["calling vehicle in 15 seconds. combat will terminate the call."]
    events = []
    r.rec = type("R", (), {"event": lambda self, *a, **k: events.append(k)})()
    slept = []
    clock = {"t": 0.0}
    monkeypatch.setattr(rmod.time, "sleep", lambda s: slept.append(s) or clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(rmod.time, "time", lambda: clock["t"])
    r._wait_for_vehicle(None, {"mount_settle_s": 3.0})
    assert 16 <= sum(slept) <= 17.5 and events[0]["line"].startswith("calling vehicle")


def test_toggle_logchat_reads_state_from_file_growth(tmp_path):
    """Switching ON writes a header to the file at once: growth = now on (8 Nov screenshot)."""
    from jedai.navigation.runner import NavigationRunner
    log = tmp_path / "1_chatlog.txt"
    log.write_text("Logging In [x]\n")
    r = NavigationRunner.__new__(NavigationRunner)
    r.chatlog = type("L", (), {"path": str(log)})()
    r._logchat_answer_on_screen = lambda: None

    class Keys:
        def __init__(self, flush):
            self.flush = flush
        def chat(self, text):
            if self.flush:
                with open(log, "a") as f:
                    f.write("[Spatial]  Chat logging ON\n")
    r.keys = Keys(flush=True)
    assert r._toggle_logchat() == "on"
    r.keys = Keys(flush=False)
    assert r._toggle_logchat() == "off"
    r._logchat_answer_on_screen = lambda: "on"          # the chat window wins when it can be read
    r._chat_anomaly = lambda reason: None
    assert r._toggle_logchat() == "on"


def test_classify_survives_ocr_garble():
    from jedai.perception.chat import classify
    assert classify(["been incapacitated by mauler", "bleeding stopped;"]) == "down"
    assert classify(["you were shatm mauler requesting cone artiuatiog"]) == "dead"
    assert classify(["dizzy", "stunned!"]) == "attacked"
    assert classify(["you have entered theed."]) is None


def test_dstar_walled_in_start_gives_up_fast(tmp_path):
    """No route out: the bounded search must end quickly, not spin to the cap."""
    import time as _t
    from jedai.navigation.dstar_lite import DStarLite
    from jedai.navigation.grid_db import NavDatabase as GridDB
    db = GridDB(str(tmp_path / "g.db"))
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            if max(abs(dx), abs(dz)) == 3:
                db.mark_blocked("t", dx * 5.0, dz * 5.0, 5)
    p = DStarLite(db, "t", search_radius_m=300.0, goal_reach_m=5.0)
    p.set_goal(0.0, 300.0)
    p.set_start(0.0, 0.0)
    t0 = _t.time()
    p.initialise()
    p.update_start(5.0, 0.0)
    assert not p.has_path() and _t.time() - t0 < 5.0
    assert _t.time() - t0 < 2.0
    db.clear_layer("t")
    p = DStarLite(db, "t", search_radius_m=300.0, goal_reach_m=5.0)
    p.set_goal(0.0, 300.0)
    p.set_start(5.0, 0.0)
    p.initialise()
    assert p.has_path()


def test_unseal_forgets_walls_nearby_only(tmp_path):
    from jedai.navigation.dstar_lite import DStarLite
    from jedai.navigation.grid_db import NavDatabase
    db = NavDatabase(str(tmp_path / "g.db"))
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            if max(abs(dx), abs(dz)) == 3:
                db.mark_blocked("t", dx * 5.0, dz * 5.0, 5)
    db.mark_blocked("t", 500.0, 500.0, 5)                 # far away: stays
    n = db.clear_blocked_near("t", 0.0, 0.0, 50.0)
    assert n >= 24
    assert db.clear_blocked_near("t", 500.0, 500.0, 5.0) >= 1
    p = DStarLite(db, "t", search_radius_m=300.0, goal_reach_m=5.0)
    p.set_goal(0.0, 300.0)
    p.set_start(0.0, 0.0)
    p.initialise()
    assert p.has_path()


# --- routes and recovering from death (16 Nov) --------------------------------

class WalkWorld:
    """A character on open ground: FORWARD/BACK move it, LEFT/RIGHT turn it. Whole-metre position reads."""
    def __init__(self, pos, facing_deg, speed=5.0, turn_rate=100.0, sign=-1, walls=()):
        self.x, self.z = pos
        self.a = math.radians(facing_deg)
        self.speed, self.rate, self.sign, self.walls = speed, turn_rate, sign, walls
        self.taps = []

    def tap(self, key, duration=0.0):
        self.taps.append((key, round(duration, 2)))
        if key in ("FORWARD", "BACK"):
            d = self.speed * duration * (1 if key == "FORWARD" else -1)
            nx, nz = self.x + d * math.cos(self.a), self.z + d * math.sin(self.a)
            if not any(x0 <= nx <= x1 and z0 <= nz <= z1 for x0, z0, x1, z1 in self.walls):
                self.x, self.z = nx, nz
        elif key in ("LEFT", "RIGHT"):
            turn = math.radians(self.rate * duration) * (1 if key == "RIGHT" else -1) * self.sign
            self.a += turn

    def release_all(self): pass
    def click(self, x, y, button="left"): self.taps.append(("CLICK", x, y))
    def read(self): return (round(self.x), round(self.z))


THEED_ROUTE = None


def _theed():
    from jedai.data import load_clone_routes
    return load_clone_routes()["naboo"]["theed"]


@pytest.mark.parametrize("facing", [0, 90, 200, 315])
def test_route_follower_walks_the_theed_exit_from_any_facing(facing):
    from jedai.navigation.route import RouteFollower
    r = _theed()
    w = WalkWorld(tuple(r["spawn"]), facing)
    t = {"t": 0.0}
    f = RouteFollower(w.read, w, sleep=lambda s: t.__setitem__("t", t["t"] + s), clock=lambda: t["t"] + 0.5 * len(w.taps))
    outcome, info = f.follow(r["waypoints"])
    assert outcome == "arrived", info
    assert math.hypot(w.x - r["exit"][0], w.z - r["exit"][1]) <= 3.5
    # it went round the corner at the far end, not straight through it
    assert min(p[0] for p in info["track"]) <= -4899


def test_route_follower_gives_up_when_walled_in():
    from jedai.navigation.route import RouteFollower
    w = WalkWorld((0, 0), 0, walls=((-50, 3, 50, 50), (-50, -50, 50, -3), (3, -50, 50, 50), (-50, -50, -3, 50)))
    f = RouteFollower(w.read, w, sleep=lambda s: None, clock=lambda: 0.0, max_stuck=6)
    assert f.follow([(20, 0)])[0] == "stuck"


CLONE_BOXES = [("clone activated", (74, 219, 191, 233)), ("closest:", (88, 246, 130, 258)),
               ("theed", (172, 246, 204, 258)), ("pre-designated: theed", (88, 258, 204, 270)),
               ("cash balance: 9708", (88, 270, 196, 282)), ("closest cloning facility", (88, 353, 203, 366)),
               ("pre-designated facility", (88, 374, 205, 388)), ("ok", (270, 474, 284, 488))]
DECAY_BOXES = [("decay report", (74, 219, 168, 233)), ("decayed items", (88, 353, 170, 366)),
               ("ok", (270, 474, 284, 488))]


def test_clone_window_is_read():
    from jedai.harness.skills.recover import clone_window, ok_button
    w = clone_window(CLONE_BOXES)
    assert (w["closest"], w["pre"]) == ("theed", "theed") and set(w["rows"]) == {"closest", "pre"}
    assert ok_button(CLONE_BOXES, w["title"], (1440, 2560, 3)) == (277, 481)
    assert ok_button([], w["title"], (1440, 2560, 3)) == (277, 481)        # not read: its usual place
    assert clone_window([("datapad", (1, 1, 9, 9))]) is None


def _recover_rig(tmp_path, monkeypatch, screens, start=(-4853, 4033)):
    import numpy as np
    from jedai.harness.skills import recover as rmod
    monkeypatch.setattr(rmod, "ROOT", tmp_path)
    monkeypatch.setattr(rmod, "ocr_boxes", lambda ocr, frame: next(screens_it, []))
    screens_it = iter(screens)
    world = WalkWorld(start, 135)

    class Runner:
        keys = world
        mounted = True
        class hud:
            class waypoint_reader:
                ocr = object()
            @staticmethod
            def read_coords(frame): return (-4853, 1, 4033)
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
        class coord_gate:
            was_reset = False
            @classmethod
            def reset(cls, value=None): cls.was_reset = True
        @staticmethod
        def read_position(): return world.read()
        @staticmethod
        def should_stop(): return False
        @classmethod
        def apply_vehicle(cls, key): cls.mounted = key not in ("walking", "running")
    t = {"t": 0.0}
    skill = rmod.RecoverFromDeath(Runner, FakeSettings(), sleep=lambda s: t.__setitem__("t", t["t"] + s),
                                  clock=lambda: t["t"] + 0.5 * len(world.taps))
    return skill, world, Runner


def test_recover_from_death_clones_and_walks_out(tmp_path, monkeypatch):
    skill, world, runner = _recover_rig(tmp_path, monkeypatch, [CLONE_BOXES, DECAY_BOXES, DECAY_BOXES, []])
    s = WorldState(":memory:")
    s.set_position("naboo", -5000, 3000)
    s.set("mounted", True)
    res = skill.run(s)
    assert res.ok and res.data["city"] == "theed", res
    clicks = [t for t in world.taps if t[0] == "CLICK"]
    assert clicks[0] == ("CLICK", 146, 381)            # the Pre-Designated row
    assert clicks[1] == ("CLICK", 277, 481)            # OK
    assert clicks[2] == ("CLICK", 277, 481)            # the decay report's OK
    assert s.get("mounted") is False and runner.coord_gate.was_reset
    assert s.get("deaths") == 1 and s.get("death_spots")[0]["x"] == -5000
    assert math.hypot(world.x + 4892, world.z - 4045) <= 3.5


def test_recover_dry_run_and_unknown_facility(tmp_path, monkeypatch):
    skill, world, _ = _recover_rig(tmp_path, monkeypatch, [CLONE_BOXES])
    res = skill.run(WorldState(":memory:"), dry_run=True)
    assert res.reason == "dry_run" and res.data["route_known"] and not world.taps
    other = [(t.replace("theed", "keren"), b) for t, b in CLONE_BOXES]
    skill, world, _ = _recover_rig(tmp_path, monkeypatch, [other, [], []])
    res = skill.run(WorldState(":memory:"))
    assert not res.ok and res.reason == "no_route" and res.data["city"] == "keren"
    assert (tmp_path / "data" / "live" / "anomalies" / "index.jsonl").exists()


def test_death_leads_to_recovery_in_the_harness():
    s = WorldState(":memory:")
    s.set("planet", "naboo")
    s.set_position("naboo", 0, 0)
    bc = BadgeCollector(WP)
    s.set("dead", True)
    d = bc.decide(s)
    assert d.skill == "recover_from_death"
    bc.on_result(d, Result("failed", "no_route"), s)
    assert s.get("dead") is True
    bc.on_result(d, Result("ok"), s)
    assert s.get("dead") is False and bc.decide(s).skill == "navigate_to"


# --- travel (16 Nov) -------------------------------------------------------------

def _travel_rig(tmp_path, monkeypatch, start, shuttle_after=1, buy_ok=True, mounted=False,
                planet="naboo", purchase_fails_once=False, board_too_far_once=False,
                already_hold_ticket=False, pilot=None, bar_live=False, ports=None):
    import numpy as np
    from jedai.harness.skills import travel as tmod
    monkeypatch.setattr(tmod, "ROOT", tmp_path)
    world = WalkWorld(start, 45)
    world.typed, world.box, world.board_tries = [], [], 0
    world.buy_tries, world.navs = 0, []
    # pilot: the pad's Ticket Collector droid, at that point. 22 Nov (Coronet).
    world.droid, world.following = pilot, False
    # bar_live: the target bar shows the live distance to the pilot (22 Nov, method B).
    # Without it the bar keeps the text of the last /tar, as the rig has always faked it.
    world.targeting, world.bar_live = False, bar_live

    def chat(text):
        world.typed.append(text)
        if text == "/tar Ticket Collector" and pilot is not None:
            world.targeting = True
            d = math.hypot(world.x - pilot[0], world.z - pilot[1])
            world.box = [(f"ticket collector ({int(d)}m)", (300, 8, 620, 21))]
        if text == "/follow" and pilot is not None:
            world.following = True
        if text == "/stopfollow":
            world.following = False
        if text.startswith("/purchaseTicket"):
            world.buy_tries += 1
            if not buy_ok or (purchase_fails_once and world.buy_tries == 1):
                world.box = [("too far from the terminal", (300, 340, 620, 353))]
            elif already_hold_ticket:
                world.box = [("you already hold a ticket for that destination", (392, 340, 700, 353))]
            else:
                world.box = [("ticket purchase complete", (392, 340, 518, 353)), ("ok", (599, 427, 613, 441))]
        if text == "/boardShuttle":
            world.board_tries += 1
            if pilot is not None and math.hypot(world.x - pilot[0], world.z - pilot[1]) < 25:
                dest = text_dest["p"]
                world.x, world.z = dest["x"] + 3, dest["z"] - 2
            elif board_too_far_once and world.board_tries == 1:
                world.box = [("too far from the shuttle", (300, 340, 620, 353))]
            elif pilot is not None:
                world.box = [("too far from the shuttle", (300, 340, 620, 353))]
            elif world.board_tries >= shuttle_after:
                dest = text_dest["p"]
                world.x, world.z = dest["x"] + 3, dest["z"] - 2
    world.chat = chat
    orig_click = world.click
    def click(x, y, button="left"):
        orig_click(x, y, button)
        world.box = []
    world.click = click
    world.dismount = lambda *a, **k: world.typed.append("/dismount")
    def boxes(ocr, frame):
        if world.bar_live and pilot is not None and frame.shape[0] < 400:
            # the target bar strip (3x-resized crop, ~150 px tall): live distance while targeted
            if world.targeting:
                d = math.hypot(world.x - pilot[0], world.z - pilot[1])
                return [(f"ticket collector ({int(d)}m)", (300, 8, 620, 21))]
            return []
        return list(world.box)
    monkeypatch.setattr(tmod, "ocr_boxes", boxes)
    text_dest = {"p": None}

    class Runner:
        keys = world
        class hud:
            class waypoint_reader:
                ocr = object()
            @staticmethod
            def read_coords(frame):
                if world.following and world.droid is not None:   # the game's follow AI walked us up
                    world.x, world.z = world.droid[0], world.droid[1] - 5
                    world.following = False
                return (round(world.x), 6, round(world.z))
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
        class coord_gate:
            @staticmethod
            def reset(value=None): pass
        @staticmethod
        def read_position(): return world.read()
        @staticmethod
        def should_stop(): return False
        @staticmethod
        def navigate(target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
            if target_xz is not None:
                world.x, world.z = target_xz
                world.navs.append((target_name, target_xz))
            return "arrived"
        @classmethod
        def apply_vehicle(cls, key): cls.mounted = key not in ("walking", "running")
        @staticmethod
        def store_vehicle(): world.typed.append("STORE")
    Runner.mounted = mounted
    t = {"t": 0.0}
    fake = FakeSettings()
    fake.planet = planet
    skill = tmod.TravelTo(Runner, fake, sleep=lambda s: t.__setitem__("t", t["t"] + s),
                          clock=lambda: t["t"] + 0.5 * len(world.taps), ports=ports)
    text_dest["p"] = None
    def run(state, to, **kw):
        p = kw.get("to_planet") or planet
        text_dest["p"] = tmod.match_point(skill.wp.get(p, {}).get("travel", []), to)
        return skill.run(state, to=to, **kw)
    return run, world, skill


def test_travel_buys_and_boards_from_lake_retreat(tmp_path, monkeypatch):
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-5497, -20), shuttle_after=2, mounted=True)
    s = WorldState(":memory:")
    res = run(s, "keren starport")
    assert res.ok, res
    assert world.typed[:2] == ["/dismount", "STORE"]                       # on foot first
    assert "/purchaseTicket naboo The_Lake_Retreat naboo Keren_Starport single" in world.typed
    assert world.typed.count("/boardShuttle") == 2                          # the shuttle wasn't in the first time
    assert ("CLICK", 606, 434) in world.taps                                # OK on "Ticket purchase complete"
    assert s.get("travel_point") == "Keren Starport" and s.position()[1] > 1300
    # it walked to the terminal spot before buying (8 m rule)
    assert any(t[0] == "FORWARD" for t in world.taps)


def test_travel_notices_a_flight_across_town(tmp_path, monkeypatch):
    """25 Dec 01:05: Theed Shuttle B is 230 m from Theed's starport. He landed there, 230 m wasn't "somewhere
    else", and he walked back to the shuttle he had come from."""
    from jedai.harness.skills.travel import TravelTo
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4991, 4072), shuttle_after=2)
    s = WorldState(":memory:")
    res = run(s, "Theed Spaceport")
    assert res.ok, res
    assert world.typed.count("/boardShuttle") == 2 and s.get("travel_point") == "Theed Spaceport"
    b = {"x": -5005.0, "z": 4072.0}
    assert TravelTo._flown((-5002, 4071), (-4811, 4203), b)
    assert not TravelTo._flown((-4811, 4203), (-4811, 4203), b)
    assert not TravelTo._flown((-4840, 4185), (-4811, 4203), b)         # walked a little that way
    assert not TravelTo._flown((-4811, 420), (-4811, 480), b)


def test_travel_dry_run_unknown_and_failures(tmp_path, monkeypatch):
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4991, 4072))
    res = run(WorldState(":memory:"), "The Lake Retreat", dry_run=True)
    assert res.reason == "dry_run" and res.data["from"] == "Theed Shuttle B" and not world.typed
    assert res.data["command"] == "/purchaseTicket naboo Theed_Shuttle_B naboo The_Lake_Retreat single"
    assert run(WorldState(":memory:"), "Mos Eisley").reason == "unknown_destination"
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(0, 0))
    assert run(WorldState(":memory:"), "The Lake Retreat").reason == "not_at_a_travel_point"
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4991, 4072), buy_ok=False)
    res = run(WorldState(":memory:"), "The Lake Retreat")
    assert res.reason == "purchase_failed" and "/boardShuttle" not in world.typed
    assert (tmp_path / "data" / "live" / "anomalies" / "index.jsonl").exists()


def test_travel_interplanetary_buys_boards_and_saves_planet(tmp_path, monkeypatch):
    """20 Nov: two planet slots in the ticket command; the landing planet is persisted."""
    from jedai.harness.skills import travel as tmod
    saved = []
    monkeypatch.setattr(tmod, "save_planet", lambda p: saved.append(p))
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4820, 4168))      # at Theed Spaceport's terminal
    s = WorldState(":memory:")
    res = run(s, "Coronet Starport", to_planet="corellia")
    assert res.ok, res
    assert "/purchaseTicket naboo Theed_Spaceport corellia Coronet_Starport single" in world.typed
    assert "/boardShuttle" in world.typed
    assert s.position() == ("corellia", -64.0, -4713.0)
    assert s.get("travel_point") == "Coronet Starport"
    assert saved == ["corellia"]


def test_travel_accepts_an_already_held_ticket(tmp_path, monkeypatch):
    """21 Nov (Theed->Coronet re-run after a game crash): the ticket was bought in the
    crashed run, so /purchaseTicket reports the duplicate. Treat it as purchased and
    board with the held ticket."""
    from jedai.harness.skills import travel as tmod
    monkeypatch.setattr(tmod, "save_planet", lambda p: None)                    # don't touch the live db
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4820, 4168), already_hold_ticket=True)
    s = WorldState(":memory:")
    res = run(s, "Coronet Starport", to_planet="corellia")
    assert res.ok, res
    assert "/purchaseTicket naboo Theed_Spaceport corellia Coronet_Starport single" in world.typed
    assert "/boardShuttle" in world.typed                                       # went on to board, didn't stall
    assert s.position() == ("corellia", -64.0, -4713.0)


def test_travel_interplanetary_rejects_a_non_interplanetary_port(tmp_path, monkeypatch):
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4991, 4072))     # Theed Shuttle B: shuttles only
    res = run(WorldState(":memory:"), "Coronet Starport", to_planet="corellia")
    assert res.reason == "port_not_interplanetary"
    assert {"Theed Spaceport", "Keren Starport"} <= set(res.data["interplanetary_ports"])
    assert not world.typed                                                    # nothing was typed or walked
    # dry run names both planets
    run, _, _ = _travel_rig(tmp_path, monkeypatch, start=(-4820, 4168))
    res = run(WorldState(":memory:"), "Coronet Starport", to_planet="corellia", dry_run=True)
    assert res.data["from_planet"] == "naboo" and res.data["to_planet"] == "corellia"
    assert res.data["command"] == "/purchaseTicket naboo Theed_Spaceport corellia Coronet_Starport single"
    assert run(WorldState(":memory:"), "Mos Eisley", to_planet="corellia").reason == "unknown_destination"


def test_travel_unrecorded_port_interplanetary(tmp_path, monkeypatch):
    """20 Nov: no recorded terminals anywhere on a new planet — approach the port's own point,
    and when the game says 'too far', walk a different side of it and retry. 22 Nov: at an
    unrecorded port the droid is tried first; with no droid the 30 m ring is the fallback."""
    from jedai.data import load_travel_ports
    from jedai.harness.skills import travel as tmod
    saved = []
    monkeypatch.setattr(tmod, "save_planet", lambda p: saved.append(p))
    # 22 Nov 18:1x (s14): Coronet Starport is now RECORDED (terminal + to_terminal walk),
    # so drop the corellia ports to keep testing the UNRECORDED-port path
    ports = {k: v for k, v in load_travel_ports().items() if k != "corellia"}
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-80, -4720), planet="corellia",
                                purchase_fails_once=True, shuttle_after=3, ports=ports)
    orig_chat = world.chat
    def chat(text):
        orig_chat(text)
        if text == "/boardShuttle" and world.board_tries <= 2:   # out of reach twice, then the pad
            world.box = [("too far from the shuttle", (300, 340, 620, 353))]
    world.chat = chat
    s = WorldState(":memory:")
    res = run(s, "Nashal Starport", to_planet="talus")
    assert res.ok, res
    assert "/purchaseTicket corellia Coronet_Starport talus Nashal_Starport single" in world.typed
    assert world.typed.count("/purchaseTicket corellia Coronet_Starport talus Nashal_Starport single") == 2
    assert world.typed.count("/boardShuttle") == 3                              # pad out of reach, re-approached
    assert world.navs == [("route_port", (-78, -4684)), ("route_port", (-55, -4739))]
    assert s.position() == ("talus", 4457.0, 5352.0)
    assert saved == ["talus"]


def test_find_phrase_sees_phrases_the_ocr_splits_across_boxes():
    """21 Nov: 'You are too far from the shuttle to board.' came back as fragments
    ('farfrom the' + 'shuttle_' + 'board'); a single-box search never sees the phrase and
    18 board tries sat out of boarding range."""
    from jedai.harness.skills.datapad import find_phrase
    boxes = [("farfrom the", (629, 1377, 687, 1389)), ("shuttle_", (690, 1378, 724, 1386)),
             ("to", (727, 1378, 737, 1386)), ("board", (740, 1378, 772, 1386))]
    assert find_phrase(boxes, "far from the shuttle") is not None
    # a whole phrase in one box still matches, with or without OCR spacing errors
    assert find_phrase([("farfrom the terminal", (0, 0, 90, 10))], "far from the terminal")
    assert find_phrase(boxes, "no ticket") is None
    # words on different lines must not merge: 'far from the' / 'shuttle' on two lines
    apart = [("far from the", (0, 100, 90, 110)), ("shuttle", (0, 130, 60, 140))]
    assert find_phrase(apart, "far from the shuttle") is None


def test_travel_board_reads_the_split_chat_line_and_walks_a_new_side(tmp_path, monkeypatch):
    """21 Nov: the Coronet departure. The game answered /boardShuttle with 'You are too far
    from the shuttle to board.', OCR'd as three fragments - the scan now sees it across the
    boxes and walks a different side of the port instead of waiting out the window there."""
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-92, -4714), planet="corellia",
                                shuttle_after=3)
    orig_chat = world.chat
    def chat(text):
        orig_chat(text)
        if text == "/boardShuttle" and world.board_tries <= 2:   # two out-of-reach answers, then the pad
            world.box = [("farfrom the", (629, 340, 687, 353)), ("shuttle_", (690, 341, 724, 349)),
                         ("board", (740, 341, 772, 349))]
    world.chat = chat
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert res.ok, res
    assert world.typed.count("/boardShuttle") == 3
    assert world.navs[0] == ("route_port", (-55, -4739))    # the re-approach, a different side
    assert s.get("travel_point") == "Bela Vistal Shuttleport B"


def test_travel_board_walks_a_new_side_when_the_chat_says_nothing(tmp_path, monkeypatch):
    """At an unrecorded port the pad is unmapped: standing still only waits on our own
    distance. No error text the OCR matched -> after two unanswered tries, walk around."""
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-92, -4714), planet="corellia",
                                shuttle_after=99)            # never boards in this window
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert res.reason == "board_shuttle_wait_timeout"
    assert len(world.navs) >= 2                               # walked around the port, not sat there
    assert world.typed.count("/boardShuttle") > 3


def test_travel_board_follows_the_ticket_collector_droid(tmp_path, monkeypatch):
    """22 Nov (Coronet): the pad sits ~70 m from the port point, outside the 30 m re-approach
    ring's reach, so /boardShuttle answered 'too far' from all four sides. The pad has a
    Ticket Collector droid (Prima official guide: the silver protocol droid by the travel
    terminal, whose radial gives the shuttle status, then the board): /tar it and /follow -
    the game's own follow AI walks the character across the plaza to the pad, where the next
    /boardShuttle is in range."""
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-92, -4714), planet="corellia",
                                shuttle_after=99, pilot=(-121, -4673))
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert res.ok, res
    assert world.typed[:1] == ["/stopfollow"]                 # a crashed run can leave the follow on
    assert "/tar Ticket Collector" in world.typed
    assert world.typed.index("/follow") > world.typed.index("/tar Ticket Collector")
    assert "/stopfollow" in world.typed[world.typed.index("/follow"):]
    assert world.typed.count("/boardShuttle") in (2, 3)       # out of reach (once or twice), in range
    assert s.get("travel_point") == "Bela Vistal Shuttleport B"
    assert s.position() == ("corellia", 6934.0, -5537.0)


def test_travel_board_triangles_the_pad_from_the_target_bar(tmp_path, monkeypatch):
    """22 Nov (Coronet, method B): the pad sits ~46 m from the port point, out of reach of
    /boardShuttle, and the bot can't see it. The game's target bar IS the range finder:
    /tar the Ticket Collector, read the strip's distance at three spots not in a line,
    places.locate solves for the pad, walk to it - and the first /boardShuttle in range
    does the rest. No /follow needed: the bar walk is its own legs."""
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-92, -4714), planet="corellia",
                                shuttle_after=99, pilot=(-121, -4673), bar_live=True)
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert res.ok, res
    assert "/follow" not in world.typed                       # the bar walk reached the pad
    assert world.typed.count("/tar Ticket Collector") <= 6    # one look round to find the droid
    assert any(k == "FORWARD" for k, *_ in world.taps)        # it walked, it didn't sit
    assert s.get("travel_point") == "Bela Vistal Shuttleport B"
    assert s.position() == ("corellia", 6934.0, -5537.0)


def test_travel_board_falls_back_to_the_ring_without_a_droid(tmp_path, monkeypatch):
    """22 Nov: the pad's droid isn't targetable (not in view, or named differently here):
    the old 30 m ring around the port point still runs, then the wait."""
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-92, -4714), planet="corellia",
                                shuttle_after=99)             # never boards in this window
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert res.reason == "board_shuttle_wait_timeout"
    assert world.typed.count("/tar Ticket Collector") == 12   # both the bar approach and the follow looked all round
    assert len(world.navs) >= 1                               # and walked the ring, not sat there
    assert world.typed.count("/boardShuttle") > 3


def test_travel_buys_from_inside_the_8m_ring_when_the_walk_fails_at_the_kiosk(tmp_path, monkeypatch):
    """22 Nov 18:05 (anomaly 20261122_180439): the walk to the terminal can fail at the
    kiosk's edge (the last metres are blocked) while the bot is still inside the 8 m
    purchase ring. The ring is the server's real gate, not the 5 m stop distance, so the
    travel must buy from there instead of failing the whole run. The walk is stubbed to
    fail 6.4 m short of the terminal - outside the 5 m stop, inside the 8 m ring: where a
    walk ends is a property of the hall, not of this check."""
    from jedai.data import load_travel_ports
    tx, tz = load_travel_ports()["corellia"]["Coronet Starport"]["terminal"]   # (-95, -4710)
    run, world, skill = _travel_rig(tmp_path, monkeypatch, start=(-118, -4695), planet="corellia",
                                    shuttle_after=3)
    skill._walk = lambda points, why: ("stuck", {"pos": (tx + 4, tz + 5)})      # 6.4 m from the terminal
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert res.ok, res
    assert "/purchaseTicket corellia Coronet_Starport corellia Bela_Vistal_Shuttleport_B single" in world.typed
    assert s.get("travel_point") == "Bela Vistal Shuttleport B"


def test_travel_still_fails_when_the_walk_fails_outside_the_8m_ring(tmp_path, monkeypatch):
    """The same walk failure 27 m short (the 18:05 partition wall) is not a kiosk stop:
    the old look + anomaly + failed result must still happen."""
    from jedai.data import load_travel_ports
    tx, tz = load_travel_ports()["corellia"]["Coronet Starport"]["terminal"]
    run, world, skill = _travel_rig(tmp_path, monkeypatch, start=(-118, -4695), planet="corellia",
                                    shuttle_after=3)
    skill._walk = lambda points, why: ("timeout", {"pos": (tx - 23, tz + 15)})  # ~27 m, the 18:05 spot
    s = WorldState(":memory:")
    res = run(s, "Bela Vistal Shuttleport B")
    assert not res.ok and res.reason == "terminal_timeout", res
    assert "terminal_timeout" in res.data.get("anomalies", [])


def test_pick_walk_follows_the_nearest_recorded_approach():
    """21 Nov (Keren): one terminal, two recorded approaches - in by the NE doorway
    (to_entrance) or straight off the shuttle (to_terminal). Follow the walk we're near."""
    from jedai.data import load_travel_ports
    from jedai.harness.skills.travel import pick_walk
    k = load_travel_ports()["naboo"]["Keren Starport"]
    assert pick_walk((1438, 2770), k.get("to_entrance"), k.get("to_terminal")) is k["to_entrance"]  # on the steps
    assert pick_walk(tuple(k["arrive"]), k.get("to_entrance"), k.get("to_terminal")) is k["to_terminal"]  # shuttle landing
    assert pick_walk((1370, 2707), k.get("to_entrance"), k.get("to_terminal")) is k["to_terminal"]  # market street (the wrong one,
    # but the chain already refused to call the skill from there - see the indoor-port tests)
    assert pick_walk((0, 0), None, None) is None


def test_route_follower_finds_the_way_out_of_a_tube():
    """Boxed in on three sides (a clone tube): sweep round until a step gets somewhere, then go."""
    from jedai.navigation.route import RouteFollower
    w = WalkWorld((0, 0), 90, walls=((-50, -50, -1.5, 50), (1.5, -50, 50, 50), (-50, 1.5, 50, 50)))
    t = {"t": 0.0}
    f = RouteFollower(w.read, w, sleep=lambda s: t.__setitem__("t", t["t"] + s), clock=lambda: t["t"])
    outcome, info = f.follow([(0, -10), (0, -30)])
    assert outcome == "arrived", info
    assert info["actions"] and not any(k == "BACK" for k, *_ in w.taps[:6])   # no backing off while sweeping


def test_clone_window_values_survive_ocr_wobble():
    from jedai.harness.skills.recover import clone_window
    base = [("clone activated", (74, 219, 191, 233)), ("closest cloning facility", (88, 353, 203, 366)),
            ("pre-designated facility", (88, 374, 205, 388))]
    for pre in ("pre-designated: theed", "pre-designated; theed", "predesignated theed", "pre-des gnated: theed",
                "pre designated:theed"):
        w = clone_window(base + [("closest: keren", (88, 246, 204, 258)), (pre, (88, 258, 204, 270))])
        assert (w["closest"], w["pre"]) == ("keren", "theed"), pre
    w = clone_window(base + [("closest:", (88, 246, 130, 258)), ("theed", (172, 246, 204, 258)),
                             ("pre-designated:", (88, 259, 168, 271)), ("keren", (172, 259, 204, 271))])
    assert (w["closest"], w["pre"]) == ("theed", "keren")


def test_clone_window_16_nov_real_read_and_stuck_window(tmp_path, monkeypatch):
    """The real OCR from 16 Nov: title misread, and a chat line that says 'clone activation'."""
    from jedai.harness.skills.recover import clone_ok, clone_window
    real = [("requesting clone activation", (699, 1377, 849, 1391)), ("clone actiyated", (481, 295, 603, 309)),
            ("closest:", (495, 329, 539, 343)), ("theed", (579, 329, 613, 343)),
            ("pre-designated: theed", (495, 341, 611, 353)), ("llosest", (496, 438, 534, 446)),
            ("cloning facility", (532, 435, 613, 451)), ("designated facility", (514, 456, 615, 471))]
    w = clone_window(real)
    assert w["title"] == (481, 295, 603, 309) and (w["closest"], w["pre"]) == ("theed", "theed")
    assert clone_ok(real, w, (1440, 2560, 3)) == (684, 557)
    assert clone_window([("requesting clone activation", (699, 1377, 849, 1391))]) is None   # chat alone: not dead
    # the window never closes: say so, don't walk off
    skill, world, _ = _recover_rig(tmp_path, monkeypatch, [real] * 30)
    res = skill.run(WorldState(":memory:"))
    assert res.reason == "clone_window_wont_close" and not any(t[0] == "FORWARD" for t in world.taps)
    assert sum(1 for t in world.taps if t == ("CLICK", 684, 557)) == 3


# --- chains (16 Nov) ---------------------------------------------------------------

def _chain_rig(tmp_path, pos, dead=False, fail=None):
    from jedai.harness.chain import Chain
    from jedai.harness.skill import SkillRegistry
    calls, where = [], {"p": pos}

    def mk(name, effect=None):
        class S(Skill):
            def run(self, state, **args):
                calls.append((name, args))
                if effect:
                    effect(args)
                return Result("failed", "boom") if fail == name else Result("ok")
            def is_dead(self): return dead
        S.name = name
        return S()
    reg = SkillRegistry()
    reg.register(mk("recover_from_death", lambda a: where.__setitem__("p", (-4892, 4045))))
    reg.register(mk("navigate_to", lambda a: where.__setitem__("p", (a["x"] + 2, a["z"]))))
    for n in ("mount", "travel_to", "clean_waypoints", "follow_waypoint"):
        reg.register(mk(n))
    s = WorldState(":memory:")
    chain = Chain(reg, s, SkillLog(tmp_path / "logs"), FakeSettings(), lambda: where["p"], say=lambda m: None)
    return chain, calls, s


def test_travel_with_a_held_ticket_does_not_buy_again(tmp_path, monkeypatch):
    """29 Nov: the server sold a new ticket on every /purchaseTicket (3 tickets, 300 cr), and 3
    tickets made boarding open a select-destination dialog. have_ticket: go straight to boarding."""
    from jedai.harness.skills import travel as tmod
    monkeypatch.setattr(tmod, "save_planet", lambda p: None)
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(-4820, 4168))
    s = WorldState(":memory:")
    res = run(s, "Coronet Starport", to_planet="corellia", have_ticket=True)
    assert res.ok, res
    assert not any(t.startswith("/purchaseTicket") for t in world.typed if isinstance(t, str))
    assert "/boardShuttle" in world.typed


def test_chain_travel_passes_have_ticket(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-4902, 3911), dead=True)
    assert chain.travel("keren starport", have_ticket=True).ok
    assert calls[2][1] == {"to": "Keren Starport", "have_ticket": True}


def test_chain_travel_strings_navigate_buy_and_clean(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-4902, 3911), dead=True)
    res = chain.travel("keren starport")
    assert res.ok
    # no death check up front (Marc, 16 Nov): only a failed step asks
    assert [c[0] for c in calls] == ["mount", "navigate_to", "travel_to", "clean_waypoints"]
    nav = calls[1][1]
    assert (nav["x"], nav["z"], nav["stop"]) == (-4991, 4072, 5.0) and nav["label"] == "route_walk"
    assert calls[2][1] == {"to": "Keren Starport"}


def test_travel_walk_never_mounts_the_approach(tmp_path):
    """20 Nov: the Theed Falls water edge trapped a swoop 250 m from its own terminal; feet cross it fine."""
    chain, calls, s = _chain_rig(tmp_path, pos=(-4902, 3911))
    res = chain.travel("keren starport", walk_approach=True)
    assert res.ok
    assert [c[0] for c in calls] == ["navigate_to", "travel_to", "clean_waypoints"]
    # default unchanged: the far approach still mounts first
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4902, 3911))
    assert chain.travel("keren starport").ok
    assert calls[0][0] == "mount"


def test_indoor_port_from_outside_goes_in_by_the_doorway(tmp_path):
    """20 Nov (Keren): arriving by land, 38 m from the terminal but outside the starport's
    wall, the walk-in aimed D* at the terminal through the wall for 34 min. Indoor ports:
    the doorway first (outdoor map), then the recorded walk (travel skill).
    21 Nov: the real doorway is the NE arched portal (stone steps at 1434-1441, 2767-2773),
    found from the 16 Nov capture - the old (1371,2703) was the junk market, no door."""
    chain, calls, s = _chain_rig(tmp_path, pos=(1444, 2755))            # where the swoop stopped
    res = chain.travel("Theed Spaceport", start="Keren Starport")
    assert res.ok
    nav = [c[1] for c in calls if c[0] == "navigate_to"]
    assert len(nav) == 1
    assert (nav[0]["x"], nav[0]["z"]) == (1438, 2770) and nav[0]["label"].endswith("_door")
    assert [c[0] for c in calls][-2:] == ["travel_to", "clean_waypoints"]


def test_indoor_port_near_the_walk_drives_from_where_he_is(tmp_path):
    """24 Dec (Keren): landed, inside, 8 m from the recorded walk, and sent out to the street door.
    The navmesh decided that; it isn't asked any more. (1370, 2707) is the junk market of 21 Nov,
    outside the plain south wall: the travel skill drives with what he learns, so he finds the way
    round himself."""
    for pos in ((1374, 2723), (1370, 2707)):
        chain, calls, s = _chain_rig(tmp_path, pos=pos)
        res = chain.travel("Theed Spaceport", start="Keren Starport")
        assert res.ok, (pos, res)
        assert [c[0] for c in calls] == ["travel_to", "clean_waypoints"]


def test_with_a_ticket_he_does_not_go_to_the_terminal_first(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(1480, 2700))
    assert chain.travel("Theed Spaceport", start="Keren Starport", have_ticket=True).ok
    assert [c[0] for c in calls] == ["travel_to", "clean_waypoints"]


def test_indoor_port_from_the_street_goes_in_by_the_door(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(1480, 2700))
    assert chain.travel("Theed Spaceport", start="Keren Starport").ok
    nav = [c[1] for c in calls if c[0] == "navigate_to"]
    assert len(nav) == 1 and (nav[0]["x"], nav[0]["z"]) == (1438, 2770) and nav[0]["label"].endswith("_door")


def test_indoor_port_just_off_the_shuttle_walks_straight_on(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(1373, 2750))            # Keren's shuttle arrival spot
    res = chain.travel("Theed Spaceport", start="Keren Starport")
    assert res.ok
    assert [c[0] for c in calls] == ["travel_to", "clean_waypoints"]


def test_chain_travel_unrecorded_departure_lets_the_skill_take_it(tmp_path, monkeypatch):
    """21 Nov: Corellia has no recorded terminals (travel_ports.json learns them from captures).
    Standing 79 m from Coronet Starport, the chain must not go hunting a recorded port (the
    nearest one on a stale "naboo" setting is Keren, 7.7 km away): the travel skill takes the
    departure itself (drive to the port point, re-approach on "too far from the terminal")."""
    from jedai.data import load_travel_ports
    from jedai.harness import chain as chain_mod
    # 22 Nov 18:1x (s14): Coronet Starport is now RECORDED (terminal + to_terminal walk) -
    # drop the corellia ports to keep testing the UNRECORDED-departure path
    ports = {k: v for k, v in load_travel_ports().items() if k != "corellia"}
    monkeypatch.setattr(chain_mod, "load_travel_ports", lambda: ports)
    monkeypatch.setattr(FakeSettings, "planet", "corellia")
    chain, calls, s = _chain_rig(tmp_path, pos=(-92, -4786))
    res = chain.travel("Bela Vistal Shuttleport B")
    assert res.ok, res
    assert [c[0] for c in calls] == ["travel_to", "clean_waypoints"]
    assert calls[0][1] == {"to": "Bela Vistal Shuttleport B", "to_planet": None}


def test_chain_travel_unrecorded_departure_checks_the_interplanetary_flag(tmp_path, monkeypatch):
    """An unrecorded port only flies off-planet when its world point says interplanetary:
    Coronet does, Vreni Island Shuttle does not."""
    from jedai.data import load_travel_ports
    from jedai.harness import chain as chain_mod
    # 22 Nov 18:1x (s14): Coronet Starport is now RECORDED - drop the corellia ports to
    # keep testing the UNRECORDED-departure path (its interplanetary flag, from the world point)
    ports = {k: v for k, v in load_travel_ports().items() if k != "corellia"}
    monkeypatch.setattr(chain_mod, "load_travel_ports", lambda: ports)
    monkeypatch.setattr(FakeSettings, "planet", "corellia")
    chain, calls, _ = _chain_rig(tmp_path, pos=(-92, -4786))            # at Coronet Starport
    res = chain.travel("Moenia", to_planet="naboo")
    assert res.ok and calls[0][1] == {"to": "Moenia", "to_planet": "naboo"}
    chain, calls, _ = _chain_rig(tmp_path, pos=(-5540, -6050))          # at Vreni Island Shuttle
    res = chain.travel("Moenia", to_planet="naboo")
    assert not res.ok and res.reason == "no_interplanetary_port"


def test_chain_clones_only_when_a_step_fails_and_we_are_dead(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-5400, 4300), dead=True, fail="navigate_to")
    res = chain.travel("Keren Starport", start="Theed Shuttle B")
    assert not res.ok and res.reason == "dead" and res.data["recovered"] is True
    assert [c[0] for c in calls][:3] == ["mount", "navigate_to", "recover_from_death"]
    assert s.get("dead") is False
    chain, calls, _ = _chain_rig(tmp_path, pos=(-5400, 4300), dead=False, fail="navigate_to")
    res = chain.travel("Keren Starport", start="Theed Shuttle B")
    assert res.reason == "boom" and "recover_from_death" not in [c[0] for c in calls]


def test_chain_start_clears_find_and_cleans_waypoints(tmp_path):
    chain, calls, _ = _chain_rig(tmp_path, pos=(0, 0))
    said = []
    chain.runner_chat = lambda t: said.append(t)
    chain.start()
    assert said == ["/find clear"] and [c[0] for c in calls] == ["clean_waypoints"]


def test_chain_skips_what_isnt_needed_and_stops_at_a_failure(tmp_path):
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4990, 4073))             # alive, at the terminal already
    assert chain.travel("The Lake Retreat").ok
    assert [c[0] for c in calls] == ["travel_to", "clean_waypoints"]
    chain, calls, _ = _chain_rig(tmp_path, pos=(-5400, 4300), fail="navigate_to")   # far: mount, then the drive fails
    res = chain.travel("Keren Starport", start="Theed Shuttle B")
    assert not res.ok and [c[0] for c in calls] == ["mount", "navigate_to"]
    assert chain.travel("Nowhere").reason == "unknown_destination"


def test_chain_travel_interplanetary(tmp_path):
    """20 Nov: a name that is not on the current planet resolves on the others,
    and the trip departs from the nearest port that flies interplanetary lines."""
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4820, 4168))             # at Theed Spaceport's terminal
    res = chain.travel("Coronet Starport")
    assert res.ok
    assert [c[0] for c in calls] == ["travel_to", "clean_waypoints"]
    assert calls[0][1] == {"to": "Coronet Starport", "to_planet": "corellia"}


def test_chain_travel_interplanetary_approaches_the_nearest_starport(tmp_path):
    chain, calls, _ = _chain_rig(tmp_path, pos=(-5200, 4000))             # 415 m from Theed Spaceport
    res = chain.travel("Coronet Starport")
    assert res.ok
    assert [c[0] for c in calls][:3] == ["mount", "navigate_to", "travel_to"]
    nav = calls[1][1]
    # indoor starport (20 Nov): in by its doorway, then the recorded walk to the terminal
    assert (nav["x"], nav["z"], nav["stop"]) == (-4853, 4169, 4.0) and nav["label"] == "route_walk_door"
    assert calls[2][1] == {"to": "Coronet Starport", "to_planet": "corellia"}


def test_chain_travel_interplanetary_rejects_a_non_interplanetary_start(tmp_path):
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4991, 4072))             # at Theed Shuttle B (shuttles only)
    res = chain.travel("Coronet Starport", start="Theed Shuttle B")
    assert res.reason == "port_not_interplanetary"
    assert "Theed Spaceport" in res.data["interplanetary_ports"] and not calls


def test_chain_travel_explicit_to_planet(tmp_path):
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4820, 4168))
    res = chain.travel("Nashal Starport", to_planet="talus")
    assert res.ok and calls[0][1] == {"to": "Nashal Starport", "to_planet": "talus"}
    res = chain.travel("Nashal Starport", to_planet="naboo")
    assert res.reason == "unknown_destination" and res.data["planet"] == "naboo"


def test_chain_travel_ambiguous_destination(tmp_path, monkeypatch):
    import copy
    from jedai.harness import chain as ch
    dup = copy.deepcopy(ch.load_world_points())
    dup["dathomir"]["travel"].append({"name": "Coronet Starport", "x": 100.0, "z": 100.0,
                                      "height": 5.0, "kind": "starport", "interplanetary": True})
    monkeypatch.setattr(ch, "load_world_points", lambda: dup)
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4820, 4168))
    res = chain.travel("Coronet Starport")
    assert res.reason == "ambiguous_destination"
    assert res.data["planets"] == ["corellia", "dathomir"] and not calls


def test_old_slain_lines_in_chat_are_not_a_death(monkeypatch):
    """16 Nov: stale death lines re-read from the chat window stopped a walk with the character alive."""
    from jedai.navigation import runner as rmod
    r = rmod.NavigationRunner.__new__(rmod.NavigationRunner)
    r.cfg = {"chat_watch_s": 0.001}
    r._chat_t, r._chat_base, r.player = 0.0, ["hello there"], (1, 0, 2)
    r.rec = type("R", (), {"event": lambda self, *a, **k: None})()
    r.chat_lines = lambda frame=None: ["hello there", "you were slain by a nuna. requesting clone activation"]
    r._clone_window_up = lambda frame: False
    assert r._chat_watch(None) is None
    r._chat_base = ["hello there"]
    r._chat_t = 0.0
    r._clone_window_up = lambda frame: True
    assert r._chat_watch(None) == "dead"


def test_travel_from_inside_keren_starport_uses_the_recorded_walks(tmp_path, monkeypatch):
    run, world, _ = _travel_rig(tmp_path, monkeypatch, start=(1373, 2748))      # where the bot arrived on 16 Nov
    s = WorldState(":memory:")
    res = run(s, "Theed Spaceport")
    assert res.ok, res
    i_buy = world.typed.index("/purchaseTicket naboo Keren_Starport naboo Theed_Spaceport single")
    assert world.typed[i_buy + 1] == "/boardShuttle"
    assert s.get("travel_point") == "Theed Spaceport"
    # the chain doesn't send the outdoor navigator into the building
    chain, calls, _ = _chain_rig(tmp_path, pos=(1373, 2748))
    assert chain.travel("Theed Spaceport").ok and [c[0] for c in calls] == ["travel_to", "clean_waypoints"]


# --- take_mission (layout measured from the 16 Nov recording, frames 494 and 498) ---------

def _browser_boxes(rows, loading=False, tx=370, ty=707):
    b = [("mission browser", (tx, ty, tx + 119, ty + 8)), ("destroy", (tx + 16, ty + 31, tx + 54, ty + 40)),
         ("deliver", (tx + 70, ty + 31, tx + 110, ty + 40)),
         ("creator", (tx + 160, ty + 56, tx + 200, ty + 64)), ("title", (tx + 507, ty + 56, tx + 529, ty + 64)),
         ("payment", (tx + 700, ty + 56, tx + 745, ty + 64)), ("start", (tx + 910, ty + 56, tx + 940, ty + 64)),
         ("refresh", (tx + 120, ty + 508, tx + 160, ty + 518)), ("accept mission", (tx + 375, ty + 508, tx + 455, ty + 518)),
         ("mission details", (tx + 645, ty + 508, tx + 730, ty + 518)), ("exit", (tx + 960, ty + 508, tx + 978, ty + 518)),
         ("you successfully make a payment of 100 credits", (570, 1272, 990, 1282))]
    for i, (creator, title, pay, start) in enumerate(rows):
        y = ty + 81 + 20 * i
        b += [(creator, (tx + 9, y, tx + 9 + 8 * len(creator), y + 9)), (title, (tx + 352, y, tx + 352 + 8 * len(title), y + 9)),
              (str(pay), (tx + 747 - 9 * len(str(pay)), y, tx + 747, y + 9)), (start, (tx + 752, y, tx + 835, y + 9))]
    if loading:
        b.append(("downloading available missions...", (1175, 700, 1395, 712)))
    return b


MISSIONS = [("toopa thovva", "important policy speech", 116, "196m to the sw"),
            ("lee-be czekto", "important policy speech", 1096, "206m to the w"),
            ("ege skira", "solo kloo-horn recording!", 1351, "116m to the sw")]


def _detail_boxes(x=160, y=399):
    f = [("item:", "datadisk"), ("start:", "264m to the w"), ("destination:", "6835m to the e"),
         ("creator:", "eva taugae"), ("reward:", "776 credits"), ("difficulty:", "5")]
    b = [("colo claw in honeyed spice-milk", (148, 240, 384, 250))]
    for i, (lab, val) in enumerate(f):
        ly = y - 112 + 56 * i
        b += [(lab, (x, ly, x + 9 * len(lab), ly + 10)), (val, (x + 375 - 8 * len(val), ly + 27, x + 375, ly + 37))]
    b += [("close", (x + 146, y + 487, x + 172, y + 497)), ("accept", (x + 1020, y + 487, x + 1055, y + 497))]
    return b


def test_mission_browser_rows_are_read_with_payment_and_distance():
    from jedai.harness.skills import mission as m
    boxes = _browser_boxes(MISSIONS)
    win = m.browser_window(boxes)
    assert set(win["read"]) == {"destroy", "deliver", "refresh", "accept", "details", "exit"}
    rows = m.mission_rows(boxes, win)
    assert [(r["creator"], r["payment"], r["start_m"], r["start_dir"]) for r in rows] == [
        ("toopa thovva", 116, 196, "sw"), ("lee-be czekto", 1096, 206, "w"), ("ege skira", 1351, 116, "sw")]
    assert m.choose(rows, "short")["payment"] == 116 and m.choose(rows, "rich")["payment"] == 1351
    assert m.choose(rows, "rich", max_payment=1200)["payment"] == 1096
    assert m.choose(rows, "short", min_payment=5000) is None
    assert m.browser_window([("you have entered theed", (570, 1257, 700, 1266))]) is None


def test_mission_browser_works_from_layout_when_labels_are_not_read():
    from jedai.harness.skills import mission as m
    boxes = [tb for tb in _browser_boxes(MISSIONS) if tb[0] in ("mission browser",) or tb[1][1] in (788, 808, 828)]
    # payment and distance merged into one box on the first row
    boxes = [tb for tb in boxes if tb[0] not in ("116", "196m to the sw")] + [("116 196m to the sw", (1090, 788, 1205, 797))]
    win = m.browser_window(boxes)
    assert win["read"] == [] and win["buttons"]["accept"] == (784, 1220) and win["tabs"]["deliver"] == (460, 740)
    rows = m.mission_rows(boxes, win)
    assert [r["payment"] for r in rows] == [116, 1096, 1351] and rows[0]["start_m"] == 196


def test_mission_details_fields():
    from jedai.harness.skills import mission as m
    d = m.detail_window(_detail_boxes() + _browser_boxes(MISSIONS))
    assert d["fields"]["item"] == "datadisk" and d["fields"]["creator"] == "eva taugae"
    assert (d["start_m"], d["start_dir"], d["destination_m"], d["destination_dir"], d["reward"]) == (264, "w", 6835, "e", 776)
    assert d["accept"] == (1197, 891) and d["close"] == (319, 891)
    assert m.detail_window(_browser_boxes(MISSIONS)) is None
    assert m.parse_distance("6835m to the E") == (6835, "e") and m.parse_distance("important") is None


def _mission_rig(tmp_path, monkeypatch, screens):
    import numpy as np
    from jedai.harness.skills import mission as mmod
    monkeypatch.setattr(mmod, "ROOT", tmp_path)
    it = iter(screens)
    last = {"b": []}

    def fake_ocr(ocr, frame):
        if frame.shape[0] != 1440:                # the 2x re-read of a window: same screen, 2x coordinates
            return []
        last["b"] = next(it, last["b"])
        return last["b"]
    monkeypatch.setattr(mmod, "ocr_boxes", fake_ocr)

    class Keys(FakeKeys):
        def __init__(self):
            super().__init__()
            self.clicks = []
        def click(self, x, y, button="left"): self.clicks.append((x, y))
        def release_all(self): pass
        def tap(self, k, d=0.0): self.pressed.append(k)

    class Runner:
        keys = Keys()
        class hud:
            class waypoint_reader:
                ocr = object()
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
    return mmod.TakeMission(Runner, FakeSettings(), sleep=lambda s: None), Runner


TERMINAL = [("mission terminal", (1085, 440, 1185, 452))]
# 16 Nov: the box after Accept (positions from data/live/mission/20261116_160501/09_closed.jpg)
CONFIRM = [("are you sure you want to accept this mission?", (1136, 700, 1434, 714)),
           ("cancel", (1180, 724, 1220, 736)), ("ok", (1346, 725, 1366, 737))]


def test_take_mission_without_the_ok_box_is_an_anomaly(tmp_path, monkeypatch):
    skill, runner = _mission_rig(tmp_path, monkeypatch, [
        _browser_boxes(MISSIONS), _browser_boxes(MISSIONS), _detail_boxes() + _browser_boxes(MISSIONS), []])
    res = skill.run(WorldState(":memory:"))
    assert not res.ok and res.reason == "no_accept_confirm"


def test_take_mission_dry_run_reads_and_takes_nothing(tmp_path, monkeypatch):
    skill, runner = _mission_rig(tmp_path, monkeypatch, [
        TERMINAL, _browser_boxes([], loading=True), _browser_boxes(MISSIONS), _detail_boxes() + _browser_boxes(MISSIONS)])
    s = WorldState(":memory:")
    res = skill.run(s, dry_run=True)
    assert res.ok and res.reason == "dry_run"
    assert len(res.data["missions"]) == 3 and res.data["would_take"]["payment"] == 116
    assert res.data["would_take"]["destination_m"] == 6835
    c = runner.keys.clicks
    assert runner.keys.typed[:2] == ["/tar mission", "/ui action defaultAction"]
    assert (1197, 891) not in c and (784, 1220) not in c     # neither Accept button
    assert runner.keys.pressed[-2:] == ["ESC", "ESC"] and s.get("missions", []) == []


def test_take_mission_accepts_and_checks_the_list(tmp_path, monkeypatch):
    skill, runner = _mission_rig(tmp_path, monkeypatch, [
        _browser_boxes(MISSIONS), _browser_boxes(MISSIONS), _detail_boxes() + _browser_boxes(MISSIONS),
        CONFIRM + _browser_boxes(MISSIONS), _browser_boxes(MISSIONS[1:]), []])
    s = WorldState(":memory:")
    s.set_position("naboo", -4865, 4182)
    res = skill.run(s)
    assert res.ok and res.data["mission"]["verified"] is True
    c = runner.keys.clicks
    assert c.index((1197, 891)) < c.index((1356, 731)) and c[-1] == (1339, 1220)      # Accept, OK, then Exit
    assert s.get("missions")[0]["title"] == "important policy speech" and s.get("missions")[0]["taken_at"]["x"] == -4865
    assert not (tmp_path / "data" / "live" / "anomalies").exists()


def test_take_mission_falls_back_to_a_double_click(tmp_path, monkeypatch):
    skill, runner = _mission_rig(tmp_path, monkeypatch, [TERMINAL] * 7 + [_browser_boxes(MISSIONS), _browser_boxes(MISSIONS),
                                                         _detail_boxes() + _browser_boxes(MISSIONS)])
    res = skill.run(WorldState(":memory:"), dry_run=True)
    assert res.ok and runner.keys.typed.count("/tar mission") == 2
    assert runner.keys.clicks[0] == runner.keys.clicks[1] == (1135, 562)      # under the name label


def test_take_mission_without_a_terminal_in_view_is_an_anomaly(tmp_path, monkeypatch):
    skill, runner = _mission_rig(tmp_path, monkeypatch, [[]])
    res = skill.run(WorldState(":memory:"))
    assert not res.ok and res.reason == "no_mission_browser"
    assert (tmp_path / "data" / "live" / "anomalies" / "index.jsonl").exists()
    assert runner.keys.pressed[-2:] == ["ESC", "ESC"]


def _find_rig(tmp_path, monkeypatch, start, thing, facing=20, seen_within=64, walls=()):
    import numpy as np
    from jedai.harness.skills import find as fmod
    monkeypatch.setattr(fmod, "ROOT", tmp_path)
    world = WalkWorld(start, facing, walls=walls, turn_rate=42.0)
    world.typed = []
    world.chat = lambda t: world.typed.append(t)
    world.combo = lambda *k, **kw: world.typed.append("+".join(k))
    from jedai.harness.skills import datapad as dmod
    monkeypatch.setattr(dmod, "ocr_boxes", lambda ocr, frame: [])
    monkeypatch.setattr(dmod.CleanWaypoints, "_close", lambda self, h: None)

    class Runner:
        keys = world
        mounted = False
        class hud:
            class waypoint_reader:
                ocr = object()
            @staticmethod
            def read_coords(frame): return (world.read()[0], 1, world.read()[1])
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
        @staticmethod
        def read_position(): return world.read()
        @staticmethod
        def should_stop(): return False
    t = {"t": 0.0}
    skill = fmod.FindNearest(Runner, FakeSettings(), sleep=lambda s: t.__setitem__("t", t["t"] + s),
                             clock=lambda: t["t"] + 0.5 * len(world.taps), learned_path=tmp_path / "learned.json")

    def target(label="target"):
        d = math.hypot(thing[0] - world.x, thing[1] - world.z)
        return ("mission terminal", round(d)) if d <= seen_within else None
    skill._target = target
    return skill, world


def test_find_nearest_works_out_where_the_thing_is_and_walks_up(tmp_path, monkeypatch):
    from jedai.navigation import places
    skill, world = _find_rig(tmp_path, monkeypatch, start=(5277, 6682), thing=(5240, 6712))
    s = WorldState(":memory:")
    res = skill.run(s, what="mission")
    assert res.ok, res
    assert math.hypot(world.x - 5240, world.z - 6712) <= 5 and res.data["dist"] <= 5
    assert world.typed[0] == "/find terminal_mission" and "/tar mission" in world.typed
    place, d = places.nearest("naboo", "mission", (5277, 6682), tmp_path / "learned.json")
    assert place["source"] == "found" and d < 60                       # remembered for next time
    assert s.position()[0] == "naboo"


def test_find_nearest_three_metres_off_with_an_unreadable_distance(tmp_path, monkeypatch):
    """25 Dec 00:52, Theed: he stood 3 m from the mission terminal, the bar said "(&m)", and the delivery
    ended with "not reached"."""
    from jedai.navigation import places
    skill, world = _find_rig(tmp_path, monkeypatch, start=(5254, 6700), thing=(5240, 6712))
    good, said = skill._target, []
    def target(label="target"):
        said.append(label)
        got = good(label)
        return got if got and got[1] > 6 else None                       # near it, nothing can be read
    skill._target = target
    s = WorldState(":memory:")
    res = skill.run(s, what="mission")
    assert res.ok, res
    assert math.hypot(world.x - 5240, world.z - 6712) <= 5
    assert any(x.startswith("after_turn") for x in said)
    assert places.nearest("naboo", "mission", (5254, 6700), tmp_path / "learned.json")[1] < 30


def test_find_nearest_goes_to_the_spot_it_used_before(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(5251, 6712), thing=(5240, 6712))
    from jedai.navigation import places
    places.learn("naboo", "mission", "mission terminal", (5243, 6712), learned_path=tmp_path / "learned.json")
    res = skill.run(WorldState(":memory:"), what="mission")
    assert res.ok and math.hypot(world.x - 5243, world.z - 6712) <= 3.5
    assert len([t for t in world.typed if t.startswith("/tar")]) == 2       # one look, one walk, there


def test_find_nearest_dry_run_only_reports(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(5277, 6682), thing=(5240, 6712))
    res = skill.run(WorldState(":memory:"), what="mission", dry_run=True)
    assert res.ok and res.reason == "seen" and res.data["dist"] == 48 and world.taps == []
    assert res.data["nearest_known"]["name"] == "mission terminal, theed"


def test_find_nearest_none_in_range_gives_the_nearest_known(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(-4991, 4072), thing=(0, 0))
    res = skill.run(WorldState(":memory:"), what="mission")
    assert not res.ok and res.reason == "none_in_range"
    assert res.data["nearest_known"]["dist"] == round(math.hypot(-4865 + 4991, 4182 - 4072))
    assert [t[0] for t in world.taps] == ["RIGHT"] * 6 and world.typed.count("/tar mission") == 6     # looked all round
    assert world.typed[0] == "/find terminal_mission"                                                 # /find first
    assert abs(sum(t[1] for t in world.taps) * 42 - 360) < 3


def test_find_nearest_turns_to_see_a_terminal_behind(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(0, 0), thing=(-3, 0), facing=0)
    def target(label="target"):                       # only seen when roughly facing it
        to = math.atan2(0 - world.z, -3 - world.x)
        off = abs((to - world.a + math.pi) % (2 * math.pi) - math.pi)
        return ("mission terminal", 3) if off < math.radians(50) else None
    skill._target = target
    res = skill.run(WorldState(":memory:"), what="mission")
    assert res.ok and res.reason == "in_reach" and len(world.taps) == 3


def test_find_nearest_reads_city_and_distance_from_the_waypoint_panel(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(-5491, -22), thing=(0, 0))
    class WP:
        def __init__(s, n, d): s.name, s.distance = n, d
    shown = {"wps": [WP("my house", 900)]}                       # the player's own: left alone
    skill.runner.hud.waypoints = staticmethod(lambda frame, stop: shown["wps"])
    skill.runner.chat_mark = staticmethod(lambda: 0)
    def chat_since(mark):
        shown["wps"] = shown["wps"] + [WP("Theed (Terminal)", 4036)]
        return ["An active waypoint has been set to the nearest 'Theed (Terminal)'."]
    skill.runner.chat_since = staticmethod(chat_since)
    res = skill.run(WorldState(":memory:"), what="mission")
    assert res.ok and res.reason == "waypoint", res
    wp = res.data["waypoint"]
    assert (wp["name"], wp["city"], wp["dist"]) == ("Theed (Terminal)", "Theed", 4036)
    assert world.typed == ["/find terminal_mission"] and world.taps == []        # no datapad, no /tar sweep


def test_find_nearest_stops_when_the_panel_never_shows_the_find_waypoint(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(-5491, -22), thing=(0, 0))
    skill.runner.hud.waypoints = staticmethod(lambda frame, stop: [])
    skill.runner.chat_mark = staticmethod(lambda: 0)
    skill.runner.chat_since = staticmethod(lambda m: ["an active waypoint has been set to the nearest 'theed (terminal)'."])
    res = skill.run(WorldState(":memory:"), what="mission")
    assert not res.ok and res.reason == "waypoint_not_read" and world.taps == []     # no 6-way /tar from 4 km


def test_chain_find_goes_to_the_find_waypoint_then_looks_again(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-4991, 4072))
    from jedai.harness.skill import Result as R
    n = {"n": 0}
    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            n["n"] += 1
            if n["n"] == 1:
                return R("ok", "waypoint", {"waypoint": {"name": "Theed (Terminal)", "city": "Theed", "dist": 167}})
            return R("ok")
    chain.registry.register(Find())
    assert chain.find("mission").ok
    assert [c[0] for c in calls] == ["find_nearest", "mount", "follow_waypoint", "find_nearest"]
    assert calls[2][1]["expect"] == 167 and calls[3][1]["near"] is True


def test_places_parse_target_and_locate():
    from jedai.navigation import places as p
    assert p.parse_target("target: mission terminal (2m)") == ("mission terminal", 2)
    assert p.parse_target("mission terminal(l2m") == ("mission terminal", 12)
    assert p.parse_target("target:") is None
    assert p.parse_target("target: mission terminal( zm)") == ("mission terminal", 7)     # 16 Nov: "(7m)" read as "zm"
    r = [(x, z, round(math.hypot(30 - x, -40 - z))) for x, z in [(0, 0), (7, 0), (7, -7)]]
    x, z, fit = p.locate(r)
    assert math.hypot(x - 30, z + 40) < 4 and p.spread(r) > 1 > p.spread([(0, 0, 1), (5, 0, 1), (9, 0, 1)])
    assert p.nearest("naboo", "starport", (5277, 6682))[0]["name"] == "Kaadara Starport"


def test_chain_mission_finds_the_terminal_then_takes(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-4857, 4165))
    from jedai.harness.skill import Result as R
    def mk(n):
        class S(Skill):
            name = n
            def run(self, state, **a):
                calls.append((n, a))
                return R("ok")
        return S()
    chain.registry.register(mk("take_mission")); chain.registry.register(mk("find_nearest"))
    assert chain.mission(dry_run=True).ok
    assert [c[0] for c in calls] == ["find_nearest", "take_mission"]
    assert calls[0][1]["what"] == "mission" and calls[1][1]["dry_run"] is True


def test_chain_find_falls_back_to_the_nearest_known_place(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-4991, 4072))
    from jedai.harness.skill import Result as R
    n = {"n": 0}
    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            n["n"] += 1
            if n["n"] == 1:
                return R("failed", "none_in_range", {"nearest_known": {"name": "mission terminal, theed", "x": -4865, "z": 4182, "dist": 167}})
            return R("ok")
    chain.registry.register(Find())
    assert chain.find("mission").ok
    assert [c[0] for c in calls] == ["find_nearest", "mount", "navigate_to", "find_nearest"]


def test_chain_find_takes_a_shuttle_when_the_nearest_is_in_another_city(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(-5491, -22))            # the Lake Retreat
    from jedai.harness.skill import Result as R
    n = {"n": 0}
    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            n["n"] += 1
            if n["n"] == 1:
                return R("ok", "waypoint", {"waypoint": {"name": "Theed (Terminal)", "city": "Theed", "dist": 4036}})
            if n["n"] == 2:
                return R("ok", "waypoint", {"waypoint": {"name": "Theed (Terminal)", "city": "Theed", "dist": 120}})
            return R("ok", "in_reach")
    chain.registry.register(Find())
    class Travel(Skill):
        name = "travel_to"
        def run(self, state, **a):
            calls.append(("travel_to", a))
            chain.read_position = lambda: (-4857, 4165)
            return R("ok")
    chain.registry._skills["travel_to"] = Travel()
    assert chain.find("mission").ok
    names = [c[0] for c in calls]
    # Theed has four ports: the one whose distance from here is nearest the waypoint's 4036 m...
    assert names[:2] == ["find_nearest", "travel_to"] and calls[1][1]["to"] == "Theed Shuttle B"
    # ...unless we already know a mission terminal in Theed: then the port beside it
    known = {"name": "mission terminal, theed", "x": -4865, "z": 4182}
    assert chain.port_in("Theed", 4036, (-5491, -22), known=known)["name"] == "Theed Spaceport"
    assert names[-2:] == ["follow_waypoint", "find_nearest"] and calls[-1][1]["near"] is True


def test_mission_payment_and_start_read_as_one_box():
    """16 Nov: the OCR ran the payment and start columns together; 1073 + 129m became 12901."""
    from jedai.harness.skills.mission import parse_pay_start as f
    assert f("1073| 1290 to tie sw") == (1073, 129, "sw")
    assert f("758 | 124m1 to te w") == (758, 124, "w")
    assert f("1335 217m to tie €") == (1335, 217, "e")
    assert f("1158") == (1158, None, None) and f("129m to the SW") == (None, 129, "sw")


def test_find_nearest_uses_tar_when_the_panel_misses_but_a_known_one_is_here(tmp_path, monkeypatch):
    """16 Nov: at the Theed terminal the panel showed 'Theed (Terminal) 1m' but the '1' wasn't read."""
    skill, world = _find_rig(tmp_path, monkeypatch, start=(-4862, 4180), thing=(-4865, 4182))
    skill.runner.hud.waypoints = staticmethod(lambda frame, stop: [])
    skill.runner.chat_mark = staticmethod(lambda: 0)
    skill.runner.chat_since = staticmethod(lambda m: ["an active waypoint has been set to the nearest 'theed (terminal)'."])
    res = skill.run(WorldState(":memory:"), what="mission")
    assert res.ok and res.reason == "in_reach", res
    assert world.typed[:3] == ["/find terminal_mission", "/find clear", "/tar mission"]


def test_chain_deliver_pickup_shuttle_and_drop_off(tmp_path):
    """Theed terminal -> pickup NPC in Theed -> shuttle -> destination NPC (Marc's recording, 16 Nov)."""
    chain, calls, s = _chain_rig(tmp_path, pos=(-4835, 4156))
    from jedai.harness.skill import Result as R
    leg = {"n": 0}
    panel = {"d": 206}

    class Npc(Skill):
        name = "mission_npc"
        def panel_dist(self, title, reads=3):
            assert title == "Important Policy Speech"
            return panel["d"]
        def run(self, state, **a):
            calls.append(("mission_npc", a))
            leg["n"] += 1
            if leg["n"] == 1:
                panel["d"] = 6900                          # the waypoint jumps to the destination
                return R("ok", "picked_up")
            panel["d"] = "gone"
            return R("ok", "completed", {"reward": 1096})

    def mk(n, res):
        class S(Skill):
            name = n
            def run(self, state, **a):
                calls.append((n, a))
                return res
        return S()
    mission = {"title": "Important Policy Speech", "destination_m": 6937, "destination_dir": "e",
               "taken_at": {"planet": "naboo", "x": -4835, "z": 4156}}
    chain.registry.register(Npc())
    chain.registry.register(mk("find_nearest", R("ok", "in_reach")))
    chain.registry.register(mk("take_mission", R("ok", "", {"mission": mission})))
    chain.registry.register(mk("dismount", R("ok")))

    class Travel(Skill):
        name = "travel_to"
        def run(self, state, **a):
            calls.append(("travel_to", a))
            chain.read_position = lambda: (1380, 2750)
            panel["d"] = 400
            return R("ok")
    chain.registry._skills["travel_to"] = Travel()
    res = chain.deliver()
    assert res.ok and res.reason == "completed" and res.data["reward"] == 1096, res
    names = [c[0] for c in calls]
    assert names[:4] == ["find_nearest", "take_mission", "mount", "follow_waypoint"]      # (rig has no abort_missions)
    assert calls[3][1]["expect"] == 206 and names[4] == "mission_npc"
    assert "travel_to" in names and calls[names.index("travel_to")][1]["to"].startswith("Keren")
    assert names[-2:] == ["follow_waypoint", "mission_npc"] and s.get("missions_done") == 1


def test_mission_npc_reads_pickup_and_completion(tmp_path, monkeypatch):
    from jedai.harness.skills import deliver as dmod
    skill, world = _find_rig(tmp_path, monkeypatch, start=(0, 0), thing=(0, 2))
    skill.__class__ = dmod.MissionNpc
    class WP:
        def __init__(s, n, d): s.name, s.distance = n, d
    shown = {"wps": [WP("Important Policy Speech", 2)], "chat": []}
    skill.runner.hud.waypoints = staticmethod(lambda frame, stop: shown["wps"])
    skill.runner.chat_mark = staticmethod(lambda: 0)
    skill.runner.chat_since = staticmethod(lambda m: shown["chat"])
    def chat(t):
        world.typed.append(t)
        if t == "/ui action defaultAction":
            shown["wps"] = [WP("Important Policy Speech", 10152)]
            shown["chat"] = ['"do not show these documents to anyone.", vosti says to sumane larif.']
    world.chat = chat
    skill.runner.keys.chat = chat
    skill._name_tags = lambda: [("koha", (1100, 600)), ("vosti", (1300, 600))]   # two people in view
    skill._row = lambda title: None
    bar = {"koha": ("koha aukkero", 31), "vosti": ("vosti", 2)}
    skill._target = lambda label="target": bar[world.typed[-1].split()[-1]] if world.typed[-1].startswith("/tar") else None
    res = skill.run(WorldState(":memory:"), title="Important Policy Speech")
    assert res.ok and res.reason == "picked_up" and res.data["waypoint_after"] == 10152
    assert world.typed[:4] == ["/tar koha", "/tar vosti", "/ui action defaultAction", "/stopFollow"]      # koha is 31 m off: not him; vosti 2 m: no walk
    shown["chat"] = ["mission complete! your reward of 1,096 has been placed in your bank account."]
    shown["wps"] = []
    def chat2(t):
        world.typed.append(t)
    skill.runner.keys.chat = chat2
    res = skill.run(WorldState(":memory:"), title="Important Policy Speech")
    assert res.ok and res.reason == "completed" and res.data["reward"] == 1096


def test_a_measured_terminal_far_off_is_left_to_the_planner(tmp_path, monkeypatch):
    skill, world = _find_rig(tmp_path, monkeypatch, start=(5277, 6682), thing=(5240, 6712))
    res = skill.run(WorldState(":memory:"), what="mission", near=True, straight_m=10.0)
    assert not res.ok and res.reason == "not_reached"
    est = res.data["estimate"]
    assert math.hypot(est[0] - 5240, est[1] - 6712) <= 5 and math.hypot(world.x - 5277, world.z - 6682) < 25


def _mission_npc(dmod, rows, chat, exact=True):
    """A MissionNpc whose panel reads `rows` one after the other (the last one stays) and whose chat says `chat`."""
    npc = dmod.MissionNpc.__new__(dmod.MissionNpc)
    npc.sleep = lambda s: None
    npc.runner = type("R", (), {"chat_since": lambda self, m: chat})()
    left = list(rows)
    def dist(title, reads=3):
        npc.panel_exact = exact and left[0] != "gone"
        return left.pop(0) if len(left) > 1 else left[0]
    npc.panel_dist = dist
    return npc


def test_an_old_reward_line_does_not_finish_a_mission_whose_waypoint_still_stands():
    """25 Dec, deliver_19: at the pickup, 3 m from the waypoint, "completed, reward 57 cr": the line of the delivery
    before, read a little differently. The mission paid 56 and was never picked up."""
    from jedai.harness.skills import deliver as dmod
    old = ["mission complete! your reward of 57 has been placed in your bank account."]
    for leg in ("pickup", "destination", None):
        out = _mission_npc(dmod, [3], old)._outcome("secret passcodes", 2, 0, leg)
        assert out["result"] is None and out["old_line"] == old[0], (leg, out)
    # somebody else says something: not our NPC either
    assert _mission_npc(dmod, [3], ["what do you want, junk dealer says to sumane larif."])._outcome("secret passcodes", 2, 0, "pickup")["result"] is None
    # the real ones: the waypoint goes (at once, or a moment after the chat), or jumps
    assert _mission_npc(dmod, ["gone"], old)._outcome("secret passcodes", 2, 0, "destination")["result"] == "completed"
    late = _mission_npc(dmod, [3, "gone"], old)._outcome("secret passcodes", 2, 0, "destination")
    assert late["result"] == "completed" and late["reward"] == 57
    assert _mission_npc(dmod, [3, 130], ["take this, avare says to sumane larif."])._outcome("secret passcodes", 3, 0, "pickup")["result"] == "picked_up"
    # an old line in the chat while the pickup works: picked up, not finished
    assert _mission_npc(dmod, [130], old)._outcome("secret passcodes", 3, 0, "pickup")["result"] == "picked_up"
    # a panel that isn't read off the pixels is no proof: as before
    assert _mission_npc(dmod, [3], old, exact=False)._outcome("secret passcodes", 2, 0, "destination")["result"] == "completed"


def test_mission_npc_tries_the_one_on_the_waypoint_before_the_junk_dealer_further_off(tmp_path, monkeypatch):
    from jedai.harness.skills import deliver as dmod
    skill, world = _find_rig(tmp_path, monkeypatch, start=(0, 0), thing=(0, 2))
    skill.__class__ = dmod.MissionNpc
    state = {"d": 2, "chat": []}
    def dist(title, reads=3):
        skill.panel_exact = state["d"] != "gone"
        return state["d"]
    skill.panel_dist = dist
    skill._row = lambda title: None
    skill.runner.chat_mark = staticmethod(lambda: 0)
    skill.runner.chat_since = staticmethod(lambda m: state["chat"])
    bar = {"junk": ("junk dealer", 12), "sori": ("sori plera", 3)}
    talked = []
    def chat(t):
        world.typed.append(t)
        if t == "/ui action defaultAction":
            who = next(x for x in reversed(world.typed) if x.startswith("/tar")).split()[-1]
            talked.append(who)
            if who == state["him"]:
                state["d"] = 240
    world.chat = skill.runner.keys.chat = chat
    skill._name_tags = lambda: [("junk", (1280, 600)), ("sori", (1500, 600))]      # the dealer is straight ahead
    skill._target = lambda label="target": bar[world.typed[-1].split()[-1]] if world.typed[-1].startswith("/tar") else None
    state["him"] = "sori"
    res = skill.run(WorldState(":memory:"), title="Secret Passcodes", leg="pickup")
    assert res.ok and res.reason == "picked_up" and talked == ["sori"], (res, talked)
    # the NPC stands further off than the waypoint says: he still gets his turn, after a look all the way round
    talked.clear(), state.update(d=2, him="junk")
    res = skill.run(WorldState(":memory:"), title="Secret Passcodes", leg="pickup")
    assert res.ok and res.reason == "picked_up" and talked == ["sori", "sori", "junk"], (res, talked)


@pytest.mark.parametrize("bar, met", [
    ([9, 14, 2, 30], ["tab", "tab", "tab"]),         # the third one stands on the waypoint: TAB stops there
    ([None] * 9, ["tab", "tab"]),                      # TAB does nothing here: on to the name tags
    ([9, 14, 9, 14] * 9, ["tab"] * 12),                # he isn't among them: the same
])
def test_tab_finds_the_npc_by_his_distance(tmp_path, monkeypatch, bar, met):
    from jedai.harness.skills import deliver as dmod
    skill, world = _find_rig(tmp_path, monkeypatch, start=(0, 0), thing=(0, 2))
    skill.__class__ = dmod.MissionNpc
    state = {"d": 2, "n": -1}
    monkeypatch.setitem(skill.settings.raw.setdefault("harness", {}), "npc_by_tab", True)      # (off since 26 Dec)
    def dist(title, reads=3):
        skill.panel_exact = True
        return state["d"]
    skill.panel_dist, skill._row = dist, lambda title: None
    skill.runner.chat_mark, skill.runner.chat_since = staticmethod(lambda: 0), staticmethod(lambda m: [])
    pressed = []
    def press(k):
        pressed.append(k.lower())
        state["n"] += 1
    world.press = press
    monkeypatch.setattr(dmod.PixelHud, "target_of", staticmethod(lambda runner, frame: bar[state["n"]]))
    skill._target = lambda label="target": ("hebo", bar[state["n"]]) if state["n"] >= 0 and bar[state["n"]] is not None else None
    skill._name_tags = lambda: []
    def chat(t):
        world.typed.append(t)
        if t == "/ui action defaultAction":
            state["d"] = 240
    world.chat = skill.runner.keys.chat = chat
    skill._look = lambda label: None
    skill._anomaly = lambda reason, **kw: None
    res = skill.run(WorldState(":memory:"), title="Secret Passcodes", leg="pickup")
    assert [p for p in pressed if p == "tab"] == met
    assert (res.ok and res.reason == "picked_up" and res.data["talked_to"] == "hebo") if 2 in bar else res.reason == "npc_not_talked"


def test_a_real_10m_after_7m_is_not_repaired_to_1m():
    from jedai.perception.text import repair_extra_digit as r
    assert r(10, 7, 8.0) == 10                 # 16 Nov: stopped 10 m short of the NPC
    assert r(778, 79, 8.0) == 78 and r(2988, 298, 30.0) == 298


def test_choose_waypoint_prefers_the_row_that_reads_like_the_name():
    """16 Nov: 'Gtan' (295m) and 'Grano Work of Mineralogy' (295m) were one row read twice."""
    from jedai.navigation import runner as rmod
    r = rmod.NavigationRunner.__new__(rmod.NavigationRunner)
    r.cfg = {"fuzzy_threshold": 0.5}
    r.scan_for_waypoints = lambda: [{"name": "Gtan", "distance": 295}, {"name": "Grano Work of Mineralogy", "distance": 295},
                                    {"name": "Manumission Documents", "distance": 71}]
    assert r.choose_waypoint("grand work of mineralogy", 295)["name"] == "grand work of mineralogy"
    assert r.choose_waypoint("", 295)["name"] == "Gtan"                 # no name: distance only, as before


def test_chain_start_clones_first_if_the_clone_window_is_up(tmp_path):
    chain, calls, s = _chain_rig(tmp_path, pos=(0, 0), dead=True)
    chain.runner_chat = lambda t: None
    chain.start()
    assert [c[0] for c in calls] == ["recover_from_death", "clean_waypoints"] and s.get("dead") is False


def test_abort_missions_only_touches_icons_whose_radial_says_abort(tmp_path, monkeypatch):
    """Positions from Marc's recording (16 Nov, 2026-11-16_164723_cancel_mission)."""
    import numpy as np
    from jedai.harness.skills import datapad as dp
    monkeypatch.setattr(dp.AbortMissions, "_dir", staticmethod(lambda: tmp_path / "datapad"))
    pad = [("datapad", (430, 228, 500, 244)), ("waypoints", (660, 256, 730, 268)), ("data", (742, 256, 772, 268))]
    r2 = [("a helper r2", (641, 340, 730, 352)), ("unit", (670, 360, 700, 372))]
    mission = [("manumissio", (720, 340, 800, 352)), ("n docume...", (720, 360, 800, 372))]
    bike = [("speederbike", (820, 360, 900, 372))]
    confirm = [("are you sure you want to remove this mission?", (1136, 702, 1434, 716)), ("cancel", (1180, 726, 1220, 738)),
               ("ok", (1347, 727, 1367, 739))]
    screens = iter([pad, pad + r2 + mission + bike, pad + r2 + mission + bike, pad + r2 + mission + bike, confirm, pad + r2 + bike, []])
    last = {"b": []}
    def fake(ocr, frame, *a):
        last["b"] = next(screens, last["b"])
        return last["b"]
    monkeypatch.setattr(dp, "ocr_boxes", fake)
    def zoom(self, frame, cx, cy, **kw):
        if kw.get("rect") is None:
            return [("3) abort mission", (850, 310, 935, 324))]
        last_x = Runner.keys.clicks[-1][0]                       # the pane shows what was selected last
        if abs(last_x - 760) < 3:
            return [("manumission documents", (440, 262, 640, 276)), ("mission 0bject", (500, 278, 580, 290))]
        return [("speederbike", (440, 262, 640, 276)), ("vehicle control device", (470, 278, 610, 290))]
    monkeypatch.setattr(dp.AbortMissions, "_zoom_ocr", zoom)
    monkeypatch.setattr(dp.AbortMissions, "_close", lambda self, h: None)

    class Keys:
        def __init__(self): self.clicks, self.pressed = [], []
        def combo(self, *k): pass
        def click(self, x, y, b="left"): self.clicks.append((x, y, b))
        def press(self, k): self.pressed.append(k)
    class Runner:
        keys = Keys()
        class hud:
            class waypoint_reader:
                ocr = object()
        class screen:
            @staticmethod
            def grab(): return np.zeros((1440, 2560, 3), np.uint8)
    s = WorldState(":memory:")
    s.set("missions", [{"title": "manumission documents"}])
    assert dp.AbortMissions(Runner, FakeSettings(), sleep=lambda _: None).run(s).reason == "nothing_held"
    assert Runner.keys.clicks == []                                      # no titles, no probe: datapad not opened
    res = dp.AbortMissions(Runner, FakeSettings(), sleep=lambda _: None).run(s, titles=["s0lo kloo-horn recordingi"])   # a misread name: the pane decides
    c = Runner.keys.clicks
    assert res.ok and res.data["aborted"] == ["manumission documents"] and s.get("missions") == []
    assert c[0] == (757, 262, "left")                                    # the Data tab
    assert c[1][2] == "left" and abs(c[1][0] - 760) < 3                  # select the mission icon: pane says Mission Object
    assert c[2][2] == "right" and abs(c[2][0] - 760) < 3                 # only then the radial
    assert [x for x in c if x[2] == "right"] == [c[2]]                   # nothing else is right-clicked
    assert c[3] == (892, 317, "left") and c[4] == (1357, 733, "left")    # Abort Mission, then OK


@pytest.mark.parametrize("follower_rate", [42.0, 100.0])
def test_route_follower_gets_out_of_the_theed_tube_facing_the_wall(follower_rate):
    """16 Nov: facing the tube wall, way out to the left; standing turns are 42 deg/s, the follower
    assumed 100, so every turn fell short and it shuffled left-right for ever. Now it gets out
    with the right rate, and still does if the rate is wrong."""
    from jedai.navigation.route import RouteFollower
    r = _theed()
    sx, sz = r["spawn"]
    walls = ((sx + 1.5, sz - 50, sx + 50, sz + 50), (sx - 3, sz + 1.5, sx + 50, sz + 50))     # east and north of the tube
    w = WalkWorld((sx, sz), 45, walls=walls, turn_rate=42.0)                                  # facing the corner
    t = {"t": 0.0}
    f = RouteFollower(w.read, w, turn_rate_deg_s=follower_rate, sleep=lambda s: t.__setitem__("t", t["t"] + s),
                      clock=lambda: t["t"] + 0.5 * len(w.taps))
    outcome, info = f.follow(r["waypoints"])
    assert outcome == "arrived", (outcome, info.get("pos"), info.get("waypoint"))


@pytest.mark.parametrize("facing", [0, 45, 135, 250])
def test_route_follower_with_a_compass_checks_its_turns(facing):
    """16 Nov: the facing comes from the waypoint arrow (45 deg steps); turns are made, looked at
    and made again, so a wrong turn rate (100 assumed, 42 real) or swapped LEFT/RIGHT can't strand it."""
    from jedai.navigation.route import RouteFollower
    r = _theed()
    sx, sz = r["spawn"]
    walls = ((sx + 1.5, sz - 50, sx + 50, sz + 50), (sx - 3, sz + 1.5, sx + 50, sz + 50))
    w = WalkWorld((sx, sz), facing, walls=walls, turn_rate=42.0, sign=1)             # sign=1: LEFT/RIGHT swapped
    t = {"t": 0.0}
    def compass():                                                                   # bearing faced, to 45 deg
        return (round((90 - math.degrees(w.a)) / 45) * 45) % 360
    f = RouteFollower(w.read, w, turn_rate_deg_s=100.0, facing_fn=compass, sleep=lambda s: t.__setitem__("t", t["t"] + s),
                      clock=lambda: t["t"] + 0.5 * len(w.taps))
    outcome, info = f.follow(r["waypoints"])
    assert outcome == "arrived", (outcome, info.get("pos"), info.get("waypoint"))
    assert not any(k == "BACK" for k, *_ in w.taps)                                  # never had to back off a wall


def test_compass_accepts_only_a_waypoint_3km_away():
    from jedai.navigation.compass import Compass
    class W:
        def __init__(s, n, d, a): s.name, s.distance, s.arrow = n, d, a
    rows, typed = {"r": [W("Dee'ja Peak Shuttleport", 11690, "NE")]}, []
    class R:
        class keys:
            @staticmethod
            def chat(t):
                typed.append(t)
                if len(typed) == 2:                                    # only the second form works
                    rows["r"] = rows["r"] + [W("bot compass", 3000, "W")]
        class hud:
            @staticmethod
            def waypoints(frame, stop): return rows["r"]
        class screen:
            @staticmethod
            def grab(): return None
        should_stop = staticmethod(lambda: False)
    c = Compass(R, "naboo", sleep=lambda s: None)
    assert c.set((-4877, 4028)) and typed[0] == "/waypoint -4877 7028 bot_compass" and len(typed) == 2
    assert c.facing() == 90                                            # north is to the left: facing east


def test_chain_find_prefers_a_place_we_know_over_the_find_waypoint(tmp_path):
    """16 Nov: /find's 'Theed (Terminal)' led to a wall. A terminal we've used ourselves is 150 m off: go there."""
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4892, 4044))
    from jedai.harness.skill import Result as R
    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            if a.get("near"):
                return R("ok", "in_reach")
            return R("ok", "waypoint", {"waypoint": {"name": "Theed (Terminal)", "city": "Theed", "dist": 69},
                                        "nearest_known": {"name": "mission terminal", "x": -4865, "z": 4182, "source": "found", "dist": 141}})
    chain.registry.register(Find())
    chain.runner_chat = lambda t: None
    assert chain.find("mission").ok
    names = [c[0] for c in calls]
    assert names == ["find_nearest", "navigate_to", "find_nearest"] and calls[1][1]["x"] == -4865


def test_chain_keeps_cleaning_waypoints_and_turns_between_tries(tmp_path):
    chain, calls, _ = _chain_rig(tmp_path, pos=(0, 0))
    from jedai.harness.skill import Result as R
    taps, n = [], {"n": 0}
    class Clean(Skill):
        name = "clean_waypoints"
        class runner:
            class keys:
                @staticmethod
                def tap(key, secs): taps.append((key, round(secs, 1)))
        def run(self, state, **a):
            n["n"] += 1
            return R("ok") if n["n"] == 3 else R("failed", "anomaly")
    chain.registry._skills["clean_waypoints"] = Clean()
    res = chain.clean_waypoints("start of the run")
    assert res.ok and n["n"] == 3 and taps == [("RIGHT", 2.1), ("RIGHT", 2.1)]
    # never works: the run stops and a request is left for an operator (Marc, 16 Nov)
    n["n"] = -100
    Clean._dir = staticmethod(lambda: tmp_path / "live" / "datapad")
    chain.runner_chat = lambda t: None
    res = chain.start()
    assert res is not None and res.reason == "waypoints_not_cleaned"
    import json as _j
    req = _j.loads(next((tmp_path / "live" / "escalations").glob("*_waypoints_not_cleaned/request.json")).read_text())
    assert req["status"] == "open" and "Destroy" in req["task"]


def test_chain_find_goes_to_a_known_place_when_the_find_waypoint_cant_be_read(tmp_path):
    """16 Nov: 'Theed (Terminal)' on the panel with no distance read; a terminal we know is 200 m away."""
    chain, calls, _ = _chain_rig(tmp_path, pos=(-4952, 3994))
    from jedai.harness.skill import Result as R
    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            if a.get("near"):
                return R("ok", "in_reach")
            return R("failed", "waypoint_not_read", {"waypoint": {"name": "Theed (Terminal)", "dist": None},
                     "nearest_known": {"name": "mission terminal", "x": -4835, "z": 4156, "source": "found", "dist": 200}})
    chain.registry.register(Find())
    said = []
    chain.runner_chat = lambda t: said.append(t)
    assert chain.find("mission").ok
    assert [c[0] for c in calls] == ["find_nearest", "mount", "navigate_to", "find_nearest"] and said == ["/find clear"]


def test_panel_names_match_badly_read_datapad_labels_but_not_other_waypoints():
    """16 Nov: 'Dee'ja Peak Shuttleport' was on the HUD panel; in the datapad its label read 'deeta' / 'shuttlepott'."""
    from jedai.harness.skills.datapad import reads_like
    assert reads_like("deeta", "Dee'ja Peak Shuttleport")
    for other in ("dathomir", "dantooine", "deen", "shuttlepott", "coronet", "endor"):
        assert not reads_like(other, "Dee'ja Peak Shuttleport"), other


def test_start_deletes_every_active_waypoint_and_checks_the_panel_is_empty(tmp_path):
    """Marc, 16 Nov: always a fresh start. Mid-run the panel holds the mission's waypoint: that stays."""
    chain, calls, _ = _chain_rig(tmp_path, pos=(0, 0))
    from jedai.harness.skill import Result as R
    panel = {"rows": [("Dee'ja Peak Shuttleport", 11713), ("bot_compass", 3000)]}
    class Find(Skill):
        name = "find_nearest"
        def _hud_waypoints(self): return list(panel["rows"])
        def run(self, state, **a): return R("ok")
    class Clean(Skill):
        name = "clean_waypoints"
        class runner:
            class keys:
                @staticmethod
                def tap(key, secs): pass
        def run(self, state, **a):
            calls.append(("clean_waypoints", a))
            if len([c for c in calls if c[0] == "clean_waypoints"]) >= 2:
                panel["rows"] = []                              # only the second go really clears it
            return R("ok")
    chain.registry.register(Find())
    chain.registry._skills["clean_waypoints"] = Clean()
    chain.runner_chat = lambda t: None
    assert chain.start() is None
    cleans = [c for c in calls if c[0] == "clean_waypoints"]
    assert len(cleans) == 2 and cleans[0][1]["extra"] == ["Dee'ja Peak Shuttleport", "bot_compass"]
    panel["rows"] = [("Grand Work of Mineralogy", 6900)]         # mid-run: the mission's waypoint
    calls.clear()
    assert chain.clean_waypoints("delete the route waypoint").ok
    assert calls[0][1]["extra"] == [] and len(calls) == 1


def test_confirm_ok_when_the_question_is_read_in_two_pieces():
    """16 Nov, real read: 'are you sure' | 'want to accept this mission?', OK not read. The click landed on Cancel."""
    from jedai.harness.skills.datapad import confirm_ok_xy
    boxes = [("are you sure", (1135, 701, 1221, 715)), ("want to accept this mission?", (1251, 701, 1437, 715)),
             ("cancel", (1183, 725, 1219, 737)), ("accept mission", (745, 1217, 821, 1229))]
    x, y = confirm_ok_xy(boxes, (1440, 2560, 3), "are you sure", "accept this mission")
    assert abs(x - 1357) <= 4 and abs(y - 731) <= 4                    # the OK button, from Cancel's position
    x, y = confirm_ok_xy(boxes[:2], (1440, 2560, 3), "are you sure")   # Cancel not read either: the whole line's middle
    assert abs(x - 1357) <= 6
    assert confirm_ok_xy([("exit", (1327, 1217, 1353, 1229))], (1440, 2560, 3), "are you sure") is None


def test_find_copes_with_a_panel_row_that_has_no_name(tmp_path, monkeypatch):
    """16 Nov: a row with a distance but no name read crashed /find's panel check."""
    from jedai.harness.skills.datapad import norm
    assert norm(None) == ""
    skill, world = _find_rig(tmp_path, monkeypatch, start=(-5491, -22), thing=(0, 0))
    class WP:
        def __init__(s, n, d): s.name, s.distance = n, d
    skill.runner.hud.waypoints = staticmethod(lambda frame, stop: [WP(None, 300), WP("Theed (Terminal)", 4036)])
    skill.runner.chat_mark = staticmethod(lambda: 0)
    skill.runner.chat_since = staticmethod(lambda m: ["an active waypoint has been set to the nearest 'theed (terminal)'."])
    res = skill.run(WorldState(":memory:"), what="mission")
    assert res.ok and res.data["waypoint"]["dist"] == 4036


@pytest.mark.parametrize("facing,walls", [
    (200, ()), (20, ()),
    (90, ((-5098, 4141, -5092, 4147),)),          # a 6 m block on the line
    (20, ((-5098, 4134, -5092, 4148),)),          # a 14 m wall across the way: has to be walked round
])
def test_close_in_walks_the_last_metres_by_the_arrow_alone(tmp_path, monkeypatch, facing, walls):
    """16 Nov, the pickup at (-5088, 4146): the panel read 11 m as 1 m, and the navigator circled it.
    close_in: face the arrow, short steps, there when the arrow is no longer ahead. Digits not needed."""
    from jedai.harness.skills import deliver as dmod
    target = (-5088, 4146)
    skill, world = _find_rig(tmp_path, monkeypatch, start=(-5104, 4142), thing=target, facing=facing, walls=walls)
    skill.__class__ = dmod.CloseIn
    class Row:
        name = "Blaster Schematics"
        def __init__(s):
            dx, dz = target[0] - world.x, target[1] - world.z
            d = round(math.hypot(dx, dz))
            s.distance = (d % 10 or 1) if 10 <= d <= 19 else d        # the digit model drops a digit
            rel = (math.degrees(math.atan2(dx, dz)) - (90 - math.degrees(world.a))) % 360      # clockwise from ahead
            s.arrow = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((rel + 22.5) // 45) % 8]
    skill.runner.hud.waypoints = staticmethod(lambda frame, stop: [Row()])
    res = skill.run(WorldState(":memory:"), title="blaster schematics", stop_m=5.0)
    assert res.ok, (res.reason, (world.x, world.z), res.data.get("log", [])[-3:])
    # 17 Nov: "near" (two short readings) hands over to the talk step, which /tar's and /follows
    # the NPC the rest of the way, so it only has to be within targeting range. The digit model
    # dropping a digit (13 -> 3) can end it a little early; that's what /follow is for.
    limit = 15.0 if res.reason == "near" else 6.0
    assert math.hypot(world.x - target[0], world.z - target[1]) <= limit, (res.reason, world.x, world.z)
    assert len(world.taps) < 120


def test_chain_hands_back_to_the_navigator_when_close_in_cant_get_round(tmp_path):
    """A wall too long for close_in (it reports 'blocked'): D* has another go, then close_in again."""
    chain, calls, s = _chain_rig(tmp_path, pos=(-5104, 4142))
    from jedai.harness.skill import Result as R
    n = {"close": 0}
    class Npc(Skill):
        name = "mission_npc"
        def panel_dist(self, title, reads=3): return 60
        def run(self, state, **a):
            calls.append(("mission_npc", a)); return R("ok", "picked_up")
    class Close(Skill):
        name = "close_in"
        def run(self, state, **a):
            calls.append(("close_in", a)); n["close"] += 1
            return R("failed", "blocked") if n["close"] == 1 else R("ok", "beside_it")
    chain.registry.register(Npc()); chain.registry.register(Close())
    res = chain._mission_leg("blaster schematics", {}, "pickup", 1500.0)
    assert res.ok and [c[0] for c in calls] == ["follow_waypoint", "close_in", "follow_waypoint", "close_in", "mission_npc"]
    assert calls[0][1]["stop"] == 10.0


def test_chain_goes_round_by_the_navmesh_when_the_npc_is_on_another_level(tmp_path):
    """17 Nov: beside the waypoint on the flat, the NPC 2 m up on a terrace: the talk fails,
    level_route walks round to his level, then the talk again."""
    chain, calls, s = _chain_rig(tmp_path, pos=(-5104, 4142))
    chain.settings.raw = {**chain.settings.raw, "planner": {"navmesh_prior": True}}      # (off by default)
    from jedai.harness.skill import Result as R
    n = {"npc": 0}
    class Follow(Skill):
        name = "follow_waypoint"
        def run(self, state, **a):
            calls.append(("follow_waypoint", a)); return R("ok", "", {"target": (-5620.0, 4710.0)})
    class Npc(Skill):
        name = "mission_npc"
        def panel_dist(self, title, reads=3): return 60
        def run(self, state, **a):
            calls.append(("mission_npc", a)); n["npc"] += 1
            return R("failed", "npc_not_talked") if n["npc"] == 1 else R("ok", "delivered")
    class Close(Skill):
        name = "close_in"
        def run(self, state, **a):
            calls.append(("close_in", a)); return R("ok", "beside_it")
    class Level(Skill):
        name = "level_route"
        def run(self, state, **a):
            calls.append(("level_route", a)); return R("ok", "")
    chain.registry._skills.pop("follow_waypoint", None)
    for k in (Follow(), Npc(), Close(), Level()):
        chain.registry.register(k)
    res = chain._mission_leg("important policy speech", {}, "destination", 1500.0)
    assert res.ok and [c[0] for c in calls] == ["follow_waypoint", "close_in", "mission_npc", "level_route", "mission_npc"]
    assert calls[3][1]["goal"] == (-5620.0, 4710.0)


@pytest.mark.parametrize("navmesh", [True, False])
def test_chain_falls_back_to_dstar_when_something_blocks_the_npc(tmp_path, navmesh):
    """17 Nov (Marc): a wall between us and the NPC on the same level: the navmesh has no other
    level to go to, so D* to his spot, on foot, then talk again."""
    chain, calls, s = _chain_rig(tmp_path, pos=(-5104, 4142))
    chain.settings.raw = {**chain.settings.raw, "planner": {"navmesh_prior": navmesh}}
    from jedai.harness.skill import Result as R
    n = {"npc": 0}
    class Follow(Skill):
        name = "follow_waypoint"
        def run(self, state, **a):
            calls.append(("follow_waypoint", a)); return R("ok", "", {"target": (-5620.0, 4710.0)})
    class Npc(Skill):
        name = "mission_npc"
        def panel_dist(self, title, reads=3): return 60
        def run(self, state, **a):
            calls.append(("mission_npc", a)); n["npc"] += 1
            return R("failed", "npc_not_talked") if n["npc"] == 1 else R("ok", "delivered")
    class Close(Skill):
        name = "close_in"
        def run(self, state, **a):
            calls.append(("close_in", a)); return R("ok", "beside_it")
    class Level(Skill):
        name = "level_route"
        def run(self, state, **a):
            calls.append(("level_route", a)); return R("failed", "same_level")
    class Nav(Skill):
        name = "navigate_to"
        def run(self, state, **a):
            calls.append(("navigate_to", a)); return R("ok", "")
    for k in ("follow_waypoint", "navigate_to"):
        chain.registry._skills.pop(k, None)
    for k in (Follow(), Npc(), Close(), Level(), Nav()):
        chain.registry.register(k)
    res = chain._mission_leg("important policy speech", {}, "destination", 1500.0)
    assert res.ok, res
    assert [c[0] for c in calls if c[0] != "clean_waypoints"] == \
        ["follow_waypoint", "close_in", "mission_npc", *(["level_route"] if navmesh else []), "navigate_to", "mission_npc"]
    assert [c[0] for c in calls].index("clean_waypoints") == 4 + navmesh       # route_npc deleted before the talk
    nav = calls[3 + navmesh][1]
    assert (nav["x"], nav["z"], nav["stop"]) == (-5620.0, 4710.0, 3.0)


def test_start_aborts_a_leftover_mission_before_cleaning_waypoints(tmp_path):
    """16 Nov: 'Blaster Schematics' stayed on the panel: it's a mission's waypoint, cleared on the Data tab."""
    chain, calls, s = _chain_rig(tmp_path, pos=(0, 0))
    from jedai.harness.skill import Result as R
    panel = {"rows": [("Blaster Schematics", 120)]}
    class Find(Skill):
        name = "find_nearest"
        def _hud_waypoints(self): return list(panel["rows"])
        def run(self, state, **a): return R("ok")
    class Abort(Skill):
        name = "abort_missions"
        def run(self, state, **a):
            calls.append(("abort_missions", a)); panel["rows"] = []; return R("ok", "", {"aborted": ["blaster"]})
    chain.registry.register(Find()); chain.registry.register(Abort())
    chain.runner_chat = lambda t: None
    s.set("active_missions", ["blaster schematics"])
    assert chain.start() is None
    assert [c[0] for c in calls] == ["abort_missions", "clean_waypoints"] and s.get("active_missions") == []
    # not on record (state lost), but its name is on the panel: aborted by that name
    calls.clear(); panel["rows"] = [("Blaster Schematics", 120)]
    assert chain.start() is None
    assert [c[0] for c in calls] == ["clean_waypoints", "abort_missions"] and calls[1][1]["titles"] == ["Blaster Schematics"]


def test_details_accept_button_is_found_in_a_taller_window():
    """17 Nov: the details window opened taller than recorded; the fixed offset put the click
    150 px above the real Accept, which was read but ignored. OCR from that run."""
    from jedai.harness.skills.mission import detail_window
    boxes = [("item:", (158, 283, 191, 297)), ("start:", (157, 353, 192, 367)),
             ("destination:", (158, 424, 224, 437)), ("reward:", (157, 564, 204, 576)),
             ("close_", (310, 1062, 336, 1070)), ("accept", (1205, 1061, 1243, 1073)),
             ("accept mission", (745, 1217, 821, 1229))]
    d = detail_window(boxes, 1440)
    assert d["accept"] == (1224, 1067) and d["close"] == (323, 1066)


def test_outcome_sees_a_pickup_without_the_word_to_or_a_first_distance():
    """17 Nov: picked up on the first talk, missed: chat read "says sumane larif" (no "to"),
    no distance before the talk, 92 m after."""
    from jedai.harness.skills import deliver as dl
    npc = dl.MissionNpc.__new__(dl.MissionNpc)
    npc.runner = type("R", (), {"chat_since": lambda self, m: ['"this speech needs to be delivered...", bine enane says sumane larif.']})()
    npc.panel_dist = lambda title, reads=3: 92
    assert npc._outcome("important policy speech", None, 0)["result"] == "picked_up"
    npc.runner = type("R", (), {"chat_since": lambda self, m: ['"why are you still here? go deliver that item"']})()
    npc.panel_dist = lambda title, reads=3: None
    assert npc._outcome("important policy speech", None, 0)["result"] == "picked_up"


def test_travel_drives_to_the_terminal_with_the_navigator(tmp_path):
    """2 Dec 20:28 (Marc): the walk to the Coronet ticket terminal was a blind replay of a
    22 Nov recorded track, straight into the block inside the west door. With travel_drive on,
    _go_to drives there with runner.navigate (D*, the walked/bumped record); the recorded walk
    is only the fallback from where the drive stops short."""
    import types
    from jedai.harness.skills.travel import TravelTo

    class R:
        def __init__(self):
            self.pos, self.calls, self.typed = (-140.0, -4719.0), [], []
            self.keys = types.SimpleNamespace(chat=self.typed.append, release_all=lambda: None)
            self.hud = types.SimpleNamespace(read_coords=lambda f: (self.pos[0], 28.0, self.pos[1]))
            self.screen = types.SimpleNamespace(grab=lambda: None)

        def navigate(self, target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
            self.calls.append((target_xz, stop_dist))
            self.pos = (target_xz[0] - 2.0, target_xz[1])
            return "arrived"

        def should_stop(self):
            return False

    r = R()
    s = types.SimpleNamespace(raw={"harness": {"travel_drive": True, "waypoint_command": "/waypoint {x} {z} {label}"}},
                              nav={})
    t = TravelTo(r, s, sleep=lambda _: None, world_points={}, ports={})
    walked = []
    t._walk = lambda pts, why: walked.append(pts) or ("arrived", {"pos": pts[-1]})
    pos, err = t._go_to(r.pos, (-95, -4710), [(-109, -4690), (-140, -4719), (-120, -4719)], "terminal", 5.0)
    assert err is None and r.calls == [((-95.0, -4710.0), 5.0)] and walked == []
    assert r.typed == ["/waypoint -95 -4710 route_port"]
    # the drive stops short: the recorded walk takes over from the nearest point on it
    r.navigate = lambda **kw: "no_progress"
    r.pos = (-140.0, -4719.0)
    pos, err = t._go_to(r.pos, (-95, -4710), [(-109, -4690), (-140, -4719), (-120, -4719)], "terminal", 5.0)
    assert walked and walked[0][0] == (-140, -4719)


def test_travel_tells_the_driver_that_within_reach_is_there(tmp_path):
    """24 Dec, Yavin 4: 4 min of hopping round the chosen metre, 5.7 m from the terminal."""
    import types
    from jedai.harness.skills.travel import TravelTo
    pos, seen = [(-6920.0, -5728.0)], []

    class R:
        keys = types.SimpleNamespace(chat=lambda s: None, release_all=lambda: None)
        hud = types.SimpleNamespace(read_coords=lambda f: (pos[0][0], 73.0, pos[0][1]))
        screen = types.SimpleNamespace(grab=lambda: None)
        also_arrive = None

        def navigate(self, target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
            seen.append((target_xz, self.also_arrive))
            pos[0] = (-6926.0, -5714.0)
            return "arrived_goal"

        def should_stop(self):
            return False

    r = R()
    s = types.SimpleNamespace(raw={"harness": {"travel_drive": True, "waypoint_command": None}}, nav={})
    t = TravelTo(r, s, sleep=lambda _: None, world_points={}, ports={})
    _p, out = t._drive((-6922.0, -5709.0), 7.0, "terminal", stand=(-6923.5, -5714.5))
    assert out == "arrived" and seen == [((-6923.5, -5714.5), ((-6922.0, -5709.0), 7.0))]
    assert r.also_arrive is None                    # the next drive has its own


def test_travel_one_misread_position_does_not_send_him_off_again(tmp_path):
    """24 Dec 21:57, Coronet: arrived 18 m from the shuttle, read once as 41 m."""
    import types
    from jedai.harness.skills.travel import TravelTo
    reads = [(-92.0, -4727.0), (-91.0, -4728.0), (-69.0, -4728.0), (-69.0, -4728.0)]
    drives = []
    r = types.SimpleNamespace(
        keys=types.SimpleNamespace(chat=lambda s: None, release_all=lambda: None), also_arrive=None,
        hud=types.SimpleNamespace(read_coords=lambda f: (lambda p: (p[0], 28.0, p[1]))(reads.pop(0) if len(reads) > 1 else reads[0])),
        screen=types.SimpleNamespace(grab=lambda: None), should_stop=lambda: False,
        navigate=lambda **kw: drives.append(kw) or "arrived_goal")
    s = types.SimpleNamespace(raw={"harness": {"travel_drive": True, "waypoint_command": None}}, nav={})
    t = TravelTo(r, s, sleep=lambda _: None, world_points={}, ports={})
    _p, out = t._drive((-51.3, -4734.8), 23.0, "shuttle", stand=(-67.5, -4728.5))
    assert out == "arrived" and len(drives) == 1


def test_travel_aims_at_a_walked_spot_by_the_terminal(tmp_path):
    """2 Dec 21:20: aimed at the kiosk's own cell (ringed by bumps), D* took an unwalked way
    round through a wall; aimed at the nearest spot within reach that the bot has stood on, it
    walks the proven approach."""
    import types
    from jedai.harness.skills.travel import TravelTo
    from jedai.navigation.dstar_lite import DStarLite
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=1)
    pl = DStarLite(db, "corellia", resolution=1)
    pl.evidence = MoveEvidence(db, "corellia", 1)
    pl.evidence.add_pass((-100, -4713), (-99, -4713))        # stood at (-98.5, -4712.5)
    pl.evidence.add_pass((-120, -4700), (-119, -4700))       # far away: not a candidate

    class R:
        def __init__(self):
            self.pos, self.calls, self.typed = (-122.0, -4715.0), [], []
            self.planner, self.db, self.planet = pl, db, "corellia"
            self.keys = types.SimpleNamespace(chat=self.typed.append, release_all=lambda: None)
            self.hud = types.SimpleNamespace(read_coords=lambda f: (self.pos[0], 28.0, self.pos[1]))
            self.screen = types.SimpleNamespace(grab=lambda: None)

        def navigate(self, target_name=None, expect_dist=None, target_xz=None, stop_dist=None):
            self.calls.append((target_xz, stop_dist))
            self.pos = target_xz
            return "arrived"

        def should_stop(self):
            return False

    r = R()
    s = types.SimpleNamespace(raw={"harness": {"travel_drive": True, "waypoint_command": "/waypoint {x} {z} {label}"}},
                              nav={})
    t = TravelTo(r, s, sleep=lambda _: None, world_points={}, ports={})
    assert t._standing_spot((-95, -4710), 5.0) == (-98.5, -4712.5)
    pos, err = t._go_to(r.pos, (-95, -4710), None, "terminal", 5.0)
    assert err is None and r.calls == [((-98.5, -4712.5), 1.5)]
    assert t._standing_spot((-95, -4710), 3.0) is None       # nothing walked within 3 m: aim at the spot


def test_badge_on_foot_stops_once_he_is_well_inside_the_circle():
    """24 Dec 23:11, Vreni Island: 28 m from the middle of a 30 m circle, with a theatre standing in the middle."""
    r, s = FakeRunner(pos=(300.0, 375.0)), WorldState(":memory:")
    r.mounted, r.chats = False, [OLD, NEW]
    s.set_position("naboo", 0.0, 0.0)
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=300.0, z=400.0, label="b", radius=30)
    assert res.reason == "badge_confirmed" and r.stop == pytest.approx(25.5)


def test_badge_counts_though_he_never_got_to_the_middle():
    r, s = FakeRunner(outcome="no_progress", pos=(300.0, 371.0)), WorldState(":memory:")
    r.mounted, r.chats = False, [OLD, NEW]
    s.set_position("naboo", 0.0, 0.0)
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=300.0, z=400.0, label="b", radius=30)
    assert res.reason == "badge_confirmed"
    r.chats = [OLD, OLD]
    res = NavigateTo(r, FakeSettings(), sleep=lambda _: None).run(s, x=300.0, z=400.0, label="b", radius=30)
    assert not res.ok


def test_travel_the_shuttle_takes_him_in_the_middle_of_a_walk():
    """24 Dec 23:46: three minutes in Keren (Naboo) on the way to a spot in Coronet (Corellia)."""
    import types
    from jedai.harness.skills.travel import TravelTo
    reads, drives = [(-70.0, -4729.0)], []

    def navigate(**kw):
        drives.append(kw)
        reads[0] = (1371.0, 2752.0)
        return "elsewhere"
    r = types.SimpleNamespace(
        keys=types.SimpleNamespace(chat=lambda s: None, release_all=lambda: None), also_arrive=None,
        hud=types.SimpleNamespace(read_coords=lambda f: (reads[0][0], 28.0, reads[0][1])),
        screen=types.SimpleNamespace(grab=lambda: None), should_stop=lambda: False, navigate=navigate)
    s = types.SimpleNamespace(raw={"harness": {"travel_drive": True, "waypoint_command": None}}, nav={})
    t = TravelTo(r, s, sleep=lambda _: None, world_points={}, ports={})
    pos, out = t._drive((-40.0, -4726.0), 12.0, "board", stand=(-40.5, -4726.5))
    assert out == "landed" and pos == (1371.0, 2752.0) and len(drives) == 1


def test_travel_waits_when_he_is_surely_in_reach_of_the_shuttle():
    import types
    from jedai.harness.skills.travel import TravelTo
    r = types.SimpleNamespace(hud=None, screen=None, should_stop=lambda: False)
    t = TravelTo(r, types.SimpleNamespace(raw={"harness": {}}, nav={}), sleep=lambda _: None, world_points={}, ports={})
    for patience, tries_before_walking in ((2, 2), (6, 6)):
        n, walked = [0], []

        def once(dest, cur, label):
            n[0] += 1
            return (cur, "nothing") if not walked else ((1371.0, 2752.0), None)
        t._board_once, t._raw_pos = once, lambda: (0.0, 0.0)
        assert t._board((0.0, 0.0), {}, 1e9, on_too_far=lambda: walked.append(n[0]), patience=patience)[1] is None
        assert walked == [tries_before_walking]


def test_a_terminal_behind_a_wall_is_reached_by_the_map(tmp_path, monkeypatch):
    """25 Dec, deliver_14, Kaadara: the mission terminal 21 m off behind a brick wall, measured to half a metre, and he
    pushed straight at the wall for 11 minutes."""
    skill, world = _find_rig(tmp_path, monkeypatch, start=(5256, 6699), thing=(5240, 6712))
    tried = []
    skill._walk = lambda pts, why: tried.append(pts) or ("stuck", {"pos": (world.x, world.z)})
    skill._look = lambda *a, **k: None
    skill._anomaly = lambda *a, **k: None
    skill.anomalies = []
    res = skill.run(WorldState(":memory:"), what="mission")
    assert not res.ok and res.reason == "not_reached" and len(tried) == 1
    x, z, fit = res.data["estimate"]
    assert math.hypot(x - 5240, z - 6712) < 4 and fit < 1.5

    chain, calls, s = _chain_rig(tmp_path, pos=(5256, 6699))
    from jedai.harness.skill import Result as R
    answers = [R("ok", "waypoint", {"waypoint": {"name": "Kaadara (Terminal)", "dist": 63}}), res, R("ok", "in_reach")]

    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            return answers.pop(0)
    chain.registry.register(Find())
    assert chain.find("mission").ok
    names = [c[0] for c in calls if c[0] in ("find_nearest", "follow_waypoint", "navigate_to")]
    assert names == ["find_nearest", "follow_waypoint", "find_nearest", "navigate_to", "find_nearest"]


def test_a_terminal_behind_a_wall_right_from_the_start(tmp_path):
    """25 Dec, deliver_16: he began 21 m from it, so there was no walk to /find's waypoint and the first look was the last."""
    chain, calls, s = _chain_rig(tmp_path, pos=(5029, 6686))
    from jedai.harness.skill import Result as R
    answers = [R("failed", "not_reached", {"estimate": (5014.1, 6670.8, 0.3)}), R("ok", "in_reach")]

    class Find(Skill):
        name = "find_nearest"
        def run(self, state, **a):
            calls.append(("find_nearest", a))
            return answers.pop(0)
    chain.registry.register(Find())
    assert chain.find("mission").ok
    names = [c[0] for c in calls if c[0] in ("find_nearest", "navigate_to")]
    assert names == ["find_nearest", "navigate_to", "find_nearest"]
