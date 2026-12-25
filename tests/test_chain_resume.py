"""Mission resume (20 Nov, Marc: "continue from mid-way"): a failed delivery run leaves its
mission held; the next run re-reads the datapad, keeps the mission, and re-enters it at the leg
the run died at (pickup or destination) instead of dropping it and starting over."""
import types

from jedai.harness.chain import Chain
from jedai.harness.log import SkillLog
from jedai.harness.skill import Result, SkillRegistry
from jedai.harness.state import WorldState


class FakeSettings:
    planet = "naboo"
    raw = {"harness": {}}
    nav = {}


def make_chain(tmp_path, held=(), npc_queue=(), panel=(), active=()):
    """A Chain whose skills are fakes. `held`: what held_missions' datapad read returns.
    `npc_queue`: the successive results of the mission_npc steps (pickup first).
    `panel`: the HUD waypoint rows find_nearest._hud_waypoints() reports. `active`: missions the
    bot thinks it holds."""
    calls, chats, npc_left, panel_rows = [], [], list(npc_queue), list(panel)
    state = WorldState(":memory:")
    state.set("active_missions", list(active))

    class S:
        def __init__(self, name, fn=None):
            self.name = name
            self.fn = fn

        def run(self, state, **a):
            calls.append((self.name, a))
            return self.fn(state, **a) if self.fn else Result("ok")

        def is_dead(self):
            return False

        def preconditions(self, state, **a):
            return None

    reg = SkillRegistry()
    reg.register(S("recover_from_death"))
    rn = S("find_nearest")
    rn._hud_waypoints = lambda: list(panel_rows)
    rn.runner = types.SimpleNamespace(keys=types.SimpleNamespace(chat=chats.append))
    reg.register(rn)
    reg.register(S("take_mission", lambda s, **a: Result("ok", "",
                 {"mission": {"title": "Inheritance Notification", "destination_m": 40, "destination_dir": "e"}})))

    def abort_fn(s, **a):
        done = list(a.get("titles", ()))
        # aborting a mission takes its waypoint row off the panel too (that's why the row goes away)
        panel_rows[:] = [(n, d) for n, d in panel_rows
                         if not any(n[:10].lower() == t[:10].lower() for t in done if t)]
        return Result("ok", "", {"aborted": done})

    reg.register(S("abort_missions", abort_fn))
    reg.register(S("held_missions", lambda s, **a: Result("ok", "", {"missions": list(held)})))
    reg.register(S("clean_waypoints"))
    reg.register(S("follow_waypoint"))
    reg.register(S("close_in"))

    class NpcS(S):
        def panel_dist(self, title, reads=3):
            return 3

        def run(self, state, **a):
            calls.append(("mission_npc", a))
            return npc_left.pop(0)

    reg.register(NpcS("mission_npc"))
    chain = Chain(reg, state, SkillLog(tmp_path / "logs"), FakeSettings(), lambda: (-4939, 4129),
                  say=lambda m: None)
    return chain, calls, state


def test_resume_of_reads_datapad_and_matches_garbled_title(tmp_path):
    chain, calls, state = make_chain(tmp_path, held=("private business communiquez",),
                                     active=("private business communiques",))
    state.set("mission_resume", {"title": "private business communiques", "leg": "pickup"})
    r = chain.resume_of()
    assert r == {"title": "private business communiquez", "leg": "pickup"}
    assert state.get("mission_resume")["title"] == "private business communiquez"  # now the held name
    assert "held_missions" in [c[0] for c in calls]


def test_resume_of_stale_mission_cleared(tmp_path):
    chain, calls, state = make_chain(tmp_path, held=())
    state.set("mission_resume", {"title": "gone mission", "leg": "destination"})
    assert chain.resume_of() is None
    assert state.get("mission_resume") is None
    assert "held_missions" in [c[0] for c in calls]


def test_resume_of_without_saved_resume(tmp_path):
    chain, calls, _ = make_chain(tmp_path, held=("something",))
    assert chain.resume_of() is None
    assert "held_missions" not in [c[0] for c in calls]


def test_start_keeps_the_mission_a_resume_run_continues(tmp_path):
    title = "Inheritance Notification"
    chain, calls, state = make_chain(tmp_path, panel=[(title, 3)], active=[title])
    state.set("mission_resume", {"title": title, "leg": "pickup"})
    assert chain.start(keep_missions=[title]) is None
    assert "abort_missions" not in [c[0] for c in calls]        # kept: not dropped
    # and the same panel row without keep is treated as stale: a mission named like it is aborted
    chain2, calls2, _ = make_chain(tmp_path, panel=[(title, 3)], active=[title])
    assert chain2.start() is None
    assert "abort_missions" in [c[0] for c in calls2]


def test_deliver_resume_skips_take_and_enters_the_leg(tmp_path):
    title, held_name = "Inheritance Notification", "inherence notification"
    chain, calls, state = make_chain(tmp_path, held=(held_name,), active=[title],
                                     npc_queue=[Result("ok", ""), Result("ok", "completed", {"reward": 120})])
    state.set("mission_resume", {"title": title, "leg": "pickup"})
    resume = chain.resume_of()
    chain.start(keep_missions=[resume["title"]])
    res = chain.deliver(resume=resume)
    assert res.ok and res.reason == "completed"
    names = [c[0] for c in calls]
    assert "take_mission" not in names and "abort_missions" not in names   # neither found nor dropped
    npc_titles = [c[1]["title"] for c in calls if c[0] == "mission_npc"]
    assert npc_titles == [held_name, held_name]                            # the title as the datapad reads it
    assert state.get("missions_done") == 1
    assert state.get("active_missions") == [] and state.get("mission_resume") is None


def test_fresh_flow_sets_resume_and_failed_destination_parks_it(tmp_path):
    chain, calls, state = make_chain(tmp_path,
                                     npc_queue=[Result("ok", ""), Result("failed", "too_far")])
    res = chain.deliver()
    assert not res.ok
    # pickup done, destination not: the next run must resume at the destination leg
    assert state.get("mission_resume") == {"title": "Inheritance Notification", "leg": "destination"}
    assert "take_mission" in [c[0] for c in calls]


def test_fresh_flow_complete_clears_resume(tmp_path):
    chain, calls, state = make_chain(tmp_path,
                                     npc_queue=[Result("ok", ""), Result("ok", "completed", {"reward": 120})])
    res = chain.deliver()
    assert res.ok and res.reason == "completed"
    assert state.get("mission_resume") is None and state.get("missions_done") == 1
    assert state.get("active_missions") == []


def test_failed_pickup_keeps_the_pickup_leg(tmp_path):
    chain, calls, state = make_chain(tmp_path, npc_queue=[Result("failed", "npc_not_talked")])
    res = chain.deliver()
    assert not res.ok and res.reason == "npc_not_talked"
    assert state.get("mission_resume") == {"title": "Inheritance Notification", "leg": "pickup"}


def test_resume_keep_applies_to_every_goal_not_just_deliver(tmp_path):
    """20 Nov: a goto run dropped the held 'Jawzas were spacefarers!' because go.py
    only consulted resume_of() for deliver. Every goal keeps the resume mission;
    only an explicit abort (or a dry run) drops it."""
    held = "Jawzas Were Spacefarers!"
    chain, calls, state = make_chain(tmp_path, held=(held,), active=[held])
    state.set("mission_resume", {"title": "jawzas were spacefarers!", "leg": "destination"})
    for goal in ("deliver", "goto", "travel", "mission", "find", "boot"):
        assert chain.resume_keep(goal, False) == {"title": held, "leg": "destination"}
    assert chain.resume_keep("abort", False) is None
    assert chain.resume_keep("recover", False) is None
    assert chain.resume_keep("goto", True) is None        # dry run: nothing is touched
    # and the goto wiring itself: start(keep_missions=[resume_keep(...)]) leaves it alone
    chain2, calls2, _ = make_chain(tmp_path, held=(held,), active=[held], panel=[(held, 467)])
    state2 = chain2.state
    state2.set("mission_resume", {"title": "jawzas were spacefarers!", "leg": "destination"})
    resume = chain2.resume_keep("goto", False)
    assert chain2.start(keep_missions=[resume["title"]]) is None
    assert "abort_missions" not in [c[0] for c in calls2]


def test_start_never_destroys_the_vehicle(tmp_path):
    """22 Nov (note s17.1, Marc): the destroy step is out of the chain - an irreversible
    action is never a "self-heal" retry (22 Nov 21:37 it ran a second time and destroyed
    the x31 landspeeder, a spare). start() must not call it, whatever the state says,
    and must not set vehicle_destroyed itself."""
    chain, calls, state = make_chain(tmp_path)

    class DV:
        name = "destroy_vehicle"

        def __init__(self, into):
            self.into = into

        def preconditions(self, state, **a):
            return None

        def run(self, state, **a):
            self.into.append(("destroy_vehicle", a))
            return Result("ok", "", {"destroyed": "swoop"})

    chain.registry.register(DV(calls))

    assert chain.start() is None
    assert "destroy_vehicle" not in [c[0] for c in calls]      # no flag: nothing to do

    state.set("vehicle_disabled", {"since": 1.0})
    assert chain.start() is None                               # the flag is no longer a trigger
    assert "destroy_vehicle" not in [c[0] for c in calls]
    assert state.get("vehicle_destroyed") is None

    chain.start()                                              # ...on every subsequent run
    assert "destroy_vehicle" not in [c[0] for c in calls]


# -- several in a row (CAPABILITIES P8, 24 Dec) ----------------------------------------------

def _paid(n):
    return Result("ok", "completed", {"reward": n})


def _loop_rig(tmp_path, queue, **kw):
    import types
    chain, calls, state = make_chain(tmp_path, npc_queue=queue, **kw)
    chain.settings.path = types.MethodType(lambda self, name: tmp_path, chain.settings) \
        if not isinstance(getattr(type(chain.settings), "path", None), property) else chain.settings.path
    t = [0.0]

    def clock():
        t[0] += 60.0
        return t[0]
    chain.clock = clock
    return chain, calls, state


def test_three_deliveries_in_a_row_and_what_they_pay(tmp_path):
    import json
    chain, calls, state = _loop_rig(tmp_path, [Result("ok", ""), _paid(120), Result("ok", ""), _paid(300),
                                               Result("ok", ""), _paid(80)])
    res = chain.deliver_many(3)
    assert res.ok and res.data["done"] == 3 and res.data["credits"] == 500 and res.data["credits_per_hour"] > 0
    assert [c[0] for c in calls].count("take_mission") == 3
    rows = [json.loads(ln) for ln in (tmp_path / "live" / "missions" / "deliveries.jsonl").read_text().splitlines()]
    assert [r["paid"] for r in rows] == [120, 300, 80] and all(r["ok"] for r in rows)
    assert state.get("missions_done") == 3 and state.get("mission_resume") is None


def test_one_that_fails_is_picked_up_once_then_dropped(tmp_path):
    held = "Inheritance Notification"
    bad = Result("failed", "npc_not_talked")
    chain, calls, state = _loop_rig(tmp_path, [bad, bad, Result("ok", ""), _paid(90)], held=(held,))
    res = chain.deliver_many(1)
    assert res.ok and res.data == {**res.data, "done": 1, "tries": 3, "credits": 90}
    names = [c[0] for c in calls]
    assert names.count("take_mission") == 2                      # the second try went on with the first mission
    assert "abort_missions" in names                             # and then it was dropped


def test_the_loop_stops_after_three_failures_and_when_time_is_up(tmp_path):
    bad = Result("failed", "npc_not_talked")
    chain, calls, _ = _loop_rig(tmp_path, [bad] * 9)
    res = chain.deliver_many(10)
    assert not res.ok and res.reason == "npc_not_talked" and res.data["tries"] == 3
    chain, calls, _ = _loop_rig(tmp_path, [Result("ok", ""), _paid(50)] * 9)
    res = chain.deliver_many(10, max_min=4)
    assert res.ok and 1 <= res.data["done"] < 10


def test_a_mission_never_takes_him_far_out_on_foot(tmp_path):
    """24 Dec (Marc): "so as not to get the bot killed". 900 m: by shuttle, not across country."""
    chain, calls, _ = make_chain(tmp_path, npc_queue=[Result("ok", "")])
    chain.settings.raw = {"harness": {"mission_walk_limit_m": 700}}
    chain.registry.get("mission_npc").panel_dist = lambda title, reads=3: 900
    chain.port_for_mission = lambda *a: None
    res = chain.deliver()
    assert res.reason == "no_port_for_mission" and "follow_waypoint" not in [c[0] for c in calls]


def test_a_row_of_his_own_that_will_not_go_does_not_end_the_run(tmp_path):
    """24 Dec: with the monitor's close button no longer "deleting" rows, a waypoint whose datapad label can't
    be read stays. One or two of his own: carry on. Somebody else's, or a list filling up: stop, as before."""
    def rig(rows):
        chain, calls, _ = make_chain(tmp_path, panel=rows)
        chain.registry.get("abort_missions").fn = lambda s, **a: Result("ok", "", {"aborted": []})   # no mission's
        return chain
    chain = rig([('route "reni_island shuttle', 12)])
    assert chain.start() is None
    chain = rig([("Some player's house", 12)])
    assert chain.start() is not None
    chain = rig([("route_a", 12), ("route_b", 40), ("badge_c", 90)])
    assert chain.start() is not None


def test_a_digit_too_many_on_the_panel_is_not_a_flight(tmp_path):
    """25 Dec 01:01, Theed: pickup 189 m to the east, read off the panel as 1898, and he set off to fly there."""
    chain, _calls, _state = make_chain(tmp_path)                            # he stands at (-4939, 4129)
    m = {"title": "Into the hot zone", "start_m": 189, "destination_m": 106,
         "taken_at": {"planet": "naboo", "x": -4939, "z": 4129}}
    fits = chain._fits_the_mission
    assert fits(1898, m, "pickup") == 189
    assert fits(191, m, "pickup") == 191
    assert fits(1068, {**m, "taken_at": {"x": -4800, "z": 4129}}, "destination") in (106, 168)
    assert fits(3333, m, "pickup") == 3333                                  # no digit to drop: left as it is
    assert fits(1898, {"title": "x"}, "pickup") == 1898                     # nothing to compare it with
    assert fits(6937, {**m, "destination_m": 6900}, "destination") == 6937  # another city, really


def test_a_mission_taken_up_again_knows_what_the_terminal_said(tmp_path):
    title = "Inheritance Notification"
    chain, _calls, state = make_chain(tmp_path, held=(title,), active=[title],
                                      npc_queue=[Result("ok", ""), Result("ok", "completed", {"reward": 120})])
    state.set("missions", [{"title": "Something else", "start_m": 5}, {"title": title, "start_m": 77}])
    seen = []
    chain._fits_the_mission = lambda d, mission, leg: seen.append(mission.get("start_m")) or d
    assert chain.deliver(resume={"title": "inheritance notificatlon", "leg": "pickup"}).ok
    assert seen == [77, 77]


def test_the_stop_file_ends_this_run_and_no_later_one(tmp_path, monkeypatch):
    """25 Dec: he was flying to the wrong side of the city, and there was no way to stop him from outside."""
    import os
    import time
    from jedai.control import keys
    f = tmp_path / "stop_run"
    monkeypatch.setattr(keys, "STOP_FILE", f)
    chain, calls, _ = make_chain(tmp_path)
    assert not keys.stop_file()
    f.write_text("")
    os.utime(f, (time.time() - 3600,) * 2)                  # left over from an earlier run
    monkeypatch.setattr(keys, "_started", time.time() - 60)
    assert not keys.stop_file()
    os.utime(f, (time.time(),) * 2)
    assert keys.stop_file() and keys.kill_pressed("f12")
    calls.clear()
    chain.settings.path = lambda name: tmp_path
    res = chain.deliver_many(3)
    assert not res.ok and res.data["tries"] == 1 and calls == []
    assert chain.clean_waypoints("x").reason == "stopped_by_file" and calls == []


def test_a_mission_walk_is_told_what_is_known_of_the_place(tmp_path):
    chain, calls, state = make_chain(tmp_path)
    m = {"title": "Into the hot zone", "start_m": 189, "start_dir": "e", "destination_m": 106, "destination_dir": "sw",
         "taken_at": {"planet": "naboo", "x": -4838, "z": 4158}}
    chain.settings.planet = "naboo"
    assert chain._sights("into te hot zone", m, "pickup") == [(-4838, 4158, 189, "e")]
    assert chain._sights("into te hot zone", m, "destination") == [(-4838, 4158, 106, "sw")]
    state.set("mission_sights", {"title": "into the hot zone", "leg": "pickup", "at": [(-4799.0, 4240.0, 200.0)]})
    assert chain._sights("into te hot zone", m, "pickup")[1] == (-4799.0, 4240.0, 200.0, None)
    assert len(chain._sights("into te hot zone", m, "destination")) == 1       # the other leg is another place
    assert chain._sights("x", {}, "pickup") == []


def test_what_the_first_delivery_paid(tmp_path):
    """25 Dec 02:12, Theed: paid 84, and the log said "reward None": the chat line reads badly."""
    from jedai.harness.skills.deliver import MissionNpc
    lines = ["longer awayfrom keydoard", "start following vese i-ze,", "comp yout eda 0f 84 has weem placer vour bank account",
             "amotner copy otthe antidote compounds vese t-ze says jumane larif; fortunately"]
    npc = MissionNpc.__new__(MissionNpc)
    npc.runner = types.SimpleNamespace(chat_since=lambda mark: lines)
    npc.panel_dist = lambda title, reads=3: "gone"
    out = npc._outcome("into the hot zone", 4, 0)
    assert out["result"] == "completed" and out["reward"] == 84
    lines[2] = "nothing to read here"                                   # then what the terminal promised
    assert npc._outcome("into the hot zone", 4, 0)["result"] == "completed"
    chain, _calls, state = make_chain(tmp_path, npc_queue=[Result("ok", ""), Result("ok", "completed", {"reward": None})])
    state.set("missions", [{"title": "Inheritance Notification", "payment": 177}])
    res = chain.deliver(resume={"title": "Inheritance Notification", "leg": "pickup"})
    assert res.data["reward"] == 177 and res.data["reward_from"] == "terminal"
