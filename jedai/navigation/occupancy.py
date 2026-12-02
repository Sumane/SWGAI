"""
Vision occupancy map (27 Nov 2026): the bot's own picture of where walls and open floor are,
built from depth frames, replacing the Core3 navmesh prior (Marc, 25 Nov: no game data).

Pipeline per frame (perception/camera.py does the geometry):
    depth (metres) + camera + HUD pose -> world points (x, z, height above the ground)
    -> this grid.

The grid is the standard robotics one: 0.5 m cells holding log-odds of "occupied".
  * a point between obstacle_min and obstacle_max above the ground is a HIT on its cell
    (a wall, a crate, a counter; anything above obstacle_max is ceiling/overhang: ignored);
  * a point on the ground is free, and so is every cell on the straight line from the eye to
    any point it sees (you can't see through a wall, so the line of sight was open);
  * each cell is updated at most once per frame, evidence is clamped, so one bad frame can't
    wall off a doorway and the map can change its mind as the bot looks again.

D* keeps its 2 m cells. `VisionLayer` turns the fine grid into a cost multiplier per D* cell
with the same contract as navigation/depth_hints.DepthHints (multiplier(node), returns changed
nodes), so it drops into `planner.hints` with no D* change. A D* cell counts as passable when
it holds a clear 1 m x 1 m block (the character fits through), which is what lets a 2-2.5 m
doorway that straddles two 2 m cells stay open. Contact marks (CLEAR / BLOCKED / SUSPECT)
still beat vision: D* only applies hints to cells it has never touched.

Pure numpy. Nothing here knows about the game.
"""

from __future__ import annotations

import math

import numpy as np

UNKNOWN, FREE, OCC = 0, 1, 2
TILE = 64                       # cells per tile side (sparse storage)

DEFAULTS = {
    "res_m": 0.5,
    "l_hit": 0.85,              # log-odds added by a hit (p ~ 0.7)
    "l_free": -0.5,             # ... by a pass-through (p ~ 0.38)
    "l_min": -4.0,
    "l_max": 4.0,
    "occ_above": 1.2,           # log-odds above this = OCC (two hits)
    "free_below": -0.9,         # below this = FREE (two frames agreeing)
    "obstacle_min_m": 0.35,     # above the ground by this much = obstacle (a kerb is ~0.2)
    "obstacle_max_m": 2.2,      # ... up to here; higher is ceiling / overhang
    "ground_tol_m": 0.25,       # |height| below this = floor
    "max_range_m": 25.0,        # trust depth out to here (beyond: noisy, ignored)
}


class OccupancyGrid:
    def __init__(self, cfg=None):
        c = dict(DEFAULTS)
        c.update({k: v for k, v in (cfg or {}).items() if k in DEFAULTS})
        self.c = c
        self.res = float(c["res_m"])
        self.tiles: dict[tuple[int, int], np.ndarray] = {}
        self.frames = 0

    # -- indexing -------------------------------------------------------------------
    def cell(self, x, z):
        return (np.floor(np.asarray(x) / self.res).astype(np.int64),
                np.floor(np.asarray(z) / self.res).astype(np.int64))

    def _add(self, ci: np.ndarray, cj: np.ndarray, value: float):
        """Add `value` once to each listed cell (callers pass unique cells)."""
        if ci.size == 0:
            return
        ti, tj = np.floor_divide(ci, TILE), np.floor_divide(cj, TILE)
        key = ti * 1_000_003 + tj
        order = np.argsort(key, kind="stable")
        ci, cj, ti, tj, key = ci[order], cj[order], ti[order], tj[order], key[order]
        starts = np.r_[0, np.flatnonzero(np.diff(key)) + 1, key.size]
        lo, hi = float(self.c["l_min"]), float(self.c["l_max"])
        for s, e in zip(starts[:-1], starts[1:]):
            k = (int(ti[s]), int(tj[s]))
            t = self.tiles.get(k)
            if t is None:
                t = self.tiles[k] = np.zeros((TILE, TILE), np.float32)
            li, lj = ci[s:e] - k[0] * TILE, cj[s:e] - k[1] * TILE
            t[li, lj] = np.clip(t[li, lj] + value, lo, hi)

    def forget_disc(self, x: float, z: float, r: float):
        """Back to unknown within r of (x, z): a new look there replaces the old one."""
        i0, j0 = int(math.floor((x - r) / self.res)), int(math.floor((z - r) / self.res))
        i1, j1 = int(math.floor((x + r) / self.res)), int(math.floor((z + r) / self.res))
        for ti in range(i0 // TILE, i1 // TILE + 1):
            for tj in range(j0 // TILE, j1 // TILE + 1):
                t = self.tiles.get((ti, tj))
                if t is None:
                    continue
                ci = (np.arange(TILE) + ti * TILE + 0.5) * self.res - x
                cj = (np.arange(TILE) + tj * TILE + 0.5) * self.res - z
                t[(ci[:, None] ** 2 + cj[None, :] ** 2) <= r * r] = 0.0

    def scale_disc(self, x: float, z: float, r: float, factor: float):
        """Multiply what's stored within r of (x, z) by factor (29 Nov: old scan votes fade)."""
        i0, j0 = int(math.floor((x - r) / self.res)), int(math.floor((z - r) / self.res))
        i1, j1 = int(math.floor((x + r) / self.res)), int(math.floor((z + r) / self.res))
        for ti in range(i0 // TILE, i1 // TILE + 1):
            for tj in range(j0 // TILE, j1 // TILE + 1):
                t = self.tiles.get((ti, tj))
                if t is None:
                    continue
                ci = (np.arange(TILE) + ti * TILE + 0.5) * self.res - x
                cj = (np.arange(TILE) + tj * TILE + 0.5) * self.res - z
                m = (ci[:, None] ** 2 + cj[None, :] ** 2) <= r * r
                t[m] *= factor

    def cells_below(self, value: float) -> np.ndarray:
        """All cells holding less than value, as [[i, j], ...]."""
        out = []
        for (ti, tj), t in self.tiles.items():
            ii, jj = np.nonzero(t < value)
            if ii.size:
                out.append(np.stack([ii + ti * TILE, jj + tj * TILE], 1))
        return np.concatenate(out).astype(np.int64) if out else np.zeros((0, 2), np.int64)

    def add_cells(self, cells: np.ndarray, value: float):
        """Add value once to each listed (unique) cell, clamped to l_min..l_max."""
        if len(cells):
            self._add(cells[:, 0], cells[:, 1], value)

    def max_in(self, node, d_res: float) -> float:
        """Largest stored value inside one D* cell."""
        n = max(1, int(round(d_res / self.res)))
        i0, j0 = int(round(node[0] * d_res / self.res)), int(round(node[1] * d_res / self.res))
        ii, jj = np.mgrid[i0:i0 + n, j0:j0 + n]
        return float(self.logodds(ii.ravel(), jj.ravel()).max())

    def min_in(self, node, d_res: float) -> float:
        """Smallest stored value inside one D* cell."""
        n = max(1, int(round(d_res / self.res)))
        i0, j0 = int(round(node[0] * d_res / self.res)), int(round(node[1] * d_res / self.res))
        ii, jj = np.mgrid[i0:i0 + n, j0:j0 + n]
        return float(self.logodds(ii.ravel(), jj.ravel()).min())

    def logodds(self, ci, cj) -> np.ndarray:
        ci, cj = np.atleast_1d(np.asarray(ci, np.int64)), np.atleast_1d(np.asarray(cj, np.int64))
        out = np.zeros(ci.shape, np.float32)
        ti, tj = np.floor_divide(ci, TILE), np.floor_divide(cj, TILE)
        for k in set(zip(ti.tolist(), tj.tolist())):
            t = self.tiles.get(k)
            if t is None:
                continue
            sel = (ti == k[0]) & (tj == k[1])
            out[sel] = t[ci[sel] - k[0] * TILE, cj[sel] - k[1] * TILE]
        return out

    def classify(self, l: np.ndarray) -> np.ndarray:
        s = np.full(l.shape, UNKNOWN, np.int8)
        s[l > self.c["occ_above"]] = OCC
        s[l < self.c["free_below"]] = FREE
        return s

    def state_at(self, x: float, z: float) -> int:
        ci, cj = self.cell(x, z)
        return int(self.classify(self.logodds(ci, cj))[0])

    def window(self, x0: float, z0: float, x1: float, z1: float):
        """Dense log-odds over a world box: (array[i_x, j_z], x0_snapped, z0_snapped)."""
        i0, j0 = int(math.floor(x0 / self.res)), int(math.floor(z0 / self.res))
        i1, j1 = int(math.floor(x1 / self.res)), int(math.floor(z1 / self.res))
        ii, jj = np.mgrid[i0:i1 + 1, j0:j1 + 1]
        l = self.logodds(ii.ravel(), jj.ravel()).reshape(ii.shape)
        return l, i0 * self.res, j0 * self.res

    # -- integration ----------------------------------------------------------------
    def integrate(self, wx, wz, up, eye_xz) -> dict:
        """
        One frame of world points (x, z, height above ground) seen from eye_xz.
        Returns counts for logging: {"hit": cells, "free": cells}.
        """
        c = self.c
        wx, wz, up = (np.asarray(a, np.float64) for a in (wx, wz, up))
        ex, ez = float(eye_xz[0]), float(eye_xz[1])
        rng = np.hypot(wx - ex, wz - ez)
        keep = rng < float(c["max_range_m"])
        wx, wz, up, rng = wx[keep], wz[keep], up[keep], rng[keep]
        obst = (up > c["obstacle_min_m"]) & (up < c["obstacle_max_m"])
        ground = np.abs(up) < c["ground_tol_m"]

        # hits: unique cells holding an obstacle point
        hi, hj = self.cell(wx[obst], wz[obst])
        hit = np.unique(np.stack([hi, hj], 1), axis=0) if hi.size else np.zeros((0, 2), np.int64)

        # rays: one per distinct endpoint cell (thousands of pixels land in the same cell)
        ends = obst | ground
        ei, ej = self.cell(wx[ends], wz[ends])
        if ei.size:
            uniq, idx = np.unique(np.stack([ei, ej], 1), axis=0, return_index=True)
            px, pz = wx[ends][idx], wz[ends][idx]
            is_obst = obst[ends][idx]
            free = self._ray_cells(ex, ez, px, pz, is_obst)
            # cells that hold a hit this frame aren't also cleared by it
            if free.size and hit.size:
                hk = set(map(tuple, hit.tolist()))
                free = np.array([f for f in free.tolist() if tuple(f) not in hk], np.int64).reshape(-1, 2)
        else:
            free = np.zeros((0, 2), np.int64)

        self._add(free[:, 0], free[:, 1], float(c["l_free"]))
        self._add(hit[:, 0], hit[:, 1], float(c["l_hit"]))
        self.last_hit = hit                       # for scan votes (VisionMapper.end_scan)
        self.frames += 1
        return {"hit": int(len(hit)), "free": int(len(free))}

    def _ray_cells(self, ex, ez, px, pz, is_obst) -> np.ndarray:
        """Unique cells on the lines of sight. A ray to an obstacle stops one cell short of it."""
        dx, dz = px - ex, pz - ez
        L = np.hypot(dx, dz)
        stop = np.where(is_obst, np.maximum(L - self.res, 0.0), L)
        step = self.res * 0.5
        n = int(np.ceil(stop.max() / step)) + 1 if stop.size else 0
        if n <= 0:
            return np.zeros((0, 2), np.int64)
        t = np.arange(n) * step                                # distances along the ray
        with np.errstate(invalid="ignore", divide="ignore"):
            ux, uz = np.where(L > 0, dx / L, 0), np.where(L > 0, dz / L, 0)
        sx = ex + ux[:, None] * t[None, :]
        sz = ez + uz[:, None] * t[None, :]
        ok = t[None, :] <= stop[:, None]
        ci, cj = self.cell(sx[ok], sz[ok])
        if ci.size == 0:
            return np.zeros((0, 2), np.int64)
        return np.unique(np.stack([ci, cj], 1), axis=0)

    # -- D* resolution --------------------------------------------------------------
    def coarse_state(self, node, d_res: float, fit_m: float = 1.0) -> int:
        """
        State of one D* cell (index at d_res metres) from the fine cells inside it:
          FREE if it holds a fit_m x fit_m block of FREE fine cells (the character fits);
          OCC  if nothing fits and at least half a cell-width of wall has been seen in it;
          UNKNOWN otherwise (not seen enough).
        """
        x0, z0 = node[0] * d_res, node[1] * d_res
        n = max(1, int(round(d_res / self.res)))
        k = max(1, int(round(fit_m / self.res)))
        i0, j0 = int(round(x0 / self.res)), int(round(z0 / self.res))
        ii, jj = np.mgrid[i0:i0 + n, j0:j0 + n]
        s = self.classify(self.logodds(ii.ravel(), jj.ravel())).reshape(n, n)
        free = (s == FREE).astype(np.int32)
        if k <= n:
            # any k x k all-free block? (2-D sliding sum)
            cs = np.pad(free.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
            blk = cs[k:, k:] - cs[:-k, k:] - cs[k:, :-k] + cs[:-k, :-k]
            if (blk == k * k).any():
                return FREE
        # nothing fits through: a wall if at least half a cell-width of it has been seen
        # (a thin wall fills one row of fine cells, so "most of the cell" would never trigger)
        if (s == OCC).sum() >= max(2, n // 2):
            return OCC
        return UNKNOWN


class VisionLayer:
    """
    D* cost multipliers from the occupancy grid; same contract as DepthHints, so
    `planner.hints = layer` and `planner.note_hints(layer.refresh(...))` is the whole hook-up.

    Unexplored D* cells cost planner.cost_unexplored (3.0). Defaults: a cell vision says is
    open costs 1/3 of that (= a known-clear cell, never below: h stays admissible); one it says
    is wall costs 20x (60): a strong "go round", but finite, so a wrong wall can't close the
    only way. Bumping into it (contact BLOCKED) is still what makes a wall final.
    """

    def __init__(self, grid: OccupancyGrid, d_res: float, clear_mult: float = 1 / 3,
                 blocked_mult: float = 20.0, fit_m: float = 1.0, wall_tiers=None):
        self.grid, self.d_res = grid, float(d_res)
        self.clear_mult, self.blocked_mult, self.fit_m = clear_mult, blocked_mult, fit_m
        # 29 Nov (Marc): a wall seen by more scans costs more. [[votes, mult], ...] ascending:
        # the last tier whose votes the cell's strongest fine cell reaches. None = blocked_mult.
        self.wall_tiers = sorted([(float(v), float(m)) for v, m in wall_tiers]) if wall_tiers else None
        self._mult: dict[tuple[int, int], float] = {}
        self.track_votes = False                 # 2 Dec: on with move evidence (refresh reports vote changes)
        self._votes: dict[tuple[int, int], tuple[float, float]] = {}

    def votes(self, node) -> tuple[float, float]:
        """(wall votes, clear votes) for a D* cell: the strongest fine cell each way (2 Dec)."""
        return max(0.0, self.grid.max_in(node, self.d_res)), max(0.0, -self.grid.min_in(node, self.d_res))

    def _wall_mult(self, node) -> float:
        if not self.wall_tiers:
            return self.blocked_mult
        v = self.grid.max_in(node, self.d_res)
        m = self.wall_tiers[0][1]
        for votes, mult in self.wall_tiers:
            if v >= votes:
                m = mult
        return m

    def multiplier(self, node) -> float:
        return self._mult.get(node, 1.0)

    def __len__(self):
        return len(self._mult)

    def refresh(self, x0: float, z0: float, x1: float, z1: float) -> set:
        """Recompute the D* cells in a world box (call after integrating frames there)."""
        changed = set()
        r = self.d_res
        for ci in range(int(math.floor(x0 / r)), int(math.floor(x1 / r)) + 1):
            for cj in range(int(math.floor(z0 / r)), int(math.floor(z1 / r)) + 1):
                s = self.grid.coarse_state((ci, cj), r, self.fit_m)
                m = self.clear_mult if s == FREE else self._wall_mult((ci, cj)) if s == OCC else 1.0
                if m != self._mult.get((ci, cj), 1.0):
                    if m == 1.0:
                        self._mult.pop((ci, cj), None)
                    else:
                        self._mult[(ci, cj)] = m
                    changed.add((ci, cj))
                if self.track_votes:
                    # 2 Dec: the planner prices moves from the votes themselves, so a change in
                    # votes is a change even when the tiered multiplier stays the same
                    v = self.votes((ci, cj))
                    if s == FREE and v[0] > 0:
                        # a clear 1 m block fits (a doorway with wall at its edge): the walls
                        # in this cell don't stop a move through it (fit_m, as for the tiers)
                        v = (0.0, v[1])
                    if v != self._votes.get((ci, cj), (0.0, 0.0)):
                        if v == (0.0, 0.0):
                            self._votes.pop((ci, cj), None)
                        else:
                            self._votes[(ci, cj)] = v
                        changed.add((ci, cj))
        return changed

    def expire(self, now=None) -> set:          # DepthHints API: nothing fades here
        return set()


def render_topdown(grid: OccupancyGrid, x0, z0, x1, z1, px_per_m: int = 8, marks=None,
                   points=None, path=None):
    """
    Bird's-eye picture (north up): white free, black occupied, grey unknown.
    marks: [(x, z, state)] contact marks from the nav DB (1 clear = green, 2 blocked = red,
    3 suspect = orange) drawn as small squares; points: [(x, z, label)] drawn as cyan crosses;
    path: [(x, z)] drawn as a blue line. Returns a BGR image (needs cv2).
    """
    import cv2

    l, gx0, gz0 = grid.window(x0, z0, x1, z1)
    s = grid.classify(l)                              # [i_x, j_z]
    img = np.full(s.shape + (3,), 128, np.uint8)
    img[s == FREE] = (235, 235, 235)
    img[s == OCC] = (20, 20, 20)
    img = np.transpose(img, (1, 0, 2))[::-1]          # rows = z (north up), cols = x
    scale = max(1, int(round(px_per_m * grid.res)))
    img = cv2.resize(img, (img.shape[1] * scale, img.shape[0] * scale), interpolation=cv2.INTER_NEAREST)
    H = img.shape[0]

    def px(x, z):
        return int((x - gx0) * px_per_m), int(H - (z - gz0) * px_per_m)

    col = {1: (60, 180, 60), 2: (40, 40, 220), 3: (0, 140, 255)}
    for x, z, st in marks or []:
        if st in col:
            cx, cy = px(x, z)
            cv2.rectangle(img, (cx - 3, cy - 3), (cx + 3, cy + 3), col[st], 1)
    if path:
        pts = np.array([px(x, z) for x, z in path], np.int32)
        cv2.polylines(img, [pts], False, (220, 120, 0), 2)
    for x, z, label in points or []:
        cx, cy = px(x, z)
        cv2.drawMarker(img, (cx, cy), (255, 255, 0), cv2.MARKER_CROSS, 12, 2)
        cv2.putText(img, str(label), (cx + 6, cy - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 0), 1)
    return img
