import threading
import time

from jedai.config import load_settings
from jedai.control.channel import CommandChannel
from jedai.control.controller import MasterController
from jedai.control.keys import KeyClient

KEYS = load_settings(local_file="none.yaml").keys


class FakeInput:
    def __init__(self):
        self.events = []

    def press(self, k): self.events.append(("press", k))
    def keyDown(self, k): self.events.append(("down", k))
    def keyUp(self, k): self.events.append(("up", k))


class StopAfter:
    def __init__(self, seconds):
        self.until = time.time() + seconds

    def is_pressed(self, key):
        return time.time() > self.until


def test_channel_roundtrip(tmp_path):
    ch = CommandChannel(tmp_path / "sub" / "nav_state.json")
    assert ch.write({"cmd": "TAP", "key": "LEFT"})
    assert ch.read() == {"cmd": "TAP", "key": "LEFT"}
    assert not list(tmp_path.glob("sub/*.tmp"))     # temp file swapped away


def test_controller_maps_logical_keys(tmp_path):
    inp = FakeInput()
    mc = MasterController(CommandChannel(tmp_path / "c.json"), KEYS, "f8", inp, StopAfter(0))
    mc.execute({"cmd": "KEY_DOWN", "key": "FORWARD"})
    mc.execute({"cmd": "PRESS", "key": "AUTORUN"})
    mc.execute({"cmd": "TAP", "key": "LEFT", "duration": 0})
    mc.execute({"cmd": "RELEASE_ALL"})
    assert ("down", "up") in inp.events and ("press", "numlock") in inp.events
    assert ("down", "left") in inp.events and ("up", "left") in inp.events
    assert "f8" not in [k for _, k in inp.events]      # kill key never pressed
    assert mc.autorun_on is False                      # released by RELEASE_ALL


def test_navigator_and_controller_end_to_end(tmp_path):
    """KeyClient -> file -> MasterController -> key events, with acknowledgement."""
    path = tmp_path / "nav_state.json"
    inp = FakeInput()
    mc = MasterController(CommandChannel(path), KEYS, "f8", inp, StopAfter(2.0))
    t = threading.Thread(target=mc.run, daemon=True)
    t.start()
    kc = KeyClient(CommandChannel(path), ack_timeout=1.0)
    kc.start_autorun()
    kc.key_down("FORWARD")
    kc.stop_movement()
    t.join(3)
    # 24 Dec: it starts by letting go of the movement keys (an earlier one may have died holding one)
    start = next(i for i, (what, _k) in enumerate(inp.events) if what != "up")
    assert ("up", "up") in inp.events[:start] and ("up", "numlock") not in inp.events[:start]
    assert inp.events[start:start + 3] == [("press", "numlock"), ("down", "up"), ("press", "numlock")]
    assert ("up", "up") in inp.events


def test_dismount_command_types_in_chat(tmp_path):
    inp = FakeInput()
    mc = MasterController(CommandChannel(tmp_path / "c.json"), KEYS, "f8", inp, StopAfter(0))
    sent = []
    kc = KeyClient(CommandChannel(tmp_path / "c.json"))
    kc.send = lambda payload, wait_for_idle=True, timeout=None: (sent.append(payload), mc.execute(payload))
    kc.dismount("command", "/dismount")
    assert [p["cmd"] for p in sent][-3:] == ["PRESS", "TYPE", "PRESS"]
    typed = "".join(k for e, k in inp.events if e == "press" and len(k) == 1)
    assert typed == "/dismount"
    assert inp.events[-1] == ("press", "enter")


def test_dismount_key_method(tmp_path):
    kc = KeyClient(CommandChannel(tmp_path / "c.json"))
    sent = []
    kc.send = lambda payload, wait_for_idle=True, timeout=None: sent.append(payload)
    kc.dismount("key", key="9")
    assert sent[-1] == {"cmd": "PRESS", "key": "9"}


class PickyInput(FakeInput):
    """Like XTest: an unknown key name raises."""

    def keyDown(self, k):
        if k == "numpad3":
            raise ValueError("No keycode for key 'numpad3' on this X display")
        super().keyDown(k)


def test_a_bad_key_name_is_reported_and_the_controller_lives(tmp_path, capsys):
    """24 Dec 13:20: hold:NUMPAD3 killed the controller, and the test looked like it had worked."""
    path = tmp_path / "c.json"
    inp = PickyInput()
    mc = MasterController(CommandChannel(path), KEYS, "f8", inp, StopAfter(1.5))
    t = threading.Thread(target=mc.run, daemon=True)
    t.start()
    kc = KeyClient(CommandChannel(path), ack_timeout=1.0)
    kc.tap("NUMPAD3", 0.01)
    assert kc.unanswered == 0 and "numpad3" in kc.channel.last_error
    assert "couldn't do TAP" in capsys.readouterr().out
    kc.key_down("FORWARD")                       # still there
    assert ("down", "up") in inp.events and kc.channel.last_error is None
    t.join(3)


def test_unanswered_commands_are_counted(tmp_path):
    kc = KeyClient(CommandChannel(tmp_path / "c.json"), ack_timeout=0.02)
    kc.press("x"), kc.press("x")
    assert kc.unanswered == 2


def test_turn_keys_follow_the_characters_bindings(tmp_path):
    """LEFT / RIGHT mean whatever key turns this character; everything else is untouched."""
    from jedai.control.keys import load_turn_keys, save_turn_keys
    inp = FakeInput()
    mc = MasterController(CommandChannel(tmp_path / "c.json"), KEYS, "f8", inp, StopAfter(0))
    kc = KeyClient(CommandChannel(tmp_path / "c.json"))
    kc.channel = type("C", (), {"write": lambda s, p: bool(mc.execute(p)) or True,
                                "wait_for_idle": lambda s, t: True, "last_error": None})()
    kc.tap("LEFT", 0.0)
    kc.set_turn_keys("num1", "num3")
    kc.tap("LEFT", 0.0), kc.key_down("RIGHT"), kc.key_down("FORWARD"), kc.combo("CTRL", "RIGHT", duration=0.0)
    downs = [k for what, k in inp.events if what == "down"]
    assert downs == ["left", "num1", "num3", "up", "ctrl", "num3"]
    inp.events.clear()
    mc.execute({"cmd": "RELEASE_ALL"})           # lets go of num3 too, though it isn't in the key map
    assert ("up", "num3") in inp.events
    s = type("S", (), {"path": lambda self, k: tmp_path / "h"})()
    assert load_turn_keys(s) == {}
    save_turn_keys(s, kc.turn_keys)
    assert load_turn_keys(s) == {"LEFT": "num1", "RIGHT": "num3"}
