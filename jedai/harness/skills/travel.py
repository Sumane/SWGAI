"""
travel_to: take a shuttle or transport to another travel point on this planet.

Two commands do it, the same ones the game's own travel window and ticket
send (Core3: PurchaseTicketCommand, BoardShuttleCommand), so no window
clicking and nothing to misread:

  /purchaseTicket <planet> <From_Point> <planet> <To_Point> single
        within 8 m of a ticket terminal. A box "Ticket purchase complete"
        [OK] confirms it. "single" = one ticket (the default is a round trip).
  /boardShuttle
        within 25 m of the shuttle, on foot. With exactly one ticket for this
        point it goes at once; the shuttle must have landed (except at Theed
        Spaceport), so it is retried until the position jumps.

Where to stand comes from jedai/data/travel_ports.json (recorded), the travel
points themselves from world_points.json (wiki-level knowledge).
Seen 16 Nov 2026 in Marc's recording: Theed Shuttle B -> The Lake Retreat ->
Keren Starport -> Theed Spaceport -> The Lake Retreat.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import time
from pathlib import Path

from ...config import save_planet
from ...data import load_travel_ports, load_world_points
from ...navigation.places import locate, parse_target, spread
from ...perception.pixel_font import PixelHud
from ...navigation.route import RouteFollower
from ...navigation.turning import turn_by
from ..skill import Result, Skill
from .datapad import find_phrase, find_text, ocr_boxes, step_files

ROOT = Path(__file__).resolve().parents[3]


# /boardShuttle replies, newest chat line wins (29 Nov, anomaly 20261129_201518): the old check
# squashed each OCR line to bare letters and looked for "noticket", which an unrelated older
# line ("...trono" + "ticket...") contained, so a valid "next shuttle will be ready in 3m05s"
# became a hard "no ticket" stop. Now: words keep their boundaries (OCR may still drop a space
# inside a phrase) and only the lowest (= newest) matching chat line decides.
BOARD_VERDICTS = (
    ("no_ticket", (r"\bno ?tickets?\b", r"\bnot have an? ?(?:valid )?ticket", r"\bdon ?t have an? ?ticket")),
    ("far_from_the_shuttle", (r"\bfar ?from ?the ?shuttle",)),
    ("no_shuttle_nearby", (r"\bno ?shuttle ?nearby",)),
    ("riding_on_a_pet", (r"\briding ?on ?a ?pet",)),
    ("shuttle_not_ready", (r"\bnext ?shuttle", r"\bwill ?be ?ready\b")),
)


def _chat_lines(boxes, gap=8):
    """OCR boxes grouped into lines (close y, x order): [(y, normalised text)], top to bottom."""
    out, line = [], []

    def flush():
        if line:
            txt = " ".join(t for t, _b in sorted(line, key=lambda tb: tb[1][0]))
            txt = re.sub(r"[^a-z0-9]+", " ", txt.lower()).strip()
            out.append((line[-1][1][1], txt))
    for text, b in sorted(boxes, key=lambda tb: tb[1][1]):
        if line and b[1] - line[-1][1][1] > gap:
            flush()
            line = []
        line.append((text, b))
    flush()
    return out


def board_verdict(boxes):
    """The game's answer to /boardShuttle from the newest chat line that has one, else None."""
    best = None
    for y, txt in _chat_lines(boxes):
        for key, pats in BOARD_VERDICTS:
            if any(re.search(pt, txt) for pt in pats):
                if best is None or y >= best[0]:
                    best = (y, key)
    return None if best is None else best[1]


_PORT_WORDS = {"starport", "spaceport", "shuttleport", "shuttle", "outpost", "the", "iv"}


def ticket_row(boxes, title, dest_name):
    """The SELECT DESTINATION row for our ticket (29 Nov: the OCR read 'tyrena shuttle' and
    lost the ' a', so an exact-name match never clicked). Rows are boxes below the dialog
    title; the one that reads most like the destination. Tickets bought for other trips also sit
    in this list, so a row must have a word of our city in it, or something close to one. (24 Dec:
    that was the first word only. "Mos Eisley Starport" was read as "eisley starport" beside an old
    ticket to Keren, and he stood by the shuttle for 7 min without choosing.)"""
    import difflib
    alike = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio()  # noqa: E731
    want = re.sub(r"[^a-z0-9]+", " ", dest_name.lower()).strip()
    own = [w for w in want.split() if w not in _PORT_WORDS and len(w) >= 4] or want.split()[:1]
    best, best_r = None, 0.0
    for text, b in boxes:
        if not 0 < b[1] - title[1] < 320 or abs(b[0] - title[0]) > 120:
            continue                                        # not in the window (the chat names cities too)
        t = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
        if not any(alike(w, o) >= 0.75 for w in t.split() for o in own):
            continue
        r = 1.0 if want in t else alike(t, want)
        if r > best_r:
            best, best_r = b, r
    return best

def cmd_name(name: str) -> str:
    """Travel point name as the command wants it: spaces become underscores."""
    return name.strip().replace(" ", "_")


def pick_walk(pos, *walks):
    """The recorded walk to follow from `pos`: the one we are standing nearest.
    21 Nov (Keren): the same terminal has two recorded approaches - in by the NE
    doorway (to_entrance) or straight off the shuttle (to_terminal)."""
    best, best_d = None, float("inf")
    for w in walks:
        if not w:
            continue
        d = min(math.hypot(p[0] - pos[0], p[1] - pos[1]) for p in w)
        if d < best_d:
            best, best_d = w, d
    return best


def match_point(points: list[dict], name: str) -> dict | None:
    """The travel point called `name` (case and punctuation forgiving, unique prefix allowed)."""
    def norm(s):
        return "".join(ch for ch in s.lower() if ch.isalnum())
    n = norm(name)
    exact = [p for p in points if norm(p["name"]) == n]
    if exact:
        return exact[0]
    part = [p for p in points if n and n in norm(p["name"])]
    return part[0] if len(part) == 1 else None


def nearest_point(points: list[dict], x: float, z: float, within: float = 150.0) -> dict | None:
    best = min(points, key=lambda p: math.hypot(p["x"] - x, p["z"] - z), default=None)
    if best is None or math.hypot(best["x"] - x, best["z"] - z) > within:
        return None
    return best


def _noted(runner, spot):
    """Tell the runner that a waypoint went up there (see NavigationRunner._right_row)."""
    note = getattr(runner, "note_waypoint", None)
    if note is not None:
        note(float(spot[0]), float(spot[1]))


class TravelTo(Skill):
    name = "travel_to"

    def __init__(self, runner, settings, sleep=time.sleep, clock=time.time, world_points=None, ports=None):
        self.runner, self.settings, self.sleep, self.clock = runner, settings, sleep, clock
        self.wp = world_points if world_points is not None else load_world_points()
        self.ports = ports if ports is not None else load_travel_ports()
        self._step, self.anomalies = 0, []

    # -- seeing / logging -------------------------------------------------------
    def _ocr(self):
        return getattr(getattr(self.runner.hud, "waypoint_reader", None), "ocr", None)

    @staticmethod
    def _dir():
        return ROOT / "data" / "live" / "travel"

    def _look(self, label):
        import cv2
        frame = self.runner.screen.grab()
        boxes = ocr_boxes(self._ocr(), frame) if self._ocr() is not None else []
        d = self._dir()
        d.mkdir(parents=True, exist_ok=True)
        self._step += 1
        name = f"{self._step:02d}_{label}"
        cv2.imwrite(str(d / f"{name}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        (d / f"{name}.json").write_text(json.dumps([[t, b] for t, b in boxes], indent=0))
        return frame, boxes

    def _anomaly(self, reason, **info):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        root = ROOT / "data" / "live" / "anomalies"
        d = root / f"{stamp}_travel_{reason}"
        d.mkdir(parents=True, exist_ok=True)
        if self._dir().exists():
            for f in step_files(self._dir()):
                shutil.copy2(f, d / f.name)
        rec = {"time": stamp, "skill": self.name, "reason": reason, "dir": str(d), **info}
        (d / "anomaly.json").write_text(json.dumps(rec, indent=1, default=str))
        with open(root / "index.jsonl", "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
        print(f"[travel] anomaly '{reason}' logged: {d}")
        self.anomalies.append(reason)

    def _raw_pos(self):
        """Position straight from the HUD (the runner's filter would reject the jump of a journey)."""
        for _ in range(4):
            x, _, z = self.runner.hud.read_coords(self.runner.screen.grab())
            if x is not None and z is not None and not (x == z and abs(x) > 50) \
                    and max(abs(x), abs(z)) <= 8192:            # no planet goes further than that
                return float(x), float(z)
            self.sleep(0.4)
        return None

    # -- moving about the port ----------------------------------------------------
    def _walk(self, points, why):
        c = self.settings.nav
        gate = getattr(self.runner, "coord_gate", None)
        if gate is not None and hasattr(gate, "reset"):
            gate.reset()
        f = RouteFollower(self.runner.read_position, self.runner.keys,
                          turn_rate_deg_s=float(c.get("standing_turn_deg_s", c.get("turn_rate_deg_s", 100.0))),   # turns are made standing
                          right_turn_sign=int(c.get("right_turn_sign", -1)),
                          reach_m=2.5, final_reach_m=3.0, facing_fn=getattr(self.runner, "facing", None), facing_tol_deg=6.0,
                          should_stop=self.runner.should_stop, sleep=self.sleep, clock=self.clock,
                          on_event=lambda kind, **kw: print(f"[travel] {kind} {kw}"))
        outcome, info = f.follow(points)
        self.runner.keys.release_all()
        print(f"[travel] walk to {why}: {outcome} at {info.get('pos')}")
        return outcome, info

    _monitor_checked = False

    def _check_monitor(self):
        """Once a run, with a waypoint just set: are there rows on the screen? 24 Dec 23:29: the monitor was
        off, and he flew from Coronet to Talus without a compass; only the badge walk after it looked."""
        if self._monitor_checked or not getattr(self.runner.hud, "waypoint_reader", None):
            return
        self._monitor_checked = True
        from .hud_monitor import ensure_waypoint_monitor
        fix = ensure_waypoint_monitor(self.runner, self.settings, self.sleep)
        if fix.get("via") != "already":
            print(f"[travel] waypoint monitor: {fix}")

    def _drive(self, spot, limit_m, why, legs=3, stand=None):
        """2 Dec 20:28 (Marc, watching the Coronet terminal walk hit walls): the walk to a
        terminal or pad used to be a blind replay of a recorded track (RouteFollower: no D*, no
        map, no bump memory) - the 22 Nov Coronet track starts in the NE alcove and runs east
        along z -4719 straight through the block inside the west door. Drive there with the
        navigator instead, like every other walk: D* over the walked / bumped record, vision,
        stuck handling. Up to `legs` drives while each gets closer. Returns (pos, outcome)."""
        h = self.settings.raw.get("harness", {})
        cmd = h.get("waypoint_command")
        best = None
        pos = self._raw_pos()
        outcome = None
        # 2 Dec 21:20 (replay on the 1 m map): the kiosk is surrounded by bumps (people bump the
        # terminal itself), so D* aimed at the kiosk's own cell looked for the side with the
        # fewest bumps - the north, through a wall it had failed at for 4 min - and ignored the
        # walked approach along z -4713 (34 m, all walked). Aim at the nearest spot within reach
        # of the terminal that the bot has actually stood on; the arrival check stays on the spot.
        stand = stand or self._standing_spot(spot, limit_m)
        aim, stop = (float(spot[0]), float(spot[1])), limit_m
        if stand is not None:
            # 24 Dec 17:41, Keren: 1.5 m from the walked spot was the goal, he was 2 m off after 5
            # minutes and spent 2 more hopping round it, when anywhere within limit_m will do. This
            # near the walked spot is that near the real one, whichever side he comes from.
            aim, stop = stand, max(1.5, limit_m - math.hypot(stand[0] - spot[0], stand[1] - spot[1]) - 1.0)
        if stand is not None:
            print(f"[travel] {why}: aiming at ({stand[0]:.1f},{stand[1]:.1f}), a walked spot "
                  f"{math.hypot(stand[0] - spot[0], stand[1] - spot[1]):.1f} m from it")
        for leg in range(legs):
            if cmd and leg == 0:                        # once: every /waypoint adds a row to the panel
                try:
                    self.runner.keys.chat(cmd.format(x=int(round(aim[0])), z=int(round(aim[1])), label="route_port"))
                    _noted(self.runner, aim)
                    self.sleep(float(h.get("waypoint_settle_s", 1.5)))
                    self._check_monitor()
                except Exception as e:  # noqa: BLE001
                    print(f"[travel] waypoint for the {why} drive not set: {e}")
            expect = math.hypot(aim[0] - pos[0], aim[1] - pos[1]) if pos else None
            # 24 Dec, Yavin 4: 4 min of hopping round the chosen metre, 5.7 m from the terminal, when
            # anywhere within limit_m will do
            self.runner.also_arrive = ((float(spot[0]), float(spot[1])), limit_m)
            try:
                outcome = self.runner.navigate(target_name="route_port", expect_dist=expect,
                                               target_xz=(float(aim[0]), float(aim[1])), stop_dist=stop)
            finally:
                self.runner.also_arrive = None
                self.runner.keys.release_all()
            pos = self._raw_pos() or pos
            d = math.hypot(spot[0] - pos[0], spot[1] - pos[1]) if pos else None
            if d is not None and d > 400.0 and (expect is None or expect < 200.0):
                # 24 Dec 23:46: the shuttle took him while he was walking to another side of the pad, and he
                # spent 3 minutes in Keren on the way to a spot in Coronet
                print(f"[travel] drive {leg + 1} to the {why}: that's {d:.0f} m from here now, so the shuttle has taken him")
                return pos, "landed"
            if str(outcome).startswith("arrived") and d is not None and d > limit_m:
                # 24 Dec 21:57, Coronet: he was there, one position was misread (41 m off), and he set off again
                for _ in range(3):
                    self.sleep(0.3)
                    p = self._raw_pos()
                    if p is not None and math.hypot(spot[0] - p[0], spot[1] - p[1]) <= limit_m:
                        pos, d = p, math.hypot(spot[0] - p[0], spot[1] - p[1])
                        break
            print(f"[travel] drive {leg + 1} to the {why}: {outcome}, {d if d is None else round(d, 1)} m left")
            if d is not None and d <= limit_m:
                return pos, "arrived"
            if outcome == "stopped" or self.runner.should_stop():
                return pos, outcome
            if d is None or (best is not None and d >= best - 2.0):
                break                                   # not getting closer
            best = d
        return pos, outcome

    def _seed_walks(self, port) -> int:
        """
        24 Dec: Keren's and Theed's walks were recorded from a person playing, a point every ~5 m, but
        the navigator's map of Naboo is empty (the record of walked ground started on Corellia), so D*
        would explore the hall from scratch. Enter those walks as walked ground, both ways, where he
        has no record of his own. Only captures: a walk the bot stitched together itself has its bumps
        and detours in it (Coronet). Returns how many cells were new.
        """
        r = self.runner
        ev, nav = getattr(getattr(r, "planner", None), "evidence", None), getattr(r, "navigator", None)
        if ev is None or nav is None or "capture" not in str(port.get("recorded", "")):
            return 0
        from ...navigation.grid_db import CLEAR
        new = 0
        for key in ("to_terminal", "to_board", "to_entrance"):
            pts = port.get(key) or []
            for (x0, z0), (x1, z1) in zip(pts, pts[1:]):
                d = math.hypot(x1 - x0, z1 - z0)
                if not 0.0 < d <= 12.0:
                    continue
                n, prev = max(1, int(math.ceil(d / 0.4))), None
                for i in range(n + 1):
                    x, z = x0 + (x1 - x0) * i / n, z0 + (z1 - z0) * i / n
                    c = nav._node(round(x), round(z))
                    if prev is not None and c != prev and max(abs(c[0] - prev[0]), abs(c[1] - prev[1])) == 1:
                        if ev.lived_in(c) < 1.0:            # (0.25: known from the same building elsewhere)
                            new += 1
                            nav.mark(round(x), round(z), CLEAR)
                            ev.add_pass(prev, c)
                            ev.add_pass(c, prev)
                    prev = c
        if new:
            print(f"[travel] entered this port's recorded walks as walked ground: {new} new cells")
        return new

    def _standing_spot(self, spot, limit_m):
        """The centre of the cell within limit_m of spot that the bot has stood in (walked
        record), nearest the spot; None if there is none or no planner record."""
        pl = getattr(self.runner, "planner", None)
        ev = getattr(pl, "evidence", None)
        db = getattr(self.runner, "db", None)
        if pl is None or (ev is None and db is None):
            return None
        from ...navigation.dstar_lite import world_to_cell
        from ...navigation.grid_db import CLEAR
        res = float(getattr(pl, "resolution", 1.0))
        planet = getattr(pl, "planet", None) or getattr(self.runner, "planet", None)
        k = int(math.ceil(limit_m / res)) + 1
        cx0, cz0 = world_to_cell(spot[0], res), world_to_cell(spot[1], res)
        best = None
        for dx in range(-k, k + 1):
            for dz in range(-k, k + 1):
                n = (cx0 + dx, cz0 + dz)
                x, z = (n[0] + 0.5) * res, (n[1] + 0.5) * res
                d = math.hypot(x - spot[0], z - spot[1])
                if d > limit_m or (best is not None and d >= best[0]):
                    continue
                walked = ev is not None and ev.lived_in(n) > 0
                if not walked and db is not None and planet:
                    try:
                        walked = db.get_state(planet, x, z, int(res)) == CLEAR
                    except Exception:  # noqa: BLE001
                        walked = False
                if walked:
                    best = (d, (x, z))
        return best[1] if best else None

    BUY_M, BUY_AIM_M = 7.0, 5.5          # the server sells within 8 m of any terminal, walls or not;
    BOARD_M, BOARD_AIM_M = 23.0, 19.0    # it boards within 25 m of the shuttle. Readings are whole metres

    def _cells_near(self, points, reach, res, ev, avoid=(), inner=0.0, walked=None):
        """{cell: (surcharge, (x, z), the point it's near)} for every cell within reach of a point.
        walked: how far off a cell he has stood in may be (further than one he'd have to try)."""
        from ...navigation.dstar_lite import world_to_cell
        walked = max(reach, walked or 0.0)
        out, k = {}, int(math.ceil(walked / res)) + 1
        for t in points:
            c = (world_to_cell(t[0], res), world_to_cell(t[1], res))
            for dx in range(-k, k + 1):
                for dz in range(-k, k + 1):
                    n = (c[0] + dx, c[1] + dz)
                    x, z = (n[0] + 0.5) * res, (n[1] + 0.5) * res
                    d = math.hypot(x - t[0], z - t[1])
                    if not inner <= d <= (walked if ev.lived_in(n) > 0 else reach) or any(math.hypot(x - a[0], z - a[1]) < 6.0 for a in avoid):
                        continue
                    # not on the very edge if it can be helped; ground he's never stood on is a guess
                    price = 2.0 * max(0.0, d - (reach - 1.5)) + (0.0 if ev.lived_in(n) > 0 else 40.0)
                    if n not in out or price < out[n][0]:
                        out[n] = (price, (x, z), (float(t[0]), float(t[1])))
        return out

    def _place(self, pos, port, what, avoid=()):
        """
        ((x, z) to stand at, the terminal or shuttle in reach from there): where to buy, so that the
        way there and on to the shuttle is the cheapest by what he knows of the ground; or where to
        board. None without a map or the positions: then the recorded spots, as before.
        24 Dec: Coronet, 117 m round a wall to a terminal and 137 m back, when there is one 5 m behind
        that wall. A place where the server refused (avoid) isn't offered again.
        """
        terms, ship = port.get("terminals"), port.get("transport")
        pl = getattr(self.runner, "planner", None)
        ev = getattr(pl, "evidence", None)
        if ev is None or pos is None or not (terms if what == "buy" else ship):
            return None
        from ...navigation.dstar_lite import world_to_cell
        from ...navigation.reach import costs
        try:
            res, t0 = float(getattr(pl, "resolution", 1.0)), time.time()
            pads = self._cells_near([ship], self.BOARD_AIM_M, res, ev, inner=8.0, walked=self.BOARD_M - 0.5) if ship else {}
            cand = self._cells_near(terms, self.BUY_AIM_M, res, ev, avoid, walked=self.BUY_M - 0.5) \
                if what == "buy" else pads
            if not cand:
                return None
            pts, m = [pos, *(terms if what == "buy" else ()), *([ship] if ship else ())], 60.0
            if hasattr(self.runner, "borrow_map"):
                self.runner.borrow_map(pos, ship or terms[0])
            pl.set_goal(*(ship or terms[0]))
            pl.set_start(*pos)
            pl.initialise()                             # loads what he knows of the ground
            # 24 Dec 21:48, Theed: 59 m over new ground to one terminal looked shorter than his own walk
            # to another, and he spent minutes on it. New ground is as dear here as on the way (Marc: "a
            # known path 99% of the time"), so he only picks it where he knows nothing better.
            pl.known_way = 1.0
            box = tuple(world_to_cell(f(p[i] for p in pts) + s * m, res) for i in (0, 1) for f, s in ((min, -1), (max, 1)))
            here = (world_to_cell(pos[0], res), world_to_cell(pos[1], res))
            there = costs(pl, here, box, cand, extra=300.0, limit=3000.0)
            on = costs(pl, {n: v[0] for n, v in pads.items()}, box, cand, back=True, extra=300.0, limit=3000.0) \
                if what == "buy" and pads else {}
            pl.known_way = None
            best = min(((there[n] + on.get(n, 1e6 if on else 0.0) + v[0], n) for n, v in cand.items() if n in there),
                       default=None)
            if best is None:
                return None
            _price, spot, near = cand[best[1]]
            print(f"[travel] to {what}: ({spot[0]:.1f},{spot[1]:.1f}), {math.hypot(spot[0] - near[0], spot[1] - near[1]):.1f} m "
                  f"from the {'terminal' if what == 'buy' else 'shuttle'} at ({near[0]:.0f},{near[1]:.0f}); costs {there[best[1]]:.0f}"
                  + (f", then {on[best[1]]:.0f} to where he can board" if best[1] in on else "")
                  + ("" if ev.lived_in(best[1]) > 0 else "; new ground") + f" ({time.time() - t0:.1f} s)")
            return spot, near
        except Exception as e:  # noqa: BLE001 - then the recorded spot, as before
            pl.known_way = None
            print(f"[travel] choosing where to {what} failed ({type(e).__name__}: {e}): the recorded spot")
            return None

    def _board_the_old_way(self, pos, port, dest, wait_s, src, plan):
        """Walk to the recorded boarding spot, or to an unmapped pad, and board. (new pos, error, Result
        if the walk itself failed)."""
        # 3. to the shuttle (25 m)
        pos, err = self._go_to(pos, port.get("board"), port.get("to_board"), "board", 12.0)
        if err:
            self._look(err)
            self._anomaly(err, **plan)
            return None, err, Result("failed", err, {**plan, "ticket_bought": True, "anomalies": self.anomalies})
        # 4. board (at an unrecorded port the pad is unmapped and may sit far from the port
        #    point: 22 Nov, Coronet. One /boardShuttle where we stand, then the pad's
        #    Ticket Collector droid - the 30 m ring is the fallback)
        self._left_from = pos
        if port.get("board"):
            new, err = self._board(pos, dest, wait_s)
        else:
            t0 = self.clock()
            if port.get("near_pad"):
                # 24 Dec: we know where its Ticket Collector stands (worked out, not walked): go
                # there first. Not getting there is no failure, the ways below still work.
                pos, err = self._go_to(pos, port["near_pad"], None, "pad", 10.0)
                if err:
                    print(f"[travel] couldn't get to the pad's spot ({err}): boarding from here")
            new, err = self._board_once(dest, pos, "board_try1")
            if err not in (None, "no_ticket", "riding_on_a_pet", "arrived_elsewhere"):
                new, err = self._board_unmapped(dest, new or pos,
                                                max(30.0, wait_s - (self.clock() - t0)), src)
        return new, err, None

    def _go_to(self, pos, spot, route, why, limit_m, stand=None):
        """Stand within limit_m of `spot`: already there, a drive with the navigator (2 Dec),
        then a recorded walk or a short straight line if the drive didn't get there."""
        if spot is None:
            return pos, None
        d = math.hypot(spot[0] - pos[0], spot[1] - pos[1])
        if d <= limit_m:
            return pos, None
        h = self.settings.raw.get("harness", {})
        if h.get("travel_drive", False) and hasattr(self.runner, "navigate"):
            try:
                new, outcome = self._drive(spot, limit_m, why, stand=stand) if stand else \
                    self._drive(spot, limit_m, why)
            except Exception as e:  # noqa: BLE001
                new, outcome = pos, f"crashed: {e}"
            if new is not None:
                pos = new
            if outcome in ("arrived", "landed"):
                return pos, None
            if outcome == "stopped" or self.runner.should_stop():
                return pos, f"{why}_stopped"
            d = math.hypot(spot[0] - pos[0], spot[1] - pos[1])
            if d <= limit_m:
                return pos, None
            print(f"[travel] the drive to the {why} ended {d:.0f} m short ({outcome}): "
                  f"{'the recorded walk' if route else 'a straight walk'} from here")
            route = route[min(range(len(route)), key=lambda i: math.hypot(route[i][0] - pos[0],
                                                                         route[i][1] - pos[1])):] if route else route
        if route:
            outcome, info = self._walk(list(route) + [spot], why)
        elif d <= 40:
            outcome, info = self._walk([spot], why)
        else:
            return pos, f"{why}_too_far"         # no recorded walk and too far to walk blind
        new = info.get("pos") or pos
        if outcome != "arrived" and math.hypot(spot[0] - new[0], spot[1] - new[1]) > limit_m:
            return new, f"{why}_{outcome}"
        return new, None

    def _on_foot(self, state):
        if not getattr(self.runner, "mounted", False):
            return
        c = self.settings.nav
        self.runner.keys.dismount(c.get("dismount_method", "command"), c.get("dismount_command", "/dismount"),
                                  c.get("dismount_key", ""))
        self.sleep(float(c.get("dismount_settle_secs", 2.0)))
        self.runner.store_vehicle()
        self.runner.apply_vehicle(c.get("foot_vehicle", "running"))
        state.set("mounted", False)

    # -- the two commands ------------------------------------------------------------
    def _purchase(self, src_planet, src, dst_planet, dst, tries=3):
        """Type /purchaseTicket until the 'Ticket purchase complete' box shows; click its OK.
        The two planet slots may differ: interplanetary tickets (20 Nov)."""
        cmd = f"/purchaseTicket {src_planet} {cmd_name(src)} {dst_planet} {cmd_name(dst)} single"
        for n in range(tries):
            self.runner.keys.chat(cmd)
            for _ in range(4):
                self.sleep(1.0)
                frame, boxes = self._look("purchase")
                msg = find_text(boxes, "purchase complete", "ticket purchase")
                if msg is not None:
                    self.runner.keys.click(*self._ok_under(boxes, msg, frame.shape))
                    self.sleep(0.6)
                    return True, None
                # 21 Nov (Theed->Coronet re-run): the game crashed after the ticket was
                # bought, so the server already holds it and /purchaseTicket reports the
                # duplicate instead of a purchase box. The held ticket is the requested
                # route itself - treat it as purchased and go on to board.
                hold = find_text(boxes, "already hold a ticket")
                if hold is not None:
                    self.runner.keys.click(*self._ok_under(boxes, hold, frame.shape))
                    self.sleep(0.6)
                    return True, None
                # find_phrase, not find_text: the OCR splits chat lines across boxes, and a
                # whole sentence never sits in a single box (21 Nov board tries)
                # 'far from the terminal', not 'too far ...': the OCR drops the leading words
                # of chat lines, and the match must survive that (21 Nov board tries)
                for phrase in ("far from the terminal", "no location was found", "not enough money",
                               "departure point was not found", "invalid travel route", "inventory is full"):
                    raw = find_phrase(boxes, phrase)
                    if raw is not None:
                        return False, f"{phrase}: {raw}"
            print(f"[travel] no 'Ticket purchase complete' box after try {n + 1}")
        return False, "no_confirmation"

    @staticmethod
    def _ok_under(boxes, msg, shape):
        sx, sy = shape[1] / 2560, shape[0] / 1440
        best = None
        for t, b in boxes:
            if t.strip(" .") in ("ok", "0k", "dk"):
                dy, dx = b[1] - msg[3], (b[0] + b[2]) / 2 - msg[0]
                if 30 * sy < dy < 220 * sy and 0 < dx < 420 * sx and (best is None or dy < best[0]):
                    best = (dy, ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2))
        if best:
            return best[1]
        # 16 Nov screenshot: OK is 214 px right of and 94 px below the message's top-left corner
        return int(msg[0] + 214 * sx), int(msg[1] + 94 * sy)

    _left_from = None               # where this trip's boarding began (run())

    def _landed(self, pos, dest) -> bool:
        """
        Standing at the destination, wherever the last look thought he was. 24 Dec 17:01, the first
        flight to Naboo: the screen was still loading when the 6 s were up, so it said "not boarded"
        and handed on a position in Keren; from there every check for a jump failed, and he spent
        minutes measuring the distance to Keren's own Ticket Collector.
        """
        if pos is None or self._left_from is None:
            return False
        return math.hypot(pos[0] - dest["x"], pos[1] - dest["z"]) < 200 and self._flown(pos, self._left_from, dest)

    @staticmethod
    def _flown(pos, start, dest) -> bool:
        """
        Has the shuttle moved him? A jump of more than 300 m, or, when the other port is close by, out of
        where he stood and to the far end. 25 Dec 01:05: Theed Spaceport to Theed Shuttle B is 230 m. He
        landed, nobody noticed ("no answer: walking a different side of the port"), and he walked all the
        way back to the shuttle he had come from. 18 pairs of ports are that close.
        """
        moved = math.hypot(pos[0] - start[0], pos[1] - start[1])
        if moved > 300:
            return True
        apart = math.hypot(dest["x"] - start[0], dest["z"] - start[1])
        return apart <= 600 and moved > 60 and math.hypot(pos[0] - dest["x"], pos[1] - dest["z"]) < 0.4 * apart

    def _board_once(self, dest, start, tag):
        """One /boardShuttle attempt and the game's verdict. Returns (pos, err): err is None
        once boarded (the position jumped to the destination), 'far_from_the_shuttle' /
        'no_shuttle_nearby' / 'not_boarded' mean still here, and 'no_ticket' /
        'riding_on_a_pet' / 'arrived_elsewhere' are hard stops."""
        here = self._raw_pos()
        if self._landed(here, dest):
            return here, None
        self.runner.keys.chat("/boardShuttle")
        # loading screen, then the HUD comes back somewhere else
        t1 = self.clock()
        while self.clock() - t1 < 25:
            self.sleep(2.0)
            pos = self._raw_pos()
            if pos is not None and self._flown(pos, start, dest):
                if math.hypot(pos[0] - dest["x"], pos[1] - dest["z"]) < 200:
                    return pos, None
                # 24 Dec 21:41: one misread position beside the shuttle was "arrived elsewhere", and the
                # whole try was thrown away with the shuttle a minute off. Two looks have to agree.
                self.sleep(1.0)
                again = self._raw_pos()
                if again is not None and math.hypot(again[0] - pos[0], again[1] - pos[1]) < 30:
                    return again, "arrived_elsewhere"
                continue
            if pos is not None and self.clock() - t1 > 6:
                break                       # still here: not boarded
        frame, boxes = self._look(tag)
        here = self._raw_pos()
        if self._landed(here, dest):            # the loading screen took longer than the look above
            return here, None
        sel = find_text(boxes, "select destination")
        if sel is not None:
            # more than one ticket for this point: pick ours
            row = ticket_row(boxes, sel, dest["name"])
            if row is not None:
                self.runner.keys.click((row[0] + row[2]) // 2, (row[1] + row[3]) // 2)
                self.sleep(0.4)
                self.runner.keys.click(*self._ok_under(boxes, row, frame.shape))
                return self._raw_pos(), "not_boarded"
            print(f"[travel] our ticket ({dest['name']}) isn't among the ones to choose from: "
                  f"{[t for t, b in boxes if b[1] > sel[1] and b[0] < sel[2] + 200][:6]}")
            return self._raw_pos(), "not_boarded"       # (the chat below still shows older answers)
        v = board_verdict(boxes)
        if v is not None:
            return self._raw_pos(), v
        return self._raw_pos(), "not_boarded"

    def _board(self, start, dest, wait_s, on_too_far=None, patience=2):
        """Type /boardShuttle until the position jumps to the destination. Returns (pos, error).
        on_too_far: at an unrecorded port the shuttle pad isn't mapped; if the game says the
        shuttle is out of reach, call it to walk a different side of the port, then retry.
        21 Nov: at an unrecorded port the pad is unmapped, so a plain 'waiting' loop can sit
        out of boarding range for the whole window - after two unanswered tries, walk a
        different side too. The chat scan uses find_phrase: the OCR splits the game's
        'too far from the shuttle to board' across several boxes and find_text missed it
        for 18 tries. 22 Nov: one attempt is _board_once (the ticket-collector follow needs
        it too); the loop's behaviour is unchanged."""
        t0, n, idle = self.clock(), 0, 0
        cur = start
        while self.clock() - t0 < wait_s:
            n += 1
            pos, bad = self._board_once(dest, cur, f"board_try{n}")
            if bad is None:
                return pos, None
            if bad == "arrived_elsewhere":
                return pos, bad
            if bad in ("no_ticket", "riding_on_a_pet"):
                return None, bad
            if bad == "far_from_the_shuttle" and on_too_far is not None:
                print(f"[travel] shuttle out of reach (try {n}): re-approaching the pad")
                on_too_far()
                idle = 0
                cur = self._raw_pos() or cur
                continue
            if bad == "shuttle_not_ready":
                # 29 Nov: "the next shuttle will be ready in N minutes": we're in range and
                # hold a ticket - wait for it (the window is wait_s, default 7 min)
                print(f"[travel] next shuttle not here yet (try {n}): waiting")
                self.sleep(15.0)
                idle = 0
                continue
            if bad == "no_shuttle_nearby" and on_too_far is not None:
                print(f"[travel] no shuttle at the pad yet (try {n}): the pad is unmapped, waiting")
                self.sleep(15.0)
                continue
            idle += 1
            # (patience: 24 Dec 23:45, Coronet, 19.6 m from the shuttle, where it reaches 25: it was on its way,
            # he walked off to another side and it took him in the middle of that)
            if on_too_far is not None and idle >= patience:
                # no error text the OCR matched at all: at an unmapped pad, standing still
                # only waits on our own distance - walk a different side of the port
                print(f"[travel] no answer (try {n}): walking a different side of the port")
                on_too_far()
                idle = 0
                cur = self._raw_pos() or cur
                continue
            print(f"[travel] not boarded yet (try {n}): waiting for the shuttle")
            self.sleep(15.0)
        return None, "shuttle_wait_timeout"

    # -- the ticket collector (22 Nov, Coronet) ------------------------------------
    _bar_exact = None           # the distance on the bar of the last _target_bar(), off the pixels

    def _target_bar(self, label):
        """The game's own target bar (top-right strip; the same read find.py's /tar probe
        uses): the OCR'd text, lowercased. Empty if nothing is targeted or unreadable."""
        import cv2
        frame = self.runner.screen.grab()
        fh, fw = frame.shape[:2]
        x0, y1 = int(fw * 0.74), int(fh * 0.035)
        big = cv2.resize(frame[0:y1, x0:fw], None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
        boxes = sorted(ocr_boxes(self._ocr(), big), key=lambda tb: tb[1][0]) if self._ocr() is not None else []
        text = " ".join(t for t, _ in boxes).lower()
        self._bar_exact = PixelHud.target_of(self.runner, frame)
        d = self._dir()
        d.mkdir(parents=True, exist_ok=True)
        self._step += 1
        cv2.imwrite(str(d / f"{self._step:02d}_{label}_bar.png"), big)
        (d / f"{self._step:02d}_{label}_bar.json").write_text(text)
        return text

    def _target_droid(self, name="Ticket Collector"):
        """/tar <name> until the target bar shows it, turning all the way round
        (/tar only takes what's in view - find.py). True once targeted."""
        for i in range(6):
            self.runner.keys.chat(f"/tar {name}")
            self.sleep(1.2)
            if name.lower() in self._target_bar(f"droid_tar{i}"):
                print(f"[travel] {name} targeted from where we stand")
                return True
            self._turn(60.0)
        return False

    def _turn(self, deg):
        """Turn on the spot. Standing turns are ~42 deg/s (find.py, 16 Nov)."""
        turn_by(self.runner.keys, deg, rate=float(self.settings.nav.get("standing_turn_deg_s", 42.0)),
                facing=getattr(self.runner, "facing", None), sleep=self.sleep)

    def _board_by_bar(self, dest, pos, wait_s):
        """Pad unmapped and out of reach (22 Nov, Coronet: ~70 m NW of the port point):
        triangulate it from the target bar's OWN distance - /tar the pad's Ticket
        Collector, read the strip ("ticket collector (42m)"), walk until the reading
        spots are not in a line, places.locate solves for the pad, walk to it.
        Within boarding range /boardShuttle is the arbiter ('too far' just means the
        shuttle is not at the pad yet). Returns (pos, err); err is None once boarded."""
        if not self._target_droid():
            return self._raw_pos(), "ticket_collector_not_found"
        t0, readings, board_n = self.clock(), [], 0
        while self.clock() - t0 < wait_s:
            pos = self._raw_pos() or pos
            if self._landed(pos, dest):
                return pos, None
            text = self._target_bar(f"bar{board_n}")
            got = parse_target(text, self._bar_exact)
            if got is None or "ticket" not in got[0]:
                # target lost or the bar unreadable: re-target from where we stand
                self.sleep(1.5)
                if not self._target_droid():
                    return self._raw_pos() or pos, "ticket_collector_not_found"
                continue
            name, dist = got
            print(f"[travel] the {name} is {dist} m from ({pos[0]:.0f}, {pos[1]:.0f})")
            if dist <= 8:
                board_n += 1
                p, err = self._board_once(dest, pos, f"bar{board_n}")
                if err is None:
                    return p, None
                if err in ("no_ticket", "riding_on_a_pet", "arrived_elsewhere"):
                    return p, err
                print(f"[travel] not boarded yet ({err}): waiting for the shuttle")
                self.sleep(10.0)
                continue
            if len(readings) < 6:
                readings.append((pos[0], pos[1], dist))
            if len(readings) >= 3 and spread(readings) >= 1.0:
                est = locate(readings)
                print(f"[travel] the pad works out at ({est[0]:.1f}, {est[1]:.1f}), "
                      f"fit {est[2]:.1f} m from {len(readings)} readings: walking there")
                # 2 Dec 22:14: this was a blind straight-line walk (RouteFollower): from the hall
                # it hit the building's wall 18 times (z -4719..-4726) and the window ran out.
                # Drive there with the navigator (D*, the walked/bumped record), like the terminal.
                if self.settings.raw.get("harness", {}).get("travel_drive", False):
                    self._go_to(pos, (round(est[0]), round(est[1])), None, "pad", 6.0)
                else:
                    self._walk([(est[0], est[1])], "the pad's worked-out position")
                readings.clear()          # fresh set from the new spot
            else:
                # a new reading spot: off the line, ~13 m on foot
                self._turn(90.0)
                self.runner.keys.tap("FORWARD", 2.2)
                self.sleep(0.5)
        return self._raw_pos(), "shuttle_wait_timeout"

    def _pilot_follow(self, dest, pos, wait_s):
        """The pad's Ticket Collector droid (22 Nov, Coronet; Prima official guide: the
        silver protocol droid by the travel terminal - its radial gives the shuttle status,
        then the board). /tar + /follow: the game's own follow AI walks the character across
        the plaza to the pad - no D* (the plaza's pillars trap it), no guessed geometry.
        The /boardShuttle answers are the truth: 'too far' means the walk is still going.
        Returns (pos, err); err is None once boarded."""
        if not self._target_droid():
            return self._raw_pos(), "ticket_collector_not_found"
        self.runner.keys.chat("/follow")
        t0 = self.clock()
        last = None
        try:
            while self.clock() - t0 < wait_s:
                self.sleep(20.0)
                pos, err = self._board_once(dest, pos, "follow")
                if err is None:
                    return pos, None
                if err in ("no_ticket", "riding_on_a_pet", "arrived_elsewhere"):
                    return pos, err
                if err != last:
                    print(f"[travel] following the Ticket Collector: {err}")
                last = err
        finally:
            self.runner.keys.chat("/stopfollow")
        return pos, "shuttle_wait_timeout"

    def _board_unmapped(self, dest, pos, wait_s, src):
        """An unrecorded port: the pad isn't mapped and can sit far from the port point
        (22 Nov, Coronet: ~70 m NW, outside the 30 m re-approach ring's reach). Three
        ways, one clock: the pad's own target bar (triangulate and walk to it), then
        the droid's /follow (works when the droid is in view), then the 30 m ring
        (works when the pad is at the port point)."""
        t0 = self.clock()

        def budget():
            return max(30.0, wait_s - (self.clock() - t0))

        new, err = self._board_by_bar(dest, pos, budget())
        if err is None or err in ("no_ticket", "riding_on_a_pet", "arrived_elsewhere"):
            return new, err
        print(f"[travel] the target-bar approach didn't board ({err}): the droid's follow it is")
        new, err = self._pilot_follow(dest, new or pos, budget())
        if err != "ticket_collector_not_found":
            return new, err
        print("[travel] the Ticket Collector isn't targetable from here: the 30 m ring it is")
        ring_n = {"n": 0}

        def ring():
            ring_n["n"] += 1
            self._approach_port(src, 2 + ring_n["n"])

        return self._board(new or pos, dest, budget(), on_too_far=ring)

    def _approach_port(self, point: dict, n: int):
        """Unrecorded port (20 Nov: no recorded terminal walks on a new planet): drive to a
        spot around the port's own point, from a different side on every attempt n — the
        ticket terminal sits inside the building, near the point. Returns the new position."""
        h = self.settings.raw.get("harness", {})
        ang = 0.4 + n * math.pi / 2
        rx = round(point["x"] + 30.0 * math.cos(ang))
        rz = round(point["z"] + 30.0 * math.sin(ang))
        self.runner.keys.chat(h["waypoint_command"].format(x=rx, z=rz, label="route_port"))
        _noted(self.runner, (rx, rz))
        self.sleep(float(h.get("waypoint_settle_s", 1.5)))
        pos0 = self._raw_pos()
        expect = math.hypot(rx - pos0[0], rz - pos0[1]) if pos0 else None
        try:
            outcome = self.runner.navigate(target_name="route_port", expect_dist=expect,
                                           target_xz=(rx, rz), stop_dist=10.0)
        finally:
            self.runner.keys.release_all()
        new = self._raw_pos()
        print(f"[travel] approach {n} of an unrecorded port: {outcome}, now at {new}")
        return new if new is not None else pos0

    # -- the skill ------------------------------------------------------------------
    def run(self, state, to: str, dry_run: bool = False, to_planet: str | None = None,
            have_ticket: bool = False, **_) -> Result:
        h = self.settings.raw.get("harness", {})
        planet = self.settings.planet
        dst_planet = to_planet or planet
        points = self.wp.get(planet, {}).get("travel", [])
        dst_points = self.wp.get(dst_planet, {}).get("travel", []) if dst_planet != planet else points
        if self._dir().exists():
            for f in self._dir().glob("[0-9][0-9]_*"):
                f.unlink()
        self._step, self.anomalies = 0, []
        dest = match_point(dst_points, to)
        if dest is None:
            return Result("failed", "unknown_destination",
                          {"to": to, "planet": dst_planet, "known": [p["name"] for p in dst_points]})
        pos = self._raw_pos()
        if pos is None:
            return Result("failed", "no_position")
        src = nearest_point(points, pos[0], pos[1])
        if src is None:
            return Result("failed", "not_at_a_travel_point", {"pos": pos})
        if src["name"] == dest["name"]:
            return Result("ok", "already_there", {"at": src["name"]})
        inter = dst_planet != planet
        if inter:
            if not src.get("interplanetary"):
                return Result("failed", "port_not_interplanetary",
                              {"from": src["name"], "to_planet": dst_planet,
                               "interplanetary_ports": [p["name"] for p in points if p.get("interplanetary")]})
        port = self.ports.get(planet, {}).get(src["name"], {})
        plan = {"from": src["name"], "to": dest["name"], "from_planet": planet, "to_planet": dst_planet,
                "pos": pos, "port_known": bool(port),
                "command": f"/purchaseTicket {planet} {cmd_name(src['name'])} {dst_planet} {cmd_name(dest['name'])} single"}
        print(f"[travel] {src['name']} ({planet}) -> {dest['name']} ({dst_planet}) "
              f"(standing at {pos}, port {'known' if port else 'NOT recorded'})")
        if dry_run:
            return Result("ok", "dry_run", plan)
        self._on_foot(state)
        self.runner.keys.release_all()
        self.runner.keys.chat("/stopfollow")    # 22 Nov: a crashed run can leave the follow state on
        self.sleep(0.5)

        self._seed_walks(port)
        # 1. to the ticket terminal (8 m) — a recorded spot and walk, or, at an unrecorded
        #    port, drive to the port's own point (the terminal is inside, near it)
        #    21 Nov (Keren): follow whichever recorded walk we stand nearest - the doorway
        #    walk when we came in on foot, the terminal walk when we just got off the shuttle.
        place = None
        if have_ticket and (port.get("board") or port.get("near_pad")):
            pass                                        # nothing to buy: straight to the shuttle
        elif port.get("terminal"):
            route = pick_walk(pos, port.get("to_entrance"), port.get("to_terminal"))
            refused = f"no_sale:{planet}:{src['name']}"
            place = self._place(pos, port, "buy", state.get(refused) or ())
            if place is not None:
                pos, err = self._go_to(pos, place[1], None, "terminal", self.BUY_M, stand=place[0])
                if err:
                    print(f"[travel] didn't get to that place ({err}): the recorded one")
                    place = None
            if place is None:
                pos, err = self._go_to(pos, port.get("terminal"), route, "terminal", 5.0)
            if err:
                # 22 Nov 18:05 (anomaly 20261122_180439): the walk can time out at the
                # kiosk's edge while the bot is still inside the 8 m purchase ring - the
                # ring is the server's real gate, not the 5 m stop distance.
                term = port["terminal"]
                if math.hypot(term[0] - pos[0], term[1] - pos[1]) <= 8.0:
                    print(f"[travel] {err} at the terminal, but within 8 m of it: buying from here")
                else:
                    self._look(err)
                    self._anomaly(err, **plan)
                    return Result("failed", err, {**plan, "anomalies": self.anomalies})
        else:
            d0 = math.hypot(pos[0] - src["x"], pos[1] - src["z"])
            if d0 > 60:
                pos = self._approach_port(src, 0)

        # 2. buy (at an unrecorded port, "too far from the terminal" means: walk a different
        #    side of the port and try again)
        if have_ticket:
            # 29 Nov: the server sells a new ticket on every /purchaseTicket (3 bought, 300 cr,
            # and 3 tickets then meant a "select destination" dialog at boarding)
            print("[travel] ticket already held: not buying another")
            ok, why = True, "have_ticket"
        else:
            ok, why = self._purchase(planet, src["name"], dst_planet, dest["name"])
        if not ok and "far from the terminal" in (why or "") and place is not None:
            print(f"[travel] not sold at {pos}: remembered. To the recorded spot")
            state.set(refused, list(state.get(refused) or []) + [[round(pos[0], 1), round(pos[1], 1)]])
            pos, err = self._go_to(pos, port["terminal"], route, "terminal", 5.0)
            if err is None:
                ok, why = self._purchase(planet, src["name"], dst_planet, dest["name"])
        if not ok and "far from the terminal" in (why or "") and not port.get("terminal"):
            for n in (1, 2):
                pos = self._approach_port(src, n)
                ok, why = self._purchase(planet, src["name"], dst_planet, dest["name"])
                if ok:
                    break
        if not ok:
            self._anomaly("purchase_failed", why=why, **plan)
            return Result("failed", "purchase_failed", {**plan, "why": why, "anomalies": self.anomalies})
        print("[travel] ticket bought" if not have_ticket else "[travel] going to board")
        # 3. to the shuttle (25 m) and 4. board. From the cheapest place within reach of it, if we know
        #    where it lands; the recorded spots are there for when the game says that's too far
        wait_s = float(h.get("shuttle_wait_s", 420))
        ship = self._place(pos, port, "board")
        if ship is not None:
            pos, err = self._go_to(pos, ship[1], None, "shuttle", self.BOARD_M, stand=ship[0])
            if err:
                print(f"[travel] didn't get to that place ({err}): the recorded one")
                ship = None
        if ship is not None:
            self._left_from = pos

            def nearer():
                self._go_to(self._raw_pos() or pos, port.get("board") or port.get("near_pad"),
                            port.get("to_board"), "board", 12.0)
            in_reach = ship[1] and math.hypot(ship[1][0] - pos[0], ship[1][1] - pos[1]) <= self.BOARD_M
            new, err = self._board(pos, dest, wait_s, on_too_far=nearer, patience=6 if in_reach else 2)
        else:
            new, err, res = self._board_the_old_way(pos, port, dest, wait_s, src, plan)
            if res is not None:
                return res
        if err:
            self._anomaly("board_" + err, **plan)
            return Result("failed", "board_" + err, {**plan, "ticket_bought": True, "anomalies": self.anomalies})
        gate = getattr(self.runner, "coord_gate", None)
        if gate is not None and hasattr(gate, "reset"):
            gate.reset()
        state.set_position(dst_planet, new[0], new[1])
        if inter:
            save_planet(dst_planet)
        state.set("travel_point", dest["name"])
        print(f"[travel] arrived at {dest['name']} ({dst_planet}) {new}")
        return Result("ok", "", {**plan, "arrived": new})
