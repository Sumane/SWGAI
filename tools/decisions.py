#!/usr/bin/env python3
"""What he decided, and how it went (jedai/harness/log.py: decisions.jsonl).

    python tools/decisions.py                    # a table per decision: which option, how often, how it ended
    python tools/decisions.py --last 20          # the last ones, one a line
    python tools/decisions.py --since 2026-12-25

For which_mission it also says what an option was worth: credits a minute, by how far off the pickup was.
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(folder: Path, since: str = "") -> list[dict]:
    """Decisions in order, each with its outcome ("outcome": None = never heard of again: the run ended)."""
    out = []
    for f in sorted(folder.glob("*/decisions.jsonl")):
        if f.parent.name < since:
            continue
        by_id = {}
        for line in open(f):
            try:
                r = json.loads(line)
            except ValueError:                      # cut off half-way through a line
                continue
            if r["type"] == "decision":
                by_id[r["id"]] = r
                r["outcome"], r["session"] = None, f.parent.name
                out.append(r)
            elif r["id"] in by_id:
                by_id[r["id"]]["outcome"] = r
    return out


def label(d: dict) -> str:
    if d["choice"] is None:
        return "(none)"
    o = d["options"][d["choice"]]
    if isinstance(o, dict):
        return f"{o.get('payment')} cr, pickup {o.get('start_m')} m {o.get('start_dir')}: {o.get('title')}"
    return str(o)


def table(ds: list[dict]) -> str:
    groups = defaultdict(list)
    for d in ds:
        key = f"by '{d['why']}'" if d["name"] == "which_mission" else label(d).split(":")[0] if d["name"] == "which_place" else label(d)
        groups[(d["name"], key)].append(d)
    lines = [f"{'decision':<34}{'choice':<34}{'times':>6}{'worked':>8}{'min':>7}{'cr/min':>8}"]
    for (name, key), g in sorted(groups.items()):
        ended = [d["outcome"] for d in g if d["outcome"]]
        mins = sum(o["secs"] for o in ended) / 60
        cr = sum(o.get("credits") or 0 for o in ended)
        lines.append(f"{name[:33]:<34}{key[:33]:<34}{len(g):>6}{sum(o['ok'] for o in ended):>5}/{len(ended):<2}"
                     f"{mins / len(ended) if ended else 0:>7.1f}{f'{cr / mins:.1f}' if cr and mins else '':>8}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=None, help="default: data/harness/logs")
    ap.add_argument("--since", default="")
    ap.add_argument("--last", type=int, default=0)
    a = ap.parse_args()
    ds = read(Path(a.dir) if a.dir else ROOT / "data" / "harness" / "logs", a.since)
    if not ds:
        print("no decisions logged yet")
    elif a.last:
        for d in ds[-a.last:]:
            o = d["outcome"]
            how = "?" if o is None else f"{'ok' if o['ok'] else 'FAILED ' + o['reason']} after {o['secs']:.0f} s"
            print(f"{d['id']}  {d['name']}: {label(d)}  [{d['why']}, {len(d['options'])} options]  -> {how}")
    else:
        print(table(ds))


if __name__ == "__main__":
    main()
