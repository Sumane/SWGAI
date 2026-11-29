"""
Label walk_frames/ from what happened next (29 Nov, Marc: collect collision-model data while
testing). Self-supervised: no hand labelling.

  blocked  a stuck came within BLOCKED_S seconds after the frame, and the frame was taken within
           NEAR_M metres of where it stuck (it was walking into the thing that stopped it)
  clear    no stuck in the next CLEAR_QUIET_S seconds, and it walked at least CLEAR_M metres in the
           next CLEAR_S seconds (the view ahead really was walkable)
  (29 Nov, run 8: positions sometimes jump - 7.6 m/s on foot, max 5.8 - so a frame next to a
   jump faster than MAX_SPEED is never labelled, and a "clear" walk can't include one)
  unknown  everything else (turning, standing, scanning, half-way cases): not used for training

Usage:
    python tools/label_walk_frames.py data/debug_logs/2026-11-29_*_route_goto [--out labels.csv]
Writes labels.csv in each run folder (or one combined file with --out) and prints counts.
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import sys
from pathlib import Path

BLOCKED_S = 3.0
NEAR_M = 2.5
CLEAR_S = 2.5
CLEAR_M = 3.0
CLEAR_QUIET_S = 4.0
MAX_SPEED = 6.5          # m/s; faster between two frames = a position misread


def _jsonl(path: Path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def label_run(run: Path):
    """[(file, label, t, planet)] for one run folder."""
    frames = _jsonl(run / "walk_frames" / "frames.jsonl")
    stucks = [(e["t"], e.get("pos")) for e in _jsonl(run / "events.jsonl") if e.get("kind") == "stuck"]
    def speed(a, b):
        if not (a.get("pos") and b.get("pos")) or b["t"] <= a["t"]:
            return 0.0
        return math.dist(a["pos"], b["pos"]) / (b["t"] - a["t"])

    jump = [False] * len(frames)                 # frame k is next to a misread position
    for k in range(1, len(frames)):
        if speed(frames[k - 1], frames[k]) > MAX_SPEED:
            jump[k - 1] = jump[k] = True
    rows = []
    for k, f in enumerate(frames):
        t, pos = f["t"], f.get("pos")
        label = "unknown"
        if jump[k]:
            rows.append((f["file"], label, t, f.get("planet", "")))
            continue
        for ts, sp in stucks:
            if 0.0 < ts - t <= BLOCKED_S and pos and sp and math.dist(pos, sp) <= NEAR_M:
                label = "blocked"
                break
        if label == "unknown" and f.get("state") == "MOVING" and pos:
            quiet = not any(0.0 < ts - t <= CLEAR_QUIET_S for ts, _ in stucks)
            idx = [j for j in range(k + 1, len(frames)) if frames[j]["t"] - t <= CLEAR_S and frames[j].get("pos")]
            later = [frames[j] for j in idx]
            smooth = not any(jump[j] for j in idx)
            if quiet and smooth and later and math.dist(pos, later[-1]["pos"]) >= CLEAR_M:
                label = "clear"
        rows.append((f["file"], label, t, f.get("planet", "")))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+", help="run folders (globs ok)")
    ap.add_argument("--out", help="one combined CSV (paths relative to its folder)")
    a = ap.parse_args(argv)
    runs = [Path(p) for g in a.runs for p in sorted(glob.glob(g))]
    total = {"blocked": 0, "clear": 0, "unknown": 0}
    combined = []
    for run in runs:
        rows = label_run(run)
        if not rows:
            continue
        counts = {k: sum(1 for r in rows if r[1] == k) for k in total}
        for k in total:
            total[k] += counts[k]
        print(f"{run.name}: {len(rows)} frames  blocked {counts['blocked']}  clear {counts['clear']}  "
              f"unknown {counts['unknown']}")
        if a.out:
            combined += [(str(run / "walk_frames" / r[0]), *r[1:]) for r in rows]
        else:
            with open(run / "walk_frames" / "labels.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["file", "label", "t", "planet"])
                w.writerows(rows)
    if a.out:
        with open(a.out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "label", "t", "planet"])
            w.writerows(combined)
    print(f"TOTAL blocked {total['blocked']}  clear {total['clear']}  unknown {total['unknown']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
