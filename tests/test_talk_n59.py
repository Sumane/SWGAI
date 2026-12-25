"""25 Dec, deliver_21: "/follow" ran him away from the pickup NPC, his own 35 m were taken for the waypoint jumping, the real
pickup then counted as a failed delivery, and the Command Browser stood open over the people."""
import types

from jedai.harness.skill import Result
from jedai.harness.skills import deliver as dmod
from jedai.harness.state import WorldState

from test_chain_resume import make_chain
from test_harness import _find_rig, _mission_npc


def _outcome(rows, walked, chat=(), d0=4, leg="pickup"):
    npc = _mission_npc(dmod, rows, list(chat))
    npc.panel_exact = True
    npc.runner.read_position = lambda: (float(walked), 0.0)
    return npc._outcome("colo claw", d0, 0, leg, (0.0, 0.0))["result"]


def test_his_own_walking_is_not_the_waypoint_jumping():
    assert _outcome([32], 35) is None                                      # as it happened
    assert _outcome([32], 35, ["something else, somebody says to sumane larif."]) is None
    assert _outcome([70], 72, d0=4) is None
    assert _outcome([32], 1) == "picked_up"                                # he stood still: it did jump
    assert _outcome([235], 5) == "picked_up"                               # the real one
    assert _outcome([235], 35) == "picked_up"
    assert _outcome(["gone"], 35, ["mission complete! your reward of 73 has been placed in your bank account."],
                    leg="destination") == "completed"


def _talker(tmp_path, monkeypatch, dists, works_at):
    """An NPC whose distance reads `dists` one after the other; the talk works when he is within `works_at`."""
    skill, world = _find_rig(tmp_path, monkeypatch, start=(0, 0), thing=(0, 2))
    skill.__class__ = dmod.MissionNpc
    st = {"d": 4, "at": dists[0], "left": list(dists)}
    def panel(title, reads=3):
        skill.panel_exact = True
        return st["d"]
    skill.panel_dist, skill._row = panel, lambda title: None
    skill.runner.chat_mark, skill.runner.chat_since = staticmethod(lambda: 0), staticmethod(lambda m: [])
    skill._by_tab = lambda d0, data: None
    skill._read_tags = lambda: [("tinodwe", (1300, 600))]
    def target(label="target"):
        st["at"] = st["left"].pop(0) if len(st["left"]) > 1 else st["left"][0]
        return "tinodwe hablao", st["at"]
    skill._target = target
    def chat(t):
        world.typed.append(t)
        if t == "/ui action defaultAction" and st["at"] <= works_at:
            st["d"] = 235
    world.chat = skill.runner.keys.chat = chat
    return skill, world


def test_near_enough_he_talks_without_following(tmp_path, monkeypatch):
    skill, world = _talker(tmp_path, monkeypatch, [5], 5)
    res = skill.run(WorldState(":memory:"), title="Colo Claw", leg="pickup")
    assert res.ok and res.reason == "picked_up" and "/follow" not in world.typed


def test_following_that_leads_away_is_stopped(tmp_path, monkeypatch):
    skill, world = _talker(tmp_path, monkeypatch, [5, 6, 8, 35], 4)
    res = skill.run(WorldState(":memory:"), title="Colo Claw", leg="pickup")
    assert not res.ok and res.reason == "npc_not_talked" and res.data["led_away"] and res.data["followed_to"] == 8
    assert world.typed[-1] == "/stopFollow" and world.typed.count("/ui action defaultAction") == 1


def test_following_that_works_still_does(tmp_path, monkeypatch):
    skill, world = _talker(tmp_path, monkeypatch, [9, 5, 2], 4)
    skill._pick = lambda label, want, reach: skill._target(label)
    res = skill.run(WorldState(":memory:"), title="Colo Claw", leg="pickup")
    assert res.ok and res.reason == "picked_up" and "/follow" in world.typed


def test_an_open_command_browser_is_closed_and_is_nobody():
    npc = dmod.MissionNpc.__new__(dmod.MissionNpc)
    npc.sleep = lambda s: None
    bar = [(w, (1000 + 60 * i, 919)) for i, w in enumerate(["othcr", "macro", "moodi", "sociai", "command"])]
    her = ("tinodwe", (2036, 764))
    st, pressed = {"open": True, "shuts": True}, []
    def press(k):
        pressed.append(k)
        st["open"] = not st["shuts"]
    npc.runner = types.SimpleNamespace(keys=types.SimpleNamespace(press=press))
    npc._read_tags = lambda: ([her] + bar) if st["open"] else [her]
    assert npc._name_tags() == [her] and pressed == ["ESC"]
    assert npc._name_tags() == [her] and pressed == ["ESC"]                # shut: ESC would open the game's menu
    st.update(open=True, shuts=False)
    assert npc._name_tags() == [her]


def test_a_pickup_found_at_the_destination_is_no_failed_delivery(tmp_path):
    held = ("Inheritance Notification",)
    chain, calls, state = make_chain(tmp_path, held=held, npc_queue=[
        Result("ok", "picked_up"), Result("ok", "picked_up"), Result("ok", "completed", {"reward": 73})])
    res = chain.deliver(resume={"title": held[0], "leg": "pickup"})
    assert res.ok and res.reason == "completed" and res.data["reward"] == 73
    chain, calls, state = make_chain(tmp_path, held=held, npc_queue=[Result("ok", "picked_up")] * 5)
    res = chain.deliver(resume={"title": held[0], "leg": "pickup"})
    assert not res.ok and res.reason == "not_completed"                    # not for ever


def test_somebody_behind_a_planter_is_walked_round_to_at_once(tmp_path, monkeypatch):
    """deliver_21, delivery 3: 3 m off, eight talks for nothing under four spellings of one name."""
    names = ["igouby smisu", "igouby smnisul", "igouby snisu", "igpuby smisu"]
    for first, talks in ((True, 2), (False, 2)):
        skill, world = _talker(tmp_path, monkeypatch, [3], 0)
        n = {"i": 0}
        def target(label="target"):
            n["i"] += 1
            return names[n["i"] % 4], 3
        skill._target = target
        looks = []
        skill._read_tags = lambda: looks.append(1) or [("igouby", (1300, 600))]
        skill._look, skill._anomaly = lambda label: None, lambda reason, **kw: None
        res = skill.run(WorldState(":memory:"), title="Nevz Engine Schematics", leg="pickup", first=first)
        assert not res.ok and res.reason == "npc_not_talked"
        assert world.typed.count("/ui action defaultAction") == talks, world.typed
        assert bool(res.data.get("behind_something")) == first and (len(looks) == 1) == first


def test_the_pay_is_what_the_terminal_listed(tmp_path):
    """deliver_21, delivery 4: listed 55, "your reward of 55", read as 50."""
    chain, calls, state = make_chain(tmp_path, npc_queue=[Result("ok", "picked_up"), Result("ok", "completed", {"reward": 50})])
    chain.mission = lambda dry_run=False: Result("ok", "", {"mission": {"title": "Wrild Newz", "payment": 55}, "missions": []})
    res = chain.deliver()
    assert res.ok and res.data["reward"] == 55 and res.data["reward_from"] == "terminal"
