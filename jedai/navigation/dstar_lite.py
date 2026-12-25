"""
dstar_lite.py — D* Lite Incremental Path Planner for JedAI
===========================================================
D* Lite finds the shortest path from the bot's current position to the goal,
replanning incrementally as new obstacles are discovered.

Key concepts:
  - Works on a grid of 5m cells (matches NavDatabase resolution)
  - Costs: CLEAR=1, UNEXPLORED=3, BLOCKED=inf
  - The bot is the START. The waypoint is the GOAL.
  - When a cell changes state (e.g. newly blocked), call update_cell()
    and the planner repairs only the affected portion of the path.
  - Call next_waypoint() to get the next intermediate world coordinate
    the bot should drive toward.

Reference: Koenig & Likhachev, "D* Lite" (AAAI 2002)

Fixes in v0.21 (see docs/REORGANISATION.md):
  - km is now accumulated from the start position at the last update, as in
    the paper. It was using the position from two updates ago.
  - A node popped from the queue when the search finished was dropped from the
    heap but left in the open set, so it could never be expanded again ("node
    loss"). It's now pushed back.
  - Cells marked in the database by the navigator (not via update_cell) never
    reached the planner's cache ("cache miss"). note_cell() now feeds them in.
  - Traversal costs come from config/settings.yaml (planner section).
"""

import math
import heapq
from .grid_db import (SUSPECT, STATE_NAMES, NavDatabase, UNEXPLORED, CLEAR, BLOCKED,
                      RES_NORMAL, world_to_cell, cell_to_world_centre)

# Traversal costs
COST_CLEAR      = 1.0
COST_UNEXPLORED = 3.0
COST_BLOCKED    = float('inf')

# How far around the bot to load from DB each replan (metres)
SEARCH_RADIUS_M = 300.0

# How close to the goal cell before declaring arrival (metres)
GOAL_REACH_M = 8.0




def _heuristic(cx1: int, cz1: int, cx2: int, cz2: int,
               per_cell: float = 1.0) -> float:
    """
    Octile distance in CELLS times the cost per cell.

    FIX: this used to multiply by the grid resolution (5 m), while edge costs
    are 1 (clear) or 3 (unexplored) per cell. The heuristic then overestimated
    every step, D* stopped searching before the cells round the bot were
    settled, and the path read back from them could go round in a circle: in
    the simulator the bot orbited a spot next to a wall for minutes.
    Now it is cost_clear per cell, the cheapest possible step, so it never
    overestimates. That searches more cells, so the navigator keeps the D*
    goal within ~300 m (a "carrot" on the way to a far target).
    """
    dx = abs(cx1 - cx2)
    dz = abs(cz1 - cz2)
    return per_cell * (dx + dz + (math.sqrt(2) - 2) * min(dx, dz))


class DStarLite:
    """
    Incremental replanning path planner.

    Typical usage in nav loop:
        planner = DStarLite(db, planet)
        planner.set_goal(target_wx, target_wz)
        planner.set_start(bot_wx, bot_wz)
        planner.initialise()

        # Each nav tick:
        planner.update_start(bot_wx, bot_wz)   # bot moved
        wp = planner.next_waypoint()            # where to go next
        if wp:
            steer_toward(wp)

        # When obstacle discovered:
        planner.update_cell(obs_wx, obs_wz, BLOCKED)
    """

    def __init__(self, db: NavDatabase, planet: str,
                 resolution: int = RES_NORMAL,
                 cost_clear: float = COST_CLEAR,
                 cost_unexplored: float = COST_UNEXPLORED,
                 search_radius_m: float = SEARCH_RADIUS_M,
                 goal_reach_m: float = GOAL_REACH_M,
                 cost_near_blocked: float = 10.0,
                 prior=None, cost_prior_blocked: float = 30.0,
                 cost_suspect: float = 15.0, bound_margin_m: float = 150.0,
                 hole_relax_m: float = 30.0):
        self.db         = db
        # Optional prior for UNEXPLORED cells only: prior(wx, wz) -> walkable
        # fraction 0..1, or None where it knows nothing. Used by the navmesh
        # variant (planner.navmesh_prior). Off by default: the bot should only
        # know what it has seen. Observed CLEAR/BLOCKED cells always win.
        self.prior = prior
        self.cost_prior_blocked = cost_prior_blocked
        self._prior_cache = {}
        self._penalty = {}        # node -> extra cost from failed tries near it (add_penalty)
        self._slow = {}           # node -> extra cost: slow ground, e.g. a hillside (note_slow)
        self.cost_slow_max = 8.0  # the slowest ground costs at most this much extra per cell
        self.hints = None         # DepthHints (depth_hints.py): soft multipliers on untested cells
        self.planet     = planet
        self.resolution = resolution
        self.cost_clear      = cost_clear
        self.cost_unexplored = cost_unexplored
        self.search_radius_m = search_radius_m
        self.goal_reach_m    = goal_reach_m
        self.h_per_cell      = cost_clear     # admissible: never more than a real step costs
        self.cost_near_blocked = cost_near_blocked
        self._dirty = False   # vertices changed but path not recomputed yet

        self._g    = {}   # g[node]  = cost from node to goal
        self._rhs  = {}   # rhs[node] = one-step lookahead cost
        self._open = []   # priority queue: (key, node)
        self._open_set = set()

        self._km   = 0.0  # key modifier (accumulates as start moves)
        self._start = None
        self._goal  = None
        self._last_start = None

        # Local cell state cache — avoids hitting DB on every neighbour lookup
        self._cell_states = {}
        # Search box (cells). 7 Nov: the grid had no edge, so when the start
        # was walled in the search never ran out of cells and hit the 200k
        # iteration cap on every tick (1-6 s per tick: the bot couldn't steer).
        self._bounds = None
        self.bound_margin_m = float(bound_margin_m)
        self.cost_suspect = float(cost_suspect)
        # 22 Nov (note s12): the start can sit in a navmesh hole (the Coronet hospital
        # spawn). Within this radius of a start that is in a hole, the prior's hole
        # verdict is overridden — the bot stands on that ground, so it is walkable in
        # practice. Without it the whole search region is blocked-cost and D* churns to
        # the iteration cap on every replan (14:07 run: 112 caps in 900 s, the bot
        # never got a path and never moved).
        self.hole_relax_m = float(hole_relax_m)
        self._start_in_hole = False       # set by set_start / update_start (22 Nov s12)
        # 29 Nov (Marc, run 7: 55 stucks, the same railing hit again and again): walls are
        # never infinite. A cell bumped this session costs by how often (bump_costs, e.g.
        # [500, 2000, 10000]); a BLOCKED cell from an earlier session costs prior_wall_cost.
        # So D* always has a route, and when the bot is boxed in it tries the least-bumped
        # wall first instead of the old "unseal" wiping every wall round it. Walking through a
        # cell cancels its bumps (clear_bumps). None = the old infinite walls.
        self.bump_costs = None            # list of costs by bump count (1, 2, 3+)
        self.prior_wall_cost = 100.0
        self._bump_n = {}                 # node -> bumps this session (shared with the navigator)
        self._walked = set()              # nodes walked this session: capped at bump_costs[1]
        # 2 Dec (Marc): evidence instead of walls. When set (a MoveEvidence), every move is
        # priced from what happened on it (fails / passes, by direction) plus vision's votes, and
        # capped at the ceiling; nothing is ever impassable. See _evidence_cost.
        self.evidence = None
        self.known_way = None             # metres of a way to the goal over ground he has walked, or None
        self.known_gap = ()               # cells in and around the short holes of that way: not dear
        self.ev = dict(w_fail=15.0, w_pass=30.0, w_vision_wall=8.0, w_vision_clear=1.0,
                       per_unit=1.0, ceiling=30.0, vision_clear_step=0.6, vision_clear_floor=1.3,
                       legacy_blocked=1.0, legacy_suspect=0.3, near_fail=10.0, beyond_ceiling=0.1,
                       region=3.0, region_r=2, clearance=0.0, w_now=0.0,
                       between=0.0, between_max=10.0, known_factor=1.0, line=0.0,
                       twin_cost=1.5, twin_wall=0.0)     # = config/settings.yaml planner.move_evidence
        # 25 Dec (Marc: "not happy about how we are applying weights to each cell"): a StepPrice prices every step
        # from how likely it is to fail, measured on his own walks. None = the hand-set numbers above.
        self.steps = None
        self.danger: dict = {}          # cell -> what it costs on top, because he was attacked near it (flee.Dangers)
        self._bumped: set = set()       # cells that failed on this walk
        self.pocket: set = set()        # cells of a room he has bumped about in on this walk (StepPrice.pocket_m)


    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    @property
    def goal(self):
        """Goal cell (cx, cz) or None."""
        return self._goal

    def set_goal(self, wx: float, wz: float):
        self._goal = (world_to_cell(wx, self.resolution),
                      world_to_cell(wz, self.resolution))

    def set_start(self, wx: float, wz: float):
        self._start = (world_to_cell(wx, self.resolution),
                       world_to_cell(wz, self.resolution))
        self._last_start = self._start
        self._start_in_hole = self._endpoint_in_hole(self._start)

    def set_danger(self, cells: dict):
        """Where he has been attacked costs more. Before or during a walk."""
        new = set(self.danger) | set(cells)
        self.danger = dict(cells)
        if self._goal is not None and self._start is not None:
            for c in {(x + i, z + j) for x, z in new for i in (-1, 0, 1) for j in (-1, 0, 1)}:
                self._update_around(c, r=0)
            self._dirty = True

    def new_walk(self):
        """The room he bumped about in on the last walk is no reason to pay more on this one."""
        old, self.pocket = self.pocket, set()
        self._bumped.clear()
        if old and self._goal is not None and self._start is not None:
            for c in {(x + i, z + j) for x, z in old for i in (-1, 0, 1) for j in (-1, 0, 1)}:
                self._update_around(c, r=0)
            self._dirty = True

    def initialise(self):
        """
        Full initialisation. Call once after set_goal + set_start.
        Loads known cells from DB and computes initial path.
        """
        if self._goal is None or self._start is None:
            raise RuntimeError("set_goal and set_start must be called before initialise()")

        m = int(self.bound_margin_m / self.resolution) + 1
        self._bounds = (min(self._start[0], self._goal[0]) - m, max(self._start[0], self._goal[0]) + m,
                        min(self._start[1], self._goal[1]) - m, max(self._start[1], self._goal[1]) + m)
        self._g.clear()
        self._rhs.clear()
        self._open.clear()
        self._open_set.clear()
        self._km = 0.0

        # Load known cells from DB into local cache
        self._refresh_cell_cache()

        # D* Lite initialises from goal backward
        self._rhs[self._goal] = 0.0
        key = self._calculate_key(self._goal)
        heapq.heappush(self._open, (key, self._goal))
        self._open_set.add(self._goal)

        self._compute_shortest_path()
        print(f"[D*] Initialised — start={self._start} goal={self._goal} "
              f"path_cost={self._g.get(self._start, float('inf')):.1f}")

    def _refresh_cell_cache(self):
        """
        Load DB cells into local cache.
        Covers the full bounding box from start to goal (plus SEARCH_RADIUS_M margin)
        so the planner can see the entire route, not just a bubble around the bot.
        """
        if self._start is None:
            return
        start_wx = cell_to_world_centre(self._start[0], self.resolution)
        start_wz = cell_to_world_centre(self._start[1], self.resolution)

        # If we have a goal, span the full route; otherwise just local bubble
        if self._goal is not None:
            goal_wx = cell_to_world_centre(self._goal[0], self.resolution)
            goal_wz = cell_to_world_centre(self._goal[1], self.resolution)
            r = self.search_radius_m
            min_wx = min(start_wx, goal_wx) - r
            max_wx = max(start_wx, goal_wx) + r
            min_wz = min(start_wz, goal_wz) - r
            max_wz = max(start_wz, goal_wz) + r
        else:
            r = self.search_radius_m
            min_wx, max_wx = start_wx - r, start_wx + r
            min_wz, max_wz = start_wz - r, start_wz + r

        cells = self.db.get_cells_in_region(
            self.planet, min_wx, max_wx, min_wz, max_wz, self.resolution
        )
        for cell in cells:
            self._cell_states[(cell["cx"], cell["cz"])] = cell["state"]
        if hasattr(self.db, "get_slow_in_region"):
            for cell in self.db.get_slow_in_region(self.planet, min_wx, max_wx, min_wz, max_wz, self.resolution):
                self._slow[(cell["cx"], cell["cz"])] = self.slow_cost(cell["ratio"])

    # ------------------------------------------------------------------
    # D* Lite core
    # ------------------------------------------------------------------

    def _g_val(self, node):
        return self._g.get(node, float('inf'))

    def _rhs_val(self, node):
        return self._rhs.get(node, float('inf'))

    def _calculate_key(self, node):
        g_rhs_min = min(self._g_val(node), self._rhs_val(node))
        h = _heuristic(self._start[0], self._start[1],
                       node[0], node[1], self.h_per_cell)
        return (g_rhs_min + h + self._km, g_rhs_min)

    def _neighbours(self, node):
        """8-connected grid neighbours, inside the search box."""
        cx, cz = node
        b = self._bounds
        for dcx in (-1, 0, 1):
            for dcz in (-1, 0, 1):
                if dcx == 0 and dcz == 0:
                    continue
                nx, nz = cx + dcx, cz + dcz
                if b is not None and not (b[0] <= nx <= b[1] and b[2] <= nz <= b[3]):
                    continue
                yield (nx, nz)

    def _state(self, node) -> int:
        return self._cell_states.get(node, UNEXPLORED)

    def _cost(self, state: int) -> float:
        if state == CLEAR:
            return self.cost_clear
        if state == UNEXPLORED:
            return self.cost_unexplored
        if state == SUSPECT:
            return self.cost_suspect
        return COST_BLOCKED

    def _prior_fraction(self, node):
        if node not in self._prior_cache:
            self._prior_cache[node] = self.prior(cell_to_world_centre(node[0], self.resolution),
                                                 cell_to_world_centre(node[1], self.resolution))
        return self._prior_cache[node]

    def _hole_relaxed(self, node) -> bool:
        """True within hole_relax_m of a start that sits in a navmesh hole (22 Nov s12).

        Only the start, and only when the prior says the start's own cell is not
        walkable: the bot stands on that ground (a hospital spawn, a hall), so the
        prior is wrong within the radius and D* can route out. A wall within 30 m of
        a bot on walkable ground is still a wall (test_navmesh), and a goal in a hole
        keeps its walls: the bot is steered to the hole's edge and the approach mode
        walks the last metres (the 20 Nov starport pattern).
        """
        if self.hole_relax_m <= 0.0 or self._start is None or not self._start_in_hole:
            return False
        cx = cell_to_world_centre(node[0], self.resolution)
        cz = cell_to_world_centre(node[1], self.resolution)
        return math.hypot(cx - cell_to_world_centre(self._start[0], self.resolution),
                          cz - cell_to_world_centre(self._start[1], self.resolution)) <= self.hole_relax_m

    def _endpoint_in_hole(self, node) -> bool:
        """The prior says the endpoint's own cell is not walkable (22 Nov s12)."""
        if self.prior is None:
            return False
        try:
            f = self.prior(cell_to_world_centre(node[0], self.resolution),
                           cell_to_world_centre(node[1], self.resolution))
        except Exception:
            return False
        return f is not None and f < 0.5

    def _next_to_blocked(self, node) -> bool:
        cx, cz = node
        st = self._cell_states
        wall = (BLOCKED, SUSPECT)                   # a suspect cell is probably wall too
        return (st.get((cx + 1, cz)) in wall or st.get((cx - 1, cz)) in wall or
                st.get((cx, cz + 1)) in wall or st.get((cx, cz - 1)) in wall)

    def _wall_cost(self, node, state) -> float:
        """Finite price of a BLOCKED / SUSPECT cell (bump_costs set; see __init__)."""
        n = self._bump_n.get(node, 0)
        if n > 0:
            c = self.bump_costs
            cost = float(c[min(n, len(c)) - 1])
            if node in self._walked and len(c) > 1:
                cost = min(cost, float(c[1]))      # the way it came in stays affordable
            return cost
        return self.prior_wall_cost if state == BLOCKED else self.cost_suspect

    def _evidence_cost(self, a, b) -> float:
        """2 Dec: the price of the move a -> b from evidence (self.evidence set).

        base:  walked (CLEAR) cost_clear; otherwise unexplored, made cheaper by vision's clear
               votes (down to vision_clear_floor, never below a walked cell).
        units: w_fail per failed try on this move (half for 45 deg off), minus w_pass per clean
               pass (a quarter from other sides), plus w_vision_wall per wall vote, minus
               w_vision_clear per clear vote, plus old BLOCKED / SUSPECT marks from before
               evidence (legacy_*, as fails from every side).
        price: base + per_unit * units when units > 0, the added part capped at `ceiling`
               (in cost; the settings give it as metres of walked ground)."""
        if self.steps is not None:
            return self._measured_cost(a, b)
        e = self.ev
        zone = getattr(self.evidence, "zone", None)
        if (zone is not None and b not in zone and b not in self._cell_states and b not in self._slow
                and e["region_r"] < self.evidence.ZONE
                and not (self.hints is not None and b in getattr(self.hints, "_votes", ()))):
            # 24 Dec, night: nothing has ever happened here or near here. (300 m of new ground took D* 30 s.)
            cost = max(self.cost_clear, self.cost_unexplored)
            if self.known_way and b not in self.known_gap:
                cost *= max(1.0, e["known_factor"])
            return cost * math.sqrt(2) if a[0] != b[0] and a[1] != b[1] else cost
        st = self._state(b)
        wall_v = clear_v = 0.0
        # 2 Dec 19:01 (Marc: "when it gets to where its going, it should have updated those
        # cells as clear, and has a perfectly plannable route"). A cell the bot has stood in is
        # proven floor. why_route 18:16: walked cells on the run-A route cost 10-36 because the
        # region / near-fail guesses ("walls are long, bumps nearby") were charged on them.
        # Guesses and scans never price walked ground; only bumps into it, by direction, do.
        walked = st == CLEAR or self.evidence.lived_in(b) > 0
        if self.hints is not None and getattr(self.hints, "track_votes", False):
            wall_v, clear_v = self.hints._votes.get(b, (0.0, 0.0))   # cached by VisionLayer.refresh
            if wall_v > 0 and walked:
                # 2 Dec 17:41 run: the scans paint the Coronet west door (and the wall it is in)
                # black; at 8 a vote the door cost as much as the wall, and D* went south along
                # the building hunting for holes in the noisy line. The bot has walked through
                # that door a dozen times: a cell it has stood in is not a wall, whatever a
                # scan says. Vision walls only count where the bot has never been.
                wall_v = 0.0
        if st == CLEAR:
            base = self.cost_clear
        elif walked and b in getattr(self.evidence, "twin", ()):
            base = e["twin_cost"] * self.cost_clear      # walked in the same building in another city
        else:
            base = self.cost_unexplored
            if clear_v > 0:
                base = max(e["vision_clear_floor"], base - e["vision_clear_step"] * clear_v)
            base = max(self.cost_clear, base)
            if self.known_way and not walked and b not in self.known_gap:
                base *= max(1.0, e["known_factor"])     # there is a way he knows: new ground is dear
        fails, passes = self.evidence.tally(a, b)
        if st == BLOCKED:
            fails += e["legacy_blocked"]
        elif st == SUSPECT:
            fails += e["legacy_suspect"]
        # 2 Dec 18:03 (Marc: "multiple scans of the same wall ... keep walking towards that same
        # wall?"): seen and felt evidence used to share one ceiling. A wall seen by 4 scans
        # (32 units) was already at it, so a bump there added 1.5 instead of 15: 17:41 run,
        # 3 bumps on the same move at (-127,-4758) changed its price by ~2. Now:
        #   seen (scans, near-fail guesses): capped at the ceiling, so what it only SAW never
        #     costs more than ceiling_m of detour (a misread door is retried, not circled);
        #   felt (bumps, minus clean passes): on top, never capped. Every bump into the same
        #     thing makes it dearer, until unseen ground anywhere is cheaper. Still finite.
        seen = e["w_vision_wall"] * wall_v - e["w_vision_clear"] * clear_v
        if not walked and st == UNEXPLORED and e["near_fail"] > 0 and passes == 0 and self._next_to_failed(b):
            seen += e["near_fail"]           # walls are long: next to a failed move is probably more wall
        felt = e["w_fail"] * fails - e["w_pass"] * passes
        if felt < 0:                          # walked through more than it failed: walked ground
            seen += felt                      #   outweighs what the scans say there
            felt = 0.0
        extra = e["per_unit"] * seen if seen > 0 else 0.0
        if extra > e["ceiling"]:             # past the ceiling, seen evidence counts at 10%
            extra = e["ceiling"] + e["beyond_ceiling"] * (extra - e["ceiling"])
        extra += e["per_unit"] * felt
        if e["w_now"] > 0 and hasattr(self.evidence, "failing_now"):
            extra += e["per_unit"] * e["w_now"] * self.evidence.failing_now(a, b)    # not working right now
        # 2 Dec: failures nearby add up, uncapped: one misread spot stays cheap to retry, a stretch
        # of wall that has failed again and again becomes worse than walking round it
        if e["region"] > 0 and passes < 1.0 and not walked:
            extra += e["region"] * self.evidence.near_failed(b, int(e["region_r"]))
        if e["twin_wall"] > 0 and passes < 1.0 and not walked and b in getattr(self.evidence, "twin_wall", ()):
            extra += e["twin_wall"]                      # he bumped into it in the same building elsewhere
        if e["line"] > 0 and passes < 1.0 and not walked:
            # between bumps into one long wall: the more there are, the surer
            extra += e["line"] * getattr(self.evidence, "line", {}).get(b, 0.0)
        # never crossed, though he often walked past on both sides: probably not by chance
        if e["between"] > 0 and passes < 1.0 and not walked and hasattr(self.evidence, "between"):
            extra += e["between"] * min(e["between_max"], self.evidence.between(b))
        cost = base + extra
        # 24 Dec (west door): every walked cell costs the same, so the route brushed the door's pillar
        # although the opening is 6 m wide. A little dearer beside things he has bumped: it takes the
        # middle where there is one, and a narrow way through is still cheap.
        if e["clearance"] > 0:
            cost += e["clearance"] * min(3, self.evidence.near_failed(b, 1))
        cost += self._slow.get(b, 0.0)
        if a[0] != b[0] and a[1] != b[1]:
            return cost * math.sqrt(2)
        return cost

    def _measured_cost(self, a, b) -> float:
        """The price of the step a -> b in metres of walked ground (step_price.py). What isn't about the chance of
        failing is added here: slow ground, a way he knows (new ground is dear then), the same building elsewhere."""
        ev, e = self.evidence, self.ev
        votes = getattr(self.hints, "_votes", None) if self.hints is not None and getattr(self.hints, "track_votes", False) else None
        seen = votes.get(b) if votes else None
        clear = self._cell_states.get(b) == CLEAR                # walked, even if from before steps were written down
        if b not in ev.zone and seen is None and b not in self._slow and not clear:
            cost, walked = self.steps.new_ground(ev.wide(b)), False
        else:
            walked = clear or ev.lived_in(b) > 0
            cost = self.steps.price(ev, a, b, None if walked else seen)
            if clear and b not in ev.moves:
                cost = min(cost, 1.5)
            cost += self._slow.get(b, 0.0)
            if walked and b in ev.twin and b not in ev.moves:
                cost += e["twin_cost"] - 1.0
            elif not walked and b in ev.twin_wall:
                cost += e["twin_wall"]
        if self.known_way and not walked and b not in self.known_gap:
            cost *= max(1.0, e["known_factor"])
        if not walked and b in self.pocket:
            cost += self.steps.pocket_m
        if self.danger:
            cost += self.danger.get(b, 0.0)              # (walked ground too: he knows the way, and who waits there)
        return cost * math.sqrt(2) if a[0] != b[0] and a[1] != b[1] else cost

    def _next_to_failed(self, node) -> bool:
        """A side neighbour has failed moves recorded into it (more fails than passes)."""
        ev = self.evidence
        return any(ev.failed((node[0] + dx, node[1] + dz)) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)))

    def _edge_cost(self, from_node, to_node) -> float:
        """Cost to move from from_node to to_node."""
        if self.evidence is not None:
            return self._evidence_cost(from_node, to_node)
        to_state = self._state(to_node)
        if self.bump_costs and to_state in (BLOCKED, SUSPECT):
            base = self._wall_cost(to_node, to_state)
        else:
            base = self._cost(to_state)
        if base == float('inf'):
            return float('inf')
        # Walls are longer than one cell. An unexplored cell right next to a
        # known blocked one is probably more wall, so make it dearer. Without
        # this the plan went "through" the wall one cell further along after
        # every contact, and a 300 m wall took 15+ minutes to get round.
        if to_state == UNEXPLORED and self.cost_near_blocked > base and self._next_to_blocked(to_node):
            base = self.cost_near_blocked
        if to_state == UNEXPLORED and self.prior is not None:
            f = self._prior_fraction(to_node)
            if f is not None:
                # 16 Nov (Marc: "weights between 1 and 30 are stupid"): at 30 a wall was worth a
                # 60 m detour, so D* planned through buildings. Now a cell the navmesh says is
                # mostly not walkable is a wall in all but name (finite, so there's still a route
                # if the navmesh is wrong); a mostly walkable one (a doorway that half-fills its
                # cell) stays cheap.
                # 22 Nov (note s12): except within hole_relax_m of a start that sits in a
                # hole — the bot stands on that ground, so trust it over the prior.
                if f < 0.5 and self._hole_relaxed(to_node):
                    f = 1.0
                base = (self.cost_clear + (1.0 - f) * 10.0) if f >= 0.5 else self.cost_prior_blocked
        # 21 Nov: depth hints nudge untested cells only (never CLEAR/BLOCKED/SUSPECT, never a cell
        # the navmesh calls wall), capped, and never below a known-clear cell (keeps h admissible)
        if to_state == UNEXPLORED and self.hints is not None and base < self.cost_prior_blocked:
            m = self.hints.multiplier(to_node)
            if m != 1.0:
                base = max(self.cost_clear, base * m)
        # every failed try near here has made this cell dearer (add_penalty)
        base += self._penalty.get(to_node, 0.0)
        # slow ground (a hill): dearer by how slow, never a wall (20 Nov)
        base += self._slow.get(to_node, 0.0)
        # Diagonal movement costs sqrt(2) more
        if from_node[0] != to_node[0] and from_node[1] != to_node[1]:
            return base * math.sqrt(2)
        return base

    def _update_vertex(self, node):
        if node != self._goal:
            best = float('inf')
            for nb in self._neighbours(node):
                g = self._g_val(nb)
                if g >= best:                   # not reached yet, or dearer already: its price can't matter
                    continue
                c = self._edge_cost(node, nb) + g
                if c < best:
                    best = c
            self._rhs[node] = best

        # Remove from open if present
        self._open_set.discard(node)

        if self._g_val(node) != self._rhs_val(node):
            key = self._calculate_key(node)
            heapq.heappush(self._open, (key, node))
            self._open_set.add(node)

    MAX_ITERATIONS = 1000000        # safety cap (24 Dec: 200000 was reached at 260 m of new ground: no route at all)

    def _compute_shortest_path(self):
        iterations = 0
        max_iterations = self.MAX_ITERATIONS

        while self._open and iterations < max_iterations:
            iterations += 1
            key, node = heapq.heappop(self._open)
            if node not in self._open_set:
                continue  # stale entry

            current_key = self._calculate_key(node)
            start_key = self._calculate_key(self._start)

            if key >= start_key and self._rhs_val(self._start) == self._g_val(self._start):
                # Done. Put the node back so it isn't lost from the queue.
                heapq.heappush(self._open, (key, node))
                break

            self._open_set.discard(node)

            if key < current_key:
                # Key increased — reinsert with updated key
                heapq.heappush(self._open, (current_key, node))
                self._open_set.add(node)
            elif self._g_val(node) > self._rhs_val(node):
                # Locally overconsistent — make consistent
                self._g[node] = self._rhs_val(node)
                for nb in self._neighbours(node):
                    self._update_vertex(nb)
            else:
                # Locally underconsistent — raise g, update neighbours
                self._g[node] = float('inf')
                self._update_vertex(node)
                for nb in self._neighbours(node):
                    self._update_vertex(nb)

        self._dirty = False
        if iterations >= max_iterations:
            print(f"[D*] Warning: hit iteration cap ({max_iterations})")

    def _ensure_consistent(self):
        if self._dirty and self._start is not None and self._goal is not None:
            self._compute_shortest_path()

    # ------------------------------------------------------------------
    # Runtime interface
    # ------------------------------------------------------------------

    def update_start(self, wx: float, wz: float):
        """
        Call every nav tick when the bot moves.
        Updates km modifier and triggers incremental replan if cell changed.
        """
        new_start = (world_to_cell(wx, self.resolution),
                     world_to_cell(wz, self.resolution))

        if new_start == self._start:
            self._ensure_consistent()
            return  # same cell, nothing else to do
        self._start_in_hole = self._endpoint_in_hole(new_start)
        b = self._bounds
        if b is not None and not (b[0] <= new_start[0] <= b[1] and b[2] <= new_start[1] <= b[3]):
            # walked out of the search box: start again with a box round here
            self._start = self._last_start = new_start
            self.initialise()
            return

        # Paper: km += h(s_last, s_start); s_last = s_start
        if self._last_start is not None:
            self._km += _heuristic(self._last_start[0], self._last_start[1],
                                    new_start[0], new_start[1], self.h_per_cell)
        self._last_start = new_start
        self._start = new_start
        self._compute_shortest_path()

    def note_cell(self, wx: float, wz: float, new_state: int):
        """
        Tell the planner about a cell the navigator already wrote to the DB.
        Updates the cache and affected vertices; the path is recomputed lazily
        on the next update_start / next_waypoint call. No DB write, no logging.
        """
        node = (world_to_cell(wx, self.resolution),
                world_to_cell(wz, self.resolution))
        if self._cell_states.get(node, UNEXPLORED) == new_state:
            return
        self._cell_states[node] = new_state
        if self._goal is None or self._start is None:
            return
        self._update_around(node)
        self._dirty = True

    def note_avoid(self, wx: float, wz: float):
        """
        A cell the navigator would rather not go through for the rest of this run (it backed
        out of a pocket here): priced like a cell bumped once, so D* goes round when it can and
        still has a route when it can't. Planner only, nothing saved; a known wall stays a wall.
        """
        node = (world_to_cell(wx, self.resolution), world_to_cell(wz, self.resolution))
        if self._cell_states.get(node, UNEXPLORED) in (BLOCKED, SUSPECT):
            return
        self.note_cell(wx, wz, SUSPECT)

    def slow_cost(self, ratio: float) -> float:
        """Extra cost per cell for ground crossed at `ratio` x full speed: the time it takes
        beyond a clear cell (1/ratio - 1), capped so a hill is never priced like a wall."""
        ratio = max(0.01, min(1.0, float(ratio)))
        return min(self.cost_slow_max, self.cost_clear * (1.0 / ratio - 1.0))

    def note_slow(self, wx: float, wz: float, ratio: float):
        """The bot crossed this cell slowly (a hill): price it, replan lazily. Saved by the caller."""
        node = (world_to_cell(wx, self.resolution), world_to_cell(wz, self.resolution))
        extra = self.slow_cost(ratio)
        if abs(self._slow.get(node, 0.0) - extra) < 0.25:
            return
        self._slow[node] = extra
        if self._goal is not None and self._start is not None:
            self._update_vertex(node)
            self._dirty = True

    def note_hints(self, nodes):
        """Depth hint multipliers changed for these nodes (DepthHints.observe/expire): replan lazily."""
        if not nodes or self._goal is None or self._start is None:
            return
        b = self._bounds
        for node in nodes:
            if b is not None and not (b[0] <= node[0] <= b[1] and b[2] <= node[1] <= b[3]):
                continue
            if self.evidence is None and self._cell_states.get(node, UNEXPLORED) != UNEXPLORED:
                continue                    # tested cells ignore hints: nothing to update
            # an edge's cost depends on the cell it enters, so the cells next to it change
            for nb in self._neighbours(node):
                self._update_vertex(nb)
        self._dirty = True

    def add_penalty(self, wx: float, wz: float, radius_m: float, amount: float):
        """
        The bot failed to get on from here: every cell within radius_m costs `amount` more (less
        towards the edge) for as long as this planner lives. Called again for each further
        failure, so a place it keeps failing in gets dearer and dearer until any other way,
        including back the way it came, is cheaper. Nothing is saved to the map.
        """
        cx, cz = world_to_cell(wx, self.resolution), world_to_cell(wz, self.resolution)
        k = int(radius_m / self.resolution) + 1
        touched = []
        for dx in range(-k, k + 1):
            for dz in range(-k, k + 1):
                d = math.hypot(dx, dz) * self.resolution
                if d > radius_m:
                    continue
                node = (cx + dx, cz + dz)
                self._penalty[node] = self._penalty.get(node, 0.0) + amount * (1.0 - 0.5 * d / max(radius_m, 1e-6))
                touched.append(node)
        if self._goal is None or self._start is None:
            return
        for node in touched:
            self._update_around(node, r=1)
        self._dirty = True

    def set_bumps(self, bump_n: dict, walked: set):
        """Share the session's bump counts and walked cells (a new planner gets them again)."""
        self._bump_n, self._walked = bump_n, walked
        if self._goal is None or self._start is None:
            return
        for node in list(bump_n):
            self._update_around(node, r=1)
        self._dirty = True

    def add_bump(self, wx: float, wz: float) -> int:
        """One more bump into this cell this session. Returns the count."""
        node = (world_to_cell(wx, self.resolution), world_to_cell(wz, self.resolution))
        self._bump_n[node] = self._bump_n.get(node, 0) + 1
        if self._goal is not None and self._start is not None:
            self._update_around(node, r=1)
            self._dirty = True
        return self._bump_n[node]

    def clear_bumps(self, wx: float, wz: float) -> bool:
        """The bot walked through this cell: it isn't a wall, whatever was bumped there."""
        node = (world_to_cell(wx, self.resolution), world_to_cell(wz, self.resolution))
        self._walked.add(node)
        if self._bump_n.pop(node, None) is None:
            return False
        if self._goal is not None and self._start is not None:
            self._update_around(node, r=1)
            self._dirty = True
        return True

    def bumps_at(self, wx: float, wz: float) -> int:
        node = (world_to_cell(wx, self.resolution), world_to_cell(wz, self.resolution))
        return self._bump_n.get(node, 0)

    def evidence_changed(self, node):
        """New evidence on moves into node: reprice them."""
        if self._goal is None or self._start is None:
            return
        # 24 Dec: the region and clearance prices look at failures up to region_r cells away. When this
        # cell turns into a failed one (or back), all of those change, not just its neighbours: the
        # plan kept using old prices beside a wall he had just found.
        if self.steps is not None:
            return self._reprice(tuple(node))
        r = 1
        flips = getattr(self.evidence, "flips", None)
        if flips and tuple(node) in flips:
            flips.discard(tuple(node))
            r = 1 + (int(self.ev["region_r"]) if self.ev["region"] > 0 else 1)
        self._update_around(node, r=r)
        new = getattr(self.evidence, "line_new", None)
        while new:
            self._update_around(new.pop(), r=1)
        self._dirty = True

    def _reprice(self, node):
        """Measured prices: a step that failed bears on everything up to 4 m round it, one that worked on the next cells."""
        ev = self.evidence
        far = node in ev.flips or ev.last_failed == node
        ev.flips.discard(node)
        r = 17 if far and node in ev._pushed else 5 if far else 1      # (17: as far as wide() looks)
        self.steps.forget(node, r)
        self._update_around(node, r=max(2, r))
        if far and self.steps.place:             # every gap between his bumps round here is worth less now
            for c in ev._pushed:
                if abs(c[0] - node[0]) <= 24 and abs(c[1] - node[1]) <= 24:
                    self.steps.forget(c, 3)
                    self._update_around(c, r=3)
        if far and self.steps.pocket_m:
            # (this walk's bumps only: after four deliveries in one town there are bumps on every side of everything)
            (self._bumped.add if ev.failed(node) else self._bumped.discard)(node)
            new = ev.pocket(node, self._bumped, self.steps.pocket_bumps, self.steps.pocket_sides)
            if new and self._goal not in new:                # (where he wants to go is in there: then it's no detour)
                new -= self.pocket
                self.pocket |= new
                for c in {(x + i, z + j) for x, z in new for i in (-1, 0, 1) for j in (-1, 0, 1)}:
                    self._update_around(c, r=0)      # (a step INTO a dearer cell is dearer: its neighbours too)
        while ev.line_new:
            c = ev.line_new.pop()
            self.steps.forget(c, 0)
            self._update_around(c, r=1)
        self._dirty = True

    def _update_around(self, node, r: int = 2):
        cx, cz = node
        for dx in range(-r, r + 1):
            for dz in range(-r, r + 1):
                self._update_vertex((cx + dx, cz + dz))

    def update_cell(self, wx: float, wz: float, new_state: int):
        """
        Call when a cell's state changes (e.g. obstacle discovered).
        Triggers incremental replan.
        Also writes to DB.
        """
        node = (world_to_cell(wx, self.resolution),
                world_to_cell(wz, self.resolution))
        old_state = self._cell_states.get(node, UNEXPLORED)

        if old_state == new_state:
            return  # no change

        self._cell_states[node] = new_state

        # Persist to DB
        if new_state == SUSPECT:
            self.db._set_state(self.planet, wx, wz, SUSPECT, self.resolution)
        elif new_state == BLOCKED:
            self.db.mark_blocked(self.planet, wx, wz, self.resolution)
        elif new_state == CLEAR:
            self.db.mark_clear(self.planet, wx, wz, self.resolution)

        # Replan: the changed node's own cost and (via cost_near_blocked) its
        # neighbours' costs changed, so update everything within 2 cells
        self._update_around(node)
        self._compute_shortest_path()

        print(f"[D*] Cell updated ({wx:.0f},{wz:.0f}) "
              f"{STATE_NAMES.get(old_state, old_state)} → "
              f"{STATE_NAMES.get(new_state, new_state)} | "
              f"path_cost={self._g.get(self._start, float('inf')):.1f}")

    def next_waypoint(self) -> tuple[float, float] | None:
        """
        Return the world coordinates of the next cell to move toward,
        or None if no path exists (all routes blocked/unexplored).

        Walks one step along the lowest-cost neighbour from current start.
        """
        if self._start is None or self._goal is None:
            return None
        self._ensure_consistent()

        # Check if already at goal
        start_wx = cell_to_world_centre(self._start[0], self.resolution)
        start_wz = cell_to_world_centre(self._start[1], self.resolution)
        goal_wx  = cell_to_world_centre(self._goal[0], self.resolution)
        goal_wz  = cell_to_world_centre(self._goal[1], self.resolution)
        if math.hypot(goal_wx - start_wx, goal_wz - start_wz) <= self.goal_reach_m:
            return None  # arrived

        # Find the best next step
        best_node = None
        best_cost = float('inf')

        for nb in self._neighbours(self._start):
            edge = self._edge_cost(self._start, nb)
            if edge == float('inf'):
                continue
            total = edge + self._g_val(nb)
            if total < best_cost:
                best_cost = total
                best_node = nb

        if best_node is None or best_cost == float('inf'):
            return None  # no path

        wx = cell_to_world_centre(best_node[0], self.resolution)
        wz = cell_to_world_centre(best_node[1], self.resolution)
        return (wx, wz)

    def has_path(self) -> bool:
        """Return True if a finite-cost path exists from start to goal."""
        if self._start is None:
            return False
        self._ensure_consistent()
        return self._g_val(self._start) < float('inf')

    def path_cost(self) -> float:
        return self._g_val(self._start)

    def cost_to_goal(self, node) -> float:
        """Current cost-to-goal estimate g(node) for a cell index (cx, cz)."""
        self._ensure_consistent()
        return self._g_val(node)

    def get_planned_path(self, max_steps: int = 50) -> list[tuple[float, float]]:
        """
        Return the full planned path as world coordinates (for debug/visualisation).
        """
        if not self.has_path():
            return []

        path = []
        node = self._start
        visited = set()

        for _ in range(max_steps):
            if node == self._goal:
                break
            if node in visited:
                break
            visited.add(node)

            wx = cell_to_world_centre(node[0], self.resolution)
            wz = cell_to_world_centre(node[1], self.resolution)
            path.append((wx, wz))

            best_node = None
            best_cost = float('inf')
            for nb in self._neighbours(node):
                edge = self._edge_cost(node, nb)
                if edge == float('inf'):
                    continue
                total = edge + self._g_val(nb)
                if total < best_cost:
                    best_cost = total
                    best_node = nb

            if best_node is None:
                break
            node = best_node

        return path
