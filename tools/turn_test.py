#!/usr/bin/env python3
"""
How fast does he turn while running? (24 Dec audit: the code assumed 100 deg/s, old logs say ~42.)

Holds FORWARD and the turn-right key together for a few seconds, reads the HUD position as fast as
it can, and fits a circle to the track: radius, speed, and turn rate = speed / radius. Needs about
20 m of open ground all round (Coronet plaza). Nothing is written to the map.

    python tools/turn_test.py                # 12 s, then the other way
    python tools/turn_test.py --keys num4,num6
    python tools/turn_test.py --standing     # turning on the spot instead: run, turn 2 s, run
    python tools/turn_test.py --hops         # how far a short tap on FORWARD goes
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

import numpy as np


def fit_circle(pts):
    """(x, z, radius, rms error) of the circle through [(x, z)] (least squares)."""
    p = np.asarray(pts, float)
    A = np.c_[2 * p, np.ones(len(p))]
    sol, *_ = np.linalg.lstsq(A, (p ** 2).sum(1), rcond=None)
    cx, cz = sol[:2]
    r = math.sqrt(max(0.0, sol[2] + cx * cx + cz * cz))
    err = np.hypot(p[:, 0] - cx, p[:, 1] - cz) - r
    return float(cx), float(cz), r, float(np.sqrt((err ** 2).mean()))


def analyse(track, settle_s=1.0):
    """track: [(t, x, z)]. Turn rate from the circle's angle against time, so a wrong speed can't hide."""
    t0 = track[0][0]
    use = [(t, x, z) for t, x, z in track if t - t0 >= settle_s]
    if len(use) < 8:
        return {"ok": False, "why": f"only {len(use)} positions"}
    cx, cz, r, rms = fit_circle([(x, z) for _t, x, z in use])
    if not 1.0 <= r <= 40.0 or rms > 1.5:
        return {"ok": False, "why": f"not a circle (radius {r:.1f} m, off by {rms:.1f} m): did he hit something?"}
    ang = np.unwrap([math.atan2(z - cz, x - cx) for _t, x, z in use])
    rate = np.polyfit([t for t, _x, _z in use], np.degrees(ang), 1)[0]
    return {"ok": True, "radius_m": round(r, 2), "turn_deg_s": round(abs(float(rate)), 1),
            "speed_m_s": round(abs(math.radians(float(rate))) * r, 2), "fit_rms_m": round(rms, 2),
            "positions": len(use), "clockwise": bool(rate < 0)}


def bend(before, after):
    """Degrees between two straight runs [(t, x, z)], and how long each was (m); right = +."""
    def way(tr):
        dx, dz = tr[-1][1] - tr[0][1], tr[-1][2] - tr[0][2]
        return math.degrees(math.atan2(dz, dx)), math.hypot(dx, dz)
    (a, la), (b, lb) = way(before), way(after)
    return (a - b + 180) % 360 - 180, la, lb


def fit_hops(rows):
    """[(seconds held, metres covered)] -> (speed m/s, seconds lost at the start): metres = speed *
    (held - lost), over the hops long enough to have moved."""
    use = [(t, d) for t, d in rows if d >= 1.0]
    if len({t for t, _ in use}) < 2:
        return None, None
    slope, icpt = np.polyfit([t for t, _ in use], [d for _, d in use], 1)
    return float(slope), float(-icpt / slope) if slope > 0 else None


def hop_test(r):
    """Tap FORWARD for a set time, then watch the position settle: how far does a hop really go, and
    how long after letting go is the reading final? Turns round after each pair, so it stays put."""
    rows, log = [], []
    turn = 180.0 / float(r.cfg.get("standing_turn_deg_s", 42.0))
    for n, secs in enumerate((0.2, 0.4, 0.6, 0.8, 1.0, 1.4) * 2):
        if r.should_stop():
            break
        p0 = r.read_position()
        t0 = time.time()
        r.keys.tap("FORWARD", secs)
        seen = []
        while time.time() - t0 < secs + 1.3:
            p = r.read_position()
            if p is not None and p0 is not None:
                seen.append((round(time.time() - t0 - secs, 2), round(math.hypot(p[0] - p0[0], p[1] - p0[1]), 1)))
        if seen:
            final = seen[-1][1]
            settled = next((t for t, d in seen if d == final), None)
            rows.append((secs, final))
            log.append({"held_s": secs, "metres": final, "settled_after_s": settled, "seen": seen})
            print(f"held {secs:.1f} s: {final:.1f} m, reading final {settled:.2f} s after letting go")
        if n % 2:
            r.keys.tap("RIGHT", turn)
            time.sleep(0.5)
    v, lost = fit_hops(rows)
    if v:
        print(f"HOPS: {v:.2f} m/s, {lost:.2f} s lost at the start; readings final after "
              f"{max(x['settled_after_s'] or 0 for x in log):.2f} s at most")
    return {"speed_m_s": v, "lost_s": lost, "hops": log}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--secs", type=float, default=12.0)
    ap.add_argument("--keys", default="", help="left,right key names to test, e.g. num4,num6 (default: the ones in use)")
    ap.add_argument("--standing", action="store_true",
                    help="only: run 2 s, turn on the spot for 2 s, run 2 s; the bend is the standing turn")
    ap.add_argument("--hops", action="store_true",
                    help="only: tap FORWARD for 0.2 to 1.4 s and measure how far that goes (5 m clear either way)")
    a = ap.parse_args()
    from jedai.config import settings
    from jedai.navigation.runner import NavigationRunner
    r = NavigationRunner(settings)
    if a.keys:
        r.keys.set_turn_keys(*[k.strip() for k in a.keys.split(",")])
    out = {"keys": a.keys or dict(r.keys.turn_keys)}
    print("keys:", out["keys"], "- starting in 3 s")
    time.sleep(3)

    def follow(secs):
        track, t0 = [], time.time()
        while time.time() - t0 < secs and not r.should_stop():
            t = time.time()
            p = r.read_position()
            if p is not None and (not track or (p[0], p[1]) != track[-1][1:]):
                track.append((t, float(p[0]), float(p[1])))
        return track

    def straight():
        r.keys.key_down("FORWARD")
        tr = follow(2.2)
        r.keys.key_up("FORWARD")
        time.sleep(0.6)
        return tr
    try:
        if a.hops:
            out["hops"] = hop_test(r)
        for key in () if a.hops else ("RIGHT", "LEFT"):
            if a.standing:
                one = straight()
                r.keys.tap(key, 2.0)
                time.sleep(0.5)
                two = straight()
                if len(one) < 3 or len(two) < 3:
                    out[key] = {"ok": False, "why": "couldn't read the position"}
                else:
                    deg, la, lb = bend(one, two)
                    out[key] = {"ok": min(la, lb) >= 6, "bend_deg": round(deg), "turn_deg_s": round(abs(deg) / 2.0, 1),
                                "runs_m": [round(la, 1), round(lb, 1)]}
            else:
                r.keys.key_down("FORWARD")
                r.keys.key_down(key)
                track = follow(a.secs)
                r.keys.key_up(key)
                r.keys.key_up("FORWARD")
                out[key] = {**analyse(track), "track": [[round(t - track[0][0], 2), x, z] for t, x, z in track]}
            print(key, {k: v for k, v in out[key].items() if k != "track"})
            time.sleep(1.5)
    finally:
        r.keys.release_all()
    path = settings.path("debug_dir") / f"{time.strftime('%Y-%m-%d_%H%M%S')}_turn_test.json"
    path.write_text(json.dumps(out))
    print("saved", path)


if __name__ == "__main__":
    main()
