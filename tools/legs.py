#!/usr/bin/env python3
"""How the walks went: metres, time, stops, and whether he knew the way. For the benchmark (CAPABILITIES P4).

    python tools/legs.py                          # every walk of today
    python tools/legs.py --since 2026-12-25_02    # from a time on (names of the run folders)
    python tools/legs.py --trip theed_legs        # the walks of one trip (scripts/trip.py)

The benchmark's bar: at least 18 of 20 legs arrive, median 2 stops or fewer.
"""
import argparse
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _lines(path: Path) -> list[dict]:
    out = []
    try:
        for line in open(path):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def walk(folder: Path) -> dict | None:
    """One run folder -> {"name", "result", "straight", "walked", "secs", "stops", "known", "new"}; None: no walk in it."""
    ev, ticks = _lines(folder / "events.jsonl"), _lines(folder / "ticks.jsonl")
    pos = [t["pos"] for t in ticks if t.get("pos")]
    if len(pos) < 2:
        return None
    known = next((e for e in ev if e["kind"] == "known_way" and e.get("straight", 0) > 15), {})
    end = next((e for e in reversed(ev) if e["kind"] == "end"), {})
    return {"name": folder.name, "result": end.get("result") or "cut off",
            "straight": math.dist(pos[0], pos[-1]), "walked": sum(math.dist(a, b) for a, b in zip(pos, pos[1:])),
            "secs": max(ticks[-1]["t"], end.get("t") or 0.0), "stops": sum(e["kind"] == "stuck" for e in ev),
            "known": bool(known.get("used")), "new": known.get("new"), "plan": compare(ticks, ev)}


def of_trip(name: str) -> list[str]:
    """The run folders a trip's tries recorded, from their logs."""
    folder = ROOT / "data" / "live" / "trips"
    trip = json.loads((folder / f"{name}.json").read_text())
    out = []
    for leg in trip["legs"]:
        for t in leg["tries"]:
            try:
                out += re.findall(r"debug_logs/(\S+)", (folder / t["log"]).read_text(errors="replace"))
            except OSError:
                pass
    return sorted({re.split(r"[/\s]", x)[0] for x in out})


def compare(ticks, ev):
    """What D* had planned (navigation/planned.py), None before 25 Dec."""
    sys.path.insert(0, str(ROOT))
    from jedai.navigation.planned import compare as c
    return c(ticks, ev)


def table(walks: list[dict]) -> str:
    lines = [f"{'walk':<46}{'straight':>9}{'walked':>8}{'secs':>6}{'m/s':>6}{'stops':>6}  way    {'planned':>14}  result"]
    for w in walks:
        way = "new" if not w["known"] else f"known-{w['new']}" if w["new"] else "known"
        c = w.get("plan")
        plan = f"{c['planned_m']} m {c['planned_s']} s" if c else "-"
        lines.append(f"{w['name'][:45]:<46}{w['straight']:>9.0f}{w['walked']:>8.0f}{w['secs']:>6.0f}{w['walked'] / max(1, w['secs']):>6.1f}"
                     f"{w['stops']:>6}  {way:<6} {plan:>14}  {w['result']}")
    for what, g in (("known ways", [w for w in walks if w["known"]]), ("new ground", [w for w in walks if not w["known"]])):
        if g:
            ok = [w for w in g if w["result"].startswith("arrived")]
            lines.append(f"{what}: {len(ok)} of {len(g)} arrived, median {statistics.median(w['stops'] for w in g):g} stops, "
                         f"{sum(w['walked'] for w in g) / max(1, sum(w['secs'] for w in g)):.1f} m/s")
    c = [w["plan"] for w in walks if w.get("plan") and w["result"].startswith("arrived")]
    if c:
        lines.append(f"planned against walked, {len(c)} walks that arrived: {sum(x['walked_m'] for x in c) / max(1, sum(x['planned_m'] for x in c)):.2f} x "
                     f"the metres, {sum(x['took_s'] for x in c) / max(1, sum(x['planned_s'] for x in c)):.2f} x the seconds, "
                     f"{sum(x['fails'] for x in c)} failed steps where {sum(x['planned_fails'] or 0 for x in c):.0f} were expected")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--trip", default=None)
    ap.add_argument("--min-m", type=float, default=25.0, help="leave out walks shorter than this (straight line)")
    a = ap.parse_args()
    runs = ROOT / "data" / "debug_logs"
    names = of_trip(a.trip) if a.trip else sorted(p.name for p in runs.iterdir() if p.name >= a.since)
    walks = [w for w in (walk(runs / n) for n in names) if w and (w["straight"] >= a.min_m or not w["result"].startswith("arrived"))]
    print(table(walks) if walks else "no walks")


if __name__ == "__main__":
    main()
