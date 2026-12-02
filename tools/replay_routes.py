#!/usr/bin/env python3
"""
Score the planner against recorded runs, offline (2 Dec, Marc: test changes against the runs
before touching the game). No game, no GPU. Read-only: works on a copy of the nav DB.

For every recorded run (route_goto folders with ticks.jsonl), from its start AND from every
spot where it got stuck, plan to that run's goal with the planet's saved vision map and move
evidence, and score the plan:

  len_m       planned route length;  x_line = length / straight-line distance
  walked%     share of the route's cells the bot has stood in (proven floor)
  seen_wall   route cells never walked that scans call wall (2+ votes)
  felt        route moves with bumps recorded against them
  max_move    the dearest single move on the route (and where)
  heads_ok    does the first 10 m head within 60 deg of where the successful runs went?

and, for the whole set: how many plans are sane (x_line <= 2.0) and how many leave a walked
track to the goal unused. Run it with --set key=value to try planner settings without
changing settings.yaml, and compare the totals:

    python tools/replay_routes.py --since 2026-12-02 --planet corellia
    python tools/replay_routes.py --since 2026-12-02 --planet corellia --set w_vision_wall=4
    python tools/replay_routes.py --nav-db data/replay_inputs/jedai_nav_v2.db \\
        --vision data/replay_inputs/corellia.npz --since 2026-12-02 --planet corellia

Writes data/debug_logs/<time>_replay_routes.json (every plan) and prints a table.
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


def load_planner(settings, planet, nav_db=None, vision=None, overrides=None):
    from jedai.navigation.dstar_lite import DStarLite
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence
    from jedai.navigation.vision_map import VisionMapper

    src = Path(nav_db) if nav_db else settings.path("nav_db")
    tmp = Path(tempfile.mkdtemp()) / "nav.db"
    shutil.copy2(src, tmp)
    db = NavDatabase(str(tmp), resolution=int(settings.nav.get("cell_size", 2)))
    p = settings.planner
    me = dict(p.get("move_evidence", {}) or {})
    vcfg = dict(settings.raw.get("vision", {}) or {})
    vm = VisionMapper(None, None, float(db.res), vcfg)
    vm.layer.track_votes = True
    vfile = Path(vision) if vision else settings.data_path("vision_maps", f"{planet}.npz")
    vm.load(vfile)
    ev = MoveEvidence(db, planet, db.res)

    def make():
        pl = DStarLite(db, planet, resolution=db.res, cost_suspect=p.get("cost_suspect", 15.0),
                       bound_margin_m=p.get("bound_margin_m", 150.0), cost_clear=p["cost_clear"],
                       cost_unexplored=p["cost_unexplored"], search_radius_m=p["search_radius_m"],
                       goal_reach_m=p["goal_reach_m"], cost_near_blocked=p.get("cost_near_blocked", 10.0),
                       hole_relax_m=p.get("hole_relax_m", 30.0))
        pl.evidence = ev
        for k in pl.ev:
            if k in me:
                pl.ev[k] = float(me[k])
        if "ceiling_m" in me:
            pl.ev["ceiling"] = float(me["ceiling_m"]) / float(db.res) * float(p["cost_clear"])
        for k, v in (overrides or {}).items():
            if k == "ceiling_m":
                pl.ev["ceiling"] = float(v) / float(db.res) * float(p["cost_clear"])
            elif k in pl.ev:
                pl.ev[k] = float(v)
            elif hasattr(pl, k):
                setattr(pl, k, float(v))
            else:
                raise SystemExit(f"unknown setting {k}")
        pl.hints = vm.layer
        return pl
    return make, db, vm, src, vfile


def runs_since(debug_dir: Path, since: str):
    for d in sorted(debug_dir.glob("*_route_*")):
        if d.name[:10] < since or not (d / "ticks.jsonl").exists():
            continue
        ticks = [json.loads(line) for line in open(d / "ticks.jsonl") if line.strip()]
        goal = next((t.get("goal") for t in ticks if t.get("goal")), None)
        if not ticks or goal is None:
            continue
        events = [json.loads(line) for line in open(d / "events.jsonl")] if (d / "events.jsonl").exists() else []
        start = next((e["pos"] for e in events if e.get("kind") == "start" and e.get("pos")), ticks[0].get("pos"))
        end = next((e for e in reversed(events) if e.get("kind") == "end"), {})
        stucks = [e["pos"] for e in events if e.get("kind") == "stuck" and e.get("pos")]
        track = [t["pos"] for t in ticks if t.get("pos")]
        yield dict(run=d.name, goal=goal, start=start, stucks=stucks, track=track,
                   result=end.get("result"))


def score(make, ev, vm, start, goal, good_tracks):
    from jedai.navigation.dstar_lite import world_to_cell
    pl = make()
    res = pl.resolution
    pl.set_goal(goal[0], goal[1])
    pl.set_start(start[0], start[1])
    pl.initialise()
    path = pl.get_planned_path(max_steps=600)
    straight = math.hypot(goal[0] - start[0], goal[1] - start[1])
    if len(path) < 2:
        return dict(ok=False, why="no path", straight=round(straight, 1))
    nodes = [(world_to_cell(x, res), world_to_cell(z, res)) for x, z in path]
    length = sum(math.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(path, path[1:]))
    walked = sum(1 for n in nodes if ev.lived_in(n) > 0 or pl._state(n) == 1)
    seen_wall = sum(1 for n in nodes if not (ev.lived_in(n) > 0 or pl._state(n) == 1)
                    and vm.layer._votes.get(n, (0, 0))[0] >= 2.0)
    felt = sum(1 for a, b in zip(nodes, nodes[1:]) if ev.tally(a, b)[0] > 0)
    worst = max(((pl._evidence_cost(a, b), b) for a, b in zip(nodes, nodes[1:])), key=lambda t: t[0])
    # first 10 m of the plan vs the direction successful runs left from near here
    far = next((q for q in path if math.hypot(q[0] - start[0], q[1] - start[1]) >= 10.0), path[-1])
    plan_dir = math.atan2(far[1] - start[1], far[0] - start[0])
    heads = None
    best = None
    for tr in good_tracks:
        i = min(range(len(tr)), key=lambda k: math.hypot(tr[k][0] - start[0], tr[k][1] - start[1]))
        d0 = math.hypot(tr[i][0] - start[0], tr[i][1] - start[1])
        if d0 > 6.0:
            continue
        q = next((p for p in tr[i:] if math.hypot(p[0] - tr[i][0], p[1] - tr[i][1]) >= 10.0), None)
        if q is None:
            continue
        good = math.atan2(q[1] - tr[i][1], q[0] - tr[i][0])
        diff = math.degrees(abs((plan_dir - good + math.pi) % (2 * math.pi) - math.pi))
        if best is None or diff < best:
            best = diff
    if best is not None:
        heads = best <= 60.0
    return dict(ok=True, straight=round(straight, 1), len_m=round(length, 1),
                x_line=round(length / max(straight, 1.0), 2), walked_pct=round(100.0 * walked / len(nodes)),
                seen_wall=seen_wall, felt=felt, max_move=round(worst[0], 1),
                max_at=[worst[1][0] * res + res / 2, worst[1][1] * res + res / 2],
                heads_ok=heads, off_deg=None if best is None else round(best))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default=time.strftime("%Y-%m-%d"), help="first run date (YYYY-MM-DD)")
    ap.add_argument("--planet", default=None)
    ap.add_argument("--nav-db", default=None)
    ap.add_argument("--vision", default=None)
    ap.add_argument("--set", action="append", default=[], help="planner setting override key=value")
    ap.add_argument("--max-stucks", type=int, default=6, help="stuck spots scored per run")
    a = ap.parse_args()

    from jedai.config import settings
    planet = a.planet or settings.planet
    overrides = dict(kv.split("=", 1) for kv in a.set)
    make, db, vm, src, vfile = load_planner(settings, planet, a.nav_db, a.vision, overrides)
    from jedai.navigation.move_evidence import MoveEvidence
    ev = MoveEvidence(db, planet, db.res)
    runs = list(runs_since(settings.path("debug_dir"), a.since))
    print(f"nav db {src} ({len(ev)} move records), vision {vfile} ({len(vm.layer._votes)} cells with votes), "
          f"{len(runs)} runs since {a.since}, overrides {overrides or 'none'}")

    def near(g1, g2):
        return math.hypot(g1[0] - g2[0], g1[1] - g2[1]) < 8.0
    rows = []
    for r in runs:
        good = [x["track"] for x in runs if x["result"] in ("arrived", "arrived_goal") and near(x["goal"], r["goal"])]
        spots = [("start", r["start"])] + [(f"stuck{i}", p) for i, p in enumerate(r["stucks"][::max(1, len(r["stucks"]) // a.max_stucks or 1)][:a.max_stucks])]
        for label, p in spots:
            s = score(make, ev, vm, p, r["goal"], good)
            s.update(run=r["run"], spot=label, pos=p, goal=r["goal"], result=r["result"])
            rows.append(s)

    print(f"\n{'run':28} {'spot':7} {'pos':>15} {'line':>5} {'plan':>6} {'x':>5} {'walk%':>5} "
          f"{'seenW':>5} {'felt':>4} {'maxmove':>7} {'heads':>5}")
    for s in rows:
        if not s.get("ok"):
            print(f"{s['run']:28} {s['spot']:7} {str(s['pos']):>15}  {s.get('why')}")
            continue
        print(f"{s['run']:28} {s['spot']:7} {str([round(v) for v in s['pos']]):>15} {s['straight']:5.0f} "
              f"{s['len_m']:6.0f} {s['x_line']:5.1f} {s['walked_pct']:5d} {s['seen_wall']:5d} {s['felt']:4d} "
              f"{s['max_move']:7.1f} {str(s['heads_ok']):>5}")
    ok = [s for s in rows if s.get("ok")]
    sane = sum(1 for s in ok if s["x_line"] <= 2.0)
    wrong = sum(1 for s in ok if s["heads_ok"] is False)
    print(f"\nSUMMARY: {len(ok)} plans, sane (<= 2x the straight line) {sane}, "
          f"head the wrong way vs successful runs {wrong}, "
          f"mean x_line {sum(s['x_line'] for s in ok) / max(len(ok), 1):.2f}, "
          f"no path {len(rows) - len(ok)}")
    out = settings.path("debug_dir") / f"{time.strftime('%Y-%m-%d_%H%M%S')}_replay_routes.json"
    out.write_text(json.dumps(dict(overrides=overrides, rows=rows), indent=0, default=str))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
