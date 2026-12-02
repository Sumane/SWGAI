#!/usr/bin/env python3
"""
Why did D* pick that route? (2 Dec, Marc: "why is it going in the complete wrong direction?")

Loads the planet's saved vision map and the nav DB's move evidence exactly as a run does,
plans from A to B, and shows what every move along the planned route AND along the straight
line costs, split into its parts: base (walked / unexplored / seen clear), fails, passes,
vision wall votes, vision clear votes, near-fail, region. No game, no GPU. Read-only: it works
on a copy of the nav DB.

    python tools/why_route.py -144 -4722 -110 -4723            # 17:41 run: start -> hall
    python tools/why_route.py -144 -4722 -110 -4723 --planet corellia

Writes data/debug_logs/<time>_why_route.png (cost map, black = dear, with both lines) and
.json next to it, and prints the summary.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def parts(pl, a, b):
    """The pieces of DStarLite._evidence_cost(a, b), same order and rules."""
    from jedai.navigation.grid_db import BLOCKED, CLEAR, SUSPECT, UNEXPLORED
    e = pl.ev
    st = pl._state(b)
    wall_v = clear_v = 0.0
    if pl.hints is not None and getattr(pl.hints, "track_votes", False):
        wall_v, clear_v = pl.hints._votes.get(b, (0.0, 0.0))
    raw_wall = wall_v
    lived = pl.evidence.lived_in(b)
    if wall_v > 0 and (st == CLEAR or lived > 0):
        wall_v = 0.0
    if st == CLEAR:
        base = pl.cost_clear
    else:
        base = pl.cost_unexplored
        if clear_v > 0:
            base = max(e["vision_clear_floor"], base - e["vision_clear_step"] * clear_v)
        base = max(pl.cost_clear, base)
    fails, passes = pl.evidence.tally(a, b)
    if st == BLOCKED:
        fails += e["legacy_blocked"]
    elif st == SUSPECT:
        fails += e["legacy_suspect"]
    walked = st == CLEAR or lived > 0
    near = e["near_fail"] if (not walked and st == UNEXPLORED and e["near_fail"] > 0 and passes == 0 and pl._next_to_failed(b)) else 0.0
    region = e["region"] * pl.evidence.near_failed(b, int(e["region_r"])) if (e["region"] > 0 and passes < 1.0 and not walked) else 0.0
    return dict(cell=list(b), state=int(st) if st is not None else None, base=round(base, 2),
                fails=round(fails, 2), passes=round(passes, 2), wall_votes=round(raw_wall, 2),
                wall_counted=round(wall_v, 2), clear_votes=round(clear_v, 2), lived_in=round(lived, 2),
                near_fail=near, region=round(region, 2), cost=round(pl._evidence_cost(a, b), 2))


def line_nodes(a, b):
    """8-connected cells on the straight line a -> b (both nodes)."""
    n = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
    out = []
    for i in range(n + 1):
        t = i / max(n, 1)
        c = (int(round(a[0] + (b[0] - a[0]) * t)), int(round(a[1] + (b[1] - a[1]) * t)))
        if not out or out[-1] != c:
            out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("x0", type=float)
    ap.add_argument("z0", type=float)
    ap.add_argument("x1", type=float)
    ap.add_argument("z1", type=float)
    ap.add_argument("--planet", default=None)
    a = ap.parse_args()

    import numpy as np

    from jedai.config import settings
    from jedai.navigation.dstar_lite import DStarLite, world_to_cell
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence
    from jedai.navigation.vision_map import VisionMapper

    planet = a.planet or settings.planet
    src = settings.path("nav_db")
    tmp = Path(tempfile.mkdtemp()) / "nav.db"
    shutil.copy2(src, tmp)
    db = NavDatabase(str(tmp), resolution=int(settings.nav.get("cell_size", 2)))
    p = settings.planner
    pl = DStarLite(db, planet, resolution=db.res, cost_suspect=p.get("cost_suspect", 15.0),
                   bound_margin_m=p.get("bound_margin_m", 150.0), cost_clear=p["cost_clear"],
                   cost_unexplored=p["cost_unexplored"], search_radius_m=p["search_radius_m"],
                   goal_reach_m=p["goal_reach_m"], cost_near_blocked=p.get("cost_near_blocked", 10.0),
                   hole_relax_m=p.get("hole_relax_m", 30.0))
    me = dict(p.get("move_evidence", {}) or {})
    pl.evidence = MoveEvidence(db, planet, db.res)
    for k in pl.ev:
        if k in me:
            pl.ev[k] = float(me[k])
    if "ceiling_m" in me:
        pl.ev["ceiling"] = float(me["ceiling_m"]) / float(db.res) * float(p["cost_clear"])

    vcfg = dict(settings.raw.get("vision", {}) or {})
    vm = VisionMapper(None, None, float(db.res), vcfg)
    vm.layer.track_votes = True                      # before load: load's refresh fills the votes
    vfile = settings.data_path("vision_maps", f"{planet}.npz")
    tiles = vm.load(vfile)
    pl.hints = vm.layer
    print(f"nav db {src}: {len(pl.evidence)} move records; vision {vfile}: {tiles} tiles, "
          f"{len(vm.layer._votes)} D* cells with votes")

    pl.set_goal(a.x1, a.z1)
    pl.set_start(a.x0, a.z0)
    pl.initialise()
    path = pl.get_planned_path(max_steps=400)
    res = db.res
    nodes = [(world_to_cell(x, res), world_to_cell(z, res)) for x, z in path]
    s0 = (world_to_cell(a.x0, res), world_to_cell(a.z0, res))
    g0 = (world_to_cell(a.x1, res), world_to_cell(a.z1, res))
    straight = line_nodes(s0, g0)

    def walk(ns):
        rows, total = [], 0.0
        for u, v in zip(ns, ns[1:]):
            r = parts(pl, u, v)
            total += r["cost"]
            rows.append(r)
        return rows, total

    route_rows, route_cost = walk(nodes)
    line_rows, line_cost = walk(straight)
    print(f"\nD* route: {len(nodes)} cells, cost {route_cost:.1f} (path_cost {pl.path_cost():.1f}), "
          f"{sum(math.hypot(u[0]-v[0], u[1]-v[1]) for u, v in zip(nodes, nodes[1:])) * res:.0f} m")
    print(f"straight line: {len(straight)} cells, cost {line_cost:.1f}, "
          f"{math.hypot(g0[0]-s0[0], g0[1]-s0[1]) * res:.0f} m")
    print("\nstraight line, move by move (world x,z of the cell entered):")
    hdr = "  x      z     cost  base fails pass wallV(counted) clearV lived near region"
    print(hdr)
    for r in line_rows:
        c = r["cell"]
        print(f"{c[0]*res+res/2:6.0f} {c[1]*res+res/2:7.0f} {r['cost']:6.1f} {r['base']:5.1f} {r['fails']:5.1f} "
              f"{r['passes']:4.1f} {r['wall_votes']:4.1f}({r['wall_counted']:3.1f})     {r['clear_votes']:4.1f} "
              f"{r['lived_in']:5.1f} {r['near_fail']:4.0f} {r['region']:6.1f}")
    print("\nD* route, first 25 moves:")
    print(hdr)
    for r in route_rows[:25]:
        c = r["cell"]
        print(f"{c[0]*res+res/2:6.0f} {c[1]*res+res/2:7.0f} {r['cost']:6.1f} {r['base']:5.1f} {r['fails']:5.1f} "
              f"{r['passes']:4.1f} {r['wall_votes']:4.1f}({r['wall_counted']:3.1f})     {r['clear_votes']:4.1f} "
              f"{r['lived_in']:5.1f} {r['near_fail']:4.0f} {r['region']:6.1f}")

    # cost map image: cost of entering each cell from the west (+ the two lines)
    import cv2
    xs = [n[0] for n in nodes + straight]
    zs = [n[1] for n in nodes + straight]
    pad = 25
    x0, x1, z0, z1 = min(xs) - pad, max(xs) + pad, min(zs) - pad, max(zs) + pad
    k = 6
    img = np.zeros(((z1 - z0 + 1) * k, (x1 - x0 + 1) * k, 3), np.uint8)
    for cx in range(x0, x1 + 1):
        for cz in range(z0, z1 + 1):
            c = min(pl._evidence_cost((cx - 1, cz), (cx, cz)), pl._evidence_cost((cx, cz - 1), (cx, cz)),
                    pl._evidence_cost((cx + 1, cz), (cx, cz)), pl._evidence_cost((cx, cz + 1), (cx, cz)))
            v = int(255 * (1.0 - min(1.0, (c - 1.0) / 30.0)))
            col = (v, v, v)
            if pl.evidence.lived_in((cx, cz)) > 0:
                col = (int(v * 0.6), v, int(v * 0.6))          # walked: green tint
            yy = (z1 - cz) * k
            xx = (cx - x0) * k
            img[yy:yy + k, xx:xx + k] = col

    def draw(ns, colour):
        for u, v in zip(ns, ns[1:]):
            p1 = ((u[0] - x0) * k + k // 2, (z1 - u[1]) * k + k // 2)
            p2 = ((v[0] - x0) * k + k // 2, (z1 - v[1]) * k + k // 2)
            cv2.line(img, p1, p2, colour, 2)
    draw(straight, (255, 160, 0))
    draw(nodes, (0, 0, 255))
    for n, col in ((s0, (0, 200, 0)), (g0, (0, 200, 255))):
        cv2.circle(img, ((n[0] - x0) * k + k // 2, (z1 - n[1]) * k + k // 2), 6, col, -1)
    cv2.putText(img, "blue: straight  red: D* route  green tint: walked  dark: dear", (5, 15),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 120, 255), 1)
    out = settings.path("debug_dir") / f"{time.strftime('%Y-%m-%d_%H%M%S')}_why_route"
    cv2.imwrite(str(out.with_suffix(".png")), img)
    out.with_suffix(".json").write_text(json.dumps(dict(start=[a.x0, a.z0], goal=[a.x1, a.z1],
                                                         route_cost=route_cost, line_cost=line_cost,
                                                         route=route_rows, line=line_rows), indent=0))
    print(f"\nwrote {out.with_suffix('.png')} and .json")


if __name__ == "__main__":
    main()
