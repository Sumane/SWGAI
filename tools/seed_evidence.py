#!/usr/bin/env python3
"""
Seed the nav DB's walked / bumped record at a cell size from the run logs (2 Dec 19:32: D* cells
2 m -> 1 m; move evidence is kept per cell size, so the 1 m record starts empty). Uses the same
rules as tools/res_compare.py. Backs the DB up first (<db>.bak-<time>). Only adds; run it once.

    python tools/seed_evidence.py --planet corellia --res 1 --since 2026-11-27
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
    ap.add_argument("--since", required=True)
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
    if before:
        raise SystemExit(f"{a.planet} already has {before} move records at {a.res} m: not seeding twice")
    runs = rc.load_runs(settings.path("debug_dir"), a.since, a.planet)
    walked = rc.rebuild(db, ev, a.planet, a.res, runs)
    print(f"backup {bak}\nseeded {a.planet} at {a.res} m from {len(runs)} runs: "
          f"{len(ev)} move records, {len(walked)} walked cells")


if __name__ == "__main__":
    main()
