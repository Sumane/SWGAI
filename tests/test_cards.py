"""The skill cards say what is really in the code (CAPABILITIES 5.4)."""
import inspect
import json
from types import SimpleNamespace as NS

from jedai.harness import cards
from jedai.harness.skills import default_registry


def _registry():
    settings = NS(raw={"harness": {}}, nav={}, planet="naboo", path=lambda n: None)
    return default_registry(NS(s=settings), None, settings)


def test_every_skill_has_a_card_and_every_card_a_skill():
    assert set(cards.SKILLS) == set(_registry().names())


def test_the_arguments_on_a_card_are_the_skills_own():
    reg = _registry()
    for name, c in cards.SKILLS.items():
        ps = inspect.signature(reg.get(name).run).parameters
        loose = name == "close_in"                       # run(state, **kw), handed on
        for k, a in c["args"].items():
            assert loose or k in ps, f"{name}: no argument {k}"
            if a["needed"] and not loose and ps[k].default is not inspect.Parameter.empty:
                assert ps[k].default in ("", None, "mission"), f"{name}.{k} isn't needed"
        if not c.get("never"):
            for k, p in ps.items():
                if p.default is inspect.Parameter.empty and k not in ("state", "_", "kw", "args"):
                    assert c["args"].get(k, {}).get("needed"), f"{name}: {k} is needed and not on the card"


def test_next_steps_exist_and_are_allowed():
    for name, c in cards.SKILLS.items():
        assert c.get("never") or set(c["then"]) <= set(c["fails"]), name
        for steps in (c.get("then") or {}).values():
            assert all(s in cards.SKILLS and not cards.SKILLS[s].get("never") for s in steps), name
    assert cards.next_steps("mission_npc", "npc_not_talked")[0] == "navigate_to" and cards.next_steps("boot", "x") == []


def test_tools_for_the_model_leave_out_what_it_may_never_do():
    t = cards.tool_definitions(cards.SKILLS)
    names = [d["function"]["name"] for d in t]
    assert "destroy_vehicle" not in names and "level_route" not in names and "travel_to" in names
    p = {d["function"]["name"]: d["function"]["parameters"] for d in cards.tool_definitions()}
    assert p["deliver"]["properties"]["prefer"]["enum"] == ["short", "rich"] and p["goto"]["required"] == ["x", "z"]
    json.dumps(t)
