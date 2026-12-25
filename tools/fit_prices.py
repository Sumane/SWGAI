#!/usr/bin/env python3
"""
Measure what a step is worth from his own walks (navigation/step_price.py).

Goes through the run logs in order, keeps the record of moves exactly as the bot does, and writes down for every step
he tried what was known about it before, and whether it worked. A logistic model of that gives the weights.

    python tools/fit_prices.py                       # look only: how good, how well calibrated
    python tools/fit_prices.py --save                # and write jedai/data/step_prices.json
    python tools/fit_prices.py --logs /some/folder --since 2026-12-24_1624

--since: outcomes count from here (before 24 Dec 16:24 a stop on the run was blamed on a guess); older runs only fill
the record. Runs whose heading was wrong are left out (docs/CALIBRATION_AUDIT_2026-12-24.md).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401

import numpy as np  # noqa: E402

from jedai.navigation.move_evidence import MoveEvidence, move_dir  # noqa: E402
from jedai.navigation.step_price import FEATURES, FILE, features  # noqa: E402

WRONG_HEADING = ("2026-12-24_121214", "2026-12-24_122033", "2026-12-24_155155", "2026-12-24_155700", "2026-12-24_172242",
                 "2026-12-24_173616", "2026-12-24_180224")
CRASHED = {"2026-12-25_024442": 150.0}               # the game's picture stood still from this second on
KNOWS = ("hop", "slide", "missed")                   # failures that know which step it was
# which way each fact can push: a failure never makes a step likelier to work
SIGN = dict(failed=1, failed_again=1, failed_now=1, failed_45=1, failed_other=1, worked=-1, worked_back=-1, worked_other=-1,
            beside_failed=1, beside2_failed=1, beside_worked=-1, line=1, beyond=1, near_failed=1, far_failed=1, wide=1, between=1)


class _NoDisk:
    def execute(self, *_a):
        return self

    def fetchall(self):
        return []

    @contextlib.contextmanager
    def _tx(self):
        yield self


def _cells(a, b):
    n = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
    return [(round(a[0] + (b[0] - a[0]) * i / n), round(a[1] + (b[1] - a[1]) * i / n)) for i in range(1, n + 1)]


def steps_of(folder: Path, until: float = 1e9):
    """[(t, from, to, worked, why)] of one run, in order."""
    out, last, at = [], None, 0.0
    for line in (folder / "ticks.jsonl").read_text().splitlines():
        t = json.loads(line)
        if not t.get("pos") or t["t"] > until:
            continue
        c = (math.floor(t["pos"][0]), math.floor(t["pos"][1]))
        if last is not None and c != last and max(abs(c[0] - last[0]), abs(c[1] - last[1])) <= 8 and t["t"] - at < 4:
            prev = last
            for n in _cells(last, c):
                out.append((t["t"], prev, n, True, "pass"))
                prev = n
        last, at = c, t["t"]
    for line in (folder / "events.jsonl").read_text().splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("kind") == "move_fail" and e.get("frm") and e.get("to") and e["t"] <= until:
            out.append((e["t"], tuple(e["frm"]), tuple(e["to"]), False, e.get("why") or "stop"))
    return sorted(out, key=lambda r: r[0])


def replay(logs: Path, since: str, price=None):
    """(X, y, run names, what `price` charged) for every step from `since` on."""
    ev = MoveEvidence(_NoDisk(), "all", 1.0)
    X, y, runs, charged = [], [], [], []
    for folder in sorted(p for p in logs.iterdir() if (p / "ticks.jsonl").exists() and (p / "events.jsonl").exists()):
        key = folder.name[:17]
        if key in WRONG_HEADING:
            continue
        ev.now.clear()
        ev._before = {n: sum(p for _f, p in r.values()) for n, r in ev.moves.items()}
        ev._between.clear()
        for _t, a, b, worked, why in steps_of(folder, CRASHED.get(key, 1e9)):
            if move_dir(a, b) is None:
                continue
            if key >= since and (worked or why in KNOWS):
                X.append(features(ev, a, b))
                y.append(0.0 if worked else 1.0)
                runs.append(folder.name)
                if price is not None:
                    charged.append(price(ev, a, b))
            if worked:
                ev.add_pass(a, b)
            else:
                ev.add_fail(a, b, 1.0, sure=why in KNOWS)
    return np.array(X, float), np.array(y), np.array(runs), np.array(charged)


def fit(X, y, l2: float = 1.0, rounds: int = 4000):
    """Logistic regression, every weight on its side of zero (projected Newton steps)."""
    M = np.c_[np.ones(len(X)), X]
    sign = np.array([0] + [SIGN[f] for f in FEATURES])
    R = np.full(M.shape[1], l2)
    R[0] = 0.0
    w = np.zeros(M.shape[1])
    w[0] = math.log(max(1e-6, y.mean()) / max(1e-6, 1 - y.mean()))
    for _ in range(rounds):
        p = 1 / (1 + np.exp(-np.clip(M @ w, -30, 30)))
        g = M.T @ (p - y) + R * w
        free = (sign == 0) | (np.abs(w) > 1e-12) | (g * sign < 0)
        H = (M[:, free] * (p * (1 - p))[:, None]).T @ M[:, free] + np.diag(R[free] + 1e-9)
        step = np.zeros_like(w)
        step[free] = np.linalg.solve(H, g[free])
        new = w - step
        new[(sign != 0) & (new * sign < 0)] = 0.0
        if np.abs(new - w).max() < 1e-7:
            w = new
            break
        w = 0.5 * w + 0.5 * new
        w[(sign != 0) & (w * sign < 0)] = 0.0
    return w


def prob(w, X):
    return 1 / (1 + np.exp(-np.clip(w[0] + X @ w[1:], -30, 30)))


def log_loss(p, y):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def held_out(X, y, runs, folds: int = 6, l2: float = 1.0):
    """The chance given to each step by weights that never saw its walk."""
    names = np.unique(runs)
    of = {r: k % folds for k, r in enumerate(np.random.default_rng(0).permutation(names))}
    f = np.array([of[r] for r in runs])
    p = np.zeros(len(y))
    for k in range(folds):
        p[f == k] = prob(fit(X[f != k], y[f != k], l2), X[f == k])
    return p


def main():
    from jedai.config import settings
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs", default=None)
    ap.add_argument("--since", default="2026-12-24_162400")
    ap.add_argument("--fail-cost-m", type=float, default=24.0, help="metres he could have walked in the time a failed step costs "
                    "(25 Dec: 15.8 s on average, at 0.65 s a metre with everything in)")
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args()
    logs = Path(a.logs) if a.logs else settings.path("debug_dir")
    X, y, runs, _ = replay(logs, a.since)
    p, w = held_out(X, y, runs), fit(X, y)
    print(f"{len(y)} steps from {len(set(runs))} walks, {int(y.sum())} failed ({100 * y.mean():.1f}%)")
    print(f"log loss on walks it never saw {log_loss(p, y):.4f}, knowing nothing {log_loss(np.full(len(y), y.mean()), y):.4f}")
    print("said to fail      steps   did fail")
    for lo, hi in ((0, .03), (.03, .05), (.05, .1), (.1, .2), (.2, .4), (.4, .7), (.7, 1.01)):
        m = (p >= lo) & (p < hi)
        if m.any():
            print(f"  {100 * p[m].mean():5.1f}%  {m.sum():8d}   {100 * y[m].mean():5.1f}%")
    print(f"{'(nothing known)':18s} {w[0]:+.2f}")
    for n, v in zip(FEATURES, w[1:]):
        print(f"{n:18s} {v:+.2f}")
    m = (X[:, FEATURES.index("failed_again")] >= 1) & (X[:, FEATURES.index("worked")] == 0)
    twice = math.log((y[m].sum() + 1) / ((1 - y[m]).sum() + 1))
    print(f"failed twice and never worked: tried again {int(m.sum())} times, failed {int(y[m].sum())}")
    if a.save:
        old = json.loads(FILE.read_text()) if FILE.exists() else {}
        FILE.write_text(json.dumps({"features": FEATURES, "intercept": round(float(w[0]), 4),
                                    "weights": [round(float(v), 4) for v in w[1:]], "fail_cost_m": a.fail_cost_m, "z_max": 5.0,
                                    "twice": round(twice, 2),
                                    "eyes": old.get("eyes", {}), "place": old.get("place", 0.0), "pocket_m": old.get("pocket_m", 0.0),
                                    "from": {"steps": len(y), "failed": int(y.sum()), "walks": len(set(runs)), "since": a.since,
                                             "made": time.strftime("%Y-%m-%d")}}, indent=1) + "\n")
        print(f"saved {FILE}")


if __name__ == "__main__":
    main()
