#!/usr/bin/env python3
"""
Find where a ticket can be bought, using the game as the sensor (29 Nov).

We don't know the travel terminal's name (so /tar can't find it) or its position (two recorded
spots were wrong). But "/purchaseTicket" answers "too far from the terminal" anywhere outside
8 m, which costs nothing. So: try from where we stand, then from a ring of spots round the travel
point, nearest first, until the purchase box appears (or "already hold a ticket"). Each walk is a
short straight line (<= ~12 m). Every try is logged; the winning spot is what goes in
travel_ports.json.

    python tools/probe_purchase.py --from "Coronet Shuttle B" --to "Tyrena Shuttle A"
    python tools/probe_purchase.py --from "Coronet Shuttle B" --to "Tyrena Shuttle A" --dry-run

Buys a real ticket when it succeeds (Marc's OK needed). F8 / the controller stop it like any run.
Log: data/live/travel/probe_purchase_<time>.json (+ the usual step screenshots).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def ring_spots(cx, cz, radii=(6.0, 12.0, 18.0), n=8):
    out = []
    for r in radii:
        for k in range(n):
            a = 2 * math.pi * k / n + (math.pi / n if r == radii[1] else 0.0)
            out.append((cx + r * math.sin(a), cz + r * math.cos(a)))
    return out


def order_from(pos, spots):
    """Nearest-neighbour tour from pos, so the walks stay short."""
    left, tour, p = list(spots), [], pos
    while left:
        q = min(left, key=lambda s: math.dist(p, s))
        left.remove(q)
        tour.append(q)
        p = q
    return tour


def got_ticket(t, boxes):
    from jedai.harness.skills.datapad import find_text
    return find_text(boxes, "purchase complete", "ticket purchase") or find_text(boxes, "already hold a ticket")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", required=True)
    ap.add_argument("--to", dest="dst", required=True)
    ap.add_argument("--dry-run", action="store_true", help="print the tour, move nothing, buy nothing")
    ap.add_argument("--planet", help="default: the saved planet (settings)")
    a = ap.parse_args()

    from jedai.config import settings
    from jedai.data import load_world_points
    from jedai.harness.skills.travel import TravelTo, cmd_name, match_point

    planet = a.planet or settings.planet
    points = load_world_points().get(planet, {}).get("travel", [])
    src, dst = match_point(points, a.src), match_point(points, a.dst)
    if src is None or dst is None:
        print(f"unknown travel point: {a.src if src is None else a.dst}")
        return 1
    cmd = f"/purchaseTicket {planet} {cmd_name(src['name'])} {planet} {cmd_name(dst['name'])} single"
    if a.dry_run:
        print(cmd)
        for s in ring_spots(src["x"], src["z"]):
            print(f"  spot ({s[0]:.1f}, {s[1]:.1f})")
        return 0

    from jedai.navigation.runner import NavigationRunner
    runner = NavigationRunner(settings)
    t = TravelTo(runner, settings)
    print("Switch to the game: starting in 5 s")
    time.sleep(5)
    log = {"cmd": cmd, "src": src["name"], "dst": dst["name"], "tries": []}
    out = t._dir()                                   # data/live/travel, with the step screenshots
    out.mkdir(parents=True, exist_ok=True)
    path = os.path.join(str(out), f"probe_purchase_{time.strftime('%Y%m%d_%H%M%S')}.json")
    result = "not_found"
    try:
        pos = t._raw_pos()
        tour = [pos] + order_from(pos, ring_spots(src["x"], src["z"]))
        for i, spot in enumerate(tour):
            if runner.should_stop():
                result = "stopped"
                break
            if i > 0:
                t._walk([spot], f"probe spot {i}")
            here = t._raw_pos() or spot
            runner.keys.chat(cmd)
            ok = None
            for _ in range(3):
                time.sleep(1.2)
                frame, boxes = t._look(f"probe{i:02d}")
                ok = got_ticket(t, boxes)
                if ok is not None:
                    break
            entry = {"i": i, "spot": [round(spot[0], 1), round(spot[1], 1)],
                     "pos": None if here is None else [round(here[0], 1), round(here[1], 1)],
                     "bought": ok is not None}
            log["tries"].append(entry)
            print(f"[probe] {i:2d} at {entry['pos']}: {'BOUGHT' if ok is not None else 'too far / no box'}")
            if ok is not None:
                runner.keys.click(*t._ok_under(boxes, ok, frame.shape))
                result = "bought"
                log["terminal_spot"] = entry["pos"]
                break
    finally:
        runner.keys.release_all()
        log["result"] = result
        with open(path, "w") as fh:
            json.dump(log, fh, indent=1)
        print(f"[probe] {result}; log {path}")
    return 0 if result == "bought" else 2


if __name__ == "__main__":
    sys.exit(main())
