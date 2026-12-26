"""
Feeling along a wall (25 Dec).

In a closed place he tried a wall one gap after the other: into it, a step back, a turn, four metres along, into it again,
15 seconds each. deliver_11 went on like that for 20 minutes in a building at Kaadara. But the game lets him slide: pushed
into a wall at an angle he runs on along it (212 stretches of his walks: 4 m a second at 15 to 60 degrees). So when D* wants
through the same wall a bit further on, he turns until he pushes into it at a slant and runs. Where there is a gap the push
takes him in; where there is none every metre of the wall is written down on the way.

feel_along(nav, pos, into, plan) does one go and says how it ended:
    "gap"     he is through, or the wall has ended
    "corner"  something in front as well
    "plan"    D* would rather do something else now
    "end"     the time was up
    None      he never got going
"""
from __future__ import annotations

import math
import time

SLANT = 25.0                    # degrees into the wall
LOOKS_S = 0.05


def _unit(x, z):
    d = math.hypot(x, z)
    return (x / d, z / d) if d > 1e-9 else (0.0, 0.0)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _turn(a, b) -> float:
    """Degrees from direction a to direction b, counter-clockwise."""
    return math.degrees(math.atan2(a[0] * b[1] - a[1] * b[0], _dot(a, b)))


class Wall:
    """
    The wall he slides along. w = the way he runs along it, n = into it. Where he goes tells which: held at a slant and
    running on along the wall his track is off the way he faces; where they agree nothing holds him.
    """
    SPAN, SLIP = 3.5, 13.0          # metres of track to judge by (positions are whole metres), degrees off = held
    STEADY, LAG_S = 7.0, 0.35       # only a stretch on which he didn't turn says anything, and the numbers under the
                                    # radar are up to 0.3 s behind him

    def __init__(self, into, along):
        self.n, self.w = into, along
        self.track, self.held, self.free = [], [], 0        # [(place, heading, when)], places where the wall held him
        self.faced, self.turned = None, 0.0                 # the heading he has kept since then

    def look(self, h, now):
        """Every look at the compass."""
        if self.faced is None or abs(_turn(self.faced, h)) > self.STEADY:
            self.faced, self.turned = h, now

    def add(self, p, h, now=None):
        """A new place. True: the wall holds him; False: nothing does; None: can't tell yet."""
        now = time.time() if now is None else now
        self.look(h, now)
        self.track.append(((float(p[0]), float(p[1])), h, now))
        far = next((k for k in range(len(self.track) - 2, -1, -1)
                    if math.dist(self.track[k][0], p) >= self.SPAN), None)
        if far is None or self.track[far][2] < self.turned + self.LAG_S:
            return None
        a = self.track[far][0]
        way = _unit(p[0] - a[0], p[1] - a[1])
        faces = _unit(sum(q[1][0] for q in self.track[far:]), sum(q[1][1] for q in self.track[far:]))
        slip = abs(_turn(faces, way))
        if slip < self.SLIP or slip > 80.0:
            self.free += 1
            self._sure = 0
            return False
        self.free = 0
        # held from here to where he is now: that says something about the beginning of the stretch, not yet about its end
        self.held += [q[0] for q in self.track[self._sure:far + 1]] if self._sure and far - self._sure < 6 else [a]
        self._sure = far + 1
        self._fit(way)
        return True

    _sure = 0

    def to_the_end(self):
        """He ran into something with the wall still beside him: the last stretch was wall as well."""
        if self._sure and not self.free:
            self.held += [q[0] for q in self.track[self._sure:]]

    def _fit(self, way):
        k = len(self.held)
        w = way
        if k >= 4 and math.dist(self.held[0], self.held[-1]) >= 4.0:
            mx, mz = sum(p[0] for p in self.held) / k, sum(p[1] for p in self.held) / k
            xx, zz = sum((p[0] - mx) ** 2 for p in self.held), sum((p[1] - mz) ** 2 for p in self.held)
            a = 0.5 * math.atan2(2 * sum((p[0] - mx) * (p[1] - mz) for p in self.held), xx - zz)
            w = (math.cos(a), math.sin(a))
            if _dot(w, way) < 0:
                w = (-w[0], -w[1])
            if abs(_turn(w, way)) > 30.0:               # the wall bends: the last bit counts
                w, self.held = way, self.held[-3:]
        n = (-w[1], w[0])
        self.w, self.n = w, (n if _dot(n, self.n) > 0 else (-n[0], -n[1]))


def feel_along(nav, pos, into, side, still_wanted, max_s: float = 12.0, slant: float = SLANT, aim: bool = False,
               free_m: float = 0.0):
    """
    side: +1 = he runs to the right of `into` (as he sees it), -1 to the left.
    still_wanted(p, wall): does D* still want through this wall further on? Asked every two metres.
    slant: how steeply he looks for the wall before he feels it; aim: turn by the compass (he isn't facing `into`);
    free_m: without a wall he goes on this far before he calls it a gap (Hand).
    Returns (how it ended, where he is, the wall).
    """
    r, look, sign = nav.r, nav.r.mouse_look, int(nav.cfg.get("right_turn_sign", -1))
    into = _unit(*into)
    wall, keys = Wall(into, nav._rot(into, side * sign * 90.0)), r.keys
    keys.stop_movement()
    keys.key_up("FORWARD")
    h0 = r.true_heading() if aim else None
    look.turn(side * (90.0 - slant) if h0 is None else _turn(h0, nav._rot(into, side * sign * (90.0 - slant))) * sign)
    keys.key_down("FORWARD")
    t0 = t_moved = time.time()
    last = start = asked = pos
    more, how, told = 0, "end", set()
    try:
        while time.time() - t0 < max_s:
            if r.should_stop():
                break
            time.sleep(LOOKS_S)
            p, h, now = r.read_position(), r.true_heading(), time.time()
            if p is None or h is None:
                continue
            nav.face(h)
            wall.look(h, now)
            if math.dist(p, last) >= 0.9:
                nav._record_passes([last, p])
                wall.add(p, h, now)
                last, t_moved = p, now
                for q in wall.held:                              # what is beside him there, on the wall's side, is wall
                    if q not in told:
                        told.add(q)
                        nav._blame_step(q, wall.n, 1.0, why="felt")
                if wall.free >= (2 if wall.held else 3) and math.dist(p, start) >= (0.0 if wall.held else free_m):
                    how = "gap"
                    break
            elif now - t_moved > (0.9 if last == start else 0.7):
                if math.dist(p, start) < 1.5 and more < 2:       # too steep: he stands. A bit further round
                    more += 1
                    look.turn(side * 25.0)
                    t_moved = time.time()
                    continue
                how = "corner" if math.dist(p, start) >= 1.5 else None
                break
            want = nav._rot(wall.w, -side * sign * (SLANT if wall.held else slant))        # along the wall as it turned out to be, slanting into it
            off = _turn(h, want) * sign
            if abs(off) > 9.0:
                look.nudge(max(-40.0, min(40.0, off)))
            if math.dist(p, asked) >= 2.0 and wall.held:
                asked = p
                if not still_wanted(p, wall):
                    how = "plan"
                    break
    finally:
        keys.key_up("FORWARD")
    here = r.read_position() or last
    if how == "corner":
        nav._blame_step(here, wall.w, 1.0, why="felt")
        wall.to_the_end()
        for q in wall.held:
            if q not in told:
                told.add(q)
                nav._blame_step(q, wall.n, 1.0, why="felt")
    nav.note_idle(0.2)
    nav._ev("felt", pos=here, frm=start, how=how, metres=round(math.dist(start, here), 1), secs=round(time.time() - t0, 1),
            wall=round(math.degrees(math.atan2(wall.w[0], wall.w[1])) % 180.0), held=len(told), side=side)
    return how, here, wall


class Hand:
    """
    One hand on the wall (26 Dec, Bestine: 40 minutes in the landing yard of a starport. The way out was on the side away from
    where he wanted to go; he crossed the ticket hall twice, 35 m from the door, and turned back). Bumping into things without
    getting nearer means he is inside something. Then no guessing: along the wall, always the same hand on it, round every
    corner and through every opening, until the way to the goal is free and he is nearer to it than where he began. That
    leaves any room whose door is in its outer wall, known or not. One leg at a time: between them the runner looks after
    the rest (danger, arrival).
    """
    NEARER_M, CLEAR_M, LOOK_M = 2.0, 1.6, 25.0

    def __init__(self, pos, into, side, goal, now, best=None):
        self.start, self.into, self.side, self.goal = pos, _unit(*into), side, goal
        # (nearer than he has ever been on this walk: against the west wall of a yard he was near, and it was no way out)
        self.hit_m, self.began = min(math.dist(pos, goal), 1e9 if best is None else best), now
        self.best = self.hit_m
        self.walls, self.metres, self.away = [], 0.0, 0.0
        self.empty, self.stood, self.legs = 0, 0, 0
        self.seek = self.bend = self.round = False

    def free_way(self, p, n) -> bool:
        """Nearer than where he began, and nothing he has felt between him and the goal."""
        d = math.dist(p, self.goal)
        if d > self.hit_m - self.NEARER_M:
            return False
        g = _unit(self.goal[0] - p[0], self.goal[1] - p[1])
        if n is not None and _dot(n, g) > 0.2:
            return False
        for q in self.walls:
            v = (q[0] - p[0], q[1] - p[1])
            t = _dot(v, g)
            if 0.0 < t < min(d, self.LOOK_M) and abs(v[0] * g[1] - v[1] * g[0]) < self.CLEAR_M:
                return False
        return True

    def leg(self, nav, pos):
        """One stretch. Returns (where he is, None or why it is over: "free", "round", "lost", "stands")."""
        sign = int(nav.cfg.get("right_turn_sign", -1))
        got, bent, self.bend = [0], self.bend, False

        def on(p, wall):
            self.walls += wall.held[got[0]:]
            got[0] = len(wall.held)
            self.away = max(self.away, math.dist(p, self.start))
            self.round = self.away > 12.0 and math.dist(p, self.start) < 4.0
            self.best = min(self.best, math.dist(p, self.goal))
            return not self.round and not self.free_way(p, wall.n)
        how, here, wall = feel_along(nav, pos, self.into, self.side, on, slant=SLANT if bent or not self.seek else 60.0,
                                     aim=True, free_m=5.0 if bent else 14.0 if self.seek else 0.0)
        self.legs += 1
        self.walls += wall.held[got[0]:] if len(wall.held) > got[0] else []
        self.metres += math.dist(pos, here)
        self.away = max(self.away, math.dist(here, self.start))
        back = (-wall.w[0], -wall.w[1])
        self.stood = self.stood + 1 if how is None else 0
        self.empty = self.empty + 1 if how == "gap" and not wall.held else 0
        self.seek = how == "gap"
        self.round = self.round or self.away > 12.0 and math.dist(here, self.start) < 4.0
        if self.round:
            return here, "round"
        if how == "plan" or (how != "corner" and self.free_way(here, None if how == "gap" else wall.n)):
            return here, "free"
        if self.empty >= 4:
            return here, "lost"
        if self.stood >= 4:
            return here, "stands"
        if how == "gap":
            # it may only bend away from him: first a bit more towards it; nothing there: round the edge, the same hand on it
            self.bend = bool(wall.held)
            self.into = nav._rot(wall.n, -self.side * sign * 40.0) if self.bend else \
                nav._rot(wall.n, -self.side * sign * 50.0) if bent else back
        elif how == "corner":
            self.walls.append((here[0] + wall.w[0], here[1] + wall.w[1]))
            self.into = wall.w
        elif how is None:
            self.walls.append((here[0] + self.into[0], here[1] + self.into[1]))
            self.into = nav._rot(self.into, self.side * sign * 45.0)
        else:
            self.into = wall.n
        return here, None
