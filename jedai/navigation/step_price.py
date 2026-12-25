"""
What a step is worth, measured (25 Dec 2026, Marc: "I'm not happy about how we are applying weights to each cell").

Until now the price of a step was some twenty numbers set by hand, one added after another whenever something went
wrong, and none of them checked. Held against 9,551 steps he really tried (24 and 25 Dec): they put the steps in the
right order, but the sizes were wrong. A step that had failed once cost 93 m of detour, although it works half the time;
one that had failed twice cost 276, although it never worked again (23 of 23).

Now one question decides: how likely is it that this step fails? The answer is a logistic model of what is known about
the step (FEATURES), and its weights come from his own walks (tools/fit_prices.py -> jedai/data/step_prices.json).
The price, in metres of walked ground:

    1 + fail_cost_m x p / (1 - p)          (what the failed tries cost until it works, on average)

Nothing is ever solid: p never reaches 1, so every step has a price. No number in here is a guess about the world; the
only one that isn't fitted is fail_cost_m, and that is measured as well (seconds lost by a failed step x speed).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from .move_evidence import STEP_DIR

FILE = Path(__file__).resolve().parents[1] / "data" / "step_prices.json"
FEATURES = ("failed", "failed_again", "failed_now", "failed_45", "failed_other", "worked", "worked_back", "worked_other",
            "beside_failed", "beside2_failed", "beside_worked", "line", "beyond", "near_failed", "far_failed", "wide", "between")
_VEC = {v: k for k, v in STEP_DIR.items()}
_LOG = [math.log1p(k) for k in range(400)]


def _log1p(v: float) -> float:
    return _LOG[int(v)] if v == int(v) and 0 <= v < 400 else math.log1p(max(0.0, v))


def features(ev, a, b) -> list[float]:
    """What he knows about the step a -> b before he tries it, in the order of FEATURES. ev: MoveEvidence."""
    d = STEP_DIR[(b[0] - a[0], b[1] - a[1])]
    moves = ev.moves
    f0 = f45 = fo = p0 = po = 0.0
    recs = moves.get(b)
    if recs:
        for k, (f, p) in recs.items():
            s = abs(k - d) % 8
            s = min(s, 8 - s)
            if s == 0:
                f0, p0 = f, p
            else:
                po += p
                if s == 1:
                    f45 += f
                else:
                    fo += f
    back = moves.get(a)
    back = back.get((d + 4) % 8, (0.0, 0.0))[1] if back else 0.0
    ux, uz = _VEC[d]
    lx, lz = -uz, ux                                     # one cell to the side
    side = [0, 0]
    ok = 0
    for k in (1, -1, 2, -2, 3, -3):
        r = moves.get((b[0] + k * lx, b[1] + k * lz))
        if not r:
            continue
        for j in (d, (d + 1) % 8, (d - 1) % 8):
            q = r.get(j)
            if q and q[0] > q[1]:
                side[0 if abs(k) == 1 else 1] += 1
                break
        if abs(k) == 1 and r.get(d, (0.0, 0.0))[1] > 0:
            ok += 1
    n2 = ev.near_failed(b, 2)
    lived = p0 + po > 0
    # a wall has two sides: it only counts for a step that pushes against it the way he pushed when he ran into it.
    # (Same cells, five bumps and more in the row: through it 55 to 93% failed, along it or from behind 0 to 29%.)
    n = math.hypot(ux, uz)
    row = past = 0.0
    if not lived:
        w = ev.side.get(b)
        if w and (w[1] * ux + w[2] * uz) / n > 0.38:
            row = w[0]
        w = ev.beyond.get(b)
        if w and (w[1] * ux + w[2] * uz) / n > 0.38:
            past = w[0]
    return [min(f0, 1.0), min(max(f0 - 1.0, 0.0), 3.0), min(ev.now.get((b, d), 0.0), 3.0), min(f45, 2.0), min(fo, 2.0),
            _log1p(p0), _log1p(back), _log1p(po),
            side[0], min(side[1], 2), ok, row, past,
            _log1p(n2), _log1p(max(0, ev.near_failed(b, 4) - n2)), _log1p(ev.wide(b)),
            0.0 if lived else _log1p(min(ev.between(b), 10.0))]


class StepPrice:
    def __init__(self, data: dict | None = None, path=FILE, change: dict | None = None):
        """change: {feature or setting: value}, to try something out (planner.move_evidence.prices)."""
        d = data or json.loads(Path(path).read_text())
        for k, v in (change or {}).items():
            if k in FEATURES:
                d["weights"][FEATURES.index(k)] = v
            else:
                d[k] = v
        if tuple(d["features"]) != FEATURES:
            raise ValueError(f"{path}: made for other features; run tools/fit_prices.py")
        self.w0, self.w = float(d["intercept"]), [float(v) for v in d["weights"]]
        self.fail_cost_m = float(d["fail_cost_m"])
        self.twice = float(d.get("twice", 3.2))
        # Not measured (his walks hold too few ways out of a closed room), chosen in the simulator: every bump of this walk
        # makes the other gaps in the walls round here less likely, not only the ones next to it. In Kaadara's hospital he
        # tried the walls one gap after the other, each a fair bet by itself, with the door he had come in by behind him.
        self.place = float(d.get("place", 0.0))
        self.closed = float(d.get("closed", 0.0))        # and more so when those bumps lie all round (MoveEvidence.enclosed)
        # A pocket (25 Dec, deliver_21: nine minutes in Kaadara's cantina): this many cells bumped into round here on this walk, in
        # this many of the eight directions, and he is IN something. Every cell in there he hasn't walked costs pocket_m more.
        self.pocket_m = float(d.get("pocket_m", 0.0))
        self.pocket_bumps, self.pocket_sides = int(d.get("pocket_bumps", 6)), int(d.get("pocket_sides", 4))
        self.soft = float(d.get("soft", 0.0))            # from here (log-odds) the price rises ever more slowly (0 = straight to the top)
        self.z_max = float(d.get("z_max", 5.0))          # the surest wall: p = 0.993, 3500 m
        # what his eyes add on ground he has never stood on (docs/STEP_PRICES.md: 1,444 steps on Corellia). Ground seen
        # as open is worth something; a wall seen is hardly worth more than nothing seen, so far.
        eyes = d.get("eyes") or {}
        self.seen_open, self.seen_wall = float(eyes.get("open", 0.0)), float(eyes.get("wall", 0.0))
        self.empty = self._price(self.w0)                # new ground, nothing known within 4 m
        self._z: dict = {}                               # (cell, from which side): log-odds
        self._wide = self.w[FEATURES.index("wide")]
        self._new: dict = {}

    def _price(self, z: float) -> float:
        return 1.0 + self.fail_cost_m * math.exp(min(z, self.z_max))

    def new_ground(self, wide: int) -> float:
        """Nothing known within 5 m of it; `wide` bumps within 12 m."""
        v = self._new.get(wide)
        if v is None:
            v = self._new[wide] = self._price(self.w0 + self._wide * _log1p(wide))
        return v

    def chance(self, ev, a, b) -> float:
        """How likely the step a -> b is to fail (0..1)."""
        z = self.log_odds(ev, a, b)
        return 1.0 / (1.0 + math.exp(-z))

    def log_odds(self, ev, a, b) -> float:
        key = (b, a)
        z = self._z.get(key)
        if z is None:
            z, f = self.w0, features(ev, a, b)
            for w, v in zip(self.w, f):
                if v:
                    z += w * v
            if self.place and f[5] == 0.0 and f[7] == 0.0 and (f[0] or f[8] or f[9] or f[11] or f[12] or f[14]):
                n = ev.here(b)
                z += (self.place + (self.closed * ev.enclosed(b) if self.closed and n >= 3 else 0.0)) * _log1p(n)
            if f[5] == 0.0:
                # twice tried, never worked: none of those ever worked again. What he has tried less stays below that,
                # however bad it looks: else, among walls full of bumps, everything costs the same at the top, and he
                # pressed one spot for the fifth time with an untried one beside it (simulator, a yard with one gap).
                n = f[0] + f[1]
                if n >= 2.0:
                    z = max(z, self.twice + 0.5 * (n - 2.0))
                else:
                    top = self.twice - (0.15 if n > 0 else 0.4)
                    if self.soft and z > self.soft:              # nearing the top slowly: the likelier gap stays the cheaper one
                        z = self.soft + (top - self.soft) * (1.0 - math.exp(-(z - self.soft) / (top - self.soft)))
                    z = min(z, top)
            self._z[key] = z
        return z

    def price(self, ev, a, b, seen=None) -> float:
        """Per metre of the step; the caller makes diagonals longer. seen: (wall votes, open votes) of the scans."""
        z = self.log_odds(ev, a, b)
        if seen is not None:
            z += self.seen_wall if seen[0] >= 0.9 else self.seen_open if seen[1] >= 0.9 else 0.0
        return self._price(z)

    def forget(self, around=None, r: int = 5):
        """Something new is known near `around` (None = everywhere)."""
        if around is None or len(self._z) < 400:
            self._z.clear()
            return
        x, z = around
        for i in range(x - r, x + r + 1):
            for j in range(z - r, z + r + 1):
                for dx, dz in STEP_DIR:
                    self._z.pop(((i, j), (i - dx, j - dz)), None)
