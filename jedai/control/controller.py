"""
Master controller: the dumb key executor. Watches the command channel and
fires the matching key presses with pydirectinput. Run it before the navigator.
"""

from __future__ import annotations

import time

from .channel import CommandChannel


class MasterController:
    def __init__(self, channel: CommandChannel, keymap: dict, kill_key: str = "f8",
                 input_backend=None, key_state=None):
        """
        keymap: logical -> physical key, e.g. {"FORWARD": "up"}
        input_backend / key_state: injectable for tests (default: pydirectinput / keyboard)
        """
        self.channel = channel
        self.keymap = {k: v for k, v in keymap.items() if k != "kill"}
        self.kill_key = kill_key
        if input_backend is None or key_state is None:
            from ..config import settings
            from ..platform_io import make_input, make_key_state
            input_backend = input_backend or make_input(settings)
            key_state = key_state or make_key_state(settings)
        self.input = input_backend
        self.key_state = key_state
        self.autorun_on = False
        self._held = set()          # physical keys we pressed down and haven't let go
        self.channel.write({"cmd": "IDLE"})

    def _key(self, logical: str | None) -> str | None:
        if not logical:
            return None
        return self.keymap.get(logical, logical.lower())

    def execute(self, instruction: dict):
        """Run one command. Returns True if it was a real command (not IDLE)."""
        cmd = instruction.get("cmd")
        if cmd == "IDLE" or cmd is None:
            return False

        if cmd == "PRESS":
            logical = instruction.get("key")
            physical = self._key(logical)
            if physical:
                self.input.press(physical)
                if logical == "AUTORUN":
                    self.autorun_on = instruction.get("state", not self.autorun_on)

        elif cmd == "KEY_DOWN":
            physical = self._key(instruction.get("key"))
            if physical:
                self.input.keyDown(physical)
                self._held.add(physical)

        elif cmd == "KEY_UP":
            physical = self._key(instruction.get("key"))
            if physical:
                self.input.keyUp(physical)
                self._held.discard(physical)

        elif cmd == "TAP":
            physical = self._key(instruction.get("key"))
            if physical:
                self.input.keyDown(physical)
                time.sleep(instruction.get("duration", 0.0))
                self.input.keyUp(physical)

        elif cmd == "TAP_MULTI":
            physicals = [p for p in (self._key(k) for k in instruction.get("keys", [])) if p]
            for p in physicals:
                self.input.keyDown(p)
            time.sleep(instruction.get("duration", 0.0))
            for p in reversed(physicals):
                self.input.keyUp(p)

        elif cmd == "TYPE":
            # Type text character by character (e.g. a chat command)
            for ch in instruction.get("text", ""):
                self.input.press(ch)
                time.sleep(0.02)

        elif cmd == "TYPE_SECRET":
            # A login credential: the value is read here, from the credentials file,
            # so it never goes through the command channel, a log or a prompt.
            self._type_secret(instruction.get("field", ""))

        elif cmd == "CLICK":
            if hasattr(self.input, "click"):
                self.input.click(instruction["x"], instruction["y"], instruction.get("button", "left"))

        elif cmd == "MOVE":
            if hasattr(self.input, "move"):
                self.input.move(instruction["x"], instruction["y"])

        elif cmd == "MOUSE_TURN":                       # mouse-look mode only (navigation/mouselook.py)
            self.input.turn(int(instruction["px"]))

        elif cmd == "RELEASE_ALL":
            self.release_all()

        elif cmd == "STOP_AUTORUN":
            if self.autorun_on:
                self.input.press(self.keymap["AUTORUN"])
                self.autorun_on = False

        else:
            print(f"[MC] Unknown command: {instruction}")
        return True

    def handle(self, instruction: dict) -> bool:
        """Run one command and acknowledge it. 24 Dec 13:20: an unknown key name ("numpad3") raised
        out of here and killed the controller without a word; a run that loses its controller
        carries on with whatever key was down. A command that fails is now reported back in the
        acknowledgement, and the controller lives on."""
        error = None
        try:
            if not self.execute(instruction):
                return False
        except Exception as e:  # noqa: BLE001 - whatever it was, keep serving
            error = f"{type(e).__name__}: {e}"
            print(f"[MC] {instruction.get('cmd')} {instruction.get('key') or instruction.get('keys') or ''} failed: {error}")
        self.channel.write({"cmd": "IDLE", **({"error": error} if error else {})})   # acknowledge
        return True

    def _type_secret(self, field: str):
        """Type username or password from jedai/control/secrets.py. Error messages
        name the field, never the value (the input backend's own errors can quote the
        character it failed on, so only the exception type is reported)."""
        from .secrets import SecretError, get

        try:
            value = get(field)
        except SecretError as e:
            print(f"[MC] TYPE_SECRET {field}: {e}")
            return
        try:
            for ch in value:
                self.input.press(ch)
                time.sleep(0.02)
        except Exception as e:
            print(f"[MC] TYPE_SECRET {field}: typing failed ({type(e).__name__})")
        finally:
            del value

    def release_all(self):
        for physical in [*self.keymap.values(), *sorted(self._held - set(self.keymap.values()))]:
            self.input.keyUp(physical)
        self._held.clear()
        if self.autorun_on:
            self.input.press(self.keymap["AUTORUN"])
            self.autorun_on = False

    def run(self):
        print("=== Master Controller Online ===")
        # An earlier controller may have died with a movement key held down. AUTORUN is a toggle
        # (NumLock): never touched here.
        for name in ("LEFT", "RIGHT", "FORWARD", "BACK", "num1", "num3", "num4", "num6"):
            try:
                self.input.keyUp(self._key(name))
            except Exception as e:  # noqa: BLE001
                print(f"[MC] couldn't release {name} at the start: {e}")
        print(f"Watching: {self.channel.path}")
        print(f"Press {self.kill_key.upper()} to stop.\n")
        while not self.key_state.is_pressed(self.kill_key):
            instruction = self.channel.read()
            if instruction and self.handle(instruction):
                time.sleep(0.005)
            else:
                time.sleep(0.01)
        print("\n[MC] Kill key detected. Releasing all keys and exiting.")
        for physical in self.keymap.values():
            self.input.keyUp(physical)
