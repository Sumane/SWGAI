"""
Navigator-side key commands. Sends logical keys (FORWARD, LEFT, AUTORUN...)
through the command channel; the master controller turns them into key presses.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .channel import CommandChannel


_key_state = None


# 25 Dec: a run goes on until it ends or someone at the PC stops it. He was off to the wrong end of Theed,
# and the word to stop took four minutes to get through. This file, written after a run began, stops that run
# (and no later one): it can be written from anywhere that can write files.
STOP_FILE = Path(__file__).resolve().parents[2] / "data" / "live" / "agent" / "stop_run"
_started = time.time()


def stop_file(path=None) -> bool:
    try:
        return (path or STOP_FILE).stat().st_mtime > _started
    except OSError:
        return False


def kill_pressed(kill_key: str, settings=None) -> bool:
    """True if the kill key was pressed since the last check (watched on a background thread),
    or the stop file was written since this run began."""
    global _key_state
    if stop_file():
        return True
    if _key_state is None:
        if settings is None:
            from ..config import settings
        from ..platform_io import make_key_state
        _key_state = make_key_state(settings, latch_keys=[kill_key])
    return _key_state.is_pressed(kill_key)


def _turn_keys_file(settings):
    return settings.path("harness_dir") / "turn_keys.json"


def load_turn_cal(settings) -> dict:
    """What the turn check last measured on this machine (not in git), or {}:
    {"LEFT": name, "RIGHT": name, "deg_s": turning on the spot, "run_deg_s": while running}."""
    try:
        data = json.loads(_turn_keys_file(settings).read_text())
        out = {k: str(data[k]) for k in ("LEFT", "RIGHT")}
        for k in ("deg_s", "run_deg_s"):
            if data.get(k) is not None and 10.0 <= float(data[k]) <= 400.0:
                out[k] = float(data[k])
        return out
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def load_turn_keys(settings) -> dict:
    """{"LEFT": name, "RIGHT": name} that the turn check last found to turn the character, or {}
    (= whatever settings `keys` says)."""
    return {k: v for k, v in load_turn_cal(settings).items() if k in ("LEFT", "RIGHT")}


def save_turn_keys(settings, keys: dict, **rates):
    """keys {"LEFT", "RIGHT"} plus deg_s= / run_deg_s=. A rate that isn't given is kept, if it was
    measured with the same keys."""
    old = load_turn_cal(settings)
    data = {k: keys[k] for k in ("LEFT", "RIGHT")}
    if all(old.get(k) == v for k, v in data.items()):
        data = {**old, **data}
    data.update({k: round(float(v), 1) for k, v in rates.items() if v is not None})
    try:
        f = _turn_keys_file(settings)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))
    except OSError as e:
        print(f"[keys] turn keys not saved: {e}")


class KeyClient:
    def __init__(self, channel: CommandChannel, ack_timeout: float = 2.0, turn_keys: dict | None = None):
        self.channel = channel
        self.ack_timeout = ack_timeout
        self.autorun_active = False
        # 24 Dec: which keys LEFT / RIGHT mean depends on the character's key bindings (a new one
        # has the arrows on sidestep and turning on the number pad). Every skill keeps saying
        # LEFT / RIGHT; the name sent to the controller is looked up here.
        self.turn_keys = dict(turn_keys or {})
        self.unanswered = 0             # commands in a row the controller didn't acknowledge

    def set_turn_keys(self, left: str, right: str):
        self.turn_keys = {"LEFT": left, "RIGHT": right}

    def _name(self, key):
        return self.turn_keys.get(key, key)

    def send(self, payload: dict, wait_for_idle: bool = True, timeout: float | None = None):
        if "key" in payload:
            payload = {**payload, "key": self._name(payload["key"])}
        if "keys" in payload:
            payload = {**payload, "keys": [self._name(k) for k in payload["keys"]]}
        if not self.channel.write(payload):
            return
        timeout = self.ack_timeout if timeout is None else timeout
        if not wait_for_idle:
            return
        if not self.channel.wait_for_idle(timeout):
            self.unanswered += 1
            print(f"\n[keys] No acknowledgement for {payload.get('cmd')} "
                  f"within {timeout:.1f}s. Is the controller running?")
            return
        self.unanswered = 0
        if self.channel.last_error:
            print(f"\n[keys] the controller couldn't do {payload.get('cmd')} "
                  f"{payload.get('key') or payload.get('keys') or ''}: {self.channel.last_error}")

    def press(self, key: str, state=None):
        payload = {"cmd": "PRESS", "key": key}
        if state is not None:
            payload["state"] = state
        self.send(payload)

    def tap(self, key: str, duration: float = 0.0):
        # the controller acknowledges after it lets go, so a turn held for 2+ s used to print
        # "No acknowledgement ... Is the controller running?" every time (17 Nov)
        self.send({"cmd": "TAP", "key": key, "duration": duration}, timeout=self.ack_timeout + duration)
        time.sleep(0.05)

    def tap_multi(self, keys, duration: float = 0.05):
        """Hold several keys together, e.g. ["ctrl", "h"]."""
        self.send({"cmd": "TAP_MULTI", "keys": list(keys), "duration": duration})
        time.sleep(duration + 0.05)

    def key_down(self, key: str):
        self.send({"cmd": "KEY_DOWN", "key": key})

    def key_up(self, key: str):
        self.send({"cmd": "KEY_UP", "key": key})

    def release_all(self):
        self.send({"cmd": "RELEASE_ALL"})
        self.autorun_active = False

    def type_text(self, text: str):
        # typing takes ~50 ms a character: wait for all of it, or the next command
        # (the Enter that sends it) overwrites the channel and is lost
        self.send({"cmd": "TYPE", "text": text}, timeout=self.ack_timeout + 0.12 * len(text))

    def type_secret(self, field: str):
        """Type a login credential ("username" or "password"). The controller reads
        the value from ~/.config/jedai/credentials itself: it never passes through here,
        the command channel or any log. Click the input field first."""
        self.send({"cmd": "TYPE_SECRET", "field": field}, timeout=self.ack_timeout + 4.0)

    def click(self, x: int, y: int, button: str = "left"):
        """Mouse click at screen pixel (x, y) of the game display."""
        self.send({"cmd": "CLICK", "x": int(x), "y": int(y), "button": button})

    def move_mouse(self, x: int, y: int):
        self.send({"cmd": "MOVE", "x": int(x), "y": int(y)})

    def mouse_turn(self, px: int):
        """In mouse-look: turn him by moving the mouse px to the right (minus: left)."""
        self.send({"cmd": "MOUSE_TURN", "px": int(px)}, timeout=self.ack_timeout + abs(px) / 20 * 0.01)

    def combo(self, *keys: str, duration: float = 0.08):
        """Hold keys together, e.g. combo("CTRL", "d") for the datapad."""
        self.send({"cmd": "TAP_MULTI", "keys": list(keys), "duration": duration})

    def chat(self, text: str, open_wait: float = 0.4, send_wait: float = 0.3):
        """Send a chat line / slash command: Enter, type it, Enter.
        The pauses let the chat box open before typing and finish before sending
        (without them SWG received "/mount" as "mmount")."""
        import time
        self.press("ENTER")
        time.sleep(open_wait)
        self.type_text(text)
        time.sleep(send_wait)
        self.press("ENTER")

    def dismount(self, method: str = "command", command: str = "/dismount", key: str = ""):
        """Get off the vehicle: type a chat command, or press a (toolbar) key."""
        self.stop_movement()
        if method == "key":
            if not key:
                raise ValueError("navigation.dismount_key is empty but dismount_method is 'key'")
            self.press(key)
        else:
            self.press("ENTER")
            self.type_text(command)
            self.press("ENTER")

    # Movement helpers -------------------------------------------------------
    def start_autorun(self):
        if not self.autorun_active:
            self.press("AUTORUN")
            self.autorun_active = True

    def stop_movement(self):
        if self.autorun_active:
            self.press("AUTORUN")
            self.autorun_active = False
        self.key_up("FORWARD")
