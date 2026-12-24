#!/usr/bin/env python3
"""
Take slow-ground records of a period back out of the map (24 Dec: hopping was read as slow ground,
and flat port floor in Keren and Coronet was filed as hillside). Backs the DB up first. Dry run
unless --apply. Times are this PC's local time.

    python tools/forget_slow.py --since "2026-12-24 00:00"
    python tools/forget_slow.py --since "2026-12-24 00:00" --until "2026-12-24 20:00" --planet naboo --apply
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def stamp(s: str) -> float:
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", required=True)
    ap.add_argument("--until")
    ap.add_argument("--planet")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    from jedai.config import settings
    from jedai.navigation.grid_db import NavDatabase
    path = str(settings.path("nav_db"))
    if a.apply:
        bak = f"{path}.bak-{time.strftime('%Y%m%d_%H%M%S')}"
        src, dst = sqlite3.connect(path), sqlite3.connect(bak)
        src.backup(dst)
        src.close(), dst.close()
        print("backup", bak)
    t0, t1 = stamp(a.since), stamp(a.until) if a.until else time.time()
    n = NavDatabase(path).forget_slow_between(t0, t1, planet=a.planet, dry_run=not a.apply)
    print(f"{n} slow-ground records {'removed' if a.apply else 'would go (dry run: add --apply)'}")


if __name__ == "__main__":
    main()
