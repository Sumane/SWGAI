"""
Turn on the spot by so many degrees, and look on the radar that it really was that many.

25 Dec 2026: the skills (find, travel, deliver, chain) all turned by time alone: "60 degrees" was a
key held 1.4 s. On the way that came to anything from 20 to 90, and six of those are not a full look
round. The radar says which way he faces (perception/radar.py), so: turn, look, turn the rest.
Where the radar can't be read it is one timed turn, as before.
"""
from __future__ import annotations


def wrap(deg: float) -> float:
    """-180 .. 180"""
    return (deg + 180.0) % 360.0 - 180.0


def turn_by(keys, deg: float, *, rate: float = 42.0, facing=None, sleep=None, settle_s: float = 0.4,
            tol: float = 6.0, tries: int = 3) -> float | None:
    """deg > 0 = to the right (clockwise, as on a compass). Returns how many degrees he turned as
    the radar has it, or None if it couldn't be read. facing() -> bearing or None."""
    if abs(deg) < 1:
        return 0.0
    start = facing() if facing is not None else None
    held = abs(deg) / rate
    keys.tap("RIGHT" if deg > 0 else "LEFT", held)
    if sleep is not None:
        sleep(settle_s)
    if start is None:
        return None
    turned = None
    for _ in range(max(0, tries - 1)):
        now = facing()
        if now is None:
            return turned
        # which way round: the answer nearest to what was asked (a half turn may read as -170)
        turned = min((wrap(now - start) + k * 360.0 for k in (-1, 0, 1)), key=lambda t: abs(t - deg))
        left = deg - turned
        if abs(left) <= tol:
            return turned
        if abs(left) > abs(deg) + 30:
            # it went the other way: LEFT and RIGHT are the wrong way round for this character. That is
            # for turn_check to settle, not for a skill to guess at.
            return turned
        if held and abs(turned) >= 20:         # he just showed how fast he turns
            rate, held = max(15.0, min(150.0, abs(turned) / held)), 0.0
        keys.tap("RIGHT" if left > 0 else "LEFT", abs(left) / rate)
        if sleep is not None:
            sleep(settle_s)
    now = facing()
    if now is not None:
        turned = min((wrap(now - start) + k * 360.0 for k in (-1, 0, 1)), key=lambda t: abs(t - deg))
    return turned
