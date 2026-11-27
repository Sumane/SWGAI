"""
Depth hints for D*: "this way looks open, that way looks blocked" - a nudge, never a decision.

Marc, 21 Nov: depth tells D* which cells are *less likely* to be blocked, so it tries those
first; the "can I actually reach that cell" map (contact: CLEAR / BLOCKED / SUSPECT) keeps
the final say. The rules that make it safe to leave on:

  * Only untested cells. A cell the bot has crossed or bumped (CLEAR, BLOCKED, SUSPECT) ignores
    depth completely, and so does a cell the navmesh says is wall (the planner checks both).
  * Capped. "Looks clear" makes a cell at most `clear_mult` (0.8x) as dear, "looks blocked" at
    most `blocked_mult` (3x). It can reorder D*'s guesses; it can never close a route, and the
    planner never prices a cell below a known-clear one (the heuristic stays admissible).
  * Builds up. A cell only gets a multiplier once `min_obs` frames have looked at it, so a
    single bad frame does nothing.
  * Fades. Evidence halves every `half_life_s`; old guesses drift back to 1.0x. Nothing is saved.

Feed it rays (perception/depth_columns.py) with the bot's position and heading. The planner
reads multiplier(node) - a cached value, so D*'s edge costs only change when observe()/expire()
say so (and return the nodes to update).
"""

from __future__ import annotations

import math
import time

from .grid_db import world_to_cell

DEFAULTS = {
    "clear_mult": 0.8,
    "blocked_mult": 3.0,
    "min_obs": 3,
    "half_life_s": 180.0,
    "change_eps": 0.05,        # multiplier changes smaller than this don't touch D*
    "blocked_depth_m": 2.0,    # an obstacle foot marks this far beyond it too (walls have thickness)
}


class DepthHints:
    def __init__(self, resolution: float, cfg=None, clock=time.time):
        c = dict(DEFAULTS)
        c.update({k: v for k, v in (cfg or {}).items() if k in DEFAULTS})
        self.c = c
        self.res = float(resolution)
        self.clock = clock
        self._ev = {}      # node -> [score_sum, weight, t]   (score: +1 blocked, -1 clear)
        self._mult = {}    # node -> current multiplier (only nodes != 1.0)

    # -- what the planner reads ----------------------------------------------------
    def multiplier(self, node) -> float:
        return self._mult.get(node, 1.0)

    def __len__(self):
        return len(self._mult)

    # -- evidence ------------------------------------------------------------------
    def _decayed(self, e, now):
        k = 0.5 ** (max(0.0, now - e[2]) / max(1e-6, float(self.c["half_life_s"])))
        return e[0] * k, e[1] * k

    def _mult_of(self, score, weight) -> float:
        if weight < float(self.c["min_obs"]) - 0.25:      # a little slack: recent frames have faded a bit
            return 1.0
        s = max(-1.0, min(1.0, score / weight))
        if s >= 0:
            return 1.0 + s * (float(self.c["blocked_mult"]) - 1.0)
        return 1.0 + s * (1.0 - float(self.c["clear_mult"]))

    def _set(self, node, m, changed):
        old = self._mult.get(node, 1.0)
        if m == old:
            return
        if abs(m - old) < float(self.c["change_eps"]) and m != 1.0:
            return                         # too small to bother D* (going back to 1.0 always counts)
        if abs(m - 1.0) < 1e-9:
            self._mult.pop(node, None)
        else:
            self._mult[node] = m
        changed.add(node)

    def observe_cells(self, cells, now=None) -> set:
        """cells: {node: +1 (looks blocked) / -1 (looks clear)} from ONE frame. Returns changed nodes."""
        now = self.clock() if now is None else now
        changed = set()
        for node, v in cells.items():
            e = self._ev.get(node)
            if e is None:
                score, weight = 0.0, 0.0
            else:
                score, weight = self._decayed(e, now)
            score += float(v)
            weight += 1.0
            self._ev[node] = [score, weight, now]
            self._set(node, self._mult_of(score, weight), changed)
        return changed

    def rays_to_cells(self, pos, heading, rays, min_range_m: float = 2.0) -> dict:
        """
        One frame's rays -> {node: +1/-1}. heading: unit (x, z) the camera looks along.
        "Right" is clockwise of the heading, as in depth_grid.to_world (right_turn_sign -1).
        A cell seen both clear and blocked in the same frame counts as blocked.
        """
        fx, fz = heading
        rx, rz = fz, -fx
        step = self.res / 2.0
        out = {}
        for r in rays:
            a = math.radians(r.angle_deg)
            dx, dz = math.cos(a) * fx + math.sin(a) * rx, math.cos(a) * fz + math.sin(a) * rz
            end = r.clear_m if r.blocked_at_m is None else min(r.clear_m, r.blocked_at_m - self.res)
            t = min_range_m
            while t <= end:
                node = (world_to_cell(pos[0] + dx * t, self.res), world_to_cell(pos[1] + dz * t, self.res))
                out.setdefault(node, -1)
                t += step
            if r.blocked_at_m is not None:
                t = r.blocked_at_m
                while t <= r.blocked_at_m + float(self.c["blocked_depth_m"]) + 1e-9:
                    node = (world_to_cell(pos[0] + dx * t, self.res), world_to_cell(pos[1] + dz * t, self.res))
                    out[node] = +1
                    t += step
        return out

    def observe_rays(self, pos, heading, rays, now=None, min_range_m: float = 2.0) -> set:
        return self.observe_cells(self.rays_to_cells(pos, heading, rays, min_range_m), now)

    def expire(self, now=None) -> set:
        """Let old evidence fade: recompute every multiplier. Returns changed nodes. Call every few s."""
        now = self.clock() if now is None else now
        changed = set()
        dead = []
        for node, e in self._ev.items():
            score, weight = self._decayed(e, now)
            if weight < 0.05:
                dead.append(node)
                self._set(node, 1.0, changed)
                continue
            self._set(node, self._mult_of(score, weight), changed)
        for node in dead:
            self._ev.pop(node, None)
        return changed
