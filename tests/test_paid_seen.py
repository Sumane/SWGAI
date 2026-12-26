"""25 Dec, deliver_27: 53 credits in the bank, logged as "picked up" and then as a failure."""
import pytest

from jedai.harness.skill import Result
from jedai.harness.skills import deliver as dmod
from test_chain_resume import make_chain
from test_harness import _mission_npc

SAYS = "pany grea joa stm off my purp peko nezi baetoedri says sumane larif"
PAID = "sinn complete yourreward 0f53has been placer vour dank account"


def test_the_reward_line_as_it_was_read():
    out = _mission_npc(dmod, ["gone"], [PAID, SAYS])._outcome("private party invitation", 3, 0, "destination")
    assert out["result"] == "completed" and out["reward"] == 53


def test_he_answers_and_the_panel_is_unclear_for_a_moment():
    assert _mission_npc(dmod, [None, "gone"], [SAYS])._outcome("private party", 3, 0, "destination")["result"] == "completed"
    assert _mission_npc(dmod, [None, None], [SAYS])._outcome("private party", 3, 0, "destination")["result"] == "picked_up"
    assert _mission_npc(dmod, [None, 119], [SAYS])._outcome("private party", 3, 0, "pickup")["result"] == "picked_up"


@pytest.mark.parametrize("reads, d", [(["x", None, None], "gone"), ([None, "x", None], None), ([None, None, "x"], None)])
def test_a_row_that_goes_while_he_reads_is_gone(reads, d):
    s = dmod.MissionNpc.__new__(dmod.MissionNpc)
    s.sleep, s._evidence, left = (lambda t: None), (lambda *a: None), list(reads)
    s._exact_dist = lambda title: None
    s._hud_waypoints = lambda: [("private party", None)] if left.pop(0) else []
    assert s.panel_dist("private party") == d


@pytest.mark.parametrize("look, status, reason", [
    (Result("ok", "", {"missions": []}), "ok", "completed"),                         # not in the datapad: delivered
    (Result("ok", "", {"missions": ["Wrild Newz"]}), "ok", "completed"),             # still held: on to the next waypoint
    (Result("failed", "datapad_not_found", {"missions": []}), "ok", "completed")])
def test_the_datapad_tells_when_the_panel_does_not(tmp_path, look, status, reason):
    chain, calls, state = make_chain(tmp_path, npc_queue=[Result("ok", "picked_up"), Result("ok", "picked_up"), Result("ok", "completed", {"reward": 55})])
    chain.mission = lambda dry_run=False: Result("ok", "", {"mission": {"title": "Wrild Newz", "payment": 55}, "missions": []})
    seen = []
    chain._not_held = lambda t: (seen.append(t), look.ok and not look.data["missions"])[1]
    res = chain.deliver()
    assert (res.status, res.reason) == (status, reason) and res.data["reward"] == 55 and seen
    assert (res.data.get("told_by") == "datapad") == (look.ok and not look.data["missions"])


@pytest.mark.parametrize("in_list, details, chat, pay", [(374, 57, None, 57), (374, 57, 57, 57), (374, 57, 374, 374), (55, None, 50, 55),
                                                         (55, 55, 50, 55), (None, None, 50, None), (55, None, None, 55)])
def test_the_pay_when_the_readings_differ(in_list, details, chat, pay):
    from jedai.harness.chain import listed_pay
    assert listed_pay({"payment": in_list, "reward": details}, chat) == pay
