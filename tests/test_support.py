"""First aid and the blue frog: support characters only (Marc, 25 Dec)."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from jedai.harness.skills import support as sp


def make(monkeypatch, tmp_path, cls, support=True, target=("Sumane Larif", 3), cost=60, wounds=99, regen=0, mind=480):
    chats, clicks, st = [], [], {"mind": mind, "wounds": wounds}

    def chat(t):
        chats.append(t)
        if t.startswith("/tend") and st["wounds"] > 0:
            st["wounds"] -= 1
            st["mind"] -= cost

    def sleep(s):
        st["mind"] = min(mind, st["mind"] + regen * s)
    keys = NS(release_all=lambda: None, chat=chat, click=lambda x, y: clicks.append((x, y)))
    settings = NS(raw={"harness": {"support_character": support}}, path=lambda n: tmp_path)
    s = cls(NS(keys=keys, screen=NS(grab=lambda: np.zeros((1440, 2560, 3), np.uint8))), settings, sleep=sleep)
    monkeypatch.setattr(s, "_ocr", lambda: object())
    monkeypatch.setattr(s, "_target", lambda label="": target)
    monkeypatch.setattr(s, "_follow_in", lambda label, m: m)
    monkeypatch.setattr(sp, "bars", lambda f: (336, 432, int(st["mind"])))
    monkeypatch.setattr(sp, "ocr_boxes", lambda *a: [])
    return s, chats, clicks


@pytest.mark.parametrize("cls,args", [(sp.Tend, {"who": "Sumane"}), (sp.Frog, {"who": "Frog", "say": ["Learn"]})])
def test_the_bot_himself_never(monkeypatch, tmp_path, cls, args):
    s, chats, _ = make(monkeypatch, tmp_path, cls, support=False)
    assert s.run(None, **args).reason == "not_a_support_character" and s.preconditions(None) and not chats


def test_tends_until_nothing_is_left(monkeypatch, tmp_path):
    s, chats, _ = make(monkeypatch, tmp_path, sp.Tend, wounds=2)
    r = s.run(None, who="Sumane")
    assert r.ok and r.data["casts"] == 2 and r.reason == "no_effect" and chats.count("/tendWound") == 3


def test_stops_at_the_cap_and_below_the_mind_floor(monkeypatch, tmp_path):
    s, chats, _ = make(monkeypatch, tmp_path, sp.Tend, cost=10)
    assert s.run(None, who="Sumane", casts=3).reason == "cap" and chats.count("/tendWound") == 3
    s, chats, _ = make(monkeypatch, tmp_path, sp.Tend, cost=200)
    r = s.run(None, who="Sumane")
    assert r.reason == "mind_low" and r.data["casts"] == 2 and all(a >= 240 for a, _b in r.data["mind"])


@pytest.mark.parametrize("target,why", [(("Nightspider", 3), "nobody_there"), (None, "nobody_there"), (("Sumane Larif", 30), "too_far")])
def test_only_the_right_one_and_near(monkeypatch, tmp_path, target, why):
    s, chats, _ = make(monkeypatch, tmp_path, sp.Tend, target=target)
    assert s.run(None, who="Sumane").reason == why and not any(c.startswith("/tend") for c in chats)


def test_frog_picks_the_line_then_ok(monkeypatch, tmp_path):
    s, _chats, clicks = make(monkeypatch, tmp_path, sp.Frog, target=("Blue Frog", 2))
    looks = [[], [("Learn Skill", (900, 400, 1000, 420)), ("OK", (900, 700, 930, 720))], [("Medic", (900, 400, 1000, 420))]]
    monkeypatch.setattr(sp, "ocr_boxes", lambda *a: looks.pop(0))
    monkeypatch.setattr("jedai.harness.skills.converse.ocr_boxes", lambda *a: looks.pop(0))
    r = s.run(None, who="Blue", say=["Learn Skill"])
    assert r.ok and clicks == [(950, 410), (915, 710)]
