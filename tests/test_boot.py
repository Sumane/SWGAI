"""boot: screen classification from OCR, and the loop from launch to the world.
OCR texts are taken from Marc's recording (data/captures/2026-11-20_085727_boot)."""

import numpy as np

from jedai.harness.skills.boot import BootToGame, classify_screen, same_name


def B(*texts_and_boxes):
    return [(t, b) for t, b in texts_and_boxes]


DIALOG = B(("119798", [2501, 15, 2559, 31]), ("the application could not run", [901, 699, 1093, 717]),
           ("windowed mode because the desktop resolution is smaller than the game resolution_", [1111, 701, 1663, 715]))
SPLASH = B(("sony", [0, 0, 1, 1]), ("online", [0, 0, 1, 1]), ("entertainment", [0, 0, 1, 1]))
SPLASH2 = B(("swcemmu", [0, 0, 1, 1]))
LOGIN = B(("log in", [1129, 503, 1177, 517]), ("username", [1356, 530, 1415, 544]),
          ("password", [1353, 587, 1417, 601]), ("back", [65, 1403, 103, 1417]), ("next", [2457, 1403, 2495, 1417]))
CONNECTING = LOGIN[:3] + B(("the connection to the login server is now open_.", [1125, 685, 1447, 701]),
                           ("cancel", [1261, 739, 1297, 751]), ("nest", [2459, 1403, 2495, 1417]))
CHARS = B(("select a character", [1239, 31, 1383, 45]), ("available characters", [1797, 53, 1957, 67]),
          ("sumane lant", [1240, 108, 1308, 116]), ("core3", [1708, 108, 1736, 116]),
          ("sumane larif", [449, 1354, 582, 1379]), ("exit", [69, 1395, 99, 1409]),
          ("next", [2457, 1403, 2497, 1417]))
LOADING = B(("publish 10: rise of galaxies", [1537, 481, 1759, 497]), ("shrouded in darkness", [0, 0, 1, 1]))
WORLD = B(("sumane larif", [27, 3, 95, 15]), ("mission", [0, 0, 1, 1]), ("system message", [0, 0, 1, 1]),
          ("active waypoint has been", [0, 0, 1, 1]), ("theed", [0, 0, 1, 1]))


def test_classify_recorded_screens():
    assert classify_screen(DIALOG) == "windowed_dialog"
    assert classify_screen(SPLASH) == "splash"
    assert classify_screen(SPLASH2) == "splash"
    assert classify_screen(LOGIN) == "login"
    assert classify_screen(CONNECTING) == "connecting"
    assert classify_screen(CHARS) == "char_select"
    assert classify_screen(LOADING) == "loading"
    assert classify_screen(WORLD) == "other"
    assert classify_screen(LOGIN + B(("invalid username or password", [0, 0, 1, 1]))) == "login_error"


def test_same_name_tolerates_ocr():
    assert same_name("sumane larif", "Sumane Larif")
    assert same_name("sumane lant", "Sumane Larif", 0.75)
    assert not same_name("exit", "Sumane Larif")


class Keys:
    def __init__(self):
        self.calls = []

    def click(self, x, y, button="left"):
        self.calls.append(("click", x, y))

    def press(self, k):
        self.calls.append(("press", k))

    def type_secret(self, field):
        self.calls.append(("secret", field))


class Runner:
    def __init__(self):
        self.keys = Keys()
        self.hud = None


class Settings:
    raw = {"boot": {"character": "Sumane Larif"}}


def _skill(screens, monkeypatch, tmp_path):
    sk = BootToGame(Runner(), Settings(), sleep=lambda s: None, clock=iter(range(0, 10_000, 1)).__next__)
    frame = np.zeros((1440, 2560, 3), np.uint8)
    seq = iter(screens)
    current = {"s": None}

    def look(label="look"):
        current["s"] = next(seq)
        return frame, current["s"]
    monkeypatch.setattr(sk, "_look", look)
    monkeypatch.setattr(sk, "_dir", lambda: tmp_path)
    monkeypatch.setattr(sk, "_display_up", lambda: True)
    monkeypatch.setattr(sk, "_running", lambda p: True)
    monkeypatch.setattr(sk, "_ensure_controller", lambda: True)
    monkeypatch.setattr(sk, "_hud_reads", lambda: current["s"] is WORLD)
    monkeypatch.setattr(sk, "_anomaly", lambda reason, **i: sk.anomalies.append(reason))
    sk.clear_chars = 2
    return sk


def test_boot_runs_through_every_screen(monkeypatch, tmp_path):
    screens = [DIALOG, SPLASH, SPLASH2, LOGIN, CONNECTING, CHARS, LOADING, LOADING, WORLD, WORLD]
    sk = _skill(screens, monkeypatch, tmp_path)
    res = sk.run(state=None)
    assert res.ok, res
    assert res.data["seen"] == ["windowed_dialog", "splash", "login", "connecting", "char_select", "loading", "other"]
    calls = sk.runner.keys.calls
    # the OK under the dialog's message: the middle of the whole line, just below it (Marc clicked 1280, 731)
    assert calls[0][0] == "click" and abs(calls[0][1] - 1282) < 10 and abs(calls[0][2] - 731) < 6
    # username then password, typed by the controller; this code only names the field
    assert [c for c in calls if c[0] == "secret"] == [("secret", "username"), ("secret", "password")]
    user_click = calls[calls.index(("secret", "username")) - 3]
    assert user_click[0] == "click" and abs(user_click[1] - 1272) < 6 and abs(user_click[2] - 564) < 6
    # NEXT clicked on the login and the character screens
    assert sum(1 for c in calls if c[0] == "click" and c[1] > 2400 and c[2] > 1390) == 2


def test_back_on_login_after_two_tries_fails(monkeypatch, tmp_path):
    sk = _skill([LOGIN, CONNECTING, LOGIN, CONNECTING, LOGIN], monkeypatch, tmp_path)
    res = sk.run(state=None)
    assert not res.ok and res.reason == "login_failed"
    assert "login_repeated" in sk.anomalies


def test_wrong_character_not_listed(monkeypatch, tmp_path):
    sk = _skill([CHARS], monkeypatch, tmp_path)
    monkeypatch.setattr(sk, "_zoom_ocr", lambda *a, **k: [("someone else", [1240, 108, 1308, 116])])
    res = sk.run(state=None, character="Kaelen Vos")
    assert not res.ok and res.reason == "character_not_listed"


def test_hud_reads_logs_a_reader_error_instead_of_swallowing_it(capsys):
    """22 Nov: a RAISED HUD read is not a miss. 86 swallowed CUDA OOMs read as 'nothing
    detected' and boot timed out blind after 300 s (anomaly 20261122_110212_boot_timeout).
    The error must be printed, and the read must still count as a failed (not crashed) try."""
    sk = BootToGame(Runner(), Settings(), sleep=lambda s: None, clock=iter(range(0, 10_000, 1)).__next__)

    class Hud:
        def read_coords(self, frame):
            raise RuntimeError("CUDA error: out of memory")

    class Screen:
        def grab(self):
            return np.zeros((1440, 2560, 3), np.uint8)

    sk.runner.hud = Hud()
    sk.runner.screen = Screen()
    assert sk._hud_reads() is False
    out = capsys.readouterr().out
    assert "HUD read failed" in out and "CUDA error" in out
