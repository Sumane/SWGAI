"""
Undo wall marks (BLOCKED / SUSPECT cells) the bot made during a bad stretch, e.g. a run
that read a slow hill climb as a wall (20 Nov). The cells go back to unexplored, so the
navmesh prior and the next runs decide again. CLEAR cells are never touched.

    python scripts/clear_marks.py --since "2026-11-20 10:00"                      # list only (dry run)
    python scripts/clear_marks.py --since "2026-11-20 10:00" --slow --apply      # also forget slow-ground records
    python scripts/clear_marks.py --since "2026-11-20 10:00" --until "2026-11-20 15:00" \
                                  --near -4700 4300 400 --apply                  # forget them

Times are local (the PC's clock). --near X Z RADIUS limits it to one area.
Marks made before --since stay: older walls were confirmed by earlier runs.
"""
import argparse
import math
import time
from collections import Counter
from datetime import datetime

import _bootstrap  # noqa: F401

from jedai.config import settings
from jedai.navigation.grid_db import BLOCKED, NavDatabase, cell_to_world_centre


def _ts(s: str) -> float:
    return time.mktime(datetime.strptime(s, "%Y-%m-%d %H:%M").timetuple())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", required=True, help='"YYYY-MM-DD HH:MM", local time')
    ap.add_argument("--until", default=None, help='"YYYY-MM-DD HH:MM" (default: now)')
    ap.add_argument("--planet", default=None, help="only this map layer (e.g. naboo)")
    ap.add_argument("--near", nargs=3, type=float, metavar=("X", "Z", "RADIUS"), help="only within RADIUS m of X,Z")
    ap.add_argument("--apply", action="store_true", help="really forget them (default: just list)")
    ap.add_argument("--slow", action="store_true",
                    help="also forget slow-ground (hill) records from the window (whole planet; --near doesn't apply)")
    a = ap.parse_args()

    db = NavDatabase(str(settings.path("nav_db")), resolution=int(settings.planner.get("resolution_m", 5)))
    t0, t1 = _ts(a.since), (_ts(a.until) if a.until else time.time())
    cells = db.walls_marked_between(t0, t1, a.planet)
    if a.near:
        x, z, r = a.near
        cells = [c for c in cells
                 if math.hypot(cell_to_world_centre(c["cx"], c["resolution"]) - x,
                               cell_to_world_centre(c["cz"], c["resolution"]) - z) <= r]
    by = Counter((c["planet"], "blocked" if c["state"] == BLOCKED else "suspect") for c in cells)
    print(f"{len(cells)} wall marks between {a.since} and {a.until or 'now'}"
          + (f" within {a.near[2]:.0f} m of ({a.near[0]:.0f},{a.near[1]:.0f})" if a.near else ""))
    for (planet, kind), n in sorted(by.items()):
        print(f"  {planet:20s} {kind:8s} {n}")
    for c in cells[:15]:
        wx, wz = cell_to_world_centre(c["cx"], c["resolution"]), cell_to_world_centre(c["cz"], c["resolution"])
        print(f"    ({wx:.0f},{wz:.0f}) {c['resolution']} m cell, "
              f"{'blocked' if c['state'] == BLOCKED else 'suspect'}, {time.strftime('%H:%M', time.localtime(c['updated_at']))}")
    if len(cells) > 15:
        print(f"    ... and {len(cells) - 15} more")
    if a.slow:
        n = db.forget_slow_between(t0, t1, a.planet, dry_run=not a.apply)
        print(f"{n} slow-ground records in the window" + ("" if a.apply else " (would be forgotten)"))
    if not a.apply:
        print("Dry run: nothing changed. Add --apply to forget them.")
        return
    print(f"Forgot {db.forget_cells(cells)} cells.")


if __name__ == "__main__":
    main()
