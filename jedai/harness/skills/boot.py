"""
boot: from anything (game not running, splash screens, login, character select,
loading) to standing in the world. Marc's recording, 20 Nov 2026
(data/captures/2026-11-20_085727_boot), 2560x1440:

  start_swg.sh -> (sometimes) "The application could not run in windowed mode ..." [OK]
  -> SWGEmu / SOE / LucasArts splash screens (wait, ~12 s)
  -> LOG IN: USERNAME / PASSWORD fields, [BACK] bottom left, [NEXT] bottom right
  -> "The connection to the login server is now open." [Cancel] (wait)
  -> SELECT A CHARACTER: table (Name / Galaxy / Planet / Server), the selected
     character's name large at the bottom left, [Exit], [NEXT] bottom right
  -> loading screen (lore text, "Publish 10: ..."; ~30 s)
  -> in the world: the HUD coordinates read.

No galaxy select screen on Marc's server (one galaxy, Core3).

The screen is told apart by OCR text only (classify_screen); every step looks
again before acting, so the skill can be started on any of these screens.
Username and password are typed by the controller (TYPE_SECRET): this code never
sees them. Every look is saved to data/live/boot/ for review, and anything
unexpected is logged to data/live/anomalies/.

Settings (config/settings.local.yaml):
    boot:
      character: "Sumane Larif"     # name on the character select screen
      launch: true                  # start the game if it isn't running
      timeout_s: 300
"""

from __future__ import annotations

import difflib
import re
import subprocess
import sys
import time
from pathlib import Path

from ...perception.hud import cpu_fallbacks
from ..skill import Result
from .datapad import CleanWaypoints, find_text, ocr_boxes

ROOT = Path(__file__).resolve().parents[3]

# --- telling the screens apart ------------------------------------------------------

_ERROR_WORDS = ("invalid", "incorrect", "failed", "denied", "unable", "error", "disconnected",
                "could not connect", "timed out")


def _has(texts, *words):
    return any(w in t for t in texts for w in words)


def classify_screen(boxes) -> str:
    """One of: crashed, windowed_dialog, login_error, connecting, login, char_select, splash,
    loading, other. 'other' is anything else, including the game world (checked
    with the HUD, not text)."""
    texts = [t for t, _ in boxes]
    if _has(texts, "serious problem", "needs to close", "sorry for the inconv") or _has(texts, "has encountered a"):
        return "crashed"                   # Wine's box, over the last picture (HUD and all) of the dead client
    if _has(texts, "could not run", "windowed mode"):
        return "windowed_dialog"
    login_ui = _has(texts, "log in", "username", "password", "login server")
    if login_ui and _has(texts, *_ERROR_WORDS):
        return "login_error"
    if _has(texts, "connection to the login server", "connecting", "please wait"):
        return "connecting"
    if _has(texts, "username") and _has(texts, "password"):
        return "login"
    if _has(texts, "select a character", "available characters", "choose the character"):
        return "char_select"
    # splash screens: OCR splits and garbles the logos ("sony" | "online", "swcemmu")
    if _has(texts, "sony", "lucasarts", "lucasfilm", "esrb", "entertainment") or any(
            len(t) <= 9 and difflib.SequenceMatcher(None, _letters(t), "swgemu").ratio() >= 0.7 for t in texts):
        return "splash"
    if _has(texts, "publish", "loading"):
        return "loading"
    return "other"


def _letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", (s or "").lower())


def same_name(a: str, b: str, thr: float = 0.8) -> bool:
    a, b = _letters(a), _letters(b)
    return bool(a) and bool(b) and difflib.SequenceMatcher(None, a, b).ratio() >= thr


def _centre(b):
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def _next_button(boxes, shape):
    """NEXT, bottom right (read as "next", "nest", "nexf" ...), else its usual spot."""
    h, w = shape[:2]
    for t, b in boxes:
        if re.fullmatch(r"ne[xs][tf]\W*", t.strip()) and b[0] > 0.85 * w and b[1] > 0.9 * h:
            return _centre(b)
    return int(2476 * w / 2560), int(1410 * h / 1440)


def _field_below(label_box, shape, fallback):
    """A login text field: right-aligned label above it (USERNAME / PASSWORD).
    Recording: field centre 143 px left of the label's right edge, 19-22 px below it."""
    h, w = shape[:2]
    sx, sy = w / 2560, h / 1440
    if label_box is None:
        return int(fallback[0] * sx), int(fallback[1] * sy)
    return label_box[2] - int(143 * sx), label_box[3] + int(20 * sy)


class BootToGame(CleanWaypoints):
    """Inherits the screenshot/OCR/anomaly plumbing from the datapad skill."""
    name = "boot"

    @staticmethod
    def _entered_city(boxes):
        """The spawn line of the chat, 'You have entered <city>' (22 Nov: a crash between
        take-off and landing leaves the saved planet stale, and this line - re-sent at
        login - is the ground truth of where we woke up). The OCR splits chat lines across
        boxes, so the boxes are joined line by line (find_phrase's approach). Returns the
        city name or None."""
        lines, line = [], []
        for text, b in sorted(boxes, key=lambda tb: (tb[1][1], tb[1][0])):
            if line and b[1] - line[-1][1][1] > 8:
                lines.append(line)
                line = []
            line.append((text, b))
        if line:
            lines.append(line)
        for ln in lines:
            ln.sort(key=lambda tb: tb[1][0])
            joined = " ".join(t for t, _b in ln)
            i = joined.lower().find("entered")
            if i == -1:
                continue
            rest = joined[i + len("entered"):].strip(" .,;")
            words = rest.split()
            if words:
                return " ".join(words).rstrip(".,").strip()
        return None

    def __init__(self, runner, settings, sleep=time.sleep, clock=time.time):
        super().__init__(runner, settings, sleep)
        self.clock = clock

    @staticmethod
    def _dir():
        return ROOT / "data" / "live" / "boot"

    def _ocr(self):
        ocr = super()._ocr()
        if ocr is None:          # the HUD reader's EasyOCR isn't loaded: load our own
            if getattr(self, "_own_ocr", None) is None:
                import easyocr
                try:
                    self._own_ocr = easyocr.Reader(["en"], gpu=True, verbose=False)
                except Exception:
                    self._own_ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
            ocr = self._own_ocr
        return ocr

    # --- processes ---------------------------------------------------------------------
    def _display(self) -> str:
        return str(self.settings.raw.get("platform", {}).get("x_display") or ":2")

    def _display_up(self) -> bool:
        if sys.platform == "win32":
            return True
        return Path(f"/tmp/.X11-unix/X{self._display().lstrip(':')}").exists()

    @staticmethod
    def _running(pattern: str) -> bool:
        return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0

    @staticmethod
    def _controller_pids() -> list[int]:
        out = []
        for p in Path("/proc").glob("[0-9]*"):
            try:
                args = (p / "cmdline").read_bytes().decode(errors="replace").split("\0")
            except OSError:
                continue
            if "python" in args[0] and any(a.endswith("run_controller.py") for a in args[1:3]):
                out.append(int(p.name))
        return out

    def _client_pids(self) -> list[int]:
        """The game client's own processes: started as SWGEmu.exe, not merely mentioning it."""
        out = []
        for p in Path("/proc").glob("[0-9]*"):
            try:
                arg0 = (p / "cmdline").read_bytes().split(b"\0")[0].decode(errors="replace")
                comm = (p / "comm").read_text().strip()
            except OSError:
                continue
            if re.split(r"[\\/]", arg0)[-1].lower() == "swgemu.exe" or comm.lower() == "swgemu.exe":
                out.append(int(p.name))
        return out

    def _picture_is_dead(self, looks: int = 6, gap_s: float = 1.6) -> bool:
        """The same picture to the last pixel for eight seconds: a client that has hung or crashed."""
        s = getattr(self.runner, "screen", None)
        if not hasattr(s, "still_for"):
            return False
        for _ in range(looks):
            s.grab()
            if s.still_for() == 0.0 and _:
                return False
            self.sleep(gap_s)
        return s.still_for() >= 0.6 * looks * gap_s

    def _end_client(self, boxes) -> bool:
        """Get rid of a crashed client: the box's own Close button, and if that isn't enough, its process."""
        import os
        import signal
        btn = [b for t, b in boxes if t.strip(" .[]|").lower() == "close"]
        if btn:
            self.runner.keys.click(*_centre(btn[-1]))
        # the display goes down with the client: nothing of ours may hang on to it
        if hasattr(getattr(self.runner, "screen", None), "close"):
            self.runner.screen.close()
        for sig in (None, signal.SIGTERM, signal.SIGKILL):
            if sig is not None:
                for pid in self._client_pids():
                    print(f"[boot] ending the crashed client (pid {pid})")
                    try:
                        os.kill(pid, sig)
                    except OSError:
                        pass
            for _ in range(5):
                if not self._client_pids():
                    break
                self.sleep(1.0)
            else:
                continue
            for pid in self._controller_pids():        # (it still talks to the old display; run() starts another)
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            return True
        return False

    def _launch_game(self):
        d = self._dir()
        d.mkdir(parents=True, exist_ok=True)
        print("[boot] starting the game (scripts/linux/start_swg.sh)")
        log = open(d / "game.log", "a")
        subprocess.Popen(["bash", str(ROOT / "scripts" / "linux" / "start_swg.sh")],
                         stdout=log, stderr=log, start_new_session=True, cwd=str(ROOT))

    def _ensure_controller(self) -> bool:
        """The controller sends keys to the game's display, so it can only start once that
        display exists. Started detached: it outlives this run, as if started by hand."""
        if self._running("run_controller.py"):
            return True
        print("[boot] starting the key controller")
        log = open(self._dir() / "controller.log", "a")
        subprocess.Popen([sys.executable, str(ROOT / "scripts" / "run_controller.py")],
                         stdout=log, stderr=log, start_new_session=True, cwd=str(ROOT))
        self.sleep(2.0)
        return self._running("run_controller.py")

    # --- in game -----------------------------------------------------------------------
    def _hud_reads(self) -> bool:
        try:
            x, _, z = self.runner.hud.read_coords(self.runner.screen.grab())
            return x is not None and z is not None
        except Exception as e:
            # An exception is not a miss: all-None reads mean "nothing detected", a raised
            # exception means the reader itself failed (22 Nov: 86 CUDA OOMs were swallowed
            # as misses and boot timed out blind after 300 s). Log it, keep trying.
            print(f"[boot] HUD read failed ({type(e).__name__}): {str(e)[:120]}")
            return False

    # --- screens -----------------------------------------------------------------------
    def _ok_windowed(self, frame, boxes):
        """The 'could not run in windowed mode' box: OK sits centred under the message
        (recording: 14 px below the line, at the middle of the whole line)."""
        ok = next((b for t, b in boxes if t.strip(" .[]|") in ("ok", "0k")), None)
        if ok is not None:
            return _centre(ok)
        line = [b for t, b in boxes if "could not run" in t or "windowed mode" in t]
        y = max(b[3] for b in line)
        line = [b for t, b in boxes if abs(b[3] - y) < 20 and len(t) > 3]
        x0, x1 = min(b[0] for b in line), max(b[2] for b in line)
        return (x0 + x1) // 2, y + int(14 * frame.shape[0] / 1440)

    def _login(self, frame, boxes):
        keys = self.runner.keys
        user_xy = _field_below(find_text(boxes, "username"), frame.shape, (1272, 563))
        pass_xy = _field_below(find_text(boxes, "password"), frame.shape, (1272, 623))
        for xy, field in ((user_xy, "username"), (pass_xy, "password")):
            keys.click(*xy)
            self.sleep(0.3)
            for _ in range(self.clear_chars):          # whatever a failed attempt left there
                keys.press("BACKSPACE")
            keys.type_secret(field)
            self.sleep(0.3)
        keys.click(*_next_button(boxes, frame.shape))

    def _select_character(self, frame, boxes, want: str | None):
        """Make sure `want` is the selected character, then NEXT. Returns a reason on failure."""
        h, w = frame.shape[:2]
        # the selected character's name, large, bottom left of the screen
        shown = [t for t, b in boxes if b[0] < 0.4 * w and b[1] > 0.85 * h and len(_letters(t)) >= 4
                 and t.strip() not in ("exit",)]
        if want and not any(same_name(t, want) for t in shown):
            # pick its row in the table (small text: read an enlarged crop of the table)
            head = find_text(boxes, "available characters", "select a character")
            if head is None:
                return "character_table_not_found"
            rect = (int(0.37 * w), head[1], w, head[1] + int(330 * h / 1440))
            rows = [(t, b) for t, b in self._zoom_ocr(frame, 0, 0, scale=2.0, rect=rect) if same_name(t, want, 0.75)]
            if not rows:
                return "character_not_listed"
            self.runner.keys.click(*_centre(rows[0][1]))
            self.sleep(1.0)
            frame, boxes = self._look("char_selected")
            shown = [t for t, b in boxes if b[0] < 0.4 * w and b[1] > 0.85 * h]
            if not any(same_name(t, want) for t in shown):
                return "character_not_selected"
        self.runner.keys.click(*_next_button(boxes, frame.shape))
        return None

    # --- the loop ----------------------------------------------------------------------
    clear_chars = 32
    max_logins = 2
    max_crashes = 2
    in_game_reads = 2

    def run(self, state, character: str | None = None, launch: bool | None = None,
            timeout_s: float | None = None, **_) -> Result:
        cfg = self.settings.raw.get("boot", {})
        want = character or cfg.get("character")
        launch = cfg.get("launch", True) if launch is None else launch
        timeout_s = float(timeout_s or cfg.get("timeout_s", 300))
        d = self._dir()
        d.mkdir(parents=True, exist_ok=True)
        for f in d.glob("[0-9][0-9]_*"):
            f.unlink()
        self._step, self.anomalies = 0, []
        seen, logins, launched, hud_ok, crashes = [], 0, False, 0, 0
        t0 = self.clock()

        if not want:
            print("[boot] no boot.character in settings: taking whichever character is selected")

        while self.clock() - t0 < timeout_s:
            # 1. the game and its display
            if not self._display_up() or not self._running("SWGEmu.exe"):
                if not launch:
                    return Result("failed", "game_not_running")
                if not launched:
                    self._launch_game()
                    launched = True
                self.sleep(2.0)
                continue
            if not self._ensure_controller():
                self._anomaly("controller_wont_start")
                return Result("failed", "controller_wont_start", {"seen": seen})

            # 2. which screen
            frame, boxes = self._look("screen")
            screen = classify_screen(boxes)
            if screen == "other" and hud_ok + 1 >= self.in_game_reads and crashes == 0 and self._picture_is_dead():
                screen = "crashed"                          # hung, with no box to say so
            if screen == "crashed":
                crashes += 1
                self._anomaly("client_crashed", n=crashes)
                print("[boot] the game client has crashed: closing it")
                if crashes > self.max_crashes or not self._end_client(boxes):
                    return Result("failed", "client_wont_stay_up" if crashes > self.max_crashes else "crashed_client_wont_close",
                                  {"seen": seen})
                seen.append(screen)
                launched, hud_ok, logins = False, 0, 0
                t0 = self.clock()                           # a fresh start gets the full time
                self.sleep(3.0)
                continue
            if not seen or seen[-1] != screen:
                print(f"[boot] {screen}")
                seen.append(screen)

            if screen in ("other", "splash", "loading", "connecting"):
                # In the world, chat can contain words the other screens are known by
                # ("SWGEmu", "loading"), so the HUD decides, not the text.
                hud_ok = hud_ok + 1 if self._hud_reads() else 0
                if hud_ok >= self.in_game_reads:
                    entered = self._entered_city(boxes)
                    if entered:
                        print(f"[boot] the chat says 'You have entered {entered}'")
                    print("[boot] in the world")
                    # 24 Dec: a new character starts in mouse-look, where menu clicks only swing
                    # the camera round. Every menu skill needs the pointer.
                    from ...perception.mouse_mode import ensure_pointer_mode
                    try:
                        pointer = ensure_pointer_mode(self.runner.screen, self.runner.keys, self.sleep)
                    except Exception as e:  # noqa: BLE001 - never lose a good boot over this
                        print(f"[boot] mouse mode not checked: {type(e).__name__}: {e}")
                        pointer = None
                    return Result("ok", "", {"seen": seen, "seconds": round(self.clock() - t0, 1),
                                             "entered_city": entered,
                                             "pointer_mode": pointer,
                                             "hud_cpu_fallbacks": cpu_fallbacks()})
                self.sleep(1.5 if screen == "other" else 2.0)
                continue
            hud_ok = 0

            if screen == "windowed_dialog":
                self.runner.keys.click(*self._ok_windowed(frame, boxes))
                self.sleep(1.5)
            elif screen == "login_error":
                self._anomaly("login_error", text=[t for t, _ in boxes])
                return Result("failed", "login_error", {"seen": seen})
            elif screen == "login":
                if logins >= self.max_logins:
                    # back on the login screen after trying: the login didn't take
                    self._anomaly("login_repeated", logins=logins)
                    return Result("failed", "login_failed", {"seen": seen})
                logins += 1
                self._login(frame, boxes)
                self.sleep(3.0)
            elif screen == "char_select":
                why = self._select_character(frame, boxes, want)
                if why:
                    self._anomaly(why, character=want)
                    return Result("failed", why, {"seen": seen})
                self.sleep(5.0)

        self._anomaly("timeout", seen=seen)
        return Result("failed", "timeout", {"seen": seen})

    def _close(self, h):                  # nothing to close (the datapad version opens one)
        pass
