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


def test_start_destroys_the_disabled_vehicle_once(tmp_path):
    """22 Nov (note s9): the first run that sees vehicle_disabled destroys the
    control device; the state remembers (once); a failure doesn't block the run
    and the next run retries."""
    chain, calls, state = make_chain(tmp_path)

    class DV:
        name = "destroy_vehicle"

        def __init__(self, into, ok=True):
            self.into, self.ok = into, ok

        def preconditions(self, state, **a):
            return None

        def run(self, state, **a):
            self.into.append(("destroy_vehicle", a))
            return Result("ok", "", {"destroyed": "swoop"}) if self.ok else Result("failed", "still_listed")

    chain.registry.register(DV(calls))

    assert chain.start() is None
    assert "destroy_vehicle" not in [c[0] for c in calls]      # no flag: nothing to do

    state.set("vehicle_disabled", {"since": 1.0})
    assert chain.start() is None
    assert [c[0] for c in calls].count("destroy_vehicle") == 1
    assert state.get("vehicle_destroyed") is not None          # remembered: once

    chain.start()
    assert [c[0] for c in calls].count("destroy_vehicle") == 1

    # a failure doesn't block the run; the next run retries
    chain2, calls2, state2 = make_chain(tmp_path)
    state2.set("vehicle_disabled", {"since": 1.0})
    chain2.registry.register(DV(calls2, ok=False))
    assert chain2.start() is None                              # the run goes on (on foot)
    assert [c[0] for c in calls2].count("destroy_vehicle") == 1
    assert state2.get("vehicle_destroyed") is None             # not remembered: retry next run
