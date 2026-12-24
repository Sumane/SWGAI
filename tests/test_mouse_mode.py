"""Pointer mode or mouse-look, read off the radar's frame (24 Dec). The strips are real screenshots."""
from pathlib import Path

import numpy as np
import pytest

from jedai.perception.mouse_mode import ensure_pointer_mode, pointer_mode

STRIPS = np.load(Path(__file__).parent / "mouse_mode_strips.npz")


def frame(name, scale=1):
    f = np.zeros((720, 1280, 3), np.uint8)
    f[628:720, 0:100] = STRIPS[name]
    return np.repeat(np.repeat(f, scale, 0), scale, 1)


@pytest.mark.parametrize("scale", [1, 2])
@pytest.mark.parametrize("layout", ["default", "marc"])
def test_reads_the_mode(layout, scale):
    assert pointer_mode(frame(f"pointer_{layout}", scale)) is True
    assert pointer_mode(frame(f"look_{layout}", scale)) is False


def test_no_hud_no_answer():
    assert pointer_mode(np.zeros((720, 1280, 3), np.uint8)) is None


class Client:
    def __init__(self, mode, alt_works=True):
        self.mode, self.alt_works, self.pressed = mode, alt_works, []

    def grab(self):
        return frame(f"{self.mode}_marc")

    def press(self, k):
        self.pressed.append(k)
        if self.alt_works:
            self.mode = {"look": "pointer", "pointer": "look"}[self.mode]


def run(c):
    return ensure_pointer_mode(c, c, sleep=lambda s: None, log=lambda m: None)


def test_switches_only_when_needed():
    c = Client("pointer")
    assert run(c) is True and c.pressed == []
    c = Client("look")
    assert run(c) is True and c.pressed == ["ALT"] and c.mode == "pointer"


def test_puts_it_back_if_it_does_not_help():
    c = Client("look", alt_works=False)
    assert run(c) is False and c.pressed == ["ALT", "ALT"]
