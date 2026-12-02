#!/usr/bin/env python3
"""
Seed the nav DB's walked / bumped record at a cell size from the run logs (2 Dec 19:32: D* cells
2 m -> 1 m; move evidence is kept per cell size, so the 1 m record starts empty). Uses the same
rules as tools/res_compare.py. Backs the DB up first (<db>.bak-<time>). Only adds; run it once.

    python tools/seed_evidence.py --planet corellia --res 1 --since 2026-11-27
    python tools/seed_evidence.py --planet corellia --res 1 --add --near -95 -4710 400 \
        --runs $(cd data/debug_logs && ls -d 2026-11-22_*_route_*)

--add --runs: add named run folders to an existing record (2 Dec 20:59: the 22 Nov walks that
reached the Coronet ticket terminal predate --since, so the 1 m record had no way into that room).
Don't add a run twice: its passes would count double.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402,F401


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--planet", required=True)
    ap.add_argument("--res", type=int, required=True)
    ap.add_argument("--since", default=None)
    ap.add_argument("--runs", nargs="*", default=None, help="named run folders (with --add)")
    ap.add_argument("--add", action="store_true", help="add to an existing record")
    ap.add_argument("--near", nargs=3, type=float, default=None, metavar=("X", "Z", "R"),
                    help="only runs whose track comes within R m of (X, Z) (keeps other planets out)")
    ap.add_argument("--nav-db", default=None, help="default: settings paths.nav_db")
    a = ap.parse_args()

    from jedai.config import settings
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence
    import res_compare as rc

    path = a.nav_db or str(settings.path("nav_db"))
    bak = f"{path}.bak-{time.strftime('%Y%m%d_%H%M%S')}"
    shutil.copy2(path, bak)
    db = NavDatabase(path, resolution=a.res)
    ev = MoveEvidence(db, a.planet, a.res)
    before = len(ev)
    if before and not a.add:
        raise SystemExit(f"{a.planet} already has {before} move records at {a.res} m: not seeding twice "
                         f"(use --add --runs <folders> for runs not seeded yet)")
    if a.runs:
        runs = [r for r in rc.load_runs(settings.path("debug_dir"), "0000", None) if r["run"] in set(a.runs)]
        missing = set(a.runs) - {r["run"] for r in runs}
        if missing:
            raise SystemExit(f"no usable ticks in: {sorted(missing)}")
    elif a.since:
        runs = rc.load_runs(settings.path("debug_dir"), a.since, a.planet)
    else:
        raise SystemExit("give --since or --runs")
    if a.near:
        import math
        x, z, r = a.near
        runs = [run for run in runs if any(math.hypot(p[0] - x, p[1] - z) <= r for _t, p in run["track"])]
    print("runs:", ", ".join(run["run"] for run in runs))
    walked = rc.rebuild(db, ev, a.planet, a.res, runs)
    print(f"backup {bak}\nseeded {a.planet} at {a.res} m from {len(runs)} runs: "
          f"{before} -> {len(ev)} move records, {len(walked)} walked cells from these runs")


if __name__ == "__main__":
    main()
