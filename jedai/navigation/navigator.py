"""
Navigator: the D*-first movement state machine (v0.20 logic, reorganised).

States:
  MOVING        — D* steers. Speed below stop_speed_ratio for stop_debounce
                  ticks -> RECALIBRATING.
  RECALIBRATING — Try neighbouring cells in D* score order. Each attempt
                  marks the cell CLEAR or BLOCKED. Success -> MOVING.
                  All fail -> the runner does an explore sweep.
  EXPLORING     — Cross exploration, run once at startup by the runner.

Target estimation (target_estimator.py):
  Every few metres the bot records (position, waypoint distance, arrow). The
  distances are circles round the target; as the bot moves they intersect at
  it. The arrow only says which 45° sector the target is in. The estimate is
  refined on every reading and D* is pointed at it once the geometry pins it
  down (estimator.confident()). Before that the bot follows the arrow.

  FIX: v0.20 projected   target = position + heading * distance   once, when
  the arrow first read N. N means anywhere within ±22.5°, which at 3 km is up
  to ±1100 m sideways, and the estimate was never refreshed because the arrow
  then stopped reading N. D* drove to that wrong point: "navigating away from
  the target".

Mounted vs on foot:
  CLEAR is recorded whether mounted or not: a cell the bot drove through is
  clear. BLOCKED is only recorded on foot: a vehicle takes metres to stop and
  slides along walls, so it can't tell which cell stopped it. If the bot gets
  stuck twice in the same place while mounted, tick() returns "DISMOUNT"; on
  foot, blocked cells are confirmed and D* plans around them.

The navigator talks to the game only through `runner`, which must provide:
    runner.keys            KeyClient (key_down, key_up, tap, stop_movement)
    runner.read_position() -> (x, z) or None   (grabs a frame)
    runner.read_target_distance() -> int or None   (grabs a frame)
    runner.db, runner.planner, runner.planner_active (bool attribute)
    runner.planet, runner.should_stop()
"""

from __future__ import annotations

import math
import time
from collections import deque

from .grid_db import BLOCKED, CLEAR, SUSPECT, UNEXPLORED

# 29 Nov: bumps for this session (one script run, all its legs), keyed by (planet, D* resolution):
# {"t0": session start, "n": {node: bumps}, "walked": {nodes walked}}. Shared with every planner
# (planner.set_bumps), so a new leg or a layer switch keeps what the bot has already hit.
_SESSION = {}


def session_bumps(planet, resolution):
    key = (planet, resolution)
    if key not in _SESSION:
        _SESSION[key] = {"t0": time.time(), "n": {}, "walked": set()}
    return _SESSION[key]


def reset_session_bumps():
    _SESSION.clear()
from .wall_feel import feel_along
from .target_estimator import ARROW_DEG, Exact, TargetEstimator


class Navigator:
    MOVING = "MOVING"
    RECALIBRATING = "RECALIBRATING"
    EXPLORING = "EXPLORING"

    def __init__(self, runner, cfg: dict):
        self.r = runner
        self.cfg = cfg
        self.cell = float(cfg["cell_size"])
        self.reset()

    # ------------------------------------------------------------------
    def reset(self):
        self.state = self.MOVING
        # Heading vector, updated from position deltas during clean movement
        self.heading = None
        self._prev_pos = None
        self._heading_buffer = deque(maxlen=5)
        # Target estimate
        self.target_wx = None
        self.target_wz = None
        self.est_locked = False          # True once D* has been pointed at a confident estimate
        self._est_dist_at_last = None
        self.estimator = TargetEstimator(
            min_spacing_m=float(self.cfg.get("estimate_spacing_m", 5.0)),
            dist_sigma_m=float(self.cfg.get("estimate_dist_sigma_m", 3.0)),
            right_turn_sign=int(self.cfg.get("right_turn_sign", -1)))
        self._blamed = {}                  # {cell: how often it stopped him since he last got through it}
        # CLEAR interpolation
        self._last_mark_pos = None
        self._last_mark_time = 0.0
        self._min_speed_since_mark = 999.0
        # Stop debounce
        self._stop_ticks = 0
        self._pos_hist = deque()
        # 24 Dec: seconds spent actually driving (see _drive_tick), and where it was at each tick
        self._drive_clock = 0.0
        self._idle = 0.0
        self._drive = deque()              # (driving seconds, pos, height)
        self._circled = deque(maxlen=20)   # (time, pos) of every "going round in circles"
        # Recalibration
        self._recal_candidates = []
        self._recal_visited = set()
        self._recal_origin = None
        self._recal_cycles = 0
        self._track = deque(maxlen=2000)   # where the bot has been (for backtracking)
        self._escape = None                # {"until", "target", "why"} after an unstick
        self._backtracks = 0
        self._avoid = []                   # off-limits circles for this run (see _avoid_zone)
        self._hand, self._hand_best, self._hand_side, self._hand_last = None, None, 0, -1e9      # (see hand_begin)
        self._bumps = []                   # (x, z, radius, amount) of every failure this run (see _penalise)
        self._pen_planner = None
        self._pushes = []                  # (pos, heading) each time it got stuck here
        self._stuck_hist = deque(maxlen=200)   # (time, pos, heading) of every stuck
        # Slow ground (20 Nov): (time, pos, height) of recent ticks, when slow going started,
        # cells already recorded as slow this run, and the side of the next zig-zag leg
        self._motion = deque()
        self._slow_since = None
        self._slow_noted = set()
        self._zig, self._last_zig_t = 1, 0.0

    @property
    def mounted(self) -> bool:
        """True while on a vehicle (set by the runner from the vehicle profile)."""
        return bool(getattr(self.r, "mounted", False))

    def after_dismount(self):
        """Back on foot: start recalibration afresh, now with mapping."""
        self._escape = None
        self.state = self.MOVING
        self._stop_ticks = 0
        self._pos_hist = deque()
        self._motion = deque()
        self._slow_since = None
        self._recal_candidates = []
        self._recal_visited = set()
        self._recal_origin = None
        self._recal_cycles = 0
        self._last_mark_pos = None
        self._min_speed_since_mark = 999.0

    def reset_estimator(self):
        """After a re-align: clear the heading (it's stale). The target readings stay valid."""
        self._prev_pos = None
        self._heading_buffer = deque(maxlen=5)
        self.heading = None

    # ------------------------------------------------------------------
    # Grid marking
    # ------------------------------------------------------------------
    def _evidence(self):
        """The planner's MoveEvidence when evidence mode is on (2 Dec), else None."""
        pl = getattr(self.r, "planner", None)
        return getattr(pl, "evidence", None) if self.r.planner_active else None

    def _node(self, wx, wz):
        from .dstar_lite import world_to_cell
        res = self.r.planner.resolution
        return (world_to_cell(wx, res), world_to_cell(wz, res))

    def _record_fail(self, wx, wz, state, from_pos):
        """Evidence mode: the move from where the bot is towards (wx, wz) failed. Weight 1 for a
        stuck (BLOCKED), less for a guess (SUSPECT: slide marks beside it)."""
        ev = self._evidence()
        src = from_pos if from_pos is not None else self._last_mark_pos
        if ev is None or src is None:
            return False
        a, t = self._node(*src), self._node(wx, wz)
        if a == t:
            return False
        step = (a[0] + (t[0] > a[0]) - (t[0] < a[0]), a[1] + (t[1] > a[1]) - (t[1] < a[1]))
        w = 1.0 if state == BLOCKED else float(self.cfg.get("evidence_suspect_weight", 0.3))
        w *= float(getattr(self, "_fail_share", 1.0))     # one stuck = one unit, split over what it blames
        # 2 Dec (west door): the bot's centre gets into the cell ahead before its body meets
        # the wall, so the wall may be in the cell after it. If the bot has stood in the cell
        # ahead, the failure is split between that move and the same move one cell further on.
        beyond = (2 * step[0] - a[0], 2 * step[1] - a[1])
        lived = ev.lived_in(step) >= float(self.cfg.get("evidence_lived_in", 1.0))
        if lived:
            w *= 0.5
        # 25 Dec, simulator, his own way through Theed: a stop on the run was blamed on a cell he had walked
        # through, as a guess ("suspect", 0.15 of a bump), and the old passes outweighed it. So D* sent him
        # into the same step again, 12 times, until he gave up as trapped. The second time it's no guess.
        n = self._blamed[step] = self._blamed.get(step, 0) + 1
        again = n >= 2 and bool(self.cfg.get("blame_twice", True))
        if again:
            w = max(w, float(getattr(self, "_fail_share", 1.0)))
        if ev.add_fail(a, step, w, sure=again):
            self.r.planner.evidence_changed(step)
            f, p = ev.tally(a, step)
            self._ev("move_fail", frm=a, to=step, weight=w, fails=round(f, 2), passes=round(p, 2))
            if lived:
                if ev.add_fail(step, beyond, w):
                    self.r.planner.evidence_changed(beyond)
                    f2, p2 = ev.tally(step, beyond)
                    self._ev("move_fail", frm=step, to=beyond, weight=w, fails=round(f2, 2),
                             passes=round(p2, 2), why="lived_in")
            return True
        return False

    def _record_passes(self, points):
        """Evidence mode: the bot was read moving through these points in order: every step
        between neighbouring D* cells is a clean pass."""
        ev = self._evidence()
        if ev is None:
            return
        prev = None
        for x, z in points:
            n = self._node(x, z)
            if prev is not None and n != prev and max(abs(n[0] - prev[0]), abs(n[1] - prev[1])) == 1:
                self._blamed.pop(n, None)
                if ev.add_pass(prev, n):
                    self.r.planner.evidence_changed(n)
            prev = n

    def forget_since(self, since: float) -> int:
        """The game stood still from then on (crashed): the bumps he has had since are nothing he walked into."""
        ev = self._evidence()
        if ev is None:
            return 0
        cells = ev.take_back(since)
        for c in cells:
            self.r.planner.evidence_changed(c)
        self._ev("bumps_taken_back", n=len(cells))
        return len(cells)

    def remember_way(self, points) -> int:
        """
        He has arrived: the way he came, without its loops and dead ends, is walked ground. Returns the
        number of steps that weren't on the map yet.

        25 Dec, Theed: passes are only written down while he keeps moving, and a hop starts from standing.
        Where he had felt his way along, on the first walk through a place, his track was full of holes,
        and on the way back through the same alleys, minutes later, it was "no way he knows, exploring".
        (Writing hops down while he is still looking for the way made first walks worse: a dead end he
        has walked in is cheap ground, and he went on trying in there. Simulator, 40 towns.)
        """
        ev = self._evidence()
        if ev is None or self.mounted:
            return 0
        way, at, last = [], {}, None
        for p in points:
            if last is not None and math.dist(p, last) > 8.0:
                way, at = [], {}                        # a hole in the readings: only the way from here on
                last = None
            n = 1 if last is None else max(1, int(math.ceil(max(abs(p[0] - last[0]), abs(p[1] - last[1])) / self.cell)))
            for i in range(1, n + 1):
                q = p if last is None else (last[0] + i / n * (p[0] - last[0]), last[1] + i / n * (p[1] - last[1]))
                c = self._node(*q)
                if c in at:                             # been here: what lies between was a loop
                    for d in way[at[c] + 1:]:
                        del at[d]
                    del way[at[c] + 1:]
                    continue
                at[c] = len(way)
                way.append(c)
            last = p
        new = 0
        for a, b in zip(way, way[1:]):
            if ev.lived_in(b) < 1.0 and not ev.failed(b) and ev.add_pass(a, b):
                new += 1
        return new

    def mark(self, wx, wz, state, replan_now=False, from_pos=None):
        """
        Record a cell in the map. Does nothing while mounted.
        replan_now: also replan immediately (planner.update_cell), otherwise the
        planner is told and replans on its next update (FIX: D* cache miss).
        Returns True if the cell was recorded.
        """
        if state == CLEAR and self.cfg.get("map_only_when_stuck", False):
            # 8 Nov (Marc): the navmesh is the map; it changes only where the
            # bot actually gets stuck. No clear marks while driving.
            return False
        if state == CLEAR and self._near_cell_edge(wx, wz) and \
                self.r.db.get_state(self.r.planet, wx, wz) == BLOCKED:
            # FIX (simulator, then explains the in-game flip-flopping): a bot
            # pressed against a wall is often reported just inside the wall's
            # 5 m cell (whole-metre coordinates, walls not on cell lines). Marking
            # that CLEAR because "it's standing there" erased the wall every time.
            # A blocked cell is only cleared from its middle.
            return False
        if state in (BLOCKED, SUSPECT) and self._evidence() is not None:
            # 2 Dec (Marc): no walls. A failed move is evidence against that move only; the
            # planner prices it (by direction, capped). Nothing is written to the cell.
            if self.mounted:
                return False
            return self._record_fail(wx, wz, state, from_pos)
        if state in (BLOCKED, SUSPECT) and not (self.mounted and self.cfg.get("mounted_mapping", "clear_only") != "all"):
            self._ev("blocked" if state == BLOCKED else "suspect", cell=(wx, wz))
        if self.mounted:
            # mounted_mapping: "clear_only" (default) = keep CLEAR, drop BLOCKED;
            # "none" = nothing while mounted; "all" = old behaviour
            mode = self.cfg.get("mounted_mapping", "clear_only")
            if mode == "none" or (mode == "clear_only" and state != CLEAR):
                return False
        if state == BLOCKED and self._finite_walls() and self.r.planner_active:
            self._apply_penalties()                     # the planner has this session's bumps
            n = self.r.planner.add_bump(wx, wz)
            self._ev("bump", cell=(wx, wz), n=n)
        if replan_now and self.r.planner_active:
            self.r.planner.update_cell(wx, wz, state)   # also writes the DB
            return True
        if state == CLEAR:
            self.r.db.mark_clear(self.r.planet, wx, wz)
        elif state == SUSPECT:
            self.r.db._set_state(self.r.planet, wx, wz, SUSPECT)
        else:
            self.r.db.mark_blocked(self.r.planet, wx, wz)
        if self.r.planner_active:
            self.r.planner.note_cell(wx, wz, state)
        return True

    # ------------------------------------------------------------------
    # Heading
    # ------------------------------------------------------------------
    def update_heading(self, pos, during_clean_movement=True):
        """
        The way it faces, from the turn keys, the HUD track (whole metres) and the arrow.

        24 Dec: it used to be the direction of the last 3 m and nothing else. Turn taps didn't count
        until it had moved, so against a wall every tap put it 8 deg further out (4, 12, 20 ... 68),
        after a tap on the run it was half a turn behind, and every turn on the spot started the 3 m
        again, so a row of short steps never corrected it (31 deg out in the simulator).

        Now every turn counts at once (note_turn, pivot), every step adds to where it should be by
        now (_reckon), and every 6 m or so the track says how far the heading was off: the direction
        of the real displacement against the predicted one, however crooked the way. Weighted like a
        Kalman filter: _hvar is how unsure the heading is (deg^2), whole-metre positions make a
        stretch of d metres good to 23/d deg. One odd stretch (sliding along a wall) is not believed.
        """
        if pos is None:
            return
        if self._prev_pos is None:
            self._anchor(pos)
            return
        dx, dz = pos[0] - self._prev_pos[0], pos[1] - self._prev_pos[1]
        d = math.hypot(dx, dz)
        if not self.cfg.get("heading_dead_reckon", True) or self.heading is None or self.mounted:
            # FIX: coordinates are whole metres, so a 1 m move only gives the
            # heading to the nearest 45°. Wait for a few metres.
            if d < float(self.cfg.get("heading_min_move_m", 3.0)) or not during_clean_movement:
                return
            h = (dx / d, dz / d)
            self._heading_buffer.append(h)
            self.heading, self._hvar = h, (23.0 / d) ** 2 + 9.0
            self._anchor(pos)
            return
        self._reckon_run()
        if d > self._way:                               # he got further than the keys account for
            self._reckon(d - self._way)
        px, pz = self._pred
        pd = math.hypot(px, pz)
        if self._way < 6.0 or not during_clean_movement:
            return
        if min(d, pd) < 3.0:
            if self._way >= 15.0:
                self._anchor(pos)                       # round and round on one spot: start again
            return
        off = math.degrees(math.atan2(px * dz - pz * dx, px * dx + pz * dz))
        r = (23.0 / min(d, pd)) ** 2 + 9.0
        if d < 0.6 * pd:
            r += 25.0 ** 2                              # got less far than it should: slid, or slow ground
        self._hvar += 2.0
        if off * off > 6.0 * (self._hvar + r):          # doesn't fit. Next time it's believed more
            again = self._odd is not None and abs((off - self._odd + 180.0) % 360.0 - 180.0) < 30.0
            self._odd = off
            if not again:
                self._hvar += 15.0 ** 2
                self._anchor(pos)
                return
            self._hvar = 1e4                            # twice the same: the heading was wrong
        self._odd = None
        k = self._hvar / (self._hvar + r)
        self.heading = self._rot(self.heading, k * off)
        self._hvar *= 1.0 - k
        self._heading_buffer.append(self.heading)
        self._anchor(pos)

    _radar = False                   # the heading was read off this very picture: nothing to work out

    def face(self, h) -> None:
        """The way he faces, read off the radar (the runner, every tick). None: not readable, go on reckoning."""
        self._radar = h is not None
        if h is None:
            return
        self._heading_buffer.append(h)
        self.heading, self._hvar, self._odd, self._tap = h, 4.0, None, (0.0, 0.0)

    _odd = None                      # how far off the last stretch was, if it wasn't believed
    _hvar = 100.0                    # how unsure the heading is, deg^2
    _pred = (0.0, 0.0)               # where it should be since _prev_pos, by the keys
    _way = 0.0                       # metres of steps in that

    def _anchor(self, pos):
        self._prev_pos, self._pred, self._way = pos, (0.0, 0.0), 0.0

    def _reckon(self, metres):
        """It went this far the way it faces."""
        if self.heading is not None and metres > 0:
            self._pred = (self._pred[0] + metres * self.heading[0], self._pred[1] + metres * self.heading[1])
            self._way += metres

    def _reckon_run(self):
        """The steps since the last look: a hop's own length, or FORWARD held that long."""
        now, speed = time.time(), self.hop_speed()
        if self._driven is not None:                    # a hop, after its turn on the spot
            self._reckon(speed * self._driven)
        elif self._drive_last is not None and 0.0 < now - self._drive_last <= 10.0:
            secs = max(0.0, now - self._drive_last - self._idle)
            deg, tap = self._tap
            tap = min(tap, secs)
            if tap > 0 and self.heading is not None:    # while turning it faced half-way, on average
                h, self.heading = self.heading, self._rot(self.heading, -deg / 2.0)
                self._reckon(speed * tap)
                self.heading = h
            self._reckon(speed * (secs - tap))
        self._tap = (0.0, 0.0)

    _tap = (0.0, 0.0)                # (degrees the heading was rotated, seconds) of the last tap on the run

    def note_turn(self, side, secs, standing=False):
        """The runner tapped LEFT (-1) / RIGHT (+1) for secs."""
        if not self.cfg.get("heading_dead_reckon", True) or not side or secs <= 0 or self.heading is None:
            return
        deg = int(self.cfg.get("right_turn_sign", -1)) * side * self.turn_rate(standing) * secs
        self.heading = self._rot(self.heading, deg)
        if not standing:
            self._tap = (deg, secs)
        self._hvar += (0.05 * deg) ** 2

    def _seed_heading(self, h, times=3):
        for _ in range(times):
            self._heading_buffer.append(h)
        self.heading, self._hvar = h, 8.0 ** 2

    def heading_stable(self):
        """True if the last 3+ heading samples agree within 15 degrees."""
        if len(self._heading_buffer) < 3:
            return False
        ref = self._heading_buffer[-1]
        for h in list(self._heading_buffer)[:-1]:
            dot = max(-1.0, min(1.0, ref[0] * h[0] + ref[1] * h[1]))
            if math.degrees(math.acos(dot)) > 15:
                return False
        return True

    # ------------------------------------------------------------------
    # Target estimation
    # ------------------------------------------------------------------
    @staticmethod
    def project_target(pos, heading, dist):
        """target = pos + heading * dist, or None if it would be behind us."""
        tx = pos[0] + heading[0] * dist
        tz = pos[1] + heading[1] * dist
        to_t = (tx - pos[0], tz - pos[1])
        mag = math.hypot(*to_t)
        if mag > 0:
            dot = heading[0] * (to_t[0] / mag) + heading[1] * (to_t[1] / mag)
            if dot <= 0:
                return None
        return tx, tz

    _goal_xy = None
    known_target = None     # (x, z) when the caller knows where the target is

    _carrot = None

    def _dstar_goal(self, tx, tz, pos):
        """
        The target itself if it's within dstar_horizon_m, otherwise a point that
        far along the straight line to it (a carrot). Keeps D* fast in Python;
        the carrot moves on as the bot gets near it.
        """
        wary = getattr(self.r, "wary", None)
        round_ = wary.way_round(pos, (tx, tz)) if wary is not None else None
        if round_ is not None:
            self._horizon = min(80.0, max(16.0, math.dist(pos, round_)))
            return round_[0], round_[1], math.dist(round_, (tx, tz)) > 1.0
        horizon = float(self.cfg.get("dstar_horizon_m", 300.0))
        dx, dz = tx - pos[0], tz - pos[1]
        d = math.hypot(dx, dz)
        # 24 Dec, night: on ground he has never seen D* looks everywhere: 13 s of standing still for 180 m, and
        # at 260 m no route at all. There a nearer point does. A way he knows is planned to its end.
        new = float(self.cfg.get("dstar_horizon_new_m", 0.0))
        if 0 < new < min(d, horizon) and self._known_way_m(pos, (tx, tz)) is None:
            horizon = new
            part = self._known_part(pos, (tx, tz))
            if part is not None:
                self._horizon = 16.0                # (on from there once he's within half of this)
                return part[0], part[1], True
        self._horizon = horizon
        if d <= horizon or d == 0:
            return tx, tz, False
        return pos[0] + dx / d * horizon, pos[1] + dz / d * horizon, True

    _horizon = None                 # how far ahead the present carrot was put

    def _known_part(self, pos, goal):
        """The far end of the ground he knows on the way there, if that helps (reach.known_part)."""
        pl = self.r.planner
        try:
            from .reach import known_part
            got = known_part(pl.evidence, self._node(*pos), self._node(*goal),
                             unknown=float(pl.cost_unexplored) / float(pl.cost_clear))
        except Exception:  # noqa: BLE001 - then the straight line
            return None
        if got is None:
            return None
        (cx, cz), way, left = got
        res = float(getattr(pl, "resolution", 1.0))
        print(f"\n[D*] he knows {way * res:.0f} m of the way, to ({cx * res:.0f},{cz * res:.0f}); "
              f"then {left * res:.0f} m he doesn't")
        return (cx + 0.5) * res, (cz + 0.5) * res

    def _known_way_m(self, pos, goal):
        """Metres of the way he knows from here to there (ground he has stood on), None if there isn't one."""
        pl = self.r.planner
        ev = getattr(pl, "evidence", None)
        if ev is None or not hasattr(ev, "walked") or not hasattr(pl, "known_way"):
            return None
        try:
            from .reach import known_way
            ends = ev, self._node(*pos), self._node(*goal)
            m = known_way(*ends, slack=0)
            m = known_way(*ends, slack=1) if m is None else m
        except Exception:  # noqa: BLE001 - then he plans less far, that's all
            return None
        return None if m is None else m * float(getattr(pl, "resolution", 1.0))

    _cleared_t = 0.0

    def steer_clear(self, pos, now, every_s: float = 5.0) -> bool:
        """The red rings have moved: if the way round them now begins somewhere else, make for that. True if it does."""
        if self._goal_xy is None or now - self._cleared_t < every_s:
            return False
        want = self.r.wary.way_round(pos, self._goal_xy)
        have = self._carrot or self._goal_xy
        if want is None or math.dist(want, pos) < 5.0:
            return False
        turn = math.atan2(want[1] - pos[1], want[0] - pos[0]) - math.atan2(have[1] - pos[1], have[0] - pos[0])
        if abs(math.degrees(math.atan2(math.sin(turn), math.cos(turn)))) < 15.0:
            return False
        self._cleared_t = now
        if not self.mounted:
            self.r.keys.key_up("FORWARD")           # (as in _advance_carrot: planning takes a moment)
            self.note_stopped()
            self.r._hopping = True
        self._set_target(self._goal_xy[0], self._goal_xy[1], self._est_dist_at_last, pos)
        return True

    def _advance_carrot(self, pos):
        """Move the carrot on once the bot is halfway to it."""
        if self._carrot is None or pos is None or self._goal_xy is None:
            return
        horizon = self._horizon or float(self.cfg.get("dstar_horizon_m", 300.0))
        if math.hypot(self._carrot[0] - pos[0], self._carrot[1] - pos[1]) < horizon / 2:
            if not self.mounted:
                self.r.keys.key_up("FORWARD")       # planning takes a second or more: not while running blind
                self.note_stopped()
                self.r._hopping = True              # = FORWARD is up: the runner presses it again
            self._set_target(self._goal_xy[0], self._goal_xy[1], self._est_dist_at_last, pos)

    def _look_for_known_way(self, pos, goal):
        """
        24 Dec (Marc): "if the bot has a known path to the waypoint, he should use it 99% of the time.
        Seems silly doing slow exploration when it previously navigated there already." If ground he
        has stood on joins here and the goal, everything else gets much dearer (known_factor), so he
        leaves it only where it fails him. Not when it's an absurd detour (known_max_detour).

        25 Dec, Theed: "even a known path slightly closer". He had come 190 m from the mission terminal, but the
        first 9 m of that walk weren't on the map, so back he was given another way he knew, 292 m, through
        an alley that had cost him two minutes. So a way with a short hole in it counts too: up to
        known_gap_m of new ground altogether, worth its while against one he knows completely.
        Returns True when that search has left the planner initialised for this goal, ready to use.
        """
        pl = self.r.planner
        ev = getattr(pl, "evidence", None)             # (_evidence() is None until D* runs)
        if ev is None or not hasattr(pl, "known_way") or not hasattr(ev, "walked"):
            return
        pl.known_way, pl.known_gap = None, ()
        if pl.ev.get("known_factor", 1.0) <= 1.0:
            return
        try:
            from .reach import known_way
            res = float(getattr(pl, "resolution", 1.0))
            ends = ev, self._node(*pos), self._node(*goal)
            m = known_way(*ends, slack=0)              # a gap of one cell can be a wall (Coronet, x = -98)
            m = known_way(*ends, slack=1) if m is None else m
        except Exception as e:  # noqa: BLE001 - then as before: priced, not preferred
            print(f"\n[D*] known way check failed ({type(e).__name__}: {e})")
            return
        straight = math.hypot(goal[0] - pos[0], goal[1] - pos[1])
        # (26 Dec, Bestine: 126 m by the way he knew, 10 m straight on, with the wall of the ticket hall between: he was let
        # off the known way by 6 m and lost three minutes at that wall. 126 m are 25 seconds.)
        fine = m is not None and m * res <= float(self.cfg.get("known_max_detour", 6.0)) * straight + float(self.cfg.get("known_extra_m", 150.0))
        gap = float(self.cfg.get("known_gap_m", 25.0))
        ready, most = False, None
        if gap > 0 and straight > 15.0 and not (fine and m * res <= 1.35 * straight + 10.0):
            most, ready = self._mostly_known(pos, goal), True
            if most is not None and most[1] <= gap and most[1] <= 0.34 * most[0] \
                    and (not fine or most[0] + 2.0 * most[1] <= 0.85 * m * res):
                pl.known_way, new, pl.known_gap = most
                print(f"\n[D*] he knows a way but for {new:.0f} m of it: {pl.known_way:.0f} m (straight line {straight:.0f} m"
                      + (f", {m * res:.0f} m by the one he knows all of" if fine else "") + "). Taking it")
                self._ev("known_way", metres=round(pl.known_way), new=round(new), straight=round(straight), used=True)
                return False                            # (dearer round about now: plan it again)
        if m is None:
            print(f"\n[D*] no way he knows all the way to ({goal[0]:.0f},{goal[1]:.0f}): exploring where it's missing")
        elif m * res > float(self.cfg.get("known_max_detour", 6.0)) * straight + float(self.cfg.get("known_extra_m", 150.0)):
            print(f"\n[D*] the way he knows is {m * res:.0f} m for {straight:.0f} m: not holding him to it")
        else:
            pl.known_way = m * res
            print(f"\n[D*] he knows a way: {m * res:.0f} m (straight line {straight:.0f} m). Taking it")
        self._ev("known_way", metres=None if m is None else round(m * res), straight=round(straight),
                 used=pl.known_way is not None)
        return ready and pl.known_way is None

    def _mostly_known(self, pos, goal, around: int = 6):
        """(metres, metres of it he has never walked, the cells round those) of the cheapest way, or None."""
        pl = self.r.planner
        try:
            pl.set_start(pos[0], pos[1])
            pl.initialise()
            nodes = [self._node(*p) for p in pl.get_planned_path(max_steps=2000)]
        except Exception as e:  # noqa: BLE001 - then without
            print(f"\n[D*] known way check failed ({type(e).__name__}: {e})")
            return None
        if len(nodes) < 2 or max(abs(nodes[-1][0] - self._node(*goal)[0]), abs(nodes[-1][1] - self._node(*goal)[1])) > 6:
            return None
        res, ev = float(getattr(pl, "resolution", 1.0)), pl.evidence
        total = new = 0.0
        holes = []
        for a, b in zip(nodes, nodes[1:]):
            d = math.dist(a, b) * res
            total += d
            if not (pl._state(b) == CLEAR or ev.lived_in(b) > 0):
                new += d
                holes.append(b)
        cells = {(x + i, z + j) for x, z in holes for i in range(-around, around + 1) for j in range(-around, around + 1)}
        return total, new, cells

    def _set_target(self, tx, tz, dist, start_pos):
        """Point D* at a target estimate (or at a carrot on the way to it)."""
        self.target_wx, self.target_wz = tx, tz
        self._goal_xy = (tx, tz)
        self._est_dist_at_last = dist
        self.est_locked = True
        gx, gz, is_carrot = self._dstar_goal(tx, tz, start_pos)
        self._carrot = (gx, gz) if is_carrot else None
        tx, tz = gx, gz
        if self.r.planner_active:
            # FIX: D* Lite's g/rhs values are distances to the goal, so moving
            # the goal on a live planner left it routing to the old target.
            # Re-initialise from the current position when the goal cell changes.
            old_goal = self.r.planner.goal
            self.r.planner.set_goal(tx, tz)
            if self.r.planner.goal != old_goal:
                if not self._look_for_known_way(start_pos, (tx, tz)):
                    self.r.planner.set_start(start_pos[0], start_pos[1])
                    self.r.planner.initialise()
                self._note_plan()
            return
        self.r.planner.set_goal(tx, tz)
        if not self.r.planner_active:
            ready = self._look_for_known_way(start_pos, (tx, tz))
            try:
                if not ready:
                    self.r.planner.set_start(start_pos[0], start_pos[1])
                    self.r.planner.initialise()
                self.r.planner_active = True
                print(f"\n[D*] Active — target ({tx:.0f},{tz:.0f}) dist={dist}m")
                self._note_plan()
                # 20 Nov (Keren): a goal inside a building is a hole in the city navmesh; D*
                # then "plans" through walls and the bot crawls along them. Say so, and the
                # runner gives up sooner (no_progress_in_building_s).
                prior = getattr(self.r.planner, "prior", None)
                try:
                    inside = prior is not None and (prior(tx, tz) or 0.0) < 0.05 and prior(tx, tz) is not None
                except Exception:  # noqa: BLE001
                    inside = False
                if inside and not getattr(self.r, "_goal_in_hole", False):
                    self.r._goal_in_hole = True
                    print("[D*] The target is inside a building on the navmesh (no walkable ground there): "
                          "this needs a doorway or a recorded walk, not a straight line")
                    self._ev("goal_in_navmesh_hole", target=(tx, tz))
            except Exception as e:
                print(f"\n[D*] Init failed: {e}")

    def _note_plan(self):
        """25 Dec (Marc): the route as planned goes into the log, to be held against the one he walks (planned.py)."""
        try:
            from .planned import describe
            d = describe(self.r.planner, self._goal_xy)
            if d is not None:
                self._ev("plan", **d)
        except Exception as e:  # noqa: BLE001 - a note, never a reason to stop
            print(f"\n[plan] not written down: {type(e).__name__}: {e}")

    def observe_target(self, pos, dist, arrow=None, force_goal=False):
        """
        Feed one reading to the estimator and, when it has moved enough, move
        the D* goal to the new estimate.

        The arrow is only used while the heading is trustworthy (it is relative
        to the way the bot faces). The goal moves when the estimate is confident,
        or always with force_goal (e.g. the bot is stuck and needs some goal).
        Returns True if the D* goal was (re)set.
        """
        if pos is None or dist is None:
            return False
        panel, self.panel_dist = self.panel_dist, None
        way, self.panel_bearing = self.panel_bearing, None
        if self.known_target is not None and self.known_by_estimate and not self.dist_reckoned:
            self._check_known_estimate(pos, dist if panel is None else panel, way)
        if self.known_target is not None:
            # real coordinates given (wiki knowledge): no estimating needed
            if not self.r.planner_active or self._goal_xy != self.known_target:
                self._set_target(self.known_target[0], self.known_target[1], dist, pos)
                print(f"\n[EST] Known target ({self.known_target[0]:.0f},{self.known_target[1]:.0f})")
                return True
            return False
        if self.dist_reckoned:
            return False                        # worked out from the estimate itself: says nothing about it
        use_arrow = arrow if (self.heading is not None and self.heading_stable()) else None
        if not self.estimator.add(pos, dist, use_arrow, self.heading, way):
            return False
        est = self.estimator.solve()
        if est is None:
            return False
        self.target_wx, self.target_wz = est
        if self._estimate_is_known():
            self.known_target, self.known_by_estimate, self._known_misses = (float(est[0]), float(est[1])), True, 0
            self._set_target(est[0], est[1], dist, pos)
            self._ev("target_known", pos=pos, est=est, sigma=self.estimator.sigma_m, dist=dist,
                     readings=len(self.estimator.readings))
            print(f"\n[EST] The target is at ({est[0]:.0f},{est[1]:.0f}) ±{self.estimator.sigma_m:.1f}m: "
                  f"from here on like any known place")
            return True
        # Once D* is running (even if it was started early because the bot got
        # stuck), keep its goal on the latest estimate. FIX: a goal set from an
        # early, poor estimate was never corrected unless the estimate became
        # "confident", so D* kept driving to the wrong place.
        if not (force_goal or self.r.planner_active or
                self.estimator.confident(self._confident_sigma(dist))):
            return False
        goal_ok = self.r.planner_active and self.r.planner.goal is not None
        if goal_ok and self._goal_xy is not None:
            moved = math.hypot(est[0] - self._goal_xy[0], est[1] - self._goal_xy[1])
            if moved < max(float(self.cfg.get("goal_move_m", 20.0)), 0.02 * dist):
                return False
        old = self._goal_xy
        self._set_target(est[0], est[1], dist, pos)
        self._ev("goal", pos=pos, est=est, sigma=self.estimator.sigma_m, dist=dist,
                 readings=len(self.estimator.readings), carrot=self._carrot)
        old_s = f"({old[0]:.0f},{old[1]:.0f})" if old is not None else "(none)"
        print(f"\n[EST] Target {old_s} -> ({est[0]:.0f},{est[1]:.0f}) "
              f"±{self.estimator.sigma_m:.0f}m dist={dist}m readings={len(self.estimator.readings)}")
        return True

    # 24 Dec, night: a mission's waypoint gives a distance and an arrow, no coordinates, so missions had none of
    # what makes a trip work: known ways first, turning on the spot to the next leg, the arrow holding his
    # heading, the row on the panel that fits. A few hundred metres of readings pin the target to a metre or
    # two. Then it IS a known target, as long as the panel's distance keeps agreeing.
    known_by_estimate = False
    _known_misses = 0
    # 25 Dec: this tick's distance was worked out from where he takes the target to be (the panel couldn't be read).
    # Such distances were taken as readings: they agreed perfectly with a place that was 33 m wrong.
    dist_reckoned = False
    panel_dist = None               # what the panel itself was read as this tick
    panel_bearing = None            # and which way it pointed (target_estimator.Exact), if that was read to the degree

    def _estimate_is_known(self, e=None) -> bool:
        lim, e = float(self.cfg.get("estimate_known_m", 0.0)), e or self.estimator
        if lim <= 0 or e.sigma_m is None or e.rms is None or self.mounted:
            return False
        enough = 3 if e.sights else int(self.cfg.get("estimate_known_readings", 8))
        return (len(e.readings) >= enough and e.sigma_m <= lim
                and e.rms <= 2.0 and e.baseline() >= 30.0)

    def _check_known_estimate(self, pos, dist, way=None):
        """The panel still says how far it is, and what it says on this walk counts for more than what was said
        elsewhere. 25 Dec 08:33, Kaadara: by four sights the mission was at (4958,6781) +-1 m; the panel's own
        readings said (4978,6808), to a metre, from the 9th on. Six minutes later three misses in a row showed the
        first was wrong, and the good readings were thrown away with it."""
        off = abs(math.hypot(self.known_target[0] - pos[0], self.known_target[1] - pos[1]) - dist)
        if not self.estimator.add(pos, dist, None, None, way):
            return
        self._known_misses = self._known_misses + 1 if off > 5.0 + 0.02 * dist else 0
        own = self._by_this_walk()
        if own is not None and self._estimate_is_known(own):
            if math.dist(own.estimate, self.known_target) > 4.0:
                self._ev("target_moved", pos=pos, was=self.known_target, est=own.estimate, sigma=own.sigma_m,
                         readings=len(own.readings))
                print(f"\n[EST] By the panel on this walk the target is at ({own.estimate[0]:.0f},{own.estimate[1]:.0f}) "
                      f"±{own.sigma_m:.0f}m, not ({self.known_target[0]:.0f},{self.known_target[1]:.0f})")
                self.estimator = own
                self.known_target = (float(own.estimate[0]), float(own.estimate[1]))
            self._known_misses = 0
            return
        if self._known_misses >= 3 and any(isinstance(r[3], Exact) for r in self.estimator.readings):
            # 25 Dec: a place from one look is good to some metres to the side, and that shows once he has walked a bit
            est = self.estimator.solve()
            if (est is not None and self.estimator.rms is not None and self.estimator.rms <= 3.0
                    and self.estimator.sigma_m <= float(self.cfg.get("estimate_confident_m", 25.0))):
                self._ev("target_moved", pos=pos, was=self.known_target, est=est, sigma=self.estimator.sigma_m,
                         readings=len(self.estimator.readings), why="looks")
                self.known_target, self._known_misses = (float(est[0]), float(est[1])), 0
                return
        if self._known_misses >= 3:
            self._ev("target_not_known", pos=pos, est=self.known_target, off=round(off, 1), dist=dist)
            print(f"\n[EST] The target isn't at ({self.known_target[0]:.0f},{self.known_target[1]:.0f}) "
                  f"({off:.0f} m off): estimating again")
            self.known_target, self.known_by_estimate, self._known_misses = None, False, 0
            e = self.estimator
            if own is not None and own.rms is not None and own.rms <= 2.0:
                self.estimator = own                # they agree with each other: they are the good ones
            else:                                   # (few so far: it is the sights that were wrong)
                e.readings, e.sights = e.readings[e.sights:] if own is None and e.sights else e.readings[-3:], 0
            return
        if off <= 5.0 + 0.02 * dist:
            est = self.estimator.solve()            # it gets better on the way
            if est is not None and 2.0 < math.dist(est, self.known_target) < 15.0:
                self.known_target = (float(est[0]), float(est[1]))

    def _by_this_walk(self):
        """The estimate from this walk's own readings of the panel only (solved), or None without sights / too few."""
        e = self.estimator
        if not e.sights or len(e.readings) - e.sights < 6:
            return None
        # (on foot the panel is good to a metre: see _place_by_sights)
        own = TargetEstimator(e.min_spacing, e.max_readings, e.dist_sigma if self.mounted else min(1.5, e.dist_sigma),
                              right_turn_sign=e.sign)
        own.readings, own.estimate = list(e.readings[e.sights:]), self.known_target
        return own if own.solve() is not None else None

    def _confident_sigma(self, dist):
        """How sure we must be before D* follows the estimate: 25 m, or 4% of the range far away."""
        return max(float(self.cfg.get("estimate_confident_m", 25.0)), 0.04 * dist)

    # ------------------------------------------------------------------
    # CLEAR interpolation
    # ------------------------------------------------------------------
    def mark_clear_interpolated(self, pos, speed_pct, now=None):
        now = time.time() if now is None else now
        self._min_speed_since_mark = min(self._min_speed_since_mark, speed_pct)
        if now - self._last_mark_time < (1.0 / self.cfg["clear_hz"]):
            return
        if pos is None:
            return
        if self._last_mark_pos is not None:
            d = math.hypot(pos[0] - self._last_mark_pos[0], pos[1] - self._last_mark_pos[1])
            if d >= self.cell:
                if self._min_speed_since_mark >= self.cfg["stop_speed_ratio"]:
                    steps = max(1, int(d / self.cell))
                    if not self.mounted:
                        self._record_passes([(self._last_mark_pos[0] + (i / steps) * (pos[0] - self._last_mark_pos[0]),
                                              self._last_mark_pos[1] + (i / steps) * (pos[1] - self._last_mark_pos[1]))
                                             for i in range(steps + 1)])
                    for i in range(steps + 1):
                        t = i / steps
                        x = self._last_mark_pos[0] + t * (pos[0] - self._last_mark_pos[0])
                        z = self._last_mark_pos[1] + t * (pos[1] - self._last_mark_pos[1])
                        # FIX (in-game, Theed): the straight line between two reads
                        # 2 s apart cuts corners, and it was re-clearing cells the
                        # bot had just found blocked, so D* sent it back into the
                        # same wall 31 times. Only a cell the bot was actually read
                        # standing in (the ends of the line) may clear a block.
                        if 0 < i < steps and self.r.db.get_state(self.r.planet, x, z) == BLOCKED:
                            continue
                        if self.mark(x, z, CLEAR) and i in (0, steps):
                            self._walked_through(x, z)
                else:
                    if self.mark(pos[0], pos[1], CLEAR):
                        self._walked_through(pos[0], pos[1])
                self._last_mark_pos = pos
                self._last_mark_time = now
                self._min_speed_since_mark = 999.0
        else:
            self._last_mark_pos = pos
            self._last_mark_time = now
        if self.r.planner_active:
            self.r.planner.update_start(pos[0], pos[1])

    _unseal_t = 0.0

    def _unseal(self, pos):
        """
        D* has no route at all: the map has us walled in. We're standing here,
        so we got in: some of those walls are wrong (Marc, 7 Nov: "just remove
        all updates in a 50 m radius"). Forget the blocked cells round us and
        replan; real walls get marked again as we bump into them.
        """
        if self.r.planner.has_path() or time.time() - self._unseal_t < 3.0:
            return
        self._unseal_t = time.time()
        radius = float(self.cfg.get("unseal_radius_m", 50.0))
        if self._finite_walls():
            # 29 Nov: walls are finite, so "no route" means something else is wrong (the goal
            # outside the search box). Forget only walls from earlier sessions, close by, a
            # limited number of times: this session's bumps are the best evidence there is.
            self._unseals = getattr(self, "_unseals", 0) + 1
            if self._unseals > int(self.cfg.get("unseal_max", 1)):
                return
            n = self.r.db.clear_blocked_near(self.r.planet, pos[0], pos[1], radius,
                                             older_than=self._session()["t0"])
            print(f"\n[D*] no route out: forgot {n} older blocked cells within {radius:.0f} m, replanning")
            self._ev("unseal", pos=pos, cells=n, radius=radius, kept_session=True)
            self.r._switch_layer(self.r.planet, pos)
            return
        n = self.r.db.clear_blocked_near(self.r.planet, pos[0], pos[1], radius)
        if n == 0:
            radius *= 2                                    # walled in from further out
            n = self.r.db.clear_blocked_near(self.r.planet, pos[0], pos[1], radius)
        print(f"\n[D*] no route out: forgot {n} blocked cells within {radius:.0f} m, replanning")
        self._ev("unseal", pos=pos, cells=n, radius=radius)
        self.r._switch_layer(self.r.planet, pos)           # fresh planner, no stale cache

    # ------------------------------------------------------------------
    # Steering
    # ------------------------------------------------------------------
    def dstar_is_straight(self, pos):
        """True if D*'s next cell is within ~20 degrees of the current heading."""
        if not self.r.planner_active or pos is None or self.heading is None:
            return False
        wp = self.r.planner.next_waypoint()
        if wp is None:
            return False
        dx, dz = wp[0] - pos[0], wp[1] - pos[1]
        mag = math.hypot(dx, dz)
        if mag < 0.1:
            return True
        return self.heading[0] * (dx / mag) + self.heading[1] * (dz / mag) > 0.94

    def turn_rate(self, standing: bool) -> float:
        """How fast LEFT / RIGHT turn right now, deg/s. 24 Dec audit: turn_rate_deg_s (100) was
        used for everything but pivots, and on foot it is wrong: the 2 Dec walk pictures and the
        HUD track both say ~42 deg/s running, the same as standing. So every correction came out
        2.4x too small, and turns "of 45 deg" after a bump were 19."""
        c = self.cfg
        if self.mounted:
            return float(getattr(self.r, "turn_rate_deg_s", None) or c.get("turn_rate_deg_s", 100.0))
        if standing:
            return float(c.get("standing_turn_deg_s", 42.0))
        return float(c.get("running_turn_deg_s", c.get("standing_turn_deg_s", 42.0)))

    def turning_circle_m(self) -> float:
        """Radius of the tightest circle it can run: speed / turn rate (5.4 m/s at 42 deg/s = 7.4 m)."""
        speed = float(getattr(self.r, "max_speed", 0) or 5.4)
        return speed / math.radians(max(1.0, self.turn_rate(standing=False)))

    def _out_of_reach(self, pos, wp) -> bool:
        """
        True when wp can't be reached by turning while running: it lies inside the turning circle,
        so the bot would swing past it and come round again (the orbiting of 28 Nov - 2 Dec), or cut
        into whatever is beside it. A point d away and a deg off the nose needs a circle of radius
        d / (2 sin a). Needs at least reach_min_deg, so heading noise (whole-metre positions)
        doesn't make it stop and turn all the time.
        """
        if self.mounted or not self.cfg.get("pivot_by_reach", True) or pos is None or wp is None:
            return False
        a = self.steer_angle_deg
        if a < float(self.cfg.get("reach_min_deg", 30.0)):
            return False
        if a >= 90.0:
            return True
        d = math.hypot(wp[0] - pos[0], wp[1] - pos[1])
        return d / (2.0 * math.sin(math.radians(a))) < float(self.cfg.get("reach_slack", 1.0)) * self.turning_circle_m()

    def hops(self, pos=None) -> bool:
        """Close work on foot: turn on the spot, run exactly as far as the next point, look again."""
        return bool(self.cfg.get("hop_mode", True)) and not self.mounted \
            and getattr(self, "heading", None) is not None and getattr(self.r, "planner_active", False)

    hop_secs, hop_turn = 0.0, 0
    _hop = None                      # (from, metres asked for) of the hop just made

    def _hop_or_run(self, pos, wp):
        """
        24 Dec. A tick takes 0.4-1.5 s, 2-8 m at a run, and a running turn needs a 15 m wide circle:
        near a corner or a door it was past the point before the next look. Marc's way indoors: stop,
        turn to face it, go exactly that far, look again. In the open (the route is straight for
        hop_below_m or more) it runs and corrects on the way, as before.
        """
        c = self.cfg
        turn = self.steer_toward(pos, wp[0], wp[1])
        a, d = self.steer_angle_deg, math.hypot(wp[0] - pos[0], wp[1] - pos[1])
        if d < 0.5:
            return 0
        dx, dz = wp[0] - pos[0], wp[1] - pos[1]
        side = turn or (1 if self._turn_cross(dx, dz) >= 0 else -1)
        run_on, self._run_on = self._run_on, False
        if d >= float(c.get("hop_below_m", 8.0)) or (run_on and a <= self._run_turn_deg()):
            if a <= self._run_turn_deg():
                return turn
            self.pivot_side = side
            return "PIVOT"
        # how far off the nose is good enough: half a metre to the side at the far end
        tol = max(5.0, min(15.0, math.degrees(math.atan2(0.5, d))))
        self.hop_turn = side if a > tol else 0
        v, lost = self.hop_speed(), self.hop_lost() + self._hop_more
        self.hop_secs = max(0.12, min(float(c.get("hop_max_s", 1.5)), d / v + lost))
        self._hop = (pos, self.hop_secs)
        self._driven = max(0.0, self.hop_secs - lost)   # (_reckon_run and the driving clock count this)
        return "HOP"

    _hop_lost = None                 # learned: seconds of a hop in which he doesn't move yet
    _hop_more = 0.0                  # pushed longer because the last hop didn't move him at all

    def hop_speed(self):
        return float(self.cfg.get("hop_speed_m_s", 5.1))

    def hop_lost(self):
        return self._hop_lost if self._hop_lost is not None else float(self.cfg.get("hop_lost_s", 0.2))

    _driven = None                   # seconds he really moved since the last tick (hops)

    def cancel_hop(self):
        """The runner stops first and looks again (the reading lags 1-2 m behind a running character)."""
        self._hop = self._driven = None

    _hop_stuck = False               # this bump was found (and blamed) by a hop
    _hops = ()                       # [(from, unit direction, metres asked for)] of hops in a row one way

    def _hop_fell_short(self, pos):
        """
        Asked for so many metres, got under half: something was in the way. Whole-metre positions are
        up to 0.7 m out at each end, so it takes 2 m asked for to tell; shorter hops the same way add
        up (24 Dec, simulator: it hopped 1 m into a wall 14 times, each too short to judge).

        Every hop that did move him also says how long he takes to get going (hop_lost): with 0.25 s
        of that unaccounted for, the simulator called 302 of 310 hops a bump. A hop that didn't move
        him at all is repeated a little longer before it counts for much.
        """
        hop, self._hop = self._hop, None
        if hop is None or pos is None:
            self._hops, self._hop_more = (), 0.0
            return False
        start, secs = hop
        v, lost = self.hop_speed(), self.hop_lost()
        got, want = math.hypot(pos[0] - start[0], pos[1] - start[1]), v * (secs - lost)
        if want >= 1.0 and got >= max(1.0, 0.4 * want):
            self._hop_lost = max(0.0, min(0.6, lost + 0.15 * (secs - got / v - lost)))
        self._hop_more = min(0.3, self._hop_more + 0.1) if got < 0.5 else 0.0
        self._judge_hop(start, pos, want)
        sure = v * max(0.0, secs - lost - 0.1)          # it should have gone this far at the very least
        way = self.heading or (0.0, 0.0)
        row = [h for h in self._hops if h[1][0] * way[0] + h[1][1] * way[1] > 0.8]
        row = (row if len(row) == len(self._hops) else []) + [(start, way, sure)]
        for k in range(len(row) - 1, -1, -1):           # the last hop, the last two, ...
            asked = sum(h[2] for h in row[k:])
            if asked >= 2.0:
                if math.hypot(pos[0] - row[k][0][0], pos[1] - row[k][0][1]) <= 0.5 * asked - 0.3:
                    self._hops, self._hop_more = (), 0.0
                    return True
                break
        self._hops = row[-6:]
        return False

    def _blame_step(self, at, way, weight=1.0, why="hop"):
        """The step from the cell he is in, one cell on in direction `way`, failed. All of the
        weight on that one step: a hop says exactly where he was and which way he pushed."""
        ev = self._evidence()
        if ev is None or self.mounted:
            return False
        a = self._node(*at)
        k = int(round(math.atan2(way[1], way[0]) / (math.pi / 4.0))) % 8
        step = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))[k]
        b = (a[0] + step[0], a[1] + step[1])
        if not ev.add_fail(a, b, weight, sure=True):
            return False
        self.r.planner.evidence_changed(b)
        f, p = ev.tally(a, b)
        self._ev("move_fail", frm=a, to=b, weight=weight, fails=round(f, 2), passes=round(p, 2), why=why)
        return True

    def _judge_hop(self, start, pos, want):
        """
        Did the hop get where it was aimed? If not, what failed is the first step of it he didn't
        make, and, if he slid off sideways, the step into the thing he slid along.

        24 Dec, live, Coronet west door, 5 minutes: from A he hopped south, the pillar pushed him
        east to B; from B he hopped south-west, it pushed him back west to A. One-metre hops weren't
        judged at all, and the longer one was blamed on a step from where he ENDED, which wasn't in
        the plan. So the two steps that kept failing stayed cheap, 25 times round.
        """
        h = self.heading
        if h is None or want < 0.8 or self._evidence() is None:
            return True
        gx, gz = pos[0] - start[0], pos[1] - start[1]
        # 25 Dec, live, 43 walks: after a turn, a 1 m hop didn't move him at all 31% of the time, a 2 m hop 9%:
        # he hadn't got going yet. On an avenue in Theed he had walked three times that wrote down "blocked"
        # to the south, west and east of one spot, and he then ran straight off across it. So the first
        # time a short hop does nothing, nothing is written down: the same again, pushed longer.
        if want < 1.8 and math.hypot(gx, gz) < 0.5 and self.cfg.get("hop_try_twice", True):
            here = (self._node(*start), int(round(math.atan2(h[1], h[0]) / (math.pi / 4.0))) % 8)
            if self._stood != here:
                self._stood, self._hop_more = here, float(self.cfg.get("hop_again_s", 0.35))
                return True
            self._stood = None
            self._blame_step(start, h, 1.0)
            return False
        self._stood = None
        along, side = gx * h[0] + gz * h[1], abs(gx * h[1] - gz * h[0])
        # Pushed well to the side is a slide even if it also took him forwards. 24 Dec 16:52, Coronet
        # hall: aimed north-east he ended 3 m east and 1 m south, half the hop "along", so nothing was
        # wrong; aimed south-west he slid back west. Five minutes between two walls.
        slid = side > max(1.2, 0.45 * want)
        if not slid and (along >= 0.5 * want or want - along < 0.8):
            return not self._missed_again(start, pos, want, h)
        # one metre is as fine as the reading: a single short hop is half as sure
        w = 1.0 if want >= 1.8 else 0.5
        # sliding off at 45 deg covers as much along the hop as across it: only the rest was free
        done = float(int(max(0.0, along - side) + 0.3))
        self._blame_step((start[0] + done * h[0], start[1] + done * h[1]), h, w)
        if side >= 0.6 and math.hypot(gx, gz) >= 0.8:
            mx, mz = want * h[0] - gx, want * h[1] - gz
            self._blame_step(pos, (mx, mz), w, why="slide")
            self._ev("slide", pos=pos, into=(round(mx, 1), round(mz, 1)), metres=round(math.hypot(gx, gz), 1))
        return False

    _stood = None                    # (cell, direction) of a short hop that did nothing, waiting for its second go
    _missed = None                   # {(from cell, aimed cell): short hops that ended in another cell}

    def _missed_again(self, start, pos, want, h):
        """
        A short hop that ends one cell beside the one it was aimed at may be rounding. The same hop,
        the same miss, a second time is something in the way.

        24 Dec 17:48, live, Coronet hall: aimed north-west along a wall he came out 1 m north, half
        the hop "along", so nothing was wrong; hopped back south, and again, for minutes.
        """
        a, b = self._node(*start), self._node(round(start[0] + want * h[0]), round(start[1] + want * h[1]))
        if self._missed is None or len(self._missed) > 200:
            self._missed = {}
        if want > 2.2:
            # 25 Dec, simulator, a closed room: D* sent him 4 m diagonally into a cell of the wall, he slid past and came
            # out beside it. Most of the hop was "along", nothing was wrong, and he got the same plan again for 11
            # minutes. A cell he has never been in, aimed at twice and twice not reached though he came close: a bump.
            ev = self._evidence()
            aim = (start[0] + want * h[0], start[1] + want * h[1])
            here = self._node(*pos)
            if (not self.cfg.get("miss_long_hops", True) or here == b or ev is None or ev.lived_in(b) > 0
                    or max(abs(here[0] - b[0]), abs(here[1] - b[1])) > 2):
                self._missed.pop(b, None)
                return False
            n = self._missed[b] = self._missed.get(b, 0) + 1
            if n < 2:
                return False
            self._missed.pop(b, None)
            return self._blame_step((aim[0] - h[0], aim[1] - h[1]), h, 1.0, why="missed")
        if a == b or self._node(*pos) == b:
            self._missed.pop((a, b), None)
            return False
        n = self._missed[(a, b)] = self._missed.get((a, b), 0) + 1
        return n >= 2 and self._blame_step(start, h, 1.0, why="missed")

    def turn_tap_secs(self):
        """
        How long to hold LEFT/RIGHT this tick: proportional to how far off we are.
        FIX: every correction was a 0.1 s tap (~10°) once per ~2 s tick, about
        5°/s. At 16 m/s that is a 180 m turning circle, and in the simulator the
        bot orbited the waypoint 100 m out for six minutes.
        """
        rate = self.turn_rate(standing=False)
        gain = float(self.cfg.get("steer_gain", 0.6))   # < 1: don't overshoot with coordinate lag
        return max(0.1, min(float(self.cfg.get("steer_max_tap_secs", 0.8)),
                            gain * self.steer_angle_deg / rate))

    def lookahead_waypoint(self):
        """
        A point a few cells along the D* path, not just the next cell.
        FIX: the next cell is only 5 m away; at vehicle speed the bot is past it
        before the next tick, so steering chased a point that kept appearing
        just behind it.
        """
        n = int(self.cfg.get("steer_lookahead_cells", 3))
        # FIX: at ~2 s per tick a runner covers 20 m between steering decisions,
        # so a point 15 m ahead was behind it by the next tick and it circled.
        # Look at least 1.5 ticks of travel ahead.
        speed = float(getattr(self.r, "max_speed", 0) or 0)
        n = max(n, int(math.ceil(1.5 * speed * self._tick_dt / self.cell)))
        if self.hops():
            n = max(n, int(math.ceil(float(self.cfg.get("hop_look_m", 14.0)) / self.cell)))
        path = self.r.planner.get_planned_path(max_steps=n + 1)
        if len(path) > 1:
            # FIX (in-game): aiming straight at a point 3+ cells along the path
            # cut the corner round the end of a known wall, so the bot walked
            # into the wall it had just mapped. Take the furthest path point it
            # can see in a straight line without crossing a blocked cell.
            start = path[0]
            best = path[1]
            if self.hops() and self._evidence() is not None and float(self.cfg.get("turn_costs_m", 0.0)) > 0:
                k = int(math.ceil(float(self.cfg.get("known_look_m", 24.0)) / self.cell))
                if self.r.planner.known_way:            # on ground he knows; on new ground see turn_costs_m in settings
                    return self._aim(self._fewest_stops(self.r.planner.get_planned_path(max_steps=k)))
            for p in path[1:n + 1]:
                if self._line_clear(start, p):
                    best = p
                else:
                    break
            return self._aim(best)
        wp = self.r.planner.next_waypoint()
        return None if wp is None else self._aim(wp)

    def _walked(self, n) -> bool:
        pl = self.r.planner
        return pl._state(n) == CLEAR or pl.evidence.lived_in(n) > 0

    def _fewest_stops(self, path):
        """
        25 Dec: where to run to next so that the whole stretch ahead takes the least TIME, not the fewest metres.
        He ran 0.9 m/s over ways he knew (a run is 5.5): of 1,396 stops to turn since last night the middle one took
        3.5 s for 2 m, and only 18% of all that time was running. A stop costs 1.7 s and the turn itself 37 deg/s, so
        turning 45 deg costs as much as running 16 m; the route was cut straight only where that cost under 1 m more.
        Now: the cheapest way along the points of D*'s route, a stop at turn_costs_m plus turn_costs_deg_m a degree,
        the straight lines between them at the price of every step on them.
        """
        c, pl = self.cfg, self.r.planner
        per_stop, per_deg = float(c.get("turn_costs_m", 9.0)), float(c.get("turn_costs_deg_m", 0.15))
        free = self._run_turn_deg()
        nodes = [self._node(*p) for p in path]
        price, INF = self._line_prices(), float("inf")
        # points where a stop can make sense: the corners of the route, and its end
        keep = [0] + [i for i in range(1, len(nodes) - 1)
                      if (nodes[i][0] - nodes[i - 1][0], nodes[i][1] - nodes[i - 1][1])
                      != (nodes[i + 1][0] - nodes[i][0], nodes[i + 1][1] - nodes[i][1])] + [len(nodes) - 1]
        P = [nodes[i] for i in keep]
        along = [sum(pl._edge_cost(u, v) for u, v in zip(nodes[a:b], nodes[a + 1:b + 1])) for a, b in zip(keep, keep[1:])]
        cost, back, way = [0.0] + [INF] * (len(P) - 1), [0] * len(P), [None] * len(P)
        if self.heading is not None:
            way[0] = self.heading
        for j in range(1, len(P)):
            for i in range(j):
                if cost[i] == INF:
                    continue
                dx, dz = P[j][0] - P[i][0], P[j][1] - P[i][1]
                d = math.hypot(dx, dz)
                if d == 0:
                    continue
                u, turn = (dx / d, dz / d), 0.0
                if way[i] is not None:
                    deg = math.degrees(math.acos(max(-1.0, min(1.0, way[i][0] * u[0] + way[i][1] * u[1]))))
                    turn = (0.0 if deg <= free and d >= 8.0 else per_stop) + per_deg * deg if deg > 5.0 else 0.0
                total = cost[i] + turn
                if total >= cost[j]:
                    continue
                total += along[i] if i == j - 1 else price(P[i], P[j], cost[j] - total)
                if total < cost[j]:
                    cost[j], back[j], way[j] = total, i, u
        j, after = len(P) - 1, None
        while back[j]:
            j, after = back[j], j
        # 25 Dec 10:16, live: 18 of 67 s went on stopping at corners he could have run round. Where he never bumped into
        # anything near the corner and the next stretch bears off little, he runs on, and turns off a little early.
        self._run_on = False
        if after is not None and j != after:
            a, b = (P[j][0] - P[0][0], P[j][1] - P[0][1]), (P[after][0] - P[j][0], P[after][1] - P[j][1])
            bend = math.degrees(abs(math.atan2(a[0] * b[1] - a[1] * b[0], a[0] * b[0] + a[1] * b[1])))
            ev = pl.evidence
            if bend <= self._run_turn_deg() and not ev.failed(P[j]) and ev.near_failed(P[j], 2) == 0:
                self._run_on = True
                if math.hypot(*a) <= float(c.get("cut_corner_m", 3.0)) and price(P[0], P[after]) < INF:
                    j, self._run_on = after, False
        return path[keep[j]]

    _run_on = False                 # the next point is a corner to run round, not one to stop at

    def _run_turn_deg(self) -> float:
        """How far off the nose the next point may be for him to turn while running."""
        look = getattr(self.r, "mouse_look", None)
        if look is not None and look.on:
            return float(self.cfg.get("mouse_run_turn_deg", 50.0))
        return float(self.cfg.get("run_turn_deg", 20.0))

    def _line_prices(self):
        """price(a, b, limit): what running straight from cell a to cell b costs, step by step (every cell the line
        touches; near its edge the dearer side counts). Only over ground he
        walked, or up to cut_beside cells beside it, away from bumps: a saved turn is worth 20 m, and at that price
        he went for walls he hadn't touched yet. Stops counting above limit."""
        pl, seen = self.r.planner, {}
        r = int(self.cfg.get("cut_beside", 0))

        def near_track(n):
            ev = pl.evidence
            return (r > 0 and pl._state(n) == UNEXPLORED and not ev.failed(n) and ev.near_failed(n, r) == 0
                    and n not in getattr(ev, "twin_wall", ()) and n not in pl._slow
                    and not (hasattr(ev, "between") and ev.between(n) > 0)
                    and any(ev.lived_in((n[0] + i, n[1] + j)) > 0
                            for i in range(-r, r + 1) for j in range(-r, r + 1)))

        def step(u, v):
            if (u, v) not in seen:
                m = math.dist(u, v)
                seen[(u, v)] = (0.0 if not m else pl._edge_cost(u, v) / m if self._walked(v)
                                else pl.cost_clear if near_track(v) else float("inf"))
            return seen[(u, v)]

        def price(a, b, limit=float("inf")):
            dx, dz = b[0] - a[0], b[1] - a[1]
            k = max(abs(dx), abs(dz))
            if k == 0:
                return 0.0
            m, total, u = math.hypot(dx, dz) / k, 0.0, a
            for i in range(1, k + 1):
                x, z = a[0] + dx * i / k, a[1] + dz * i / k
                v = (int(math.floor(x + 0.5)), int(math.floor(z + 0.5)))
                p = step(u, v)
                fx, fz = x - v[0], z - v[1]
                side = (v[0] + (1 if fx > 0 else -1), v[1]) if abs(fx) > abs(fz) else (v[0], v[1] + (1 if fz > 0 else -1))
                if max(abs(fx), abs(fz)) > 0.25:            # the line runs near the edge: the cell beside it counts too
                    p = max(p, step(u, side) if side != u and max(abs(side[0] - u[0]), abs(side[1] - u[1])) == 1 else 0.0)
                total += p * m
                if total >= limit:
                    return float("inf")
                u = v
            return total
        return price

    def _aim(self, p):
        """22 Dec: the HUD gives whole metres, so with 1 m cells the reading n IS cell n, but a
        path point is that cell's centre, n + 0.5. Steering from n to m + 0.5 aimed half a cell
        to the north-east of the route all the time (into door frames). Shift the point so the
        direction is cell to cell. Bigger cells: the reading isn't a cell, leave it."""
        res = float(getattr(self.r.planner, "resolution", 0) or 0)
        if res != 1.0 or not self.cfg.get("aim_cell_to_cell", True):
            return p
        return (p[0] - 0.5, p[1] - 0.5)

    def _line_clear(self, a, b):
        if self._evidence() is not None:
            return self._line_as_good_as_route(a, b)
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        steps = max(1, int(d))
        for i in range(1, steps + 1):
            t = i / steps
            if self.r.planner._state(self._cell_of(a[0] + t * (b[0] - a[0]),
                                                   a[1] + t * (b[1] - a[1]))) == BLOCKED:
                return False
        return True

    def _line_as_good_as_route(self, a, b) -> bool:
        """22 Dec: evidence mode never writes BLOCKED, so the corner-cutting guard above passed
        everything since 2 Dec. 22:52 run, Coronet west door: D* went down the wall and out of
        the door, the bot steered at a point 3 cells on, diagonally into the door frame, 13
        times. Now the straight line must cost no more than D*'s own way to that point, and may
        only touch never-walked ground if the route does too."""
        pl = self.r.planner
        na, nb = self._node(*a), self._node(*b)
        route = [self._node(*p) for p in pl.get_planned_path(max_steps=60)]
        if nb not in route:
            return False
        route = route[:route.index(nb) + 1]

        def walked(n):
            return pl._state(n) == CLEAR or pl.evidence.lived_in(n) > 0
        r = int(self.cfg.get("cut_beside", 0))
        beside = {}

        def near_track(n):
            """24 Dec, night: a track he walked once is one cell wide, and zigzags. Held to it, he made 281 hops
            of 1-2 m over 190 m (simulator, his own track in Bela Vistal: 310 s; with this 60). Up to cut_beside
            cells off it is fine where nothing he ever ran into is any nearer than that."""
            if n not in beside:
                ev = pl.evidence
                beside[n] = (r > 0 and pl._state(n) == UNEXPLORED and not ev.failed(n) and ev.near_failed(n, r) == 0
                             and n not in getattr(ev, "twin_wall", ()) and n not in pl._slow
                             and not (hasattr(ev, "between") and ev.between(n) > 0)
                             and any(ev.lived_in((n[0] + i, n[1] + j)) > 0
                                     for i in range(-r, r + 1) for j in range(-r, r + 1)))
            return beside[n]

        def total(nodes):
            return sum(pl.cost_clear * math.dist(u, v) if not walked(v) and near_track(v) else pl._edge_cost(u, v)
                       for u, v in zip(nodes, nodes[1:]))
        k = max(abs(nb[0] - na[0]), abs(nb[1] - na[1]))
        line = [(round(na[0] + (nb[0] - na[0]) * i / k), round(na[1] + (nb[1] - na[1]) * i / k))
                for i in range(k + 1)] if k else [na]
        if total(line) > total(route) + float(self.cfg.get("cut_slack", 1.0)):
            return False

        if all(walked(n) for n in route[1:]):
            m = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / (0.2 * pl.resolution)))
            touched = {self._node(a[0] + (b[0] - a[0]) * i / m, a[1] + (b[1] - a[1]) * i / m)
                       for i in range(m + 1)} - {na}
            return all(walked(n) or near_track(n) for n in touched)
        return True

    _behind_turn = 0
    pivot_side = 0
    _last_pivot_t = 0.0
    _last_grace_t = -1e9

    def pivot(self, side, angle_deg=None):
        """Turn on the spot (FORWARD released) by angle_deg (default: how far off D* is)."""
        c, keys = self.cfg, self.r.keys
        angle = self.steer_angle_deg if angle_deg is None else angle_deg
        # 16 Nov: on foot, turning on the spot is ~42 deg/s. At 100, every "turn 30 deg" after a
        # bump came out as about 12, and the bot walked back into the same wall.
        rate = self.turn_rate(standing=True)
        keys.key_up("FORWARD")
        look, t0 = getattr(self.r, "mouse_look", None), time.time()
        if look is not None and look.on and not self.mounted:       # 25 Dec: a fifth of the time the key takes
            got = look.turn((1 if side > 0 else -1) * angle)
            if got is not None and got * side < 0.5 * angle:        # it didn't work this once: the key for the rest
                rest = angle - got * (1 if side > 0 else -1)
                keys.tap("RIGHT" if side > 0 else "LEFT", rest / rate)
            self.note_idle(time.time() - t0 + 0.2)
        else:
            keys.tap("RIGHT" if side > 0 else "LEFT", angle / rate)
            self.note_idle(angle / rate + float(c.get("turn_settle_s", 0.6)))
        if self.heading is not None:            # dead-reckon; movement corrects it
            var = self._hvar
            self._seed_heading(self._rot(self.heading, side * int(c.get("right_turn_sign", -1)) * angle))
            self._hvar = var + (0.05 * angle) ** 2
        if self.mounted or not c.get("heading_dead_reckon", True):
            self._prev_pos = None
        self._finish_turn()
        self._behind_turn = 0
        # Not resetting the stop/grind detection here: pivoting every tick
        # against a wall hid the fact that it was stuck (simulator).
        self._last_pivot_t = time.time()
        # 22 Dec: 64 of the 127 stucks on 2 Dec came within 1.6 s of a turn on the spot or a scan.
        # Speed is a rolling average, so it was still ~0 from standing and turning, and "just
        # turned" was filed as a bump on open floor. Give it time to get moving; at most once per
        # turn_grace_every_s, so turning again and again against a real wall is still caught.
        # 24 Dec: with the driving clock the turn itself no longer counts, so no grace is needed.
        grace = 0.0 if c.get("drive_clock", True) else float(c.get("turn_grace_s", 1.5))
        if grace > 0 and time.time() - self._last_grace_t >= float(c.get("turn_grace_every_s", 4.0)):
            self._last_grace_t = time.time()
            self.hold_stuck(grace)
        self._ev("pivot", side="RIGHT" if side > 0 else "LEFT", angle=angle)

    def _finish_turn(self, tries: int = 3) -> None:
        """Look where the turn ended (the radar) and turn the rest. Reckoned turns were 5 to 16 deg out."""
        read, want = getattr(self.r, "true_heading", None), self.heading
        if read is None or want is None or self.mounted:
            return
        tol = float(self.cfg.get("turn_tol_deg", 4.0))
        for i in range(tries + 1):
            h = read()
            if h is None:
                return
            self.face(h)
            off = math.degrees(math.atan2(h[1] * want[0] - h[0] * want[1], h[0] * want[0] + h[1] * want[1]))    # + = to the right
            if abs(off) <= tol or i == tries:
                return
            look = getattr(self.r, "mouse_look", None)
            if look is not None and look.on and i == 0 and abs(off) >= 8.0:
                t0 = time.time()
                look.turn(off)
                self.note_idle(time.time() - t0)
                continue
            secs = max(0.03, abs(off) / self.turn_rate(standing=True))
            self.r.keys.tap("RIGHT" if off > 0 else "LEFT", secs)
            self.note_idle(secs)

    _tick_dt = 0.5           # seconds per main-loop tick (measured)
    _last_tick_t = None
    steer_angle_deg = 0.0

    def _near_cell_edge(self, wx, wz, margin=1.5):
        fx = wx - math.floor(wx / self.cell) * self.cell
        fz = wz - math.floor(wz / self.cell) * self.cell
        return min(fx, self.cell - fx, fz, self.cell - fz) < margin

    def _cell_of(self, wx, wz):
        return (int(math.floor(wx / self.cell)), int(math.floor(wz / self.cell)))

    def _turn_cross(self, dx, dz):
        """Sign-corrected cross product: > 0 means 'turn RIGHT' (see right_turn_sign)."""
        return self.cfg.get("right_turn_sign", 1) * (self.heading[0] * dz - self.heading[1] * dx)

    def steer_toward(self, pos, wx, wz):
        """-1 = left, 0 = straight, +1 = right, toward world point (wx, wz)."""
        if pos is None or self.heading is None:
            return 0
        dx, dz = wx - pos[0], wz - pos[1]
        mag = math.hypot(dx, dz)
        if mag < 1.0:
            return 0
        # FIX: normalise so the deadband is an angle (sin θ), not metres.
        cross = self._turn_cross(dx, dz) / mag
        dot = (self.heading[0] * dx + self.heading[1] * dz) / mag
        self.steer_angle_deg = math.degrees(math.atan2(abs(cross), dot))   # how far off, 0..180
        behind = dot < 0
        if behind:
            # FIX: a target behind has cross ≈ 0 and its sign flips with every
            # wobble, so the bot tapped left, right, left... and drove 700 m the
            # wrong way in the simulator. Pick a side once and keep turning.
            if self._behind_turn == 0:
                self._behind_turn = 1 if cross >= 0 else -1
            return self._behind_turn
        self._behind_turn = 0
        if abs(cross) < self.cfg["steer_deadband"]:
            return 0
        return 1 if cross > 0 else -1

    # ------------------------------------------------------------------
    # Recalibration
    # ------------------------------------------------------------------
    def recal_candidates(self, pos):
        """Non-blocked neighbour cells, best first (D* cost, else target/heading)."""
        if pos is None:
            return []
        cx = int(math.floor(pos[0] / self.cell))
        cz = int(math.floor(pos[1] / self.cell))
        out = []
        for dcx in (-1, 0, 1):
            for dcz in (-1, 0, 1):
                if dcx == 0 and dcz == 0:
                    continue
                nb = (cx + dcx, cz + dcz)
                wx = nb[0] * self.cell + self.cell / 2
                wz = nb[1] * self.cell + self.cell / 2
                if self.r.db.get_state(self.r.planet, wx, wz) == BLOCKED:
                    continue
                if self.r.planner_active:
                    score = self.r.planner.cost_to_goal(nb)
                elif self.target_wx is not None:
                    score = math.hypot(wx - self.target_wx, wz - self.target_wz)
                elif self.heading is not None:
                    ddx, ddz = wx - pos[0], wz - pos[1]
                    mag = math.hypot(ddx, ddz)
                    score = -((self.heading[0] * ddx + self.heading[1] * ddz) / mag if mag > 0 else 0)
                else:
                    score = math.hypot(wx - pos[0], wz - pos[1])
                out.append((score, wx, wz, nb))
        out.sort(key=lambda c: c[0])
        return out

    def attempt_cell(self, pos, wx, wz, duration=None):
        """
        Drive to (wx, wz), steering on the way, for up to `duration` seconds.
        Got there, or got clearly closer -> CLEAR (and seeds heading); otherwise
        the cell is marked BLOCKED (on foot). Returns (success, final_pos).

        FIX: this used to turn on the spot first (align_to_direction), but the
        heading only updates when the bot moves, so the turn ran blind until it
        timed out and the bot then drove off in whatever direction it faced.
        Now it holds FORWARD and steers, so the heading keeps updating.
        """
        duration = self.cfg["recal_attempt_secs"] if duration is None else duration
        if pos is None:
            return False, pos
        d = math.hypot(wx - pos[0], wz - pos[1])
        if d < 0.5:
            return True, pos

        keys = self.r.keys
        keys.stop_movement()
        time.sleep(0.2)
        start = self.r.read_position()
        if start is None:
            return False, pos
        d = math.hypot(wx - start[0], wz - start[1])
        if self.heading is not None and \
                (self.heading[0] * (wx - start[0]) + self.heading[1] * (wz - start[1])) < 0:
            duration += 2.0                       # turning round first takes a while
        self._prev_pos = start
        self._behind_turn = 0

        if self.heading is None:
            # FIX: with no heading, steering returns "straight" and the bot drove
            # 50-80 m in whatever direction it faced. A short pulse gives a heading.
            self._prev_pos = start
            keys.tap("FORWARD", 0.4)
            p = self.r.read_position()
            if p is not None:
                self.update_heading(p)
                start = p
                d = math.hypot(wx - start[0], wz - start[1])
        target_cell = self._cell_of(wx, wz)
        travelled, last_p = 0.0, start
        holding = False
        mode = None              # None = forward/turning, "back" = reversing
        deadline = time.time() + duration
        final_pos = start
        while time.time() < deadline:
            if self.r.should_stop():
                break
            p = self.r.read_position()
            if p is None:
                continue
            final_pos = p
            travelled += math.hypot(p[0] - last_p[0], p[1] - last_p[1])
            last_p = p
            if mode != "back":
                self.update_heading(p)
            left = math.hypot(wx - p[0], wz - p[1])
            if travelled > d + 15.0:
                break        # wandering or overshooting: give up on this cell
            # FIX: stop at the cell instead of holding FORWARD for the full
            # duration (a 20 m leg became 100 m on a swoop)
            if left <= max(1.5, 0.2 * d) or (self._cell_of(*p) == target_cell and d - left >= 1.0):
                break
            if self.heading is not None and left > 0.5:
                dot = (self.heading[0] * (wx - p[0]) + self.heading[1] * (wz - p[1])) / left
                if mode == "back" or (mode is None and dot < -0.5):
                    # Cell (mostly) behind: reverse into it rather than turning
                    # round. Turning on foot means a forward pulse for every
                    # 30° to see the new heading, which spiralled 12 m round a 5 m cell.
                    if mode != "back":
                        if holding:
                            keys.key_up("FORWARD"); holding = False
                        keys.key_down("BACK"); mode = "back"
                    if dot > -0.2:            # no longer behind us: stop reversing
                        break
                    continue
                if dot < 0.64:
                    # More than ~50° off: turn with FORWARD released, then a short
                    # forward pulse so the heading (from movement) updates. Holding
                    # FORWARD while turning drove a 10 m circle round a 5 m cell.
                    if holding:
                        keys.key_up("FORWARD"); holding = False
                    turn = 1 if self._turn_cross(wx - p[0], wz - p[1]) >= 0 else -1
                    keys.tap("RIGHT" if turn > 0 else "LEFT", 0.25)
                    keys.tap("FORWARD", 0.15)
                    continue
            if not holding:
                keys.key_down("FORWARD"); holding = True
            turn = self.steer_toward(p, wx, wz)
            if turn:
                keys.tap("RIGHT" if turn > 0 else "LEFT", 0.1)
        if holding:
            keys.key_up("FORWARD")
        if mode == "back":
            keys.key_up("BACK")

        progress = math.hypot(final_pos[0] - start[0], final_pos[1] - start[1])
        # FIX: success used to be "moved 1.5 m in any direction", and the target
        # cell was then stamped CLEAR. Sliding along a wall counted, so cells
        # INSIDE the wall were marked clear again and again, and the bot never
        # learnt the wall. Now it must have got closer, and the cell is only
        # marked CLEAR if the bot actually got there.
        left = math.hypot(wx - final_pos[0], wz - final_pos[1])
        # in the cell AND actually moved towards it (a bot pressed against a wall
        # can already be reported inside the wall's 5 m cell)
        reached = self._cell_of(*final_pos) == target_cell and d - left >= 1.0
        closer = d - left >= max(1.5, 0.5 * d)
        tag = " (mounted: not mapped)" if self.mounted else ""
        if reached or closer:
            self.mark(final_pos[0], final_pos[1], CLEAR)
            if self.r.planner_active and reached:
                self.mark(wx, wz, CLEAR, replan_now=True)
            print(f"[CELL] ({wx:.0f},{wz:.0f}) CLEAR (moved {progress:.1f}m){tag}")
            if self.heading is not None:
                self._seed_heading(self.heading)    # latest facing, from the drive
            return True, final_pos

        if d - left >= 1.0 or progress >= 4.0:
            # Got closer but didn't get there, or moved about without getting
            # closer (turning round took too long). Either way it says nothing
            # about the cell: don't mark it. BLOCKED = pushed and couldn't move.
            print(f"[CELL] ({wx:.0f},{wz:.0f}) not reached (moved {progress:.1f}m), not marked{tag}")
            return False, final_pos
        # FIX: never mark the target BLOCKED from here. With ~2 s position
        # reads, "didn't move" mostly meant "hadn't got going yet", and clear
        # cells the bot had just come through were marked as walls. Real
        # obstacles are marked by the main loop when the bot is pushing into one.
        print(f"[CELL] ({wx:.0f},{wz:.0f}) not reached (moved {progress:.1f}m), not marked{tag}")
        return False, final_pos

    def align_to_direction(self, ndx, ndz, timeout=3.0):
        """
        Rotate until heading matches (ndx, ndz) within 15 degrees.

        NOT USED any more (attempt_cell steers while driving instead). Kept for
        reference: the heading only updates when the bot has moved >= 1 m, but
        this loop only turns on the spot, so it usually ran to the timeout.
        """
        deadline = time.time() + timeout
        keys = self.r.keys
        while time.time() < deadline:
            if self.r.should_stop():
                return
            if self.heading is not None:
                dot = max(-1.0, min(1.0, self.heading[0] * ndx + self.heading[1] * ndz))
                if math.degrees(math.acos(dot)) < 15:
                    return
                keys.tap("RIGHT" if self._turn_cross(ndx, ndz) > 0 else "LEFT", 0.1)
            else:
                keys.tap("RIGHT", 0.1)
            p = self.r.read_position()
            if p is not None:
                self.update_heading(p)
            time.sleep(0.05)

    # ------------------------------------------------------------------
    # Cross exploration (once at startup)
    # ------------------------------------------------------------------
    def run_cross_exploration(self, origin_pos):
        """
        Seed the heading with a 2s forward move (the bot has just aligned to
        arrow = N), take a first target estimate from it, then try 20m legs
        forward and back (and left/right if both were short).
        Returns (target_wx, target_wz), either can be None.
        """
        cfg = self.cfg
        keys = self.r.keys
        print(f"\n🔍  Cross exploration from ({origin_pos[0]:.0f},{origin_pos[1]:.0f})...")

        def try_leg(label, dx, dz):
            wx = origin_pos[0] + dx * cfg["explore_leg_m"]
            wz = origin_pos[1] + dz * cfg["explore_leg_m"]
            print(f"   Leg {label}: attempting ({wx:.0f},{wz:.0f})")
            success, final = self.attempt_cell(origin_pos, wx, wz, duration=cfg["explore_leg_secs"])
            travelled = math.hypot(final[0] - origin_pos[0], final[1] - origin_pos[1])
            leg_dist = self.r.read_target_distance()
            if leg_dist is not None:
                self.estimator.add(final, leg_dist)     # sideways legs fix the target best
            print(f"   Leg {label}: {'CLEAR' if success else 'BLOCKED'} ({travelled:.1f}m) — returning")
            self.attempt_cell(final, origin_pos[0], origin_pos[1], duration=cfg["explore_leg_secs"])
            return travelled

        origin_dist = self.r.read_target_distance()
        print("   Seeding forward direction...")
        keys.key_down("FORWARD")
        time.sleep(2.0)
        keys.key_up("FORWARD")
        seed = self.r.read_position()
        seed_dist = self.r.read_target_distance()

        if seed is not None and seed[0] != origin_pos[0]:
            fdx, fdz = seed[0] - origin_pos[0], seed[1] - origin_pos[1]
            fmag = math.hypot(fdx, fdz)
            if fmag > 0.5:
                fwd = (fdx / fmag, fdz / fmag)
                self._seed_heading(fwd)
                self.mark(seed[0], seed[1], CLEAR)
                print(f"   Forward direction: ({fwd[0]:.2f},{fwd[1]:.2f})")
                if seed_dist is not None:
                    # first reading (arrow was N after the align); the legs add more
                    self.estimator.add(origin_pos, origin_dist)
                    self.estimator.add(seed, seed_dist, "N", fwd)
                    est = self.estimator.solve()
                    if est is not None:
                        self.target_wx, self.target_wz = est
                        print(f"   First target guess: ({est[0]:.0f},{est[1]:.0f}) dist={seed_dist}m "
                              f"(±{self.estimator.sigma_m:.0f}m)")
            if cfg.get("cross_explore_legs", False):
                self.attempt_cell(seed, origin_pos[0], origin_pos[1], duration=cfg["explore_leg_secs"])
        else:
            print("   Seed move failed — heading unknown, using origin")

        # Marc, 16 Nov: "the forward and backward leg is absolutely frustrating, this can't be
        # needed anymore". It isn't: the 2 s seed above gives the heading and a first guess, and
        # the estimator sharpens it from every reading on the way. The legs (20 m out and back,
        # twice) stay behind a switch, off.
        if not cfg.get("cross_explore_legs", False):
            p = self.r.read_position()
            d = self.r.read_target_distance()
            if p is not None and d is not None:
                self.observe_target(p, d, None)
            print("   Seeded: no exploration legs, estimating on the way.")
            return self.target_wx, self.target_wz

        if self.heading is None:
            print("   No heading — skipping cross, will estimate during navigation")
            return self.target_wx, self.target_wz

        fwd = self.heading
        rgt = (fwd[1], -fwd[0])
        bwd = (-fwd[0], -fwd[1])
        lft = (-fwd[1], fwd[0])

        fwd_travel = try_leg("FORWARD", *fwd)
        bwd_travel = try_leg("BACKWARD", *bwd)
        if fwd_travel < 10.0 and bwd_travel < 10.0:
            print("   Narrow passage detected — trying LEFT/RIGHT")
            try_leg("LEFT", *lft)
            try_leg("RIGHT", *rgt)

        # Only hand D* a goal if the legs pinned the target down; otherwise
        # follow the arrow and keep collecting readings.
        p = self.r.read_position()
        d = self.r.read_target_distance()
        if p is not None and d is not None:
            self.observe_target(p, d, None)

        print("   Cross exploration complete.")
        return self.target_wx, self.target_wz

    # ------------------------------------------------------------------
    # Main tick
    # ------------------------------------------------------------------
    def tick(self, pos, speed_pct, arrow, dist):
        """
        One navigation step. Returns:
          -1 / 0 / +1   tap left / nothing / tap right
          "STOP"        stop forward movement (just entered RECALIBRATING)
          "RECAL"       runner should call do_recal()
          "DISMOUNT"    stuck twice in the same place on a vehicle: get off
        """
        self._last_arrow = arrow
        now = time.time()
        if self._last_tick_t is not None and 0 < now - self._last_tick_t < 10:
            self._tick_dt = 0.8 * self._tick_dt + 0.2 * (now - self._last_tick_t)
        self._last_tick_t = now
        if pos is not None and (not self._track or math.hypot(
                pos[0] - self._track[-1][0], pos[1] - self._track[-1][1]) >= 2.0):
            self._track.append(pos)
        if self.state == self.MOVING and self._radar:
            if pos is not None:
                self._anchor(pos)
        elif self.state == self.MOVING:
            self._heading_from_arrow(pos, arrow)
            self.update_heading(pos, during_clean_movement=True)
            self._check_heading_against_arrow(pos, arrow)

        self.mark_clear_interpolated(pos, speed_pct)

        if self.r.planner_active and pos is not None:
            self.r.planner.update_start(pos[0], pos[1])
            self._unseal(pos)

        self.observe_target(pos, dist, arrow)
        self._advance_carrot(pos)
        self._apply_avoid(pos)
        self._apply_penalties()

        if self.state == self.MOVING:
            held = now >= self._no_stuck_until
            # 20 Nov (Marc): walking up a hill is slow, and slow was read as stuck: the
            # hillside got marked blocked and D* routed away from the only way up. Slow but
            # steady progress the way it's going (or uphill) is slow ground, not a wall.
            self._note_motion(pos, now)
            slow = self._slow_progress(now) if held else None
            if slow is not None:
                self._on_slow_ground(pos, now, *slow)
            elif self._slow_since is not None and now - self._slow_since > 1.0:
                self._slow_since = None
            if self.cfg.get("drive_clock", True):
                verdict = self._drive_tick(pos, now, held)
                if slow is not None:
                    self._drive.clear()
                    verdict = None
                if verdict == "circling":
                    turn = self._break_circle(pos, now)
                    if turn:
                        return turn
                    verdict = "grinding"            # it keeps happening here: treat it as an obstacle
                if verdict == "grinding":
                    print("\n[NAV] Moving but getting nowhere (grinding along a wall?)")
                    self._mark_grind_wall(self._grind_track, getattr(self, "_grind_track_t", None))
                if verdict is not None:
                    self._stuck_why = verdict
                    return self._enter_recal(pos)
            elif not held:
                # the runner let go of FORWARD itself (stepping in the last metres, counting
                # arrival readings): slow isn't a bump, so nothing gets marked (Marc, 16 Nov)
                self._stop_ticks = 0
                self._pos_hist.clear()
            elif slow is not None:
                self._stop_ticks = 0
                self._pos_hist.clear()
            elif speed_pct < self.cfg["stop_speed_ratio"]:
                self._stop_ticks += 1
                if self._stop_ticks >= self.cfg["stop_debounce"]:
                    self._stop_ticks = 0
                    return self._enter_recal(pos)
            else:
                self._stop_ticks = 0
            if not self.cfg.get("drive_clock", True) and held and slow is None and self._grinding(pos):
                print("\n[NAV] Moving but getting nowhere (grinding along a wall?)")
                self._mark_grind_wall(self._grind_track, getattr(self, "_grind_track_t", None))
                return self._enter_recal(pos)

            # After an unstick, keep going the new way for a while before D*
            # gets the wheel back. FIX (in-game, Theed): D* turned straight back
            # into the same wall after every 2 s unstick, 31 times in a row.
            esc = self._escape
            if esc is not None and pos is not None and esc["why"] == "follow":
                if self._follow_step(pos, esc):
                    self.steer_by, self.last_waypoint = "follow", esc["target"]
                    return self.steer_toward(pos, *esc["target"])
                esc = self._escape = None
            if esc is not None and pos is not None:
                while esc.get("path") and math.hypot(esc["target"][0] - pos[0], esc["target"][1] - pos[1]) <= 8.0:
                    esc["target"] = esc["path"].pop(0)          # next point back along the track
                if time.time() < esc["until"] and \
                        math.hypot(esc["target"][0] - pos[0], esc["target"][1] - pos[1]) > 8.0:
                    self.steer_by, self.last_waypoint = esc["why"], esc["target"]
                    return self.steer_toward(pos, *esc["target"])
                self._escape = None
                self._ev("escape_done", pos=pos, why=esc["why"])

            if self.r.planner_active and self.r.planner.has_path():
                wp = self.lookahead_waypoint()
                if wp is not None:
                    self.steer_by, self.last_waypoint = "D*", wp
                    if self.hops(pos):
                        return self._hop_or_run(pos, wp)
                    turn = self.steer_toward(pos, wp[0], wp[1])
                    # FIX (in-game "big circles"): turning round while running
                    # takes a 40 m loop at 2 s per tick. Stop and turn on the spot.
                    # 24 Dec: or when the point is inside its turning circle: it can't run there.
                    if turn and (self.steer_angle_deg >= float(self.cfg.get("pivot_deg", 100.0))
                                 or self._out_of_reach(pos, wp)) \
                            and time.time() - self._last_pivot_t > float(self.cfg.get("pivot_every_s", 3.0)):
                        self.pivot_side = turn
                        return "PIVOT"
                    return turn
            self.steer_by, self.last_waypoint = "arrow", None

            # 21 Nov (Corellia, after the fresh login): the HUD waypoint window is
            # closed, so the arrow never comes and the old fallback returned 0 =
            # drive straight and wander (the 21:39 run: arrow null the whole time,
            # no D* path at 6.9 km, ~15 min circling the plaza pillars). When the
            # target's coordinates are known (goto), steer by bearing instead.
            if arrow is None and self.known_target is not None:
                self.steer_by = "bearing"
                return self.steer_toward(pos, *self.known_target)

            # No confident estimate yet: follow the arrow. It's drawn relative to
            # the screen, so E = target on your right = press RIGHT, whatever the
            # world axes do. FIX: S/SE/SW used to return 0 = drive straight away.
            self.steer_angle_deg = float(ARROW_DEG.get(arrow, 0))
            if self.steer_angle_deg > 180:
                self.steer_angle_deg = 360 - self.steer_angle_deg
            if arrow in ("NE", "E", "SE", "S"):
                return 1
            if arrow in ("NW", "W", "SW"):
                return -1
            return 0

        if self.state == self.RECALIBRATING:
            return "RECAL"
        return 0

    _last_arrow = None
    steer_by = "-"
    last_waypoint = None

    def _ev(self, kind, **fields):
        rec = getattr(self.r, "rec", None)
        if rec is not None:
            rec.event(kind, **fields)
    _heading_warned = 0.0
    _arrow_off = 0

    def _heading_from_arrow(self, pos, arrow):
        """24 Dec: no heading yet, but the target is known: the arrow gives the facing to 22 deg.
        Without this the first heading came from running 3 m blind, often along a wall."""
        if (self.heading is None and self.known_target is not None and pos is not None and arrow in ARROW_DEG
                and not self.mounted and self.cfg.get("heading_dead_reckon", True)):
            dx, dz = self.known_target[0] - pos[0], self.known_target[1] - pos[1]
            if math.hypot(dx, dz) >= 5.0:
                f = math.atan2(dz, dx) - int(self.cfg.get("right_turn_sign", -1)) * math.radians(ARROW_DEG[arrow])
                self._seed_heading((math.cos(f), math.sin(f)))
                self._hvar = 13.0 ** 2
                self._anchor(pos)

    def _check_heading_against_arrow(self, pos, arrow):
        """
        The arrow says where the target is relative to the way the bot faces.
        With a good target estimate that gives the facing, to within one sector.
        If the heading from position deltas disagrees by more than ~70°, it's
        wrong (lag, sliding, a reversed move): use the arrow's instead.
        FIX: the heading was sometimes 90-180° out and D* steered off with it.
        """
        # 24 Dec, live, Keren: a known target has no estimate to be sure of (0 readings), so this
        # check had never once run on a goto or a trip. He walked 40 s facing 146 deg from where he
        # thought, with the arrow saying so every tick.
        known = self.known_target is not None
        if (pos is None or self.heading is None or arrow not in ARROW_DEG or self.target_wx is None
                or not (known or self.estimator.confident(self._confident_sigma(self._est_dist_at_last or 0)))):
            return
        bearing = math.atan2(self.target_wz - pos[1], self.target_wx - pos[0])
        far = math.hypot(self.target_wx - pos[0], self.target_wz - pos[1])
        if far < (2.5 if known else 30):
            return
        # arrow = clockwise-from-facing when right_turn_sign is -1
        sign = int(self.cfg.get("right_turn_sign", -1))
        facing = bearing - sign * math.radians(ARROW_DEG[arrow])
        cur = math.atan2(self.heading[1], self.heading[0])
        err = (cur - facing + math.pi) % (2 * math.pi) - math.pi
        if self.cfg.get("heading_dead_reckon", True) and not self.mounted and self.known_target is not None:
            # 24 Dec: the target is known, so the arrow's sector is a hard limit: go to its edge, not
            # its middle. (35 deg of slack and a jump to the middle before.)
            # 24 Dec, Yavin 4: not looking within 8 m left him 3 min hopping 50-80 deg off, 3 m from where
            # he had to be. Close by, whole metres on both sides make the bearing worth less: more slack.
            blur = math.degrees(1.0 / far) if far >= 8.0 else math.degrees(math.atan(1.4 / far))
            slack = 22.5 + 4.0 + blur
            e = math.degrees(err)
            if abs(e) > slack:
                self._arrow_off += 1
                if self._arrow_off >= 2:                # two looks in a row: not a misread arrow
                    self._ev("heading_clamped", pos=pos, arrow=arrow, err_deg=round(e))
                    edge = 22.5 if far >= 8.0 else slack - 4.0
                    self.heading = self._rot(self.heading, -(abs(e) - edge) * (1 if e > 0 else -1))
                    self._hvar = 10.0 ** 2
                    self._anchor(pos)
            else:
                self._arrow_off = 0
            return
        # The arrow pins the facing to its 45° sector (±22.5°) plus slack
        if abs(err) > math.radians(float(self.cfg.get("arrow_heading_tolerance_deg", 35.0))):
            # (Also normal while sliding along a wall: moving sideways, facing the wall.)
            now = time.time()
            if now - self._heading_warned > 10:
                print(f"\n[NAV] Heading disagrees with the arrow by {abs(math.degrees(err)):.0f}° — using the arrow")
                self._heading_warned = now
            self._ev("heading_override", pos=pos, arrow=arrow, was=self.heading,
                     now=(math.cos(facing), math.sin(facing)), err_deg=abs(math.degrees(err)))
            self._seed_heading((math.cos(facing), math.sin(facing)))

    # ------------------------------------------------------------------
    # Is it stuck? Judged on the time it was really driving (24 Dec)
    # ------------------------------------------------------------------
    _stuck_why = None

    def note_idle(self, secs):
        """It stood still on purpose for this long (a turn on the spot, a scan)."""
        self._idle += max(0.0, float(secs))

    def note_stopped(self):
        """FORWARD has just come up, to look round standing still: he ran from the last look until now
        and no longer. 24 Dec: the standing still counted as running without getting anywhere, and with
        slow frames that was a bump in the middle of an open field (simulator)."""
        if self._drive_last is not None:
            self._driven = max(0.0, time.time() - self._drive_last)

    def _drive_tick(self, pos, now, held):
        """
        None, or why it isn't getting anywhere: "stopped", "grinding" or "circling".

        24 Dec audit of the 2 Dec runs: of 71 stucks, 42 came when it had driven for under 2 of the
        last 6 s (the rest was turning on the spot or scanning), 8 while it ran freely in a small
        circle, and about 16 against something. Every one was saved as a wall. The old rules looked
        at wall-clock time and at a speed averaged over 5 ticks of whole-metre positions.

        Here a clock runs only while FORWARD is held and it isn't turning on the spot:
          stopped   the position hasn't changed for stall_s of driving, or it is still within
                    stall_m after stall_near_s; a change of height buys more time
          grinding  under grind_min_m covered in grind_window_s of driving, slowly
          circling  the same, but at a good pace: nothing is in the way, it can't turn tight enough
        """
        c = self.cfg
        dt = now - self._drive_last if self._drive_last is not None else 0.0
        self._drive_last = now
        idle = min(self._idle, max(dt, 0.0))
        self._idle = max(0.0, self._idle - dt) if dt > 0 else self._idle
        if self._driven is not None:                            # a hop: FORWARD was down this long
            idle, self._idle, self._driven = max(0.0, dt - self._driven), 0.0, None
        if not held or not 0.0 <= dt <= 10.0:
            self._drive.clear()
            return None
        self._drive_clock += dt - idle
        if self._motion:                                        # noted just before this, in the same tick
            self._motion[-1] = self._motion[-1][:3] + (self._drive_clock,)
        if pos is None:
            return None
        if self._hop_fell_short(pos):
            self._drive.clear()
            self._hop_stuck = True
            return "stopped"
        t, h = self._drive_clock, self._height()
        d = self._drive
        d.append((t, pos, h, now))
        win = float(c.get("grind_window_s", 6.0))
        while len(d) > 2 and t - d[1][0] >= win:
            d.popleft()

        # 1. stopped: the very same whole-metre position for stall_s of driving (at 0.6 m/s, the
        # slowest walk uphill, it changes every 1.7 s), or not stall_m away in stall_near_s (pressed
        # against something, the reading can flicker between two metres).
        for reach, need in ((0.5, self._stall_need(d)),
                            (float(c.get("stall_m", 1.2)), float(c.get("stall_near_s", 3.5)))):
            k = 0
            for i in range(len(d) - 1, -1, -1):
                if math.hypot(d[i][1][0] - pos[0], d[i][1][1] - pos[1]) >= reach:
                    k = i + 1
                    break
            still = t - d[k][0]
            if still < need:
                continue
            hs = [e[2] for e in list(d)[k:] if e[2] is not None]
            climbing = len(hs) >= 2 and max(hs) - min(hs) >= 1.0
            if not (climbing and still < 2.0 * need):
                d.clear()
                return "stopped"

        # 2. covering no ground
        if t - d[0][0] < 0.8 * win:
            return None
        span = max(math.hypot(e[1][0] - d[0][1][0], e[1][1] - d[0][1][1]) for e in d)
        if span >= float(c.get("grind_min_m", 8.0)):
            return None
        if self._steady_short_progress(d):
            return None                                         # slow ground: _slow_progress decides
        path = sum(math.hypot(b[1][0] - a[1][0], b[1][1] - a[1][1]) for a, b in zip(d, list(d)[1:]))
        pace = path / max(t - d[0][0], 1e-6)
        self._grind_track = [e[1] for e in d]
        self._grind_track_t = [e[3] for e in d]
        d.clear()
        top = float(getattr(self.r, "max_speed", 0) or 5.4)
        return "circling" if pace >= float(c.get("circle_pace", 0.45)) * top else "grinding"

    def _stall_need(self, d):
        """
        Seconds without a new position that mean contact. Usually stall_s, long enough for the slowest
        walk uphill. But stopping dead from a run on level ground is a bump: in the 2 Dec recordings
        the position of a running character never froze for 0.4 s with nothing there. A hill slows him
        down too, but then the height has been changing.
        """
        c = self.cfg
        need, quick = float(c.get("stall_s", 1.8)), float(c.get("stall_dead_s", 1.0))
        k = len(d) - 1
        while k > 0 and math.hypot(d[k - 1][1][0] - d[-1][1][0], d[k - 1][1][1] - d[-1][1][1]) < 0.5:
            k -= 1
        before = [e for e in d if d[k][0] - 1.5 <= e[0] <= d[k][0]]
        if len(before) < 2 or before[-1][0] - before[0][0] < 0.3:
            return need
        pace = math.hypot(before[-1][1][0] - before[0][1][0],
                          before[-1][1][1] - before[0][1][1]) / (before[-1][0] - before[0][0])
        hs = [e[2] for e in d if e[2] is not None]
        level = len(hs) >= 2 and max(hs) - min(hs) < 1.0
        top = float(getattr(self.r, "max_speed", 0) or 5.4)
        return min(need, quick) if level and pace >= 0.6 * top else need

    _drive_last = None
    _idle = _drive_clock = 0.0

    def _steady_short_progress(self, d):
        """Slow, but in a straight line and the way it means to go: flat mud, a gentle slope, a walk
        downhill. The old rule called that a wall after 5.5 s (only climbs were let off)."""
        st = self._slow_cfg()
        if not st.get("enabled", True):
            return False
        (x0, z0), (x1, z1) = d[0][1], d[-1][1]
        net = math.hypot(x1 - x0, z1 - z0)
        path = sum(math.hypot(b[1][0] - a[1][0], b[1][1] - a[1][1]) for a, b in zip(d, list(d)[1:]))
        if net < float(st.get("min_progress_m", 2.0)) or net < float(st.get("flat_efficiency", 0.7)) * path:
            return False
        goal = self.last_waypoint or ((self.target_wx, self.target_wz) if self.target_wx is not None else None)
        if goal is None:
            return False
        gx, gz = goal[0] - x0, goal[1] - z0
        gn = math.hypot(gx, gz)
        return gn > 1.0 and ((x1 - x0) * gx + (z1 - z0) * gz) / (net * gn) >= math.cos(
            math.radians(float(st.get("align_deg", 40.0))))

    def _break_circle(self, pos, now):
        """Running freely but going round and round: stop and turn on the spot to face the next point.
        Nothing is marked: it touched nothing. Again and again in one place: give up on that (0)."""
        self._circled.append((now, pos))
        here = [1 for t, p in self._circled if now - t <= 60.0 and pos is not None
                and math.hypot(p[0] - pos[0], p[1] - pos[1]) <= 10.0]
        print(f"\n[NAV] Going round in circles ({len(here)}x here): stopping to turn")
        self._ev("circling", pos=pos, times=len(here), heading=self.heading, off_deg=self.steer_angle_deg)
        if len(here) >= int(self.cfg.get("circle_max", 3)):
            self._circled.clear()
            return 0
        wp = self.lookahead_waypoint() if self.r.planner_active else self.last_waypoint
        if wp is None or self.heading is None or pos is None:
            return 0
        self.last_waypoint = wp
        turn = self.steer_toward(pos, wp[0], wp[1])
        if not turn:
            return 0
        self.pivot_side = turn
        return "PIVOT"

    _no_stuck_until = 0.0

    def hold_stuck(self, secs):
        """The runner isn't holding FORWARD: don't read slow as stuck for this long."""
        self._no_stuck_until = max(self._no_stuck_until, time.time() + secs)
        self._stop_ticks = 0

    # ------------------------------------------------------------------
    # Slow ground: hills (20 Nov)
    # ------------------------------------------------------------------
    def _slow_cfg(self) -> dict:
        return self.cfg.get("slow_terrain") or {}

    def _height(self):
        p = getattr(self.r, "player", None)
        try:
            return float(p[1]) if p is not None and p[1] is not None else None
        except (TypeError, IndexError, ValueError):
            return None

    def _note_motion(self, pos, now):
        if pos is None:
            return
        win = float(self.cfg.get("grind_window_s", 6.0))
        self._motion.append((now, pos, self._height(), self._drive_clock))
        while self._motion and now - self._motion[0][0] > 3.0 * win:
            self._motion.popleft()

    def _slow_progress(self, now):
        """
        (speed ratio, metres climbed) when the bot is moving slowly but surely over the last
        grind_window_s: at least min_progress_m covered, and either the way it means to go
        (within align_deg of its D* waypoint / target) or uphill by climb_min_m. None otherwise.

        Sliding along a wall goes sideways (not aligned) or back and forth (no net progress),
        and pushing into one makes no progress at all, so those are still stuck.
        """
        st = self._slow_cfg()
        if not st.get("enabled", True):
            return None
        win = float(self.cfg.get("grind_window_s", 6.0))
        m = [e for e in self._motion if now - e[0] <= win]
        if len(m) < 3 or now - m[0][0] < 0.8 * win:
            return None
        (t0, p0), (t1, p1) = m[0][:2], m[-1][:2]
        dx, dz = p1[0] - p0[0], p1[1] - p0[1]
        net = math.hypot(dx, dz)
        if net < float(st.get("min_progress_m", 2.0)):
            return None
        heights = [e[2] for e in m if e[2] is not None]
        climb = 0.0
        if len(heights) >= 3:
            k = max(1, len(heights) // 3)
            first, last = sorted(heights[:k]), sorted(heights[-k:])
            climb = last[len(last) // 2] - first[len(first) // 2]
        aligned = False
        goal = self.last_waypoint
        if goal is None and self.target_wx is not None:
            goal = (self.target_wx, self.target_wz)
        if goal is not None:
            gx, gz = goal[0] - p0[0], goal[1] - p0[1]
            gn = math.hypot(gx, gz)
            if gn > 1.0:
                aligned = (dx * gx + dz * gz) / (net * gn) >= math.cos(math.radians(float(st.get("align_deg", 40.0))))
        climbing = climb >= float(st.get("climb_min_m", 1.0))
        if not climbing:
            # Flat but slow (water, mud): only after steady progress over a longer stretch.
            # Boxed in, the bot shuffles back and forth and a short window can look like
            # progress (simulator, 8 m pen: it never gave up).
            if not aligned:
                return None
            long_win = float(st.get("flat_window_s", 3.0 * win))
            ml = [e for e in self._motion if now - e[0] <= long_win]
            if now - ml[0][0] < 0.8 * long_win:
                return None
            lnet = math.hypot(ml[-1][1][0] - ml[0][1][0], ml[-1][1][1] - ml[0][1][1])
            path = sum(math.hypot(b[1][0] - a[1][0], b[1][1] - a[1][1]) for a, b in zip(ml, ml[1:]))
            if lnet < 2.0 * float(st.get("min_progress_m", 2.0)) or lnet < float(st.get("flat_efficiency", 0.7)) * path:
                return None
        speed = net / max(t1 - t0, 1e-6)
        if self.cfg.get("drive_clock", True):
            # 24 Dec 18:30: hop, stop, look, turn, hop: 10-30% "speed" by the clock on the wall. 78 cells
            # of flat port floor were filed as slow ground in one trip, for good, and once he set off on
            # a hillside zig-zag in the middle of the hall. Only the time he runs counts. (The newest
            # entry has no driving time yet.)
            e, need = list(self._motion)[:-1], float(st.get("min_run_s", 2.0))
            i = next((i for i in range(len(e) - 1, -1, -1) if e[-1][3] - e[i][3] >= need), None)
            if i is None:
                return None
            speed = sum(math.hypot(b[1][0] - a[1][0], b[1][1] - a[1][1])
                        for a, b in zip(e[i:], e[i + 1:])) / (e[-1][3] - e[i][3])
        top = float(getattr(self.r, "max_speed", 0) or 10.0)
        ratio = speed / top
        if ratio >= float(st.get("slow_below_ratio", 0.6)):
            return None                                     # normal going: nothing to do
        return ratio, climb

    def _on_slow_ground(self, pos, now, ratio, climb):
        """Slow but moving: remember the ground as slow (priced, never a wall) and, if it's a
        steep climb on foot, zig-zag up it."""
        st = self._slow_cfg()
        first = self._slow_since is None
        if first:
            self._slow_since = now
        if pos is not None:
            if first:
                print(f"\n[NAV] Slow going ({ratio * 100:.0f}% speed, climbed {climb:.1f} m): "
                      f"a hill, not a wall - carrying on")
                self._ev("slow_ground", pos=pos, ratio=round(ratio, 2), climb=round(climb, 1))
            cell = self._cell_of(*pos)
            if cell not in self._slow_noted:
                self._slow_noted.add(cell)
                try:
                    self.r.db.mark_slow(self.r.planet, pos[0], pos[1], ratio, self._height(), self.r.db.res)
                except AttributeError:
                    pass                                    # a test double without the slow table
                if self.r.planner_active and hasattr(self.r.planner, "note_slow"):
                    self.r.planner.note_slow(pos[0], pos[1], ratio)
        # Zig-zag: straight up a steep hill is the slowest way up (as in the game). Angle
        # off the line, alternating sides, like a path up a hillside.
        if (st.get("switchback", True) and not self.mounted and pos is not None
                and ratio < float(st.get("switchback_below_ratio", 0.25))
                and climb >= float(st.get("climb_min_m", 1.0))
                and now - self._slow_since >= float(st.get("switchback_after_s", 10.0))
                and self._escape is None
                and now - self._last_zig_t >= float(st.get("switchback_s", 6.0))):
            goal = self.last_waypoint
            if goal is None and self.target_wx is not None:
                goal = (self.target_wx, self.target_wz)
            if goal is None:
                return
            base = math.atan2(goal[1] - pos[1], goal[0] - pos[0])
            ang = base + self._zig * math.radians(float(st.get("switchback_deg", 35.0)))
            leg = float(st.get("switchback_leg_m", 25.0))
            target = (pos[0] + leg * math.cos(ang), pos[1] + leg * math.sin(ang))
            self._escape = {"until": now + float(st.get("switchback_s", 6.0)), "target": target,
                            "why": "switchback", "path": []}
            self._ev("switchback", pos=pos, side=self._zig, target=target)
            self._zig, self._last_zig_t = -self._zig, now

    def _grinding(self, pos, now=None):
        """
        True if the bot has covered less than grind_min_m in the last
        grind_window_s although it isn't 'stopped'. FIX: pressed against a wall
        at an angle the game slides the bot along it, so the speed never drops
        below stop_speed_ratio and the bot ground back and forth for minutes.
        """
        if pos is None:
            return False
        now = time.time() if now is None else now
        win = float(self.cfg.get("grind_window_s", 6.0))
        hist = self._pos_hist
        hist.append((now, pos))
        while hist and now - hist[0][0] > win:
            hist.popleft()
        if now - hist[0][0] < 0.8 * win:
            return False
        span = max(math.hypot(p[0] - hist[0][1][0], p[1] - hist[0][1][1]) for _, p in hist)
        if span < float(self.cfg.get("grind_min_m", 8.0)):
            self._grind_track = [p for _, p in hist]
            self._grind_track_t = [t for t, _ in hist]
            hist.clear()
            return True
        return False

    def _mark_grind_wall(self, track, times=None):
        """
        While grinding the bot slid along the obstacle, so the cells just beside
        that track, on the side it was trying to go, are probably the obstacle.

        28 Nov (Coronet starport, run 085313): this sealed the bot in. It ran
        head-on into a wall; the speed reading lags, so the grind check fired
        before the stop check, and the cells beside 10 m of ordinary running
        were marked as wall: 29 of the run's 114 blocked marks were cells the
        bot had stood in, including the door it came in by and the gap past the
        wall, until D* had no route left (path_cost=inf) and sent it 120 m away.
        Now:
          - a head-on stop (hardly moved in the last grind_slide_s) is not a
            slide: nothing is marked here, the stuck mark blames the one cell;
          - cells the bot stood in on this track, and cells already known
            (walked CLEAR, BLOCKED, SUSPECT), are never touched;
          - a slide is a guess, not a contact: cells become SUSPECT (dear for
            D*, BLOCKED on a real bump), so guesses alone can't close a route.
        """
        if self.mounted or not track or not self.r.planner_active:
            return
        if self.cfg.get("map_only_when_stuck", False):
            return                                  # only stuck marks (8 Nov)
        (x0, z0), (x1, z1) = track[0], track[-1]
        lx, lz = x1 - x0, z1 - z0
        ln = math.hypot(lx, lz)
        wp = self.lookahead_waypoint()
        if ln < 1.0 or wp is None:
            return
        if times and len(times) == len(track):
            slide_s = float(self.cfg.get("grind_slide_s", 2.0))
            recent = [p for t, p in zip(times, track) if times[-1] - t <= slide_s]
            moved = max(math.hypot(p[0] - recent[-1][0], p[1] - recent[-1][1]) for p in recent)
            if moved < float(self.cfg.get("grind_slide_min_m", 1.5)):
                print("[NAV] Stopped head-on, not sliding: no slide marks")
                self._ev("grind_skipped", why="head_on", moved=round(moved, 1))
                return
        nx, nz = -lz / ln, lx / ln                      # perpendicular to the slide
        if nx * (wp[0] - x1) + nz * (wp[1] - z1) < 0:   # towards where it wanted to go
            nx, nz = -nx, -nz
        stood = {self._cell_of(x, z) for x, z in track}
        state = SUSPECT if self.cfg.get("grind_marks", "suspect") == "suspect" else BLOCKED
        seen, kept = set(), 0
        for x, z in track:
            bx, bz = x + nx * 1.0, z + nz * 1.0
            c = self._cell_of(bx, bz)
            if c in seen or c in stood:
                continue
            seen.add(c)
            if self.r.db.get_state(self.r.planet, bx, bz) != UNEXPLORED:
                continue                            # walked CLEAR or already marked
            if self.mark(bx, bz, state):
                kept += 1
        if kept:
            print(f"[NAV] Slid along an obstacle: {kept} cells marked "
                  f"{'suspect' if state == SUSPECT else 'blocked'}")

    def _enter_recal(self, pos):
        print("\n[NAV] Stopped — entering RECALIBRATING")
        self._ev("stuck", pos=pos, heading=self.heading, arrow=self._last_arrow, mounted=self.mounted,
                 why=self._stuck_why)
        # after hops the failed step has been blamed already (_judge_hop), exactly and whole
        hopped = self._hop_stuck and self._evidence() is not None and not self.mounted
        self._stuck_why = self._hop = self._driven = None
        self._hops, self._hop_more, self._hop_stuck = (), 0.0, False
        self._drive.clear()
        self.state = self.RECALIBRATING
        # Stuck before D* had a goal: give it the best estimate we have, so the
        # recalibration and D* can plan round the obstacle towards it.
        if not self.r.planner_active and pos is not None and self.target_wx is not None:
            self._set_target(self.target_wx, self.target_wz, self._est_dist_at_last, pos)

        if pos is not None and not hopped:
            self._mark_in_front(pos)

        # FIX: guard pos=None (the original crashed here if coords weren't read)
        if pos is not None:
            # FIX (simulator, dead end on a swoop): "same place" used to mean "near
            # the LAST stuck point", so sliding corner to corner (A, B, A, B...)
            # reset the count every time and it never dismounted. Count every
            # stuck point within stuck_radius_m in the last few minutes.
            now = time.time()
            win = float(self.cfg.get("stuck_window_s", 300.0))
            rad = float(self.cfg["stuck_radius_m"])
            self._stuck_hist = deque(((t, p, h) for t, p, h in self._stuck_hist if now - t <= win),
                                     maxlen=200)
            self._stuck_hist.append((now, pos, self.heading))
            near = [(p, h) for _, p, h in self._stuck_hist
                    if math.hypot(p[0] - pos[0], p[1] - pos[1]) <= rad]
            self._recal_cycles = len(near) - 1
            self._recal_origin = pos
            self._pushes = [(p, h) for p, h in near if h is not None]

            stuck_count = self._recal_cycles + 1
            # FIX (harness run, 7 Nov): wedged in a corner on foot it went
            # through stuck/back/pivot 77 times in 15 min within 3 m of one spot.
            # That many in a tiny radius (not sliding along a long wall) means
            # trapped: give the run up and let the caller decide.
            tight = sum(1 for _, p, _h in self._stuck_hist
                        if math.hypot(p[0] - pos[0], p[1] - pos[1]) <= self.cfg.get("trapped_radius_m", 8.0))
            if tight >= self.cfg.get("trapped_after_stuck", 12):
                print(f"\n[NAV] Stuck {stuck_count}x within {self.cfg['stuck_radius_m']:.0f}m: trapped, giving up this run")
                self._ev("trapped", pos=pos, times=stuck_count)
                return "TRAPPED"
            if self.mounted and stuck_count >= self.cfg["dismount_after_stuck"]:
                print(f"\n[NAV] Stuck {stuck_count}x within {self.cfg['stuck_radius_m']:.0f}m "
                      f"on a vehicle — dismounting")
                return "DISMOUNT"

        self._recal_candidates = [c for c in self.recal_candidates(pos)
                                  if c[3] not in self._recal_visited]
        return "STOP"

    def do_recal(self, pos):
        """
        Get unstuck: back off, turn, drive on. Returns True (resume MOVING).

        FIX (second in-game drive): this used to probe the 8 neighbouring 5 m
        cells one by one. With ~2 s between position reads the bot covers 10-30 m
        per read, so probes overshot by 15-25 m or, when a probe was too short to
        get moving, "moved 0.0m" and marked a clear cell BLOCKED. Free cells the
        bot had just walked through were marked as walls all round it, D* routed
        round the false walls, and the bot went the wrong way. A fixed manoeuvre
        doesn't need fast position reads, and it marks nothing it didn't hit.
        """
        c, keys = self.cfg, self.r.keys
        n = self._recal_cycles                       # times stuck here before
        esc = self._escape
        if esc is not None and esc["why"] == "backtrack" and time.time() < esc["until"] and pos is not None:
            # bumped something on the way out: step back, face the way out again, carry on
            keys.stop_movement()
            keys.key_up("FORWARD")
            keys.key_down("BACK"); time.sleep(float(c.get("unstick_back_secs", 1.0)) * 0.7); keys.key_up("BACK")
            here = self.r.read_position() or pos
            turn = self.steer_toward(here, *esc["target"]) if self.heading is not None else self._unstick_side(here, n)
            self.pivot(turn or self._unstick_side(here, n), self.steer_angle_deg if turn else 45.0)
            self._prev_pos = here
            self.state = self.MOVING
            return True
        bt = int(c.get("backtrack_after_stuck", 0))
        if bt and n + 1 >= bt and self._track and self._backtracks < int(c.get("backtrack_max", 3)):
            return self._backtrack(pos)
        side = self._unstick_side(pos, n)
        if c.get("wall_follow", False) and self.heading is not None and pos is not None:
            return self._start_follow(pos, side, n)
        if self.r.planner_active and self.heading is not None and pos is not None:
            return self._unstick_towards_plan(pos, n)
        angle = min(45.0 * (1 + n // 2), 135.0)      # widen the turn if it keeps happening
        turn_rate = self.turn_rate(standing=True)
        back_s = float(c.get("unstick_back_secs", 1.0))
        go_s = float(c.get("unstick_forward_secs", 2.0))
        print(f"\n[UNSTICK] back {back_s:.1f}s, turn {'RIGHT' if side > 0 else 'LEFT'} "
              f"{angle:.0f}°, forward {go_s:.1f}s (stuck {n + 1}x here)")
        self._ev("unstick", pos=pos, side="RIGHT" if side > 0 else "LEFT", angle=angle,
                 times_here=n + 1, heading=self.heading)

        keys.stop_movement()
        keys.key_up("FORWARD")
        keys.key_down("BACK"); time.sleep(back_s); keys.key_up("BACK")
        self._prev_pos = None
        keys.tap("RIGHT" if side > 0 else "LEFT", angle / turn_rate)
        if self.heading is not None:
            # dead-reckon the new facing: RIGHT turns by right_turn_sign in X/Z
            a = math.radians(angle) * side * int(c.get("right_turn_sign", -1))
            hx, hz = self.heading
            self._seed_heading((hx * math.cos(a) - hz * math.sin(a), hx * math.sin(a) + hz * math.cos(a)))
        start = self.r.read_position()
        keys.key_down("FORWARD"); time.sleep(go_s); keys.key_up("FORWARD")
        end = self.r.read_position()
        if start is not None and end is not None:
            dx, dz = end[0] - start[0], end[1] - start[1]
            d = math.hypot(dx, dz)
            if d >= 3.0:
                self._seed_heading((dx / d, dz / d))     # measured, better than reckoned
                self.mark(end[0], end[1], CLEAR)
            fd = self.r.read_target_distance()
            if fd is not None:
                self.observe_target(end, fd, None)
        if end is not None and self.heading is not None:
            secs = float(self.cfg.get("unstick_escape_secs", 2.0))
            self._escape = {"until": time.time() + secs, "why": "escape",
                            "target": (end[0] + self.heading[0] * 60, end[1] + self.heading[1] * 60)}
        self.state = self.MOVING
        self._pos_hist = deque()
        self._drive.clear()
        self._stop_ticks = 0
        self._prev_pos = end
        if self.r.planner_active and end is not None:
            self.r.planner.update_start(end[0], end[1])
        return True

    @staticmethod
    def _rot(v, deg):
        a = math.radians(deg)
        return (v[0] * math.cos(a) - v[1] * math.sin(a), v[0] * math.sin(a) + v[1] * math.cos(a))

    def _start_follow(self, pos, side, n):
        """
        Follow the wall: back off a little, then drive along it angled ~30° into
        it. SWG slides a character along a wall it pushes into at an angle, so
        this runs along the wall until it ends, then D* takes over again.
        side +1 = follow to the right of the way it was facing, -1 = left.
        (A building is passed in one go instead of one 5 m cell per bump.)
        """
        c, keys = self.cfg, self.r.keys
        into = self._push_dir(pos) or self.heading            # the way it was trying to go
        sign = int(c.get("right_turn_sign", -1))
        # "right" in screen terms is a rotation by sign*90 in X/Z
        along = self._rot(into, side * sign * 90.0)
        desired = self._rot(into, side * sign * float(c.get("follow_angle_deg", 60.0)))
        turn_rate = self.turn_rate(standing=True)
        print(f"\n[FOLLOW] Following the wall to the {'RIGHT' if side > 0 else 'LEFT'} "
              f"(stuck {n + 1}x here)")
        self._ev("follow", pos=pos, side="RIGHT" if side > 0 else "LEFT", into=into, times_here=n + 1)
        keys.stop_movement()
        keys.key_up("FORWARD")
        keys.key_down("BACK"); time.sleep(float(c.get("unstick_back_secs", 1.0)) / 2); keys.key_up("BACK")
        keys.tap("RIGHT" if side > 0 else "LEFT", float(c.get("follow_angle_deg", 60.0)) / turn_rate)
        self._seed_heading(desired)
        # FIX (in-game): the heading base was the position from BEFORE reversing,
        # so the next heading came out pointing backwards (155-176° wrong).
        here = self.r.read_position() or pos
        self._escape = {"why": "follow", "until": time.time() + float(c.get("follow_secs", 30.0)),
                        "desired": desired, "along": along, "free": 0, "start": here, "into": into,
                        "target": (here[0] + desired[0] * 60, here[1] + desired[1] * 60), "last": here}
        self.state = self.MOVING
        self._pos_hist = deque()
        self._drive.clear()
        self._stop_ticks = 0
        self._prev_pos = here
        return True

    def _follow_step(self, pos, esc):
        """Keep following? Updates the steering target. Ends when the wall does, or on timeout."""
        if time.time() > esc["until"]:
            self._ev("follow_done", pos=pos, why="timeout")
            return False
        lx, lz = esc["last"]
        dx, dz = pos[0] - lx, pos[1] - lz
        d = math.hypot(dx, dz)
        if d >= 3.0:
            esc["last"] = pos
            mx, mz = dx / d, dz / d
            # Sliding along the wall = moving across the "into" direction.
            # Moving with a clear component into it = the wall has ended.
            ix, iz = esc["into"]
            dot = mx * ix + mz * iz
            if dot > 0.35:
                esc["free"] += 1
            else:
                esc["free"] = 0
                # Sliding: the wall is on the "into" side of the track. Map it
                # (on foot), so D* doesn't send the bot back along it later.
                wx, wz = ix - dot * mx, iz - dot * mz
                wn = math.hypot(wx, wz)
                if wn > 0.2 and not self.mounted:
                    for px, pz in ((lx, lz), (pos[0], pos[1])):
                        self._mark_beside(px, pz, wx / wn, wz / wn)
            gone = math.hypot(pos[0] - esc["start"][0], pos[1] - esc["start"][1])
            if esc["free"] >= 2 and gone >= 10.0:
                print("\n[FOLLOW] Past the wall — back to D*")
                self._ev("follow_done", pos=pos, why="past the wall")
                return False
        esc["target"] = (pos[0] + esc["desired"][0] * 60, pos[1] + esc["desired"][1] * 60)
        return True

    def _push_dir(self, pos):
        """Unit vector to where D* was steering, or None."""
        if pos is None or self.last_waypoint is None or self.steer_by not in ("D*",):
            return None
        wx, wz = self.last_waypoint[0] - pos[0], self.last_waypoint[1] - pos[1]
        wn = math.hypot(wx, wz)
        return (wx / wn, wz / wn) if wn > 1.0 else None

    def _facing(self, pos):
        """Best guess at the way the bot faces: heading, else from the arrow, else D*'s direction."""
        if self.heading is not None:
            return self.heading
        a = self._last_arrow
        if a in ARROW_DEG and self.target_wx is not None and pos is not None:
            b = math.atan2(self.target_wz - pos[1], self.target_wx - pos[0])
            f = b - int(self.cfg.get("right_turn_sign", -1)) * math.radians(ARROW_DEG[a])
            return (math.cos(f), math.sin(f))
        return self._push_dir(pos)

    def _mark_in_front(self, pos):
        """
        Stuck: mark the ONE cell it couldn't get into as BLOCKED, and replan.

        Marc's rule: D* routes the bot cell to cell; if the bot can't get into
        the cell D* is sending it to, that cell is blocked and D* reroutes to the
        next best one. So the cell marked is D*'s next cell from where the bot is
        now. Only without a D* route does it fall back to the cell straight
        ahead of its facing. Never the cells beside it: running along a flat
        wall, those are open.
        """
        here = self._cell_of(*pos)
        target = None
        f = self.heading
        if self.r.planner_active and self.r.planner.has_path():
            path = self.r.planner.get_planned_path(max_steps=2)
            if len(path) > 1:
                target = path[1]
                how = "D*'s next cell"
                # 8 Nov: a third of the cells marked in Theed weren't in front
                # of the bot (some behind it): it got "stuck" again mid-turn
                # and the cell it was turning towards took the blame. Only
                # blame a cell the bot was facing.
                if f is not None and float(self.cfg.get("blame_max_angle_deg", 180.0)) < 180.0:
                    vx, vz = target[0] - pos[0], target[1] - pos[1]
                    vn = math.hypot(vx, vz)
                    if vn > 0.01:
                        cosang = (vx * f[0] + vz * f[1]) / (vn * math.hypot(f[0], f[1]) + 1e-9)
                        if cosang < math.cos(math.radians(float(self.cfg.get("blame_max_angle_deg", 30.0)))):
                            ang = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
                            print(f"\n[MAP] Stuck, but not facing D*'s next cell ({ang:.0f}° off): nothing marked")
                            self._ev("mark_skipped", cell=target, angle=round(ang))
                            return
        if target is None:
            if f is None:
                print("\n[MAP] Stuck but no route and no heading: nothing marked")
                return
            for k in (1.0, 2.0, 3.0, 4.0, 5.0):
                bx, bz = pos[0] + f[0] * k, pos[1] + f[1] * k
                if self._cell_of(bx, bz) != here:
                    break
            target, how = (bx, bz), "cell ahead"
        # two strikes: the first bump makes the cell dear (SUSPECT), the
        # second (a later attempt, after the unstick) makes it a wall
        prev = self.r.db.get_state(self.r.planet, target[0], target[1])
        state = BLOCKED if (prev == SUSPECT or not self.cfg.get("two_strikes", True)) else SUSPECT
        # 28 Nov (Marc): a cell the bot walked through recently is not a wall on one bump.
        # Whole-metre positions and 2 m cells mean the "next cell" blamed for a bump is often
        # one it has just crossed (Coronet: the door it came in by and the gap past the wall
        # were blocked this way, until D* had no route). So the first bump makes it SUSPECT
        # (dear, still passable); a second bump blocks it, which still catches real changes
        # (a player's house dropped on the path).
        if state == BLOCKED and prev == CLEAR:
            _, walked_at = self.r.db.get_cell(self.r.planet, target[0], target[1])
            trust_s = float(self.cfg.get("walked_trust_hours", 48.0)) * 3600.0
            if walked_at is not None and time.time() - walked_at < trust_s:
                state = SUSPECT
                ago = (time.time() - walked_at) / 60.0
                print(f"[MAP] ({target[0]:.0f},{target[1]:.0f}) was walked {ago:.0f} min ago: "
                      f"suspect, not blocked (a 2nd bump blocks it)")
                self._ev("walked_suspect", cell=(target[0], target[1]), walked_min_ago=round(ago, 1))
        self._penalise(pos, target)
        # 2 Dec run C: a stuck blamed D*'s next cell AND the cell ahead, each doubled by the
        # lived-in rule: up to 4 fails per bump. One bump at the corner of the route it had
        # learned in run A made that route dearer than unexplored ground, and it went off south.
        # A stuck is one unit of evidence, split over the moves it blames.
        ahead = None
        if self.cfg.get("blame_ahead_too", False) and how == "D*'s next cell" and f is not None:
            tc = self._cell_of(*target)
            for k in (1.0, 2.0, 3.0, 4.0, 5.0):
                ax, az = pos[0] + f[0] * k, pos[1] + f[1] * k
                if self._cell_of(ax, az) != here:
                    break
            if self._cell_of(ax, az) not in (here, tc):
                ahead = (ax, az)
        self._fail_share = 0.5 if (ahead is not None and self._evidence() is not None) else 1.0
        try:
            self._mark_stuck_cells(pos, target, ahead, how, state)
        finally:
            self._fail_share = 1.0

    def _mark_stuck_cells(self, pos, target, ahead, how, state):
        if self.mark(target[0], target[1], state, replan_now=True, from_pos=pos):
            word = "blocked" if state == BLOCKED else "suspect (1st bump)"
            print(f"\n[MAP] Couldn't get into {how} ({target[0]:.0f},{target[1]:.0f}): {word}, D* rerouting")
        elif self.mounted:
            print("\n[MAP] Mounted: blocked cell not recorded (dismount rule)")
            return
        # 29 Nov: on an angled wall or a railing D*'s next cell is often the wrong one, and the
        # cell the bot is actually facing is the wall. Blame that one too (finite: walking
        # through it later cancels it).
        if ahead is not None and self.mark(ahead[0], ahead[1], state, replan_now=True, from_pos=pos):
            print(f"[MAP] ...and the cell ahead ({ahead[0]:.0f},{ahead[1]:.0f})")

    def _penalise(self, pos, target):
        """
        Marc, 16 Nov: "the more it tries the more the weight should increase. it can't get stuck
        in a mindless loop". Each failure here makes the cells round it dearer, wider and heavier
        the more often it has failed in this place (4 m and +6 the first time; 14 m and +36 by
        the sixth). D* then finds its own way out: back the way it came, if that's what's left.
        """
        n = self._recal_cycles + 1
        bump = (target[0], target[1], min(2.0 + 2.0 * n, 20.0), 6.0 * n)
        self._bumps.append(bump)
        if self.r.planner_active and self._pen_planner is self.r.planner:
            self.r.planner.add_penalty(*bump)

    def _finite_walls(self) -> bool:
        return bool(self.cfg.get("bump_costs")) and self._evidence() is None

    def _session(self):
        return session_bumps(self.r.planet, getattr(self.r.planner, "resolution", None))

    def _walked_through(self, wx, wz):
        """Standing in a cell (read there, not interpolated): any bumps on it were wrong."""
        if not (self._finite_walls() and self.r.planner_active):
            return
        self._apply_penalties()
        if self.r.planner.clear_bumps(wx, wz):
            self._ev("bump_cleared", cell=(wx, wz))

    def _apply_penalties(self):
        """A new planner (layer change) starts without them: give it this run's again."""
        if self.r.planner_active and self._pen_planner is not self.r.planner:
            self._pen_planner = self.r.planner
            if self._finite_walls():
                pl = self.r.planner
                pl.bump_costs = [float(v) for v in self.cfg["bump_costs"]]
                pl.prior_wall_cost = float(self.cfg.get("prior_wall_cost", 100.0))
                ses = self._session()
                pl.set_bumps(ses["n"], ses["walked"])
            for bump in self._bumps[-60:]:
                self.r.planner.add_penalty(*bump)

    def _mark_beside(self, px, pz, nx, nz):
        """
        Mark the cell on the (nx, nz) side of a bot at (px, pz) blocked.
        Normally that's the next cell over; but if the bot is reported right at
        the edge of its own cell with that cell's body on the wall side, it's
        pressed against a wall INSIDE its own cell (whole-metre coordinates,
        walls not on cell lines), so its own cell is the blocked one.
        """
        own = self._cell_of(px, pz)
        for k in (1.0, 2.0, 3.0, 4.0, 5.0):
            bx, bz = px + nx * k, pz + nz * k
            if self._cell_of(bx, bz) != own:
                break
        if k >= 3.0 and self._near_cell_edge(px, pz):
            bx, bz = px + nx * 1.0, pz + nz * 1.0     # most of its own cell is wall-ward
        self.mark(bx, bz, BLOCKED)

    def _avoid_zone(self, origin, need):
        """
        Marc, 16 Nov: 26 bumps inside a 6 m box, "failed to get out of a hole". One bump closes
        one 2 m cell, so D* tries the cell next door, and after walking out it walks straight
        back in. So when we back out of a pocket, the whole place is put off limits for the rest
        of this run: a circle round where we kept getting stuck, reaching most of the way (26 m, then 40)
        but never to where we'll be standing after backing out. It lives in the planner
        only, not in the saved map: it's "don't go back there now", not "that's a wall".
        """
        pts = [p for _, p, _h in self._stuck_hist if math.hypot(p[0] - origin[0], p[1] - origin[1]) <= 15.0] or [origin]
        cx, cz = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        rad = max(6.0, min(float(self.cfg.get("avoid_max_m", 40.0)), need - 14.0))
        return {"c": (cx, cz), "r": rad, "on": False}

    def _apply_avoid(self, pos):
        """Tell the planner about the off-limits circles (again after it has been re-made).
        A circle only starts to count once we're out of it. Its cells are made dear, not shut:
        D* goes round when it can and still has a route if we end up inside, or the target is."""
        if not self._avoid or not self.r.planner_active or pos is None:
            return
        goal, step, pl = self._goal_xy, self.cell, self.r.planner
        for zone in self._avoid:
            (cx, cz), rad = zone["c"], zone["r"]
            if not zone["on"]:
                if math.hypot(pos[0] - cx, pos[1] - cz) < rad + 4.0:
                    continue
                zone["on"] = True
                print(f"\n[MAP] Backed out: ({cx:.0f},{cz:.0f}) and {rad:.0f} m round it are to be avoided "
                      f"for the rest of this run, D* goes round")
                self._ev("avoid_zone", centre=(cx, cz), radius=rad)
            k = int(rad // step) + 1
            for i in range(-k, k + 1):
                for j in range(-k, k + 1):
                    x, z = cx + i * step, cz + j * step
                    if math.hypot(x - cx, z - cz) > rad:
                        continue
                    pl.note_avoid(x, z)

    def _backtrack(self, pos):
        """
        Stuck here again and again: it's a pocket. Go back the way it came, far
        enough to be out of it, and mark where it kept pushing (on foot) so D*
        plans another way in.
        """
        c, keys = self.cfg, self.r.keys
        self._backtracks += 1
        origin = self._recal_origin or pos
        need = float(c.get("backtrack_m", 40.0)) * self._backtracks
        target = None
        # 16 Nov: go back ALONG the track (a point every ~6 m), not in a straight line to a point
        # 40 m back: the straight line out of a pocket is usually through its wall.
        track = list(self._track)
        ti = 0                                  # the latest point far enough from the pocket
        for i in range(len(track) - 1, -1, -1):
            if math.hypot(track[i][0] - origin[0], track[i][1] - origin[1]) >= need:
                ti = i
                break
        target = track[ti]
        # The way there: along what we walked, but not re-walking the milling about inside the
        # pocket. From where we are, hop to the EARLIEST point of the track within 8 m (that
        # skips every loop), then on from there, until the target.
        path, cur, idx = [], (pos or origin), len(track) - 1
        while idx > ti:
            j = next((k for k in range(ti, idx) if math.hypot(track[k][0] - cur[0], track[k][1] - cur[1]) <= 8.0),
                     max(ti, idx - 3))
            path.append(track[j])
            cur, idx = track[j], j
        if not path or path[-1] != target:
            path.append(target)
        marked = 0
        if not self.mounted:
            for (px, pz), (hx, hz) in self._pushes:
                for k in (1.0, 3.0, 5.0):
                    if self.mark(px + hx * k, pz + hz * k, BLOCKED):
                        marked += 1
        print(f"\n[BACKTRACK] Stuck {self._recal_cycles + 1}x here: going back to "
              f"({target[0]:.0f},{target[1]:.0f}), {need:.0f} m back along its track"
              + (f"; {marked} pushed-into cells marked blocked" if marked else ""))
        self._ev("backtrack", pos=pos, target=target, times=self._backtracks, marked=marked)
        keys.stop_movement()
        keys.key_up("FORWARD")
        keys.key_down("BACK"); time.sleep(float(c.get("unstick_back_secs", 1.0))); keys.key_up("BACK")
        # 16 Nov: the way out is behind us. Steering there while running forward just ground
        # along the pocket's wall and got stuck again, so the backtrack never left. Turn on the
        # spot to face the first point back along the track, then go.
        here = self.r.read_position() or pos
        if self.heading is not None and here is not None:
            turn = self.steer_toward(here, path[0][0], path[0][1])
            if turn:
                self.pivot(turn, self.steer_angle_deg)
        self._escape = {"until": time.time() + float(c.get("backtrack_secs", 25.0)),
                        "target": path[0], "path": path[1:], "why": "backtrack"}
        self._avoid.append(self._avoid_zone(origin, need))
        self._recal_cycles = 0
        self._recal_origin = None
        self._pushes = []
        # forget this pocket's stuck points: the next backtrack should only come
        # after a fresh run of failures (and goes further: self._backtracks)
        self._stuck_hist = deque(((t, p, h) for t, p, h in self._stuck_hist
                                  if math.hypot(p[0] - origin[0], p[1] - origin[1]) > 2 * float(
                                      c["stuck_radius_m"])), maxlen=200)
        self.state = self.MOVING
        self._pos_hist = deque()
        self._drive.clear()
        self._stop_ticks = 0
        self._prev_pos = self.r.read_position() or pos   # after reversing, not before
        return True

    def _through_wall(self, pos, into):
        """Where D*'s way from here gets past the wall he has just run into (straight on is `into`): metres along the
        wall, to the right positive; None if it doesn't, or if it is right here."""
        pl = self.r.planner
        if not self.r.planner_active or not pl.has_path():
            return None
        sign, long, prev = int(self.cfg.get("right_turn_sign", -1)), 0.0, pos
        right = self._rot(into, sign * 90.0)
        for q in pl.get_planned_path(max_steps=60)[1:]:
            long += math.dist(q, prev)
            prev = q
            d = (q[0] - pos[0], q[1] - pos[1])
            lat = d[0] * right[0] + d[1] * right[1]
            if d[0] * into[0] + d[1] * into[1] > 1.3:
                return lat if 1.5 <= abs(lat) and long <= 2.0 * abs(lat) + 5.0 else None
        return None

    _felt_at = ()                   # [(time, place, side)] of the last goes along a wall

    def feel_the_wall(self, pos):
        """
        25 Dec: he has bumped into something and D* wants through it a few metres further on. Instead of trying gap after
        gap he runs along it, pushing (wall_feel.py). Returns where that got him, or None (not done).
        """
        c = self.cfg
        look = getattr(self.r, "mouse_look", None)
        if (not c.get("feel_walls", True) or self.mounted or self.heading is None or pos is None
                or look is None or not look.on or self._evidence() is None):
            return None
        into = self.heading
        self.r.planner.update_start(pos[0], pos[1])
        lat = self._through_wall(pos, into)
        if lat is None:
            return None
        side, now = (1 if lat > 0 else -1), time.time()
        # the same go from the same spot brings nothing new
        if any(s == side and now - t < 60.0 and math.dist(p, pos) < 2.0 for t, p, s in self._felt_at):
            return None
        self._felt_at = [*self._felt_at[-8:], (now, pos, side)]

        def still_wanted(p, wall):
            self.r.planner.update_start(p[0], p[1])
            if self.cfg.get("feel_to_end", True):
                return True
            la = self._through_wall(p, wall.n)
            return la is not None and la * side > 0
        how, here, _wall = feel_along(self, pos, into, side, still_wanted)
        self._drive.clear()
        self._pos_hist = deque()
        return here if how is not None else None

    _hand = None                    # wall_feel.Hand while he goes with one hand on the wall
    _hand_side, _hand_best, _hand_t, _hand_bumps, _hand_last = 0, None, 0.0, 0, -1e9

    def hand_begin(self, pos) -> bool:
        """After a bump: time to put a hand on the wall? When he has bumped a few times and got no nearer for a while."""
        c, now, look, goal = self.cfg, time.time(), getattr(self.r, "mouse_look", None), self.known_target
        if (not c.get("hand_on_wall", True) or goal is None or pos is None or self.mounted or self.heading is None
                or look is None or not look.on or self._evidence() is None):
            return False
        d = math.dist(pos, goal)
        if self._hand_best is None or d < self._hand_best - 5.0:
            self._hand_best, self._hand_t, self._hand_bumps = d, now, 0
        self._hand_bumps += 1
        again = now - self._hand_last < 60.0
        # Far from the goal it's soon time: he only wants to get away from here. Near it trying the gaps is mostly quicker, and
        # a walk round the whole block costs more than it brings (Coronet, simulator).
        far = d > float(c.get("hand_far_m", 100.0))
        bumps, secs = ((1, 0.0) if again else (3, 25.0)) if far else ((2, 10.0) if again else (4, 60.0))
        if d < 12.0 or self._hand_bumps < bumps or now - self._hand_t < secs:
            return False
        from .wall_feel import Hand
        if not self._hand_side:
            self.r.planner.update_start(pos[0], pos[1])
            self._hand_side = 1 if (self._through_wall(pos, self.heading) or 1.0) > 0 else -1
        self._hand = Hand(pos, self.heading, self._hand_side, goal, now, best=self._hand_best)
        print(f"\n[HAND] no nearer for {now - self._hand_t:.0f} s: along the wall, {'left' if self._hand_side > 0 else 'right'} hand on it")
        self._ev("hand", pos=pos, side=self._hand_side, dist=round(d, 1))
        self.state = self.MOVING
        return True

    def hand_leg(self, pos) -> bool:
        """One stretch of it. False when he isn't at it."""
        hand = self._hand
        if hand is None:
            return False
        if pos is None:
            return True
        here, over = hand.leg(self, pos)
        now = time.time()
        if over is None and now - hand.began > float(self.cfg.get("hand_max_s", 240.0)):
            over = "time"
        self._hand_last = now
        self._drive.clear()
        self._pos_hist = deque()
        self._anchor(here)
        if over is not None:
            self._hand = None
            self._hand_best = min(self._hand_best, hand.best)
            print(f"\n[HAND] over ({over}): {hand.metres:.0f} m along walls in {now - hand.began:.0f} s, {hand.legs} stretches")
            self._ev("hand_over", pos=here, why=over, metres=round(hand.metres, 1), secs=round(now - hand.began, 1), legs=hand.legs)
            if over not in ("free", "lost"):             # all round, or no end to it: the other hand next time
                self._hand_side, self._hand_last = -self._hand_side, -1e9
                self._hand_t, self._hand_bumps = now, 0
            if self.r.planner_active:
                self.r.planner.update_start(here[0], here[1])
        return True

    def _unstick_towards_plan(self, pos, n):
        """
        Back off a step, face where D* now wants to go (it has just been told
        about the blocked cells in front), and carry on. No blind 2 s run away
        from the wall, which then needed a big loop to come back.
        """
        c, keys = self.cfg, self.r.keys
        keys.stop_movement()
        keys.key_up("FORWARD")
        back = float(c.get("hop_back_s", 0.35)) if self.hops() and n < 3 else float(c.get("unstick_back_secs", 1.0)) * 0.7
        keys.key_down("BACK"); time.sleep(back); keys.key_up("BACK")
        here = self.r.read_position() or pos
        if self.r.planner_active:
            self.r.planner.update_start(here[0], here[1])
        wp = self.lookahead_waypoint() if self.r.planner.has_path() else None
        if wp is not None:
            turn = self.steer_toward(here, wp[0], wp[1])
            angle = self.steer_angle_deg
        else:
            turn, angle = self._unstick_side(here, n), 45.0
        if turn == 0:
            turn, angle = self._unstick_side(here, n), 30.0     # D* says straight on: nudge
        print(f"\n[UNSTICK] stepped back, turning {'RIGHT' if turn > 0 else 'LEFT'} {angle:.0f}° "
              f"to D*'s new route (stuck {n + 1}x here)")
        self._ev("unstick", pos=here, side="RIGHT" if turn > 0 else "LEFT", angle=angle, times_here=n + 1)
        self.pivot(turn, angle)
        self._anchor(here)
        self.state = self.MOVING
        return True

    def _unstick_side(self, pos, n):
        """+1 = turn right, -1 = left: towards the D* path, else the arrow, else alternate."""
        if self.r.planner_active and self.heading is not None and pos is not None:
            wp = self.lookahead_waypoint()
            if wp is not None and math.hypot(wp[0] - pos[0], wp[1] - pos[1]) > 1.0:
                side = 1 if self._turn_cross(wp[0] - pos[0], wp[1] - pos[1]) >= 0 else -1
                return side if n % 2 == 0 else -side   # tried that side last time: other way
        a = self._last_arrow
        if a in ("NE", "E", "SE", "S"):
            side = 1
        elif a in ("NW", "W", "SW"):
            side = -1
        else:
            side = 1
        return side if n % 2 == 0 else -side
