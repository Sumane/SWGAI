"""
Turning with the mouse (25 Dec).

Of the time he walks, 39% went on turning: a held key turns him 37 to 42 degrees a second. In the game's mouse-look
mode the mouse turns him, and 300 pixels to the side are 25 degrees in 0.15 s (tools/mouse_mode.py, live). ALT switches
between that mode and the pointer (perception/mouse_mode.py tells them apart). Windows want the pointer. So:
mouse-look while he walks, the pointer back as soon as he stops.

How far he turns for a pixel depends on two sliders (sensitivity, dead zone), so it is measured at the start of a walk
and again with every turn, and the radar has the last word on every turn. If the radar can't be read, the mode can't be
seen or the mouse doesn't turn him, everything stays with the keys.
"""

from __future__ import annotations

import time

import numpy as np

from ..perception.mouse_mode import pointer_mode
from .turning import wrap


class MouseLook:
    """runner: anything with screen.grab(), keys (press, mouse_turn) and true bearings from facing()."""

    def __init__(self, runner, cfg):
        self.r, self.cfg = runner, cfg
        self.on = False                                 # mouse-look is on and the mouse turns him
        self.deg_px, self.dead_px = float(cfg.get("mouse_deg_px", 0.12)), float(cfg.get("mouse_dead_px", 90.0))
        self.failed = 0
        self._seen, self._first = [], []                # (pixels, degrees) of the last turns
        self.why = ""

    def _facing(self):
        return self.r.facing()

    def _mode(self, look: bool) -> bool:
        """Get into mouse-look (or out of it). True if the picture says so."""
        for _ in range(3):
            pointer = pointer_mode(self.r.screen.grab())        # (by the frame round the radar: on any background)
            if pointer is None:
                return False
            if pointer != look:
                return True
            self.r.keys.press("alt")
            # 25 Dec, deliver_20: on a busy PC the switch came later than the 0.4 s it was given. He pressed again, and
            # walked in mouse-look with everybody thinking the pointer was on. So: look until it has switched.
            t0 = time.time()
            while time.time() - t0 < 2.0:
                time.sleep(0.2)
                if pointer_mode(self.r.screen.grab()) is (not look):
                    return True
        return pointer_mode(self.r.screen.grab()) is (not look)

    def start(self) -> bool:
        """At the start of a walk: mouse-look on, and does the mouse turn him? A turn each way, some 30 degrees."""
        self.on = False
        if not self.cfg.get("mouse_turn", True) or not hasattr(self.r.keys, "mouse_turn") or self._facing() is None:
            return False
        if not self._mode(True):
            self.why = "mouse-look not seen"
            self.stop()
            return False
        self.on, self.failed = True, 0
        for deg in (30.0, -30.0):
            got = self.turn(deg, tries=5)
            if got is None or abs(got - deg) > 12.0:
                self.why = f"asked for {deg:.0f} degrees, got {'nothing to read' if got is None else round(got)}"
                self.stop()
                return False
        return True

    def stop(self) -> None:
        """The pointer back, for the windows."""
        self.on = False
        if hasattr(self.r.keys, "mouse_turn") and self.cfg.get("mouse_turn", True):
            self._mode(False)

    def px(self, deg: float) -> int:
        return int(round((abs(deg) / self.deg_px + self.dead_px) * (1 if deg > 0 else -1)))

    def nudge(self, deg: float) -> None:
        """While he runs: turn, don't wait, don't look (the next picture tells)."""
        if abs(deg) >= 1.0:
            self.r.keys.mouse_turn(self.px(deg))

    def turn(self, deg: float, tol: float = 4.0, tries: int = 3):
        """deg > 0 = to the right. Returns how far he turned by the radar (None: it couldn't be read)."""
        if abs(deg) < 1.0:
            return 0.0
        start = self._facing()
        turned = None
        for i in range(tries):
            left = deg if turned is None else deg - turned
            if abs(left) <= tol:
                break
            before, px = turned or 0.0, self.px(left)
            self.r.keys.mouse_turn(px)
            time.sleep(float(self.cfg.get("mouse_settle_s", 0.12)))
            now = self._settled()
            if start is None or now is None:
                break
            # (which way round: the answer nearest to what was asked)
            turned = min((wrap(now - start) + k * 360.0 for k in (-1, 0, 1)), key=lambda t: abs(t - deg))
            step = turned - before
            if step * left > 0 and abs(step) >= 4.0:
                self._learn(abs(px), abs(step))
        if turned is not None:
            self.failed = self.failed + 1 if abs(deg) >= 15.0 and abs(turned) < 0.3 * abs(deg) else 0
            if self.failed >= 2 and self.on:
                # (a window took the mouse, somebody pressed ALT): once more into the mode, else back to the keys
                self.failed = 0
                self.on = self._mode(True)
                print(f"\n[mouse] he doesn't turn with the mouse: {'mouse-look was off, on again' if self.on else 'the keys turn him again'}")
        return turned

    def _learn(self, px: int, deg: float) -> None:
        """Degrees = deg_px x (pixels - dead_px), fitted to the last dozen turns (and, faintly, to what he began with)."""
        if not self._seen:
            self._first = [(p, self.deg_px * (p - self.dead_px)) for p in (200.0, 800.0)]
        self._seen = (self._seen + [(float(px), float(deg))])[-12:]
        p, d = np.array(self._first + self._seen).T
        w = np.r_[0.05, 0.05, np.ones(len(self._seen))]
        a, b = np.polyfit(p, d, 1, w=w)
        if 0.02 <= a <= 0.6:
            self.deg_px, self.dead_px = float(a), float(min(300.0, max(0.0, -b / a)))

    def _settled(self, limit: float = 0.35):
        """The bearing once two looks agree (the turn runs on a little after the mouse has stopped)."""
        t0, last = time.time(), self._facing()
        while time.time() - t0 < limit:
            now = self._facing()
            if now is None or (last is not None and abs(wrap(now - last)) < 1.0):
                return now if now is not None else last
            last = now
        return last
