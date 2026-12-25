#!/usr/bin/env python3
"""
Put the ways he has already walked on the map (25 Dec). Until tonight only ground he crossed without a stop
was written down, and in hops he starts from standing, so 14 to 40% of every first walk through a place is
missing and on the way back it's "no way he knows". Since n33 a walk that arrives writes down its whole way
(Navigator.remember_way); this does the same for the walks before that, from their logs.

Reads data/debug_logs/<run>/{ticks,events}.jsonl, only runs that arrived, on foot. Only adds passes, never takes
anything away. Not while a run is going on. Dry run unless --apply (backs the DB up first).

    python tools/remember_ways.py --since 2026-12-24
    python tools/remember_ways.py --since 2026-12-24 --apply
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def read_run(d: Path):
    """(planet, [positions]) of a walk that arrived on foot, else None."""
    try:
        ends = [json.loads(ln) for ln in (d / "events.jsonl").read_text().splitlines() if '"kind": "end"' in ln]
        if not ends or ends[-1].get("result") not in ("arrived", "arrived_goal"):
            return None
        ticks = [json.loads(ln) for ln in (d / "ticks.jsonl").read_text().splitlines()]
    except (OSError, ValueError):
        return None
    ticks = [t for t in ticks if t.get("pos")]
    if len(ticks) < 2 or any(t.get("mounted") for t in ticks):
        return None
    return ticks[0].get("layer"), [tuple(t["pos"]) for t in ticks]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default="2026-12-24", help="run folders from this date on")
    ap.add_argument("--db", default=None)
    ap.add_argument("--logs", default=None)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    from jedai.config import load_settings
    from jedai.navigation.grid_db import NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence
    from jedai.navigation.navigator import Navigator
    s = load_settings()
    db = Path(a.db) if a.db else Path(s.path("nav_db"))
    logs = Path(a.logs) if a.logs else Path(s.path("debug_dir"))
    res = float(s.raw["planner"]["resolution_m"])
    work = db.with_name(db.name + time.strftime(".before_ways_%Y%m%d_%H%M%S") if a.apply else f"ways_dry_{os.getpid()}.db")
    src, dst = sqlite3.connect(f"file:{db}?mode=ro", uri=True), sqlite3.connect(work)
    src.backup(dst)                                       # apply: the backup; dry run: the copy we try it on
    src.close(), dst.close()
    if a.apply:
        print(f"backup: {work}")
    ev, total = {}, 0
    try:
        nav = NavDatabase(str(db if a.apply else work), resolution=res)
        for d in sorted(logs.iterdir()):
            if not d.is_dir() or d.name[:10] < a.since:
                continue
            got = read_run(d)
            if got is None or not got[0]:
                continue
            planet, pts = got
            e = ev.setdefault(planet, None) or MoveEvidence(nav, planet, res)
            ev[planet] = e
            shim = SimpleNamespace(_evidence=lambda e=e: e, mounted=False, cell=res,
                                   _node=lambda x, z: (int(math.floor(x / res)), int(math.floor(z / res))))
            n = Navigator.remember_way(shim, pts)
            total += n
            if n:
                print(f"{d.name:58} {planet:9} {n:4} steps")
    finally:
        if not a.apply:
            for f in work.parent.glob(work.name + "*"):
                f.unlink()                                # (our own copy)
    print(f"{total} steps {'added' if a.apply else 'would be added (dry run)'}")


if __name__ == "__main__":
    main()
