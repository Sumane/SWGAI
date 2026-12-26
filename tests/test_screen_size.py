"""26 Dec: the grabber opened the display while it was 640x480 and never looked at its size again."""
import numpy as np

from jedai.perception.screen import Screen


def test_a_display_that_grows_is_measured_again(monkeypatch):
    size, opened = [480, 640], []

    class Sct:
        def __init__(self):
            opened.append(tuple(size))
            self.h, self.w = size
            self.monitors = [None, {"h": self.h, "w": self.w}]

        def grab(self, m):
            return np.zeros((m["h"], m["w"], 4), np.uint8)

        def close(self):
            pass
    s = Screen(1, ":2")
    monkeypatch.setattr(s, "_mss", lambda: setattr(s, "_sct", s._sct or Sct()) or s._sct)
    assert s.grab().shape[:2] == (480, 640)
    size[:] = [1440, 2560]
    assert s.grab().shape[:2] == (1440, 2560) and s.grab().shape[:2] == (1440, 2560)
    assert len(opened) == 2                     # once it's big it stays open
