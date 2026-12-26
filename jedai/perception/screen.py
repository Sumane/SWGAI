"""Screen capture and safe cropping."""

from __future__ import annotations

import time
import zlib

import cv2
import numpy as np


class Screen:
    """
    Grabs frames from one monitor as BGR numpy arrays.
    On Linux `display` picks the X display (e.g. ":2", the game's own window).
    """

    SMALL_W = 1000                          # no game window of ours is narrower

    def __init__(self, monitor_index: int, display: str | None = None):
        self.monitor_index = monitor_index
        self.display = display
        self._sct = None
        self._seen = None                  # (fingerprint, first seen, last seen) of the present picture

    @classmethod
    def from_settings(cls, settings):
        from ..platform_io import capture_display
        return cls(settings.monitor_index, capture_display(settings))

    def _mss(self):
        if self._sct is None:
            import mss  # imported here so offline tools/tests don't need it
            self._sct = mss.mss(display=self.display) if self.display else mss.mss()
        return self._sct

    def grab(self) -> np.ndarray:
        sct = self._mss()
        mons = sct.monitors
        if self.monitor_index >= len(mons):
            raise RuntimeError(f"screen.monitor_index {self.monitor_index} doesn't exist; "
                               f"this display has monitors 1..{len(mons) - 1}")
        frame = cv2.cvtColor(np.array(sct.grab(mons[self.monitor_index])), cv2.COLOR_BGRA2BGR)
        self.note(frame)
        if frame.shape[1] < self.SMALL_W and self.display:
            # 26 Dec: opened while the game's display was still 640x480; mss keeps the size it measured first, so for five
            # minutes boot saw the top left corner of the login screen. Measure again at the next look.
            try:
                sct.close()
            except Exception:  # noqa: BLE001 - gone is gone
                pass
            self._sct = None
        return frame

    def close(self) -> None:
        """Let go of the display (the next grab opens it again). Before the game's display goes down with a
        crashed client: Xlib ends the whole program when a display it holds disappears."""
        sct, self._sct, self._seen = self._sct, None, None
        if sct is not None:
            try:
                sct.close()
            except Exception:  # noqa: BLE001 - gone is gone
                pass

    def note(self, frame, now: float | None = None) -> None:
        now = time.time() if now is None else now
        mark = zlib.crc32(np.ascontiguousarray(frame[::8, ::8]).tobytes())
        first = self._seen[1] if self._seen is not None and self._seen[0] == mark else now
        self._seen = (mark, first, now)

    def still_for(self) -> float:
        """
        How long every grab has shown exactly the same picture, in seconds. A running game never does that for
        long: he breathes, people walk about. 25 Dec 02:47: the client crashed on the way to the shuttle, its last
        picture stayed up with the coordinates on it, and he "walked" against it for five minutes, nine bumps.
        """
        return 0.0 if self._seen is None else self._seen[2] - self._seen[1]


def safe_crop(img, x1, y1, x2, y2):
    """Crop clamped to the image. Returns None if the crop is empty."""
    if img is None:
        return None
    h, w = img.shape[:2]
    x1, y1 = max(0, int(x1)), max(0, int(y1))
    x2, y2 = min(w, int(x2)), min(h, int(y2))
    crop = img[y1:y2, x1:x2]
    return crop if crop.size > 0 else None
