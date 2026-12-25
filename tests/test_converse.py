"""Talking to somebody who answers with choices (25 Dec, N2). No picture of the real window yet: these are made up."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from jedai.harness.skills import converse as cv
from jedai.harness.state import WorldState

HUD = [("Theed Spaceport", (2300, 380, 2500, 400)), ("Copyright", (20, 20, 80, 40))]
CHAT = [("Junk Dealer says hello", (600, 1200, 900, 1220))]
OPEN = [("Greetings, traveller. What can I", (900, 300, 1300, 325)), ("do for you?", (900, 330, 1040, 355)),
        ("I'd like to see your", (900, 420, 1130, 445)), ("stock.", (1140, 420, 1220, 445)),
        ("I want to sell some things.", (900, 460, 1230, 485)), ("Nothing, goodbye.", (900, 500, 1120, 525))]
NEXT = [("I have nothing today.", (900, 300, 1200, 325)), ("Too bad.", (900, 420, 1000, 445))]


def test_only_what_is_new_and_not_the_chat():
    got = cv.new_texts(HUD, HUD + CHAT + OPEN, (1440, 2560), (537, 1152, 1868, 1425))
    assert [t for t, _ in got] == [t for t, _ in OPEN]
    lines = [ln["text"] for ln in cv.lines_of(got)]
    assert "I'd like to see your stock." in lines and len(lines) == 5


@pytest.mark.parametrize("say,ok", [("like to see your stock", True), ("Nothing, good bye", True), ("sell some things", False),
                                    ("teach me something", False)])
def test_the_answer_is_found_by_its_words_and_never_costs(say, ok):
    lines = cv.lines_of(OPEN)
    assert (cv.the_answer(lines, say) is not None) is ok


def _skill(monkeypatch, tmp_path, looks, target=("Junk Dealer", 4)):
    chats, clicks, looks = [], [], list(looks)
    keys = NS(release_all=lambda: None, chat=chats.append, click=lambda x, y: clicks.append((x, y)))
    settings = NS(raw={"harness": {"screen_regions": {"chat": [0.21, 0.80, 0.73, 0.99]}}}, path=lambda n: tmp_path)
    runner = NS(keys=keys, screen=NS(grab=lambda: np.zeros((1440, 2560, 3), np.uint8)))
    s = cv.Converse(runner, settings, sleep=lambda t: None)
    monkeypatch.setattr(s, "_ocr", lambda: object())
    monkeypatch.setattr(s, "_target", lambda label="": target)
    monkeypatch.setattr(cv, "ocr_boxes", lambda ocr, frame, *a: looks.pop(0))
    return s, chats, clicks


def test_look_and_leave(monkeypatch, tmp_path):
    s, chats, clicks = _skill(monkeypatch, tmp_path, [HUD, HUD + OPEN])
    res = s.run(WorldState(":memory:"), who="junk")
    assert res.ok and res.reason == "looked" and not clicks
    assert "I want to sell some things." in res.data["turns"][0]["lines"]
    assert chats[0] == "/tar junk" and "/ui action conversationStart" in chats and "/ui action conversationStop" in chats
    assert len(list((tmp_path / "live" / "converse").glob("*.jpg"))) == 1


def test_say_something_and_see_what_comes(monkeypatch, tmp_path):
    s, chats, clicks = _skill(monkeypatch, tmp_path, [HUD, HUD + OPEN, HUD + NEXT])
    res = s.run(WorldState(":memory:"), who="junk", say=["see your stock"])
    assert res.ok and res.reason == "said_it_all" and clicks == [(1060, 432)]
    assert res.data["turns"][1]["lines"] == ["I have nothing today.", "Too bad."]


def test_what_costs_is_not_said_and_he_always_hangs_up(monkeypatch, tmp_path):
    s, chats, clicks = _skill(monkeypatch, tmp_path, [HUD, HUD + OPEN])
    res = s.run(WorldState(":memory:"), who="junk", say=["sell some things"])
    assert not res.ok and res.reason == "no_such_answer" and not clicks and "/ui action conversationStop" in chats


def test_nobody_there(monkeypatch, tmp_path):
    s, chats, _ = _skill(monkeypatch, tmp_path, [], target=("Mission Terminal", 4))
    assert s.run(WorldState(":memory:"), who="junk").reason == "nobody_there"
    assert not any("conversationStart" in c for c in chats)
