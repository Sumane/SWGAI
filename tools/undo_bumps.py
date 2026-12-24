#!/usr/bin/env python3
"""
Take the bumps of named runs back out of the move record (24 Dec: two runs with dead turn keys
filed bumps from a heading that was wrong). Uses the exact cells and weights each run logged
(events.jsonl, move_fail), backs the DB up first, and leaves walked passes alone: the bot really
did walk those. Dry run unless --apply. Each run is only ever undone once (undone_bumps.txt).

    python tools/undo_bumps.py --planet corellia --res 1 --runs 2026-12-24_121214_route_goto ...
    python tools/undo_bumps.py ... --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def bumps(run_dir: Path, after: float = 0.0):
    """after: only from this many seconds into the run (the ones before it were real walls)."""
    out = []
    for line in (run_dir / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        if e.get("kind") == "move_fail" and float(e.get("t", 0.0)) >= after:
            out.append((tuple(e["frm"]), tuple(e["to"]), float(e["weight"])))
    return out


def undo(db: str, planet: str, res: float, moves, apply: bool):
    """[(from, to, taken off, fails left)]. Never below 0."""
    from jedai.navigation.move_evidence import move_dir
    out = []
    conn = sqlite3.connect(db)
    try:
        for a, b, w in moves:
            key = (planet, float(res), b[0], b[1], move_dir(a, b))
            row = conn.execute("SELECT fails FROM nav_moves WHERE planet=? AND res=? AND tx=? AND tz=? AND dir=?",
                               key).fetchone()
            if row is None:
                continue
            left = max(0.0, row[0] - w)
            conn.execute("UPDATE nav_moves SET fails=? WHERE planet=? AND res=? AND tx=? AND tz=? AND dir=?",
                         (left, *key))
            out.append((a, b, row[0] - left, left))
        conn.commit() if apply else conn.rollback()
    finally:
        conn.close()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--planet", required=True)
    ap.add_argument("--res", type=float, required=True)
    ap.add_argument("--runs", nargs="+", required=True)
    ap.add_argument("--after", type=float, default=0.0, help="only bumps from this second of the run on")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    from jedai.config import settings
    db, runs_dir = str(settings.path("nav_db")), settings.path("debug_dir")
    done_file = Path(db).with_name("undone_bumps.txt")
    done = set(done_file.read_text().split()) if done_file.exists() else set()
    if set(a.runs) & done:
        sys.exit(f"already undone: {sorted(set(a.runs) & done)}")
    if a.apply:
        bak = f"{db}.bak-{time.strftime('%Y%m%d_%H%M%S')}"
        src, dst = sqlite3.connect(db), sqlite3.connect(bak)
        src.backup(dst)
        src.close(), dst.close()
        print("backup", bak)
    moves = [m for r in a.runs for m in bumps(runs_dir / r, a.after)]
    for frm, to, off, left in undo(db, a.planet, a.res, moves, a.apply):
        print(f"{frm} -> {to}: -{off:.2f}, {left:.2f} left")
    if a.apply:
        with open(done_file, "a") as f:
            f.write("\n".join(a.runs) + "\n")
    else:
        print("dry run: nothing changed (add --apply)")


if __name__ == "__main__":
    main()
