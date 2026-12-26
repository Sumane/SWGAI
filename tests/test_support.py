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
    keys = NS(press=lambda k: chats.append(k), release_all=lambda: None, chat=chat, click=lambda x, y: clicks.append((x, y)))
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
    looks = [[], [("Learn Skill", (1200, 400, 1300, 420)), ("OK", (1200, 700, 1230, 720))], [("Medic", (1200, 400, 1300, 420))]]
    monkeypatch.setattr(sp, "ocr_boxes", lambda *a: looks.pop(0))
    monkeypatch.setattr("jedai.harness.skills.converse.ocr_boxes", lambda *a: looks.pop(0))
    r = s.run(None, who="Blue", say=["Learn Skill"])
    assert r.ok and clicks == [(1250, 410), (1215, 710)]


def box(t, y, x=1200):
    return (t, (x, y, x + 12 * len(t), y + 20))


def frog_with_a_long_list(monkeypatch, tmp_path, names, show=8, moves=True):
    """A list window that shows `show` lines and goes down with the arrow key."""
    s, sent, clicks = make(monkeypatch, tmp_path, sp.Frog, target=("Character Builder Terminal", 2))
    st = {"open": False, "top": 0}

    def press(k):
        sent.append(k)
        if k == "DOWN" and moves:
            st["top"] = min(st["top"] + 1, max(0, len(names) - show))
    s.runner.keys.press = press
    chat = s.runner.keys.chat
    s.runner.keys.chat = lambda t: (chat(t), st.update(open=st["open"] or "defaultAction" in t))
    look = lambda *a: [] if not st["open"] else [box(n, 400 + 30 * i) for i, n in enumerate(names[st["top"]:st["top"] + show])] + [box("OK", 900)]
    monkeypatch.setattr(sp, "ocr_boxes", look)
    monkeypatch.setattr("jedai.harness.skills.converse.ocr_boxes", look)
    return s, sent, clicks


SKILLS = """Architect,Armorsmith,Artisan,Bio-Engineer,Bounty Hunter,Brawler,Carbineer,Chef,Combat Medic,Commando,Creature Handler,Dancer,Doctor,
Droid Engineer,Entertainer,Fencer,Image Designer,Marksman,Medic,Merchant,Musician,Pikeman,Pistoleer,Politician""".replace("\n", "").split(",")


def test_medic_is_not_combat_medic_and_further_down_the_list(monkeypatch, tmp_path):
    s, sent, clicks = frog_with_a_long_list(monkeypatch, tmp_path, SKILLS)
    r = s.run(None, who="Character", say=["Medic"])
    assert r.ok and r.data["turns"][0]["said"] == "Medic" and sent.count("DOWN") >= 6 and sent[-1] == "ESC"
    s, sent, clicks = frog_with_a_long_list(monkeypatch, tmp_path, SKILLS, moves=False)
    r = s.run(None, who="Character", say=["Medic"])
    assert r.reason == "no_such_line" and not any(y > 890 for _x, y in clicks)          # OK never pressed


def test_the_window_is_read_enlarged_and_clicked_where_it_is(monkeypatch, tmp_path):
    """26 Dec, Coronet: "character dpbdons", and no OK. Real places on the screen: the line at (133, 797), OK at (464, 1315)."""
    s, _chats, clicks = make(monkeypatch, tmp_path, sp.Frog, target=("Character Builder Terminal", 2))
    st = {"open": False}
    chat = s.runner.keys.chat
    s.runner.keys.chat = lambda t: (chat(t), st.update(open=st["open"] or "defaultAction" in t))
    native = [("character builder", (74, 212, 210, 226)), ("current testing objectives", (86, 246, 500, 270)), ("character dpbdons", (86, 790, 180, 804)),
              ("cancel", (134, 1308, 170, 1322)), ("back", (296, 1308, 320, 1322))]
    clear = [("Character Options", (86, 790, 180, 804)), ("Cancel", (134, 1308, 170, 1322)), ("Back", (296, 1308, 320, 1322)), ("OK", (456, 1308, 472, 1322))]

    def look(ocr, img, x0=0, y0=0):
        if not st["open"]:
            return []
        if img.shape[:2] == (1440, 2560):
            return native
        k, ox, oy = sp.Frog.ZOOM, 74 - 16, 212 - 16                        # the cut-out begins there, and is k times as big
        return [(t, ((a - ox) * k, (b - oy) * k, (c - ox) * k, (d - oy) * k)) for t, (a, b, c, d) in clear]
    monkeypatch.setattr(sp, "ocr_boxes", look)
    monkeypatch.setattr("jedai.harness.skills.converse.ocr_boxes", look)
    r = s.run(None, who="Character", say=["Character Options"])
    assert r.ok and r.data["turns"][0]["said"] == "Character Options"
    assert all(abs(a - b) <= 2 for got, real in zip(clicks, [(133, 797), (464, 1315)]) for a, b in zip(got, real)) and len(clicks) == 2
