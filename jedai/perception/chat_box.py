"""
Is he typing? (25 Dec, deliver_20)

With the chat line open, every key he presses goes into it instead of the game: "S" to step back is a letter then, and the
Enter that opens the line for the next command closes it ("/find clear" was said out loud). It had stayed open when the run
before was stopped, and nobody looked. The line shows it: a yellow cursor, 2 pixels wide and 13 high, that blinks, and what
has been typed. At 2560x1440, the size the client runs at.
"""
from __future__ import annotations

import time

import numpy as np

SIZE = (1440, 2560)
X0, X1, Y0, Y1 = 638, 1846, 1407, 1424                  # inside the input line, right of its "Spatial" button


def _line(frame):
    c = frame[Y0:Y1, X0:X1].astype(np.int16)
    return c[..., 0], c[..., 1], c[..., 2]


def cursor(frame) -> bool:
    """The yellow bar in the input line."""
    if frame is None or frame.shape[:2] != SIZE:
        return False
    b, g, r = _line(frame)
    n = ((g > 200) & (r > 150) & (g - b > 55)).sum(axis=0)
    tall = np.nonzero(n >= 10)[0]
    # a narrow bar and nothing yellow beside it: a yellow scene behind the glass is wider
    return bool(1 <= len(tall) <= 4 and tall[-1] - tall[0] <= 3 and int((n >= 3).sum()) <= 8)


def is_open(grab, sleep=time.sleep, looks: int = 5, every_s: float = 0.15) -> bool:
    """Looks a few times, because the cursor blinks."""
    for i in range(looks):
        if i:
            sleep(every_s)
        frame = grab()
        if frame is None or frame.shape[:2] != SIZE:
            return False
        if cursor(frame):
            return True
    return False


def close(grab, keys, sleep=time.sleep, tries: int = 3, log=print) -> bool | None:
    """Closes the input line when it is open. True = it was open and is closed now, False = it was not open,
    None = it doesn't close. With ESC: Enter leaves an EMPTY line open, the cursor blinks on (pictures of 25 Dec, 17:52),
    ESC shuts it at once. Pressed only while the cursor is seen: with the line shut, ESC opens the game's menu."""
    for i in range(tries):
        if not is_open(grab, sleep):
            return i > 0
        log("[chat] the chat line is open and takes his keys: closing it (ESC)")
        keys.press("ESC")
        sleep(0.4)
    return None if is_open(grab, sleep) else True
