#!/usr/bin/env python3
"""
Would smaller D* cells plan better? (2 Dec, Marc: "do we need to reduce the size of the squares?")

Rebuilds the walked / bumped record from the run logs at each cell size (same rules for every
size, so the sizes are compared fairly), builds the vision layer at that size from the saved
0.5 m vision map, and plans from every run's start and stuck spots to its goal, like
tools/replay_routes.py. Evidence weights are scaled so they mean the same METRES at every size
(a bump = 30 m of walking, etc.), relative to the cell size settings.yaml is written for.

Scores per size:
  x_line     planned length / straight line (mean)
  walked%    share of route length over cells the runs stood in
  near_hit   route points within 1.0 m of a place the bot's body hit something (bad: the plan
             goes through where a wall was felt)
  through    route points inside the hit cloud's wall band (a hit point within 1.0 m on BOTH
             sides of the route's direction of travel... approximated: within 0.7 m of a hit)
  plan_ms    planning time

    python tools/res_compare.py --since 2026-12-02 --planet corellia \\
        --vision data/replay_inputs/corellia.npz --sizes 2 1
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401

SCALE_KEYS = ("w_fail", "w_pass", "w_vision_wall", "w_vision_clear", "near_fail", "region")


def load_runs(debug_dir: Path, since: str, planet: str | None = None):
    out = []
    for d in sorted(debug_dir.glob("*_route_*")):
        if d.name[:10] < since or not (d / "ticks.jsonl").exists():
            continue
        ticks = [json.loads(x) for x in open(d / "ticks.jsonl") if x.strip()]
        events = [json.loads(x) for x in open(d / "events.jsonl")] if (d / "events.jsonl").exists() else []
        goal = next((t.get("goal") for t in ticks if t.get("goal")), None)   # None: seeding only
        if planet and any(t.get("layer") not in (None, planet) for t in ticks[:5]):
            continue                                       # another planet (or an area layer)
        track = [(t["t"], t["pos"]) for t in ticks if t.get("pos")]
        stucks = [(e["pos"], e.get("heading")) for e in events if e.get("kind") == "stuck" and e.get("pos")]
        start = next((e["pos"] for e in events if e.get("kind") == "start" and e.get("pos")), track[0][1] if track else None)
        out.append(dict(run=d.name, goal=goal, start=start, track=track, stucks=stucks))
    return out


def hit_points(runs, reach=0.75):
    """Where the body met something: stuck position + heading * reach."""
    pts = []
    for r in runs:
        for pos, h in r["stucks"]:
            if h and (h[0] or h[1]):
                n = math.hypot(h[0], h[1])
                pts.append((pos[0] + reach * h[0] / n, pos[1] + reach * h[1] / n))
    return pts


def rebuild(db, ev, planet, res, runs, max_speed=8.0):
    """Walked passes and bumps from run logs into ev (and CLEAR cells into db). Returns the
    walked cells. Same rules at every cell size."""
    from jedai.navigation.dstar_lite import world_to_cell
    from jedai.navigation.move_evidence import move_dir

    def node(x, z):
        return (world_to_cell(x, res), world_to_cell(z, res))

    walked_cells = set()
    # passes: consecutive readings, interpolated every 0.25 m (no jumps faster than max_speed)
    for r in runs:
        prev = None
        for t, p in r["track"]:
            if prev is not None:
                (t0, p0) = prev
                d = math.hypot(p[0] - p0[0], p[1] - p0[1])
                if 0 < d and (t - t0) > 0 and d / (t - t0) <= max_speed and d <= 12.0:
                    steps = max(1, int(d / 0.25))
                    last = node(*p0)
                    for i in range(1, steps + 1):
                        q = (p0[0] + (p[0] - p0[0]) * i / steps, p0[1] + (p[1] - p0[1]) * i / steps)
                        n = node(*q)
                        if n != last:
                            if max(abs(n[0] - last[0]), abs(n[1] - last[1])) == 1:
                                ev.add_pass(last, n)
                            last = n
                        walked_cells.add(n)
            prev = (t, p)
    # fails: the first cell boundary the body would cross going on along its heading
    for r in runs:
        for pos, h in r["stucks"]:
            if not h or not (h[0] or h[1]):
                continue
            n0 = node(*pos)
            k = 0.25
            tgt = n0
            while k <= 2.5 and tgt == n0:
                tgt = node(pos[0] + h[0] * k, pos[1] + h[1] * k)
                k += 0.25
            if tgt != n0:
                step = (n0[0] + (tgt[0] > n0[0]) - (tgt[0] < n0[0]), n0[1] + (tgt[1] > n0[1]) - (tgt[1] < n0[1]))
                if move_dir(n0, step) is not None:
                    ev.add_fail(n0, step, 1.0)
    for n in walked_cells:
        db.mark_clear(planet, n[0] * res + res / 2, n[1] * res + res / 2, int(res))
    return walked_cells


def build(settings, planet, res, runs, vision_file, max_speed=8.0, overrides=None):
    from jedai.navigation.dstar_lite import DStarLite, world_to_cell
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence, move_dir
    from jedai.navigation.vision_map import VisionMapper

    tmp = Path(tempfile.mkdtemp()) / f"nav_{res}.db"
    db = NavDatabase(str(tmp), resolution=int(res))
    ev = MoveEvidence(db, planet, res)
    walked_cells = rebuild(db, ev, planet, res, runs, max_speed)

    p = settings.planner
    me = dict(p.get("move_evidence", {}) or {})
    vcfg = dict(settings.raw.get("vision", {}) or {})
    vm = VisionMapper(None, None, float(res), vcfg)
    vm.layer.track_votes = True
    vm.load(vision_file)
    scale = float(p.get("resolution_m", 2)) / res      # settings' weights are for its own cell size

    def make():
        pl = DStarLite(db, planet, resolution=int(res), cost_suspect=p.get("cost_suspect", 15.0),
                       bound_margin_m=p.get("bound_margin_m", 150.0), cost_clear=p["cost_clear"],
                       cost_unexplored=p["cost_unexplored"], search_radius_m=p["search_radius_m"],
                       goal_reach_m=p["goal_reach_m"], cost_near_blocked=p.get("cost_near_blocked", 10.0),
                       hole_relax_m=p.get("hole_relax_m", 30.0))
        pl.evidence = ev
        for kk in pl.ev:
            if kk in me:
                pl.ev[kk] = float(me[kk])
        for kk in SCALE_KEYS:
            pl.ev[kk] *= scale
        pl.ev["ceiling"] = float(me.get("ceiling_m", 60)) / float(res) * float(p["cost_clear"])
        pl.ev["region_r"] = max(1, int(round(float(me.get("region_r", 2)) * scale)))     # cells
        for kk, vv in (overrides or {}).items():
            if kk in pl.ev:
                pl.ev[kk] = float(vv)
            else:
                setattr(pl, kk, float(vv))
        pl.hints = vm.layer
        return pl
    return make, ev, walked_cells


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--planet", default=None)
    ap.add_argument("--vision", required=True)
    ap.add_argument("--sizes", nargs="+", type=int, default=[2, 1])
    ap.add_argument("--max-stucks", type=int, default=6)
    ap.add_argument("--png", action="store_true", help="draw every plan per size")
    ap.add_argument("--set", action="append", default=[], help="planner override key=value (after scaling)")
    a = ap.parse_args()

    from jedai.config import settings
    from jedai.navigation.dstar_lite import world_to_cell
    planet = a.planet or settings.planet
    runs = [r for r in load_runs(settings.path("debug_dir"), a.since, planet) if r["goal"] is not None]
    hits = hit_points(runs)
    print(f"{len(runs)} runs, {sum(len(r['stucks']) for r in runs)} stucks, {len(hits)} hit points")

    spots = []
    for r in runs:
        st = [s[0] for s in r["stucks"]]
        st = st[::max(1, len(st) // a.max_stucks or 1)][:a.max_stucks]
        spots += [(r["run"], "start", r["start"], r["goal"])] + [(r["run"], f"stuck{i}", p, r["goal"]) for i, p in enumerate(st)]

    results = {}
    for res in a.sizes:
        make, ev, walked = build(settings, planet, res, runs, a.vision,
                                 overrides=dict(kv.split("=", 1) for kv in a.set))
        rows = []
        for run, label, p, g in spots:
            pl = make()
            t0 = time.time()
            pl.set_goal(g[0], g[1])
            pl.set_start(p[0], p[1])
            pl.initialise()
            path = pl.get_planned_path(max_steps=2000)
            ms = (time.time() - t0) * 1000
            straight = math.hypot(g[0] - p[0], g[1] - p[1])
            if len(path) < 2:
                rows.append(dict(run=run, spot=label, ok=False))
                continue
            # resample the path every 0.25 m
            pts = []
            for u, v in zip(path, path[1:]):
                d = math.hypot(v[0] - u[0], v[1] - u[1])
                n = max(1, int(d / 0.25))
                pts += [(u[0] + (v[0] - u[0]) * i / n, u[1] + (v[1] - u[1]) * i / n) for i in range(n)]
            length = sum(math.hypot(v[0] - u[0], v[1] - u[1]) for u, v in zip(path, path[1:]))
            on_walk = sum(1 for q in pts if (world_to_cell(q[0], res), world_to_cell(q[1], res)) in walked)
            # route points that pass close to where the body hit something (skip the first 1.5 m:
            # a plan from a stuck spot starts next to its own hit)
            near = sum(1 for q in pts if math.hypot(q[0] - p[0], q[1] - p[1]) > 1.5
                       and any(math.hypot(q[0] - h[0], q[1] - h[1]) < 1.0 for h in hits))
            rows.append(dict(run=run, spot=label, ok=True, x_line=length / max(straight, 1.0),
                             len_m=length, walked_pct=100.0 * on_walk / max(len(pts), 1),
                             near_hit_m=near * 0.25, plan_ms=ms, path=path))
        ok = [r for r in rows if r["ok"]]
        results[res] = rows
        print(f"\n== {res} m cells: {len(ev)} move records, {len(walked)} walked cells")
        print(f"{'run':28} {'spot':7} {'x':>5} {'len':>5} {'walk%':>5} {'nearHit_m':>9} {'ms':>6}")
        for r in rows:
            if not r["ok"]:
                print(f"{r['run']:28} {r['spot']:7}  no path")
                continue
            print(f"{r['run']:28} {r['spot']:7} {r['x_line']:5.2f} {r['len_m']:5.0f} {r['walked_pct']:5.0f} "
                  f"{r['near_hit_m']:9.2f} {r['plan_ms']:6.0f}")
        print(f"SUMMARY {res} m: plans {len(ok)}/{len(rows)}, mean x_line {sum(r['x_line'] for r in ok)/max(len(ok),1):.2f}, "
              f"sane(<=2x) {sum(1 for r in ok if r['x_line'] <= 2.0)}, "
              f"plans touching a hit {sum(1 for r in ok if r['near_hit_m'] > 0)}, "
              f"metres near hits {sum(r['near_hit_m'] for r in ok):.1f}, "
              f"mean walked {sum(r['walked_pct'] for r in ok)/max(len(ok),1):.0f}%, "
              f"plan ms mean {sum(r['plan_ms'] for r in ok)/max(len(ok),1):.0f} max {max((r['plan_ms'] for r in ok), default=0):.0f}")
        if a.png:
            draw(settings, res, rows, hits, walked)
    out = settings.path("debug_dir") / f"{time.strftime('%Y-%m-%d_%H%M%S')}_res_compare.json"
    out.write_text(json.dumps({str(k): [{kk: vv for kk, vv in r.items() if kk != "path"} for r in v]
                               for k, v in results.items()}, indent=0, default=str))
    print(f"\nwrote {out}")


def draw(settings, res, rows, hits, walked):
    import cv2
    import numpy as np
    x0, x1, z0, z1 = -190.0, -80.0, -4800.0, -4670.0
    k = 6                                   # px per metre
    img = np.full((int((z1 - z0) * k), int((x1 - x0) * k), 3), 60, np.uint8)
    for (cx, cz) in walked:
        X, Z = cx * res, cz * res
        p1 = (int((X - x0) * k), int((z1 - Z - res) * k))
        p2 = (int((X + res - x0) * k), int((z1 - Z) * k))
        cv2.rectangle(img, p1, p2, (70, 140, 70), -1)
    for h in hits:
        cv2.circle(img, (int((h[0] - x0) * k), int((z1 - h[1]) * k)), 3, (0, 0, 255), -1)
    for r in rows:
        if not r.get("ok"):
            continue
        pts = [(int((x - x0) * k), int((z1 - z) * k)) for x, z in r["path"]]
        for u, v in zip(pts, pts[1:]):
            cv2.line(img, u, v, (255, 200, 0), 1)
    cv2.putText(img, f"{res} m cells: green walked, red hits, yellow plans", (5, 15),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    out = settings.path("debug_dir") / f"{time.strftime('%Y-%m-%d_%H%M%S')}_res_{res}m.png"
    cv2.imwrite(str(out), img)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
