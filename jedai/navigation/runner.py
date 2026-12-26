"""
NavigationRunner: wires vision, keys, grid map and the Navigator together and
runs the interactive "drive to a waypoint" loop. (Was SWGMasterNavigator.)
"""

from __future__ import annotations

import math
from collections import deque
from difflib import SequenceMatcher
import os
import sys
import threading
import time

from ..control.channel import CommandChannel
from ..control.keys import KeyClient, kill_pressed, load_turn_cal, load_turn_keys, save_turn_keys
from ..perception import blips, chat_box, target
from ..perception.health import Hurt, bars
from .flee import Alarm, Dangers, Wary, way_back
from ..perception.pixel_font import PixelHud
from ..perception.depth_columns import column_rays
from ..perception.depth_model import DepthModel
from ..perception.screen import Screen
from ..perception.text import fuzzy_match, repair_extra_digit
from .depth_hints import DepthHints
from .dstar_lite import DStarLite
from .grid_db import BLOCKED, CLEAR, NavDatabase
from .mouselook import MouseLook
from .navigator import Navigator
from .reading_filter import DistanceGate, MotionGate
from .recorder import RunRecorder
from .target_estimator import Exact, TargetEstimator
from .velocity import VelocityTracker

MAP_EDGE_M = 8192.0        # every planet runs from -8192 to 8192


def _rate_from_sectors(pts):
    """Turn rate from [(seconds turned, degrees swept)] read off an 8-position arrow: the middle of
    the rates whose straight line stays within half a sector of every reading (a least-squares line
    is twice as far off: the errors are steps, not noise)."""
    import numpy as np
    t, v = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
    guess = float(np.polyfit(t, v, 1)[0])
    if abs(guess) < 5.0:
        return guess
    rates = np.linspace(0.75 * guess, 1.25 * guess, 201)[:, None, None]
    start = np.linspace(-22.5, 22.5, 46)[None, :, None]
    over = np.clip(np.abs(rates * t + start - v) - 22.5, 0.0, None).sum(-1).min(1)
    return float(rates[over <= over.min() + 1e-6].mean())


class _ChatJob(threading.Thread):
    """One look at the chat window, read while he drives on."""

    def __init__(self, runner, frame):
        super().__init__(name="chat-ocr", daemon=True)
        self.runner, self.frame, self.lines = runner, frame, []

    def run(self):
        try:
            self.lines = self.runner.chat_lines(self.frame)
        except Exception as e:  # noqa: BLE001 - no chat this time
            print(f"\n[chat] not read: {type(e).__name__}: {e}")
        finally:
            self.frame = None


class NavigationRunner:
    def __init__(self, settings, hud=None, keys=None, screen=None, db=None):
        """hud/keys/screen/db can be injected for testing."""
        self.s = settings
        self.cfg = settings.nav
        self.planet = settings.planet

        if hud is None:
            from ..perception.hud import HudReader
            print("--- Initialising Vision Systems ---")
            hud = HudReader.from_settings(settings)
        self.hud = hud
        self.screen = screen or Screen.from_settings(settings)
        self.keys = keys or KeyClient(CommandChannel(settings.path("command_file")), turn_keys=load_turn_keys(settings))

        self._use_turn_rate(load_turn_cal(settings))
        self.mouse_look = MouseLook(self, self.cfg)

        self.vehicle_speeds = settings.load_vehicles()
        print(f"   Loaded speed config for: {list(self.vehicle_speeds)}")
        self.vel_tracker = VelocityTracker()
        self.current_vehicle = None
        self.max_speed = 16.0
        self.mounted = False
        # 22 Nov (note s9): a disabled vehicle is gone for good. Timestamp (or None) of the
        # moment we found out the vehicle never comes: the Mount skill persists it to the
        # world state, can_mount() refuses it, and store_vehicle() stops pressing its key.
        self.vehicle_disabled = None
        # what the game answered the last mount attempt (see _classify_mount_reply)
        self.last_mount_reply = None
        self._slow_since = None
        self.apply_vehicle(self.cfg["default_vehicle"])

        db_path = settings.path("nav_db")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = db or NavDatabase(str(db_path), resolution=int(settings.planner.get("resolution_m", 5)))
        self.base_planet = self.planet
        self.area = None                    # problem area whose layer we're mapping, or None
        # 21 Nov: depth hints (Depth Anything -> "looks open / looks blocked" nudges for D*'s
        # untested cells). Off unless depth_hints.enabled; turns itself off if the model won't load.
        dh = dict(settings.raw.get("depth_hints", {}) or {})
        self.depth_cfg = dh
        self.depth_hints = DepthHints(self.db.res, dh) if dh.get("enabled") else None
        # 27 Nov: the vision map (docs/VISION_NAV_PLAN.md step 5). The bot's own occupancy map from
        # first-person metric depth; it takes the planner's hints slot, so depth hints go off.
        # Off unless vision.enabled; turns itself off (logged) if it can't start or errors.
        self.vision_cfg = dict(settings.raw.get("vision", {}) or {})
        self.vision = None
        self._vision_t_log = 0.0
        self._vision_poses = []
        self._vision_track = deque(maxlen=40)    # (time, pos) while moving, for the heading
        self._yaw = None                         # 28 Nov: visual heading tracker (vision on only)
        self._wp_xz = None                       # where the HUD waypoint really is (compass)
        self._wp_cands = []
        self._scans = []                         # where this run looked round
        if self.vision_cfg.get("enabled"):
            try:
                from .vision_map import VisionMapper
                self.vision = VisionMapper.from_settings(settings, d_res=float(self.db.res))
                self.depth_hints = None
                print(f"[runner] vision map ON: {self.vision_cfg.get('backend')} "
                      f"(scale {self.vision_cfg.get('scale', 1.0)})")
                self._start_heading_tracker(settings)
            except Exception as e:  # noqa: BLE001 - e.g. no data/vision/camera.json yet
                print(f"[runner] vision map OFF, can't start: {type(e).__name__}: {e}")
                self.vision = None
        self.depth_model = None
        self._depth_t = 0.0
        self._depth_expire_t = 0.0
        self._depth_log_t = 0.0
        self._depth_frames = 0
        self.planner = self._make_planner(self.planet, prior=True)
        self.planner_active = False
        self.navigator = Navigator(self, self.cfg)
        print(f"[runner] variant: {'NAVMESH PRIOR' if self.planner.prior else 'navmesh-free'}")

        self.target_name = ""
        self.last_valid_dist = 99999
        self.min_dist_seen = 99999
        self.close_read_count = 0
        self.player = (None, None, None)   # last accepted (x, y, z)
        # Drop readings that would need the bot to move faster than its vehicle
        self.coord_gate = MotionGate(self.cfg["max_coord_jump"] / 5.0, lambda: self.max_speed,
                                     clock=lambda: time.time())
        # Distance misreads are systematic (887 -> 8987 several times in a row),
        # so a jump is only believed once it has held for 8 s with nothing
        # plausible in between.
        self.dist_gate = DistanceGate(clock=lambda: time.time())
        self.rejected_dists = 0
        self.rec = RunRecorder(None, enabled=False)   # replaced per run in navigate()
        self.last_raw_coords = None
        self.last_raw_dist = None

    # =========================================================================
    def _navmesh_prior(self, p):
        """
        Two variants, one switch (planner.navmesh_prior):
          false (default) - navmesh-free: the bot only knows what it has seen.
          true            - Core3 navmesh maps (data/navmesh_priors) price
                            unexplored cells. For comparison runs only.
        Either way the navmesh is still used offline to grade the vision model.
        """
        if not p.get("navmesh_prior", False):
            return None
        from .navmesh import PriorIndex
        idx = PriorIndex(p.get("navmesh_prior_dir", "data/navmesh_priors"))
        if not idx.maps.get(self.planet):
            print(f"[runner] navmesh_prior on, but no maps for {self.planet}: running navmesh-free")
            return None
        planet = self.planet
        return lambda wx, wz: idx.fraction(planet, wx, wz)

    def should_stop(self) -> bool:
        return kill_pressed(self.s.kill_key, self.s)

    def apply_vehicle(self, key):
        cfg = self.vehicle_speeds.get(key) or self.vehicle_speeds.get("swoop", {"max": 16.0})
        self.current_vehicle = key
        self.max_speed = cfg["max"]
        self.mounted = key not in self.cfg["on_foot_vehicles"]
        self.vel_tracker.reset()
        mode = "mounted: maps clear only" if self.mounted else "on foot: maps clear + blocked"
        print(f"   🏍  Vehicle: {key} | max: {self.max_speed} m/s | {mode}")

    def dismount(self):
        """Get off the vehicle and switch to the on-foot profile (mapping on)."""
        c = self.cfg
        print("\n🚶 Dismounting...")
        self.rec.event("dismount", pos=self.player[::2])
        self._slow_since = None
        self.keys.stop_movement()
        self.keys.dismount(c["dismount_method"], c.get("dismount_command", "/dismount"),
                           c.get("dismount_key", ""))
        time.sleep(c["dismount_settle_secs"])
        self.store_vehicle()
        self.apply_vehicle(c["foot_vehicle"])
        self.navigator.after_dismount()

    def store_vehicle(self):
        """Put the vehicle away after getting off (Marc: it must be stored, not
        left standing). Pressing the vehicle's toolbar key again stores it."""
        h = self.s.raw.get("harness", {})
        if self.vehicle_disabled is not None:
            return                       # nothing to store: the vehicle never came out
        key = h.get("store_key", h.get("mount_key", ""))
        if not key:
            return
        self.keys.press(key)
        time.sleep(float(h.get("store_settle_s", 1.5)))

    def _make_planner(self, planet: str, prior: bool = False):
        p = self.s.planner
        planner = DStarLite(self.db, planet,
                         resolution=self.db.res,
                         cost_suspect=p.get("cost_suspect", 15.0),
                         bound_margin_m=p.get("bound_margin_m", 150.0),
                         cost_clear=p["cost_clear"],
                         cost_unexplored=p["cost_unexplored"],
                         search_radius_m=p["search_radius_m"],
                         goal_reach_m=p["goal_reach_m"],
                         cost_near_blocked=p.get("cost_near_blocked", 10.0),
                         prior=self._navmesh_prior(p) if prior else None,
                         cost_prior_blocked=p.get("cost_prior_blocked", 30.0),
                         hole_relax_m=p.get("hole_relax_m", 30.0))
        planner.cost_slow_max = float(p.get("cost_slow_max", 8.0))
        # depth hints only on the main map: an area layer maps a problem spot from scratch
        if prior and getattr(self, "vision", None) is not None:
            planner.hints = self.vision.layer
        elif prior and getattr(self, "depth_hints", None) is not None:
            planner.hints = self.depth_hints
        # 2 Dec (Marc): price moves from evidence (fails / passes by direction, vision votes),
        # capped, never a wall. Kept per planet in the nav DB (nav_moves).
        me = dict(p.get("move_evidence", {}) or {})
        if me.get("enabled", False) and planner.prior is None:      # (navmesh comparison runs: old pricing)
            from .move_evidence import MoveEvidence
            cache = self.__dict__.setdefault("_move_evidence", {})
            if planet not in cache:
                cache[planet] = MoveEvidence(self.db, planet, self.db.res)
            planner.evidence = cache[planet]
            for k in planner.ev:
                if k in me:
                    planner.ev[k] = float(me[k])
            if me.get("pricing") == "measured":
                from .step_price import StepPrice
                planner.steps = StepPrice(change=me.get("prices"))
                self.dangers = Dangers(self.db, planet)
                planner.danger = self._danger_cells()
            if "ceiling_m" in me:      # metres of walked ground -> cost (cost_clear per cell)
                planner.ev["ceiling"] = float(me["ceiling_m"]) / float(self.db.res) * float(p["cost_clear"])
            if getattr(planner.hints, "track_votes", None) is not None and getattr(self, "vision", None) is not None:
                planner.hints.track_votes = True
        return planner

    def borrow_map(self, *spots) -> int:
        """
        24 Dec (Marc: "seems silly doing slow exploration when it previously navigated there"): 15 of 16
        starports are one building. Near a port, what he learned in the same building elsewhere counts
        as ground he knows (twins.py), until he finds out otherwise here. Returns how many cells.
        """
        ev = getattr(self.planner, "evidence", None)
        spots = [p for p in spots if p is not None]
        if ev is None or not spots or not hasattr(ev, "lend") or float(self.planner.ev.get("twin_wall", 0.0)) <= 0.0:
            return 0
        from ..data import load_travel_ports
        from .twins import _spots, borrowed
        try:
            ports, near = load_travel_ports(), []
            for name, e in ports.get(self.base_planet, {}).items():
                at = _spots(e)
                if at is not None and min(math.dist(at[1], p) for p in spots) <= 120.0:
                    near.append((name, e))
            key = (self.base_planet, *sorted(n for n, _e in near))
            if key == getattr(self, "_borrowed", None):
                return len(ev.twin)
            walked, bumped, names = set(), set(), []
            for _name, e in near:
                w, b, n = borrowed(self.db, self.base_planet, e, ports, float(self.db.res))
                walked, bumped, names = walked | w, bumped | b, names + n
            ev.lend(walked, bumped - walked)
            self._borrowed = key
            if names:
                print(f"[map] {', '.join(key[1:])} is the same building as {', '.join(dict.fromkeys(names))}: "
                      f"{len(ev.twin)} cells he knows from there")
            return len(ev.twin)
        except Exception as e:  # noqa: BLE001 - then he explores it, as before
            print(f"[map] no map from another port ({type(e).__name__}: {e})")
            return 0

    # -- problem areas: "stuck in a box" ------------------------------------
    # Marc, 7 Nov: when the bot believes it's boxed in, flag it, and instead
    # of stopping carry on with a separate D* layer that maps that area from
    # scratch (the main map there may be wrong: a bridge over a path looks
    # like one 2D cell that is both clear and blocked). The area is reviewed
    # later (scripts/review_areas.py) and a decision made.

    def _switch_layer(self, planet_key: str, pos):
        self.planet = planet_key
        self.planner = self._make_planner(planet_key, prior=(planet_key == self.base_planet))
        self.planner_active = False
        nav = self.navigator
        nav.after_dismount()                       # fresh stuck detection
        nav._stuck_hist.clear()
        if nav._goal_xy is not None and pos is not None:
            nav._set_target(nav._goal_xy[0], nav._goal_xy[1], nav._est_dist_at_last, pos)

    def set_base_planet(self, planet: str, pos):
        """21 Nov: settings.planet was stale (the character was moved by hand, and the bot only
        persists the planet after its OWN interplanetary flight). The corrected planet becomes
        the base planet: a plain layer would lose the navmesh prior."""
        self.base_planet = planet
        self._switch_layer(planet, pos)

    def enter_area_layer(self, pos) -> bool:
        """Boxed in: switch to (or create) this area's own layer. False if already in one."""
        if self.area is not None or pos is None:
            return False
        c = self.cfg
        height = self.player[1]
        a = self.db.find_area(self.base_planet, pos[0], pos[1])
        if a is None:
            aid = self.db.add_area(self.base_planet, pos[0], pos[1], c.get("area_radius_m", 120.0), height,
                                   f"boxed in at ({pos[0]:.0f},{pos[1]:.0f}) height {height}\n")
            a = {"id": aid, "cx": pos[0], "cz": pos[1], "radius": c.get("area_radius_m", 120.0)}
            print(f"\n🚩 [AREA {aid}] Boxed in at ({pos[0]:.0f},{pos[1]:.0f}): flagged for review, "
                  f"mapping it on its own layer")
        else:
            self.db.note_area(a["id"], f"boxed in again at ({pos[0]:.0f},{pos[1]:.0f}) height {height}", visit=True)
            print(f"\n🚩 [AREA {a['id']}] Boxed in again: using its layer")
        self.area = a
        self.rec.event("area_enter", area=a["id"], pos=pos, height=height)
        layer = f"{self.base_planet}@area{a['id']}"
        # 7 Nov: the layer kept the walls from the last visit, the start was
        # sealed in, and there was no route at all. A boxed-in layer is meant
        # to map the place afresh, so forget the old cells first.
        n = self.db.clear_layer(layer)
        if n:
            print(f"   (area {a['id']}: forgot {n} cells from the last visit, mapping it afresh)")
            self.rec.event("area_reset", area=a["id"], cells=n)
        self._switch_layer(layer, pos)
        return True

    def leave_area_layer(self, pos, why: str):
        a, self.area = self.area, None
        self.db.note_area(a["id"], why)
        self.rec.event("area_leave", area=a["id"], pos=pos, why=why)
        print(f"\n🏳️  [AREA {a['id']}] {why}: back on the main map")
        self._switch_layer(self.base_planet, pos)

    def _wait_for_vehicle(self, mark, h):
        """
        Outside cities the vehicle takes ~15 s to arrive after F1 (Marc, 7 Nov);
        in a city it's there at once. Watch the chat for a countdown ("... 15
        seconds") and wait that long; with no countdown in the first few
        seconds, carry on after mount_settle_s. If chat can't be read at all,
        wait the full vehicle_call_delay_s to be safe.
        """
        import re
        settle = float(h.get("mount_settle_s", 3.0))
        full = float(h.get("vehicle_call_delay_s", 16.0))
        if self.chatlog is None and not self.chat_lines():
            print(f"   (no chat to read: waiting {full:.0f} s for the vehicle)")
            time.sleep(full)
            return
        t0 = time.time()
        while time.time() - t0 < max(settle, 3.0):
            time.sleep(0.7)
            for ln in self.chat_since(mark):
                m = re.search(r"(\d+)\s*sec", ln)
                if m and ("vehicle" in ln or "call" in ln or "arriv" in ln or "ready" in ln
                          or "generat" in ln or "wait" in ln):
                    wait = min(float(m.group(1)) + 1.5, 40.0) - (time.time() - t0)
                    print(f"   vehicle on its way: '{ln[:60]}' -> waiting {max(0, wait):.0f} s")
                    self.rec.event("vehicle_wait", line=ln, wait=wait)
                    time.sleep(max(0.0, wait))
                    return
        # no countdown seen: in a city, or the message was missed
        self.rec.event("vehicle_wait", line=None, wait=settle)

    def can_mount(self) -> bool:
        # 22 Nov: a disabled vehicle is gone for good (note s9) - never press its key again.
        return bool(self.s.raw.get("harness", {}).get("mount_key")) and self.vehicle_disabled is None

    def _classify_mount_reply(self, lines) -> str:
        """
        What the game answered a mount attempt (22 Nov: a disabled swoop answers
        with NOTHING, and the bot rode 'mounted' at foot pace for 4.5 minutes until
        a krahb killed it).
        'countdown'  - the vehicle is on its way ("... 15 seconds"): working.
        'disabled'   - the game says the vehicle is disabled/broken: gone for good.
        'indoor'     - "You can only unpack vehicles while Outside": not disabled,
                       just indoors; the vehicle is not out, so the bot is on foot.
        'no_reply'   - silence: on Core3 that is the signature of a disabled vehicle,
                       but the chat can also be unreadable - the speed check in the
                       main loop is the arbiter (see _mount_unconfirmed).
        'other'      - some other message: assume the best, the speed check decides.
        """
        import re
        joined = " | ".join(lines).lower()
        if re.search(r"\d+\s*sec", joined):
            return "countdown"
        if any(p in joined for p in self.cfg.get("disabled_vehicle_patterns",
                                                ["disabled", "no longer functional", "broken down"])):
            return "disabled"
        if "can only unpack" in joined:
            return "indoor"
        if not lines:
            return "no_reply"
        return "other"

    def mount(self):
        """Call the vehicle and get on (F1, /tar spe, /mount from harness settings)."""
        h = self.s.raw.get("harness", {})
        if self.vehicle_disabled is not None:
            print("\n🏍️  Mount skipped: the vehicle is disabled (gone for good - destroy it via the datapad)")
            self.apply_vehicle(self.cfg.get("foot_vehicle", "running"))
            return
        print("\n🏍️  Mounting...")
        self.rec.event("mount", pos=self.player[::2])
        self._slow_since = None
        self.keys.stop_movement()
        mark = self.chat_mark()
        self.keys.press(h["mount_key"])
        self._wait_for_vehicle(mark, h)
        for cmd in h.get("mount_commands", []):
            self.keys.chat(cmd)
            time.sleep(float(h.get("mount_command_gap_s", 1.0)))
        # 22 Nov (note s9): never assume the mount worked - the game's answer picks
        # the profile. The speed check in the main loop confirms it while moving.
        self.last_mount_reply = self._classify_mount_reply(self.chat_since(mark))
        if self.last_mount_reply == "disabled":
            self.vehicle_disabled = time.time()
            self.rec.event("vehicle_disabled", reply="disabled", pos=self.player[::2])
            print("\n⚠️  The game says the vehicle is disabled - it's gone for good (note s9). On foot.")
            self.apply_vehicle(self.cfg.get("foot_vehicle", "running"))
            return
        if self.last_mount_reply == "indoor":
            # inside: F1 was refused, the vehicle is not out, the bot is on foot
            self.rec.event("mount_indoor", pos=self.player[::2])
            print("\n[NAV] F1 refused indoors - on foot until outside")
            self.apply_vehicle(self.cfg.get("foot_vehicle", "running"))
            self.navigator.after_dismount()
            self.navigator._stuck_hist.clear()
            return
        self.apply_vehicle(self.cfg.get("default_vehicle", "swoop"))
        self.navigator.after_dismount()      # same reset: fresh stuck detection
        # FIX (7 Nov): the old stuck points stayed in the history, so one bump
        # after remounting counted as "stuck twice" and it got straight off
        # again (mount, 10 s, dismount; three times in 2 min)
        self.navigator._stuck_hist.clear()

    def _mount_speed_check(self, spd: float) -> bool:
        """
        22 Nov (note s9): never assume a mount worked. While "mounted", steady movement
        at foot pace (above a standing still, below the foot vehicle's max) for
        mount_confirm_s straight means the bot is ON FOOT: the vehicle never came out.
        Flips to the foot profile (and marks the vehicle disabled when the mount
        attempt got no chat reply). Returns True if it flipped.
        """
        if not self.mounted:
            return False
        foot_max = float((self.vehicle_speeds.get(self.cfg.get("foot_vehicle", "running")) or {}).get("max", 5.8))
        now = time.time()
        if 0.5 < spd <= foot_max:
            if self._slow_since is None:
                self._slow_since = now
            elif now - self._slow_since >= float(self.cfg.get("mount_confirm_s", 10.0)):
                self._mount_unconfirmed(spd)
                return True
        elif spd > foot_max:
            self._slow_since = None      # genuinely fast: a real vehicle
        return False

    def _mount_unconfirmed(self, spd: float):
        """
        A "mounted" bot moving at foot pace for mount_confirm_s straight is not on
        the vehicle (22 Nov, note s9): the vehicle never came out. Switch to the
        foot profile, and - if the last mount attempt got NO chat reply - mark the
        vehicle disabled (on Core3 a vehicle that never answers is gone for good):
        can_mount() will refuse it and the datapad destroys it.
        """
        reply = self.last_mount_reply
        self._slow_since = None
        print(f"\n⚠️  Mount unconfirmed: {float(self.cfg.get('mount_confirm_s', 10.0)):.0f} s at foot pace "
              f"({spd:.1f} m/s; reply: {reply or 'none recorded'}) - on foot, not the vehicle")
        self.rec.event("mount_unconfirmed", pos=self.player[::2], reply=reply, speed=spd)
        self.apply_vehicle(self.cfg.get("foot_vehicle", "running"))
        if reply in (None, "no_reply") and self.vehicle_disabled is None:
            self.vehicle_disabled = time.time()
            self.rec.event("vehicle_disabled", reply=reply, pos=self.player[::2])
            print("   The vehicle never came out: marking it DISABLED (permanent - destroy it via the datapad)")

    _chat_base = None
    _chat_t = 0.0
    _clone_check_t = 0.0
    _clone_check_ans = False
    chatlog = None

    # -- chat: the client's own log file when /logChat is on, OCR otherwise --
    def open_chatlog(self):
        """Find this character's chat log and make sure /logChat is on (ensure_chatlog)."""
        from ..perception.chatlog import ChatLog, find_chatlog
        pattern = self.s.raw.get("harness", {}).get("chatlog_glob")
        path = find_chatlog(pattern) if pattern else None
        if path is None:
            print("[chat] no chat log file found: reading the chat window with OCR")
        else:
            self.chatlog = ChatLog(path)
            print(f"[chat] log file {path}")
        self.ensure_chatlog(force=True)
        return self.chatlog

    # /logChat is a toggle with no way to ask its state, so the watcher types
    # it and reads the answer. 8 Nov screenshot: the answer in the chat window
    # was "Chat logging ON / Current chat log file size: 3 KB" and the file
    # had just grown: switching ON writes that header to the file at once.
    # (My 7 Nov reading, "the file only grows when logging goes OFF", was
    # backwards and left logging off for the whole 8 Nov run.) So:
    #   chat window says ON/OFF -> believe it;
    #   unreadable -> file grew = now ON, didn't grow = now OFF.
    def _chatlog_state_path(self):
        from pathlib import Path
        return Path(__file__).resolve().parents[2] / "data" / "live" / "chatlog_state.json"

    def chat_flush(self) -> bool | None:
        """Leave chat logging ON (toggle, read the answer, toggle again if it said OFF)."""
        if self.chatlog is None:
            return None
        for attempt in range(3):
            now = self._toggle_logchat()
            if now == "on":
                self._save_chat_state(True)
                return True
            if now is None:
                self._chat_anomaly("logchat_no_answer")
                return None
            # it was on and that switched it off: again
        self._chat_anomaly("logchat_stays_off")
        self._save_chat_state(False)
        return False

    def _save_chat_state(self, on):
        import json
        sp = self._chatlog_state_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"on": on, "checked": time.time()}))

    def ensure_chatlog(self, force: bool = False) -> bool | None:
        """
        Make sure /logChat is ON: at start (unless another harness process
        checked in the last chatlog_trust_s) and every chatlog_check_min.
        """
        import json
        h = self.s.raw.get("harness", {})
        if not h.get("chatlog_watch", True) or self.chatlog is None:
            return None
        try:
            st = json.loads(self._chatlog_state_path().read_text())
        except Exception:
            st = {}
        age = time.time() - float(st.get("checked", 0))
        limit = float(h.get("chatlog_trust_s", 120)) if force else float(h.get("chatlog_check_min", 10)) * 60
        if st.get("on") and age < limit:
            return True
        ok = self.chat_flush()
        print("[chat] chat logging is ON" if ok else f"[chat] chat logging state: {ok} (see data/live/anomalies)")
        return ok

    def _toggle_logchat(self):
        """Type /logChat once. Returns the state it left: 'on', 'off' or None."""
        size0 = os.path.getsize(self.chatlog.path) if os.path.exists(self.chatlog.path) else 0
        self.keys.chat("/logChat")
        grew = False
        t0 = time.time()
        while time.time() - t0 < 2.5:
            time.sleep(0.25)
            if os.path.exists(self.chatlog.path) and os.path.getsize(self.chatlog.path) > size0:
                grew = True
                break
        by_file = "on" if grew else "off"
        by_eye = self._logchat_answer_on_screen()
        if by_eye is None:
            return by_file
        if by_eye != by_file:
            print(f"[chat] /logChat: chat window says {by_eye}, file says {by_file}; going with the window")
            self._chat_anomaly("logchat_file_vs_screen")
        return by_eye

    def _logchat_answer_on_screen(self):
        """The newest 'Chat logging ON/OFF' in the chat window (enlarged OCR), or None."""
        import re
        try:
            import cv2
            from ..perception.tiles import region_box
            region = self.s.raw.get("harness", {}).get("screen_regions", {}).get("chat")
            ocr = getattr(getattr(self.hud, "waypoint_reader", None), "ocr", None)
            if region is None or ocr is None:
                return None
            frame = self.screen.grab()
            h, w = frame.shape[:2]
            x0, y0, x1, y1 = region_box(w, h, region)
            y0 = y1 - (y1 - y0) // 3                 # the newest lines are at the bottom
            crop = cv2.resize(frame[y0:y1, x0:x1], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            res = ocr.readtext(crop, detail=1, paragraph=False)
        except Exception:
            return None
        hits = []
        for box, text, _ in res:
            m = re.search(r"logg?ing\s*(on|0n|off|0ff|of)\b", text.lower())
            if m:
                hits.append((max(p[1] for p in box), "on" if m.group(1) in ("on", "0n") else "off"))
        return max(hits)[1] if hits else None

    def _chat_anomaly(self, reason: str):
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parents[2] / "data" / "live" / "anomalies"
        stamp = time.strftime("%Y%m%d_%H%M%S")
        d = root / f"{stamp}_chatlog_{reason}"
        d.mkdir(parents=True, exist_ok=True)
        try:
            import cv2
            cv2.imwrite(str(d / "screen.jpg"), self.screen.grab(), [cv2.IMWRITE_JPEG_QUALITY, 85])
        except Exception:
            pass
        rec = {"time": stamp, "skill": "chatlog_watch", "reason": reason, "dir": str(d),
               "chat_ocr": self.chat_lines()}
        (d / "anomaly.json").write_text(json.dumps(rec, indent=1))
        with open(root / "index.jsonl", "a") as fh:
            fh.write(json.dumps(rec) + "\n")

    def chat_mark(self):
        """A point in the chat to compare against later (chat_since)."""
        return ("both", self.chatlog.mark() if self.chatlog is not None else None, self.chat_lines())

    def chat_since(self, mark) -> list[str]:
        """
        Chat messages that appeared after `mark`: the log file's (exact, but
        the client may not have flushed it yet) plus the chat window's (OCR,
        but there now).
        """
        from ..perception.chat import new_lines
        _, log_mark, ocr_base = mark
        out = []
        if self.chatlog is not None and log_mark is not None:
            out = self.chatlog.since(log_mark)
        for ln in new_lines(ocr_base, self.chat_lines()):
            if ln not in out:
                out.append(ln)
        return out

    def _chat_watch(self, frame):
        """New chat lines -> 'dead' / 'down' / 'attacked' / None (logged)."""
        from ..perception.chat import classify, fresh_window
        # The log file isn't live (written only at /logChat OFF), so combat
        # is spotted by OCR of the chat window every chat_watch_s.
        every = float(self.cfg.get("chat_watch_s", 6.0))
        job = self._chat_job
        if job is not None:
            if job.is_alive():
                return None
            self._chat_job, lines = None, job.lines
        elif every <= 0 or time.time() - self._chat_t < every:
            return None
        else:
            self._chat_t = time.time()
            if getattr(getattr(getattr(self, "hud", None), "waypoint_reader", None), "ocr", None) is not None:
                # 25 Dec: reading the chat took 1.2 to 1.8 s, every 6 s, and that long he ran on without looking
                self._chat_job = _ChatJob(self, frame)
                self._chat_job.start()
                return None
            lines = self.chat_lines(frame)
        if not lines:
            return None
        base, self._chat_base = self._chat_base, lines
        if base is None:
            return None
        fresh = fresh_window(base, lines, int(self.cfg.get("chat_fresh_bottom", 2)))
        if not fresh:
            return None
        self.rec.event("chat", lines=fresh)
        kind = classify(fresh)
        if kind == "dead" and not self._clone_window_up(frame):
            # 16 Nov: old "slain / clone activation" lines from earlier deaths were
            # still in the chat window, re-read slightly differently, and the walk
            # was stopped as "dead" with the character alive. Dead only counts when
            # the CLONE ACTIVATED window is actually on screen.
            self.rec.event("dead_false_alarm", lines=fresh[-4:], pos=self.player[::2])
            print("\n[chat] 'slain' in chat but no clone window: old lines, carrying on")
            kind = None
        if kind:
            self.rec.event(kind, frame=frame, lines=fresh[-4:], pos=self.player[::2])
            if kind != "dead":
                print(f"\n⚔️  {kind}: {fresh[-1][:70]}")
        return kind

    _chat_job = None                # the chat being read, beside the driving

    def _clone_window_up(self, frame, wait: float | None = None, sure: bool = False) -> bool:
        """Is the CLONE ACTIVATED window on screen? (one full-frame OCR pass; only on a
        suspected death). 22 Nov v13: at most one pass per 60 s, answer cached -
        v10's stale "slain" lines fired it on 109 consecutive chat passes, each a
        multi-second EasyOCR stall in the middle of steering."""
        wait = float(self.cfg.get("clone_check_s", 60.0)) if wait is None else wait
        now = time.time()
        if now - self._clone_check_t < wait:
            return self._clone_check_ans
        try:
            from ..harness.skills.datapad import ocr_boxes
            from ..harness.skills.recover import clone_window
            ocr = getattr(getattr(self.hud, "waypoint_reader", None), "ocr", None)
            if ocr is None:
                return not sure                   # can't check: believe the chat, as before
            ans = clone_window(ocr_boxes(ocr, frame)) is not None
        except Exception:
            return not sure
        self._clone_check_t, self._clone_check_ans = now, ans
        return ans

    def chat_lines(self, frame=None) -> list[str]:
        """OCR the chat window (harness.screen_regions.chat)."""
        from ..perception.chat import read_chat_lines
        region = self.s.raw.get("harness", {}).get("screen_regions", {}).get("chat")
        ocr = getattr(getattr(self.hud, "waypoint_reader", None), "ocr", None)
        if region is None or ocr is None:
            return []
        return read_chat_lines(self.screen.grab() if frame is None else frame, ocr, region)

    def shutdown(self):
        self.keys.release_all()
        if self.mouse_look.on:
            self.mouse_look.stop()              # the windows want the pointer
        print("✓ All keys released")

    # =========================================================================
    # Vision
    # =========================================================================
    _was_at = None                  # the last position the main loop saw

    def update_coords(self, frame):
        """Read coords; reject jumps > max_coord_jump. Returns last accepted (x, y, z)."""
        x, y, z = self.hud.read_coords(frame)
        if x is not None and z is not None and x == z and abs(x) > 50:
            # one field read twice (seen 7 Nov: (-5028, -5028)); never a real position here
            self.rec.event("coord_duplicate", raw=(x, z))
            z = None
        if x is not None and z is not None and max(abs(x), abs(z)) > MAP_EDGE_M:
            # 24 Dec: 1376 read as 11376 in Keren. No planet goes that far.
            self.rec.event("coord_off_the_map", raw=(x, z))
            z = None
        self.last_raw_coords = (x, z) if x is not None and z is not None else None
        if x is not None and z is not None:
            if self.coord_gate.check((x, z)) is None:
                self.rec.event("coord_rejected", raw=(x, z), last=self.player[::2])
                return self.player        # implausible jump: misread
            self.player = (x, y, z)
            self.vel_tracker.update(x, z)
            self._check_height(frame, y)
            if not getattr(self, "mounted", False) and (not self._crumbs or self._crumbs[-1][1:3] != (x, z)):
                self._crumbs = [*self._crumbs[-2000:], (time.time(), x, z, getattr(self, "planet", None))]
        return self.player

    _crumbs = ()                     # where he has been seen on foot since the end of his last walk: [(when, x, z, planet)]

    def _since_last_walk(self, back_s: float = 900.0, step_m: float = 12.0) -> list:
        """
        How he got from the end of his last walk to where this one starts: the last steps up to somebody, the talk
        (/follow goes straight up to him), the two seconds straight ahead that show which way he faces.

        25 Dec, Theed: those bits, 5 to 15 m, were on nobody's record. So every walk of a delivery was an island on
        his map: "no way he knows", ten seconds of looking round and new ground between two places he had just been.
        """
        now, out = time.time(), []
        for t, x, z, planet in self._crumbs:
            if planet != self.planet or now - t > back_s:
                out = []
                continue
            if out:
                d = math.dist(out[-1], (x, z))
                if d > step_m:
                    out = []
                else:                                # (a straight run with no look in between)
                    n, (ax, az) = int(d // 4.0), out[-1]
                    out += [(ax + (x - ax) * i / (n + 1), az + (z - az) * i / (n + 1)) for i in range(1, n + 1)]
            out.append((x, z))
        return out

    _last_height = None
    _height_crops = 0
    _last_height_crop_t = 0.0

    def _check_height(self, frame, y):
        """
        Height is read but not used for navigation yet (Marc, 7 Nov: log it for
        review first). Missing reads and sudden jumps are logged with a
        full-resolution crop of the coordinate readout, for checking after the run.
        """
        c = self.cfg
        last, self._last_height = self._last_height, (y if y is not None else self._last_height)
        if y is None:
            why = "height_missing"
        elif last is not None and abs(y - last) > c.get("height_jump_m", 4.0):
            why = "height_jump"
        else:
            return
        self.rec.event(why, raw=y, last=last, pos=self.player[::2])
        now = time.time()
        if (self._height_crops < c.get("height_crops_max", 150)
                and now - self._last_height_crop_t >= c.get("height_crop_every_s", 2.0)):
            region = self.s.raw.get("harness", {}).get("screen_regions", {}).get("minimap")
            if region is not None and self.rec.crop(frame, f"{why}_{y}_was_{last}", region):
                self._height_crops += 1
                self._last_height_crop_t = now

    def facing(self, frame=None):
        """The bearing he faces, deg clockwise from north, read off the radar (perception/radar.py), or None."""
        read = getattr(self.hud, "facing", None)
        if read is None or not self.cfg.get("radar_compass", True):
            return None
        try:
            return read(self.screen.grab() if frame is None else frame)
        except Exception as e:  # noqa: BLE001 - then as before, by reckoning
            if not self._radar_failed:
                self._radar_failed = True
                print(f"\n[radar] not read: {type(e).__name__}: {e}")
            return None

    _radar_failed = False

    def true_heading(self, frame=None):
        """facing() as the unit vector (east, north) the navigator uses, or None."""
        b = self.facing(frame)
        return None if b is None else (math.sin(math.radians(b)), math.cos(math.radians(b)))

    def read_position(self):
        """Grab a frame and return (x, z) — last accepted — or None."""
        if self.coord_gate.last is None:
            self._first_position()
        x, _, z = self.update_coords(self.screen.grab())
        return (x, z) if x is not None else None

    def _first_position(self, reads: int = 7, agree: int = 3) -> None:
        """The first reading has nothing to be compared with, and everything hangs on it: which
        planet, which port, which way. So it counts only once `agree` readings say the same."""
        seen = []
        for i in range(reads):
            x, _, z = self.hud.read_coords(self.screen.grab())
            if x is not None and z is not None and max(abs(x), abs(z)) <= MAP_EDGE_M \
                    and not (x == z and abs(x) > 50):
                seen.append((x, z))
                near = [p for p in seen if math.hypot(p[0] - x, p[1] - z) < 15.0]
                if len(near) >= agree:
                    if len(near) < len(seen):
                        print(f"[pos] first readings disagreed: {seen}, taking {near[-1]}")
                    self.coord_gate.reset((x, z))
                    return
            time.sleep(0.3)
        if seen:
            print(f"[pos] first readings never agreed: {seen}")

    def target_status(self, frame):
        """(arrow, distance, screen_pos) of the waypoint matching target_name."""
        candidates = []
        self.last_row_exact, self.last_deg = False, None
        rows = list(self.hud.waypoints(frame, self.should_stop))
        walk = getattr(self, "mission_walk", False)
        orange = [w for w in rows if getattr(w, "mission", None)] if walk else []
        if walk and rows and not orange and all(getattr(w, "mission", None) is False for w in rows):
            return None, None, None                              # only his own are up: the mission's isn't there
        for wp in rows:
            if self.should_stop():
                return None, None, None
            if len(orange) == 1:                                 # (its colour says so, however its name reads)
                if wp is orange[0]:
                    candidates.append((0, wp))
            elif fuzzy_match(self.target_name, wp.name, self.cfg["fuzzy_threshold"]):
                diff = abs(wp.distance - self.last_valid_dist) if wp.distance else 99999
                candidates.append((diff, wp))
        if not candidates:
            return None, None, None
        best = min(candidates, key=lambda c: c[0])[1]
        arrow, best = self._right_row([c[1] for c in candidates], best)
        # 25 Dec: read off the pixels the distance is certain and the arrow good to 2 degrees (perception/pixel_font.py)
        exact = bool(getattr(best, "exact", False)) and best.distance is not None
        self.last_row_exact, self.last_deg = exact, getattr(best, "deg", None) if exact and arrow is not None else None
        # FIX: OCR sometimes adds a digit (887 m read as 9887 m or 8989 m). Those
        # readings wrecked the target estimate and the explore sweep's choice.
        self.last_raw_dist = best.distance
        raw = best.distance
        g = self.dist_gate
        pos = self.player[::2] if self.player[0] is not None else None
        if exact and len(candidates) == 1:
            return arrow, g.take(raw, pos), best.center
        if g.last is not None and raw is not None and not exact:
            fixed = repair_extra_digit(raw, g.last, g.allowed(pos))
            if fixed != raw:
                self.rec.event("dist_repaired", raw=raw, fixed=fixed)
                raw = fixed
        dist = g.check(raw, pos)
        if dist is None and best.distance is not None:
            self.rejected_dists += 1
            self.rec.event("dist_rejected", raw=best.distance, last=self.dist_gate.last)
        return arrow, dist, best.center

    mission_walk = False            # this walk goes to a mission: its row on the panel is the orange one
    last_row_exact = False          # the last distance came digit by digit off the pixels: it is what the panel says
    last_deg = None                 # and its arrow in degrees, clockwise from ahead (None: only one of 8, or not read)

    CAMERA_BACK_M = 10.0

    def _arrow_true(self, d, off_deg=4.0) -> bool:
        """
        The arrow is drawn from where the camera is (Marc, 17 Nov), and from behind him that is up to 10 m back: 25 Dec,
        74 m to the left of him, it showed 68 degrees for 75. In first person, far away or straight ahead it is right.
        """
        if self.last_deg is None:
            return False
        return self._fp or self.CAMERA_BACK_M * abs(math.sin(math.radians(self.last_deg))) <= math.tan(math.radians(off_deg)) * max(d or 0.0, 1.0)

    def _bearing_seen(self, pos, heading):
        """The direction to the target as this picture shows it (Exact, radians from east to north), or None."""
        if self.last_deg is None or heading is None or pos is None or not self._arrow_true(self.last_raw_dist):
            return None
        return Exact(math.atan2(heading[1], heading[0]) - math.radians(self.last_deg))

    _blips_t, _hurt = 0.0, None
    _tar_prev, _tar_t = None, 0.0

    def _note_danger(self, frame, pos, heading):
        """
        25 Dec, the first step of a sense of danger: write down who with a red ring is on the radar (perception/blips.py)
        every few seconds, and when his health drops. Nothing acts on it yet: it is to tell which of them attack.
        """
        now, every = time.time(), float(self.cfg.get("blips_every_s", 3.0))
        if every <= 0 or getattr(frame, "shape", (0,))[0] != 1440:
            return
        try:
            if self._hurt is None:
                self._hurt = Hurt()
            lost = self._hurt.look(frame, now)
            if lost is None and now - self._blips_t < every:
                return
            self._blips_t = now
            facing = None if heading is None else math.degrees(math.atan2(heading[0], heading[1]))
            seen = blips.around(frame, facing)
            self._tar_blip(seen, pos)
            self._keep_clear(seen, pos, now)
            if lost is not None:
                print(f"\n[danger] he has lost {lost}% of his health; ringed on the radar: {seen or 'nobody'}")
                self.rec.event("hurt", frame, pos=pos, lost=lost, bars=bars(frame), ringed=seen)
                if self._alarm.hit(lost, now):
                    self._run_away = True
            elif seen:
                self.rec.event("blips", shot=False, pos=pos, ringed=seen, bars=bars(frame))
        except Exception as e:  # noqa: BLE001 - it only takes notes: never let it stop a walk
            print(f"\n[danger] not read: {type(e).__name__}: {e}")
            self.cfg["blips_every_s"] = 0.0

    dangers, attacked_at, _run_away, _down_t, _down_off = None, None, False, None, 0.0
    _was_down, danger_goals = False, False       # danger_goals: end the walk when it turns out to lead to where he was attacked

    def _mouse_turn(self, right_deg: float) -> bool:
        """For the way back: with the mouse, if he walks in mouse-look. deliver_25: four of his nine seconds were one turn."""
        look = getattr(self, "mouse_look", None)
        if look is None or not look.on:
            return False
        got = look.turn(right_deg, tol=10.0, tries=2)
        return got is not None and got * right_deg > 0 and abs(got) >= 0.5 * abs(right_deg)

    def _goal_is_dangerous(self):
        """
        The place he was attacked at that lies too near where this walk goes, or None. deliver_25: after a minute he knew that
        his goal was 39 m from where he had been killed, walked on for ten and was killed again, in nine seconds.
        """
        nav, m = self.navigator, float(self.cfg.get("danger_goal_m", 70.0))
        if not self.danger_goals or m <= 0 or self.dangers is None or not self.dangers.places or nav.target_wx is None:
            return None
        if nav.known_target is None and float(nav.estimator.sigma_m or 99.0) > 12.0:
            return None
        g = nav.known_target or (nav.target_wx, nav.target_wz)
        spot = min(self.dangers.places, key=lambda p: math.dist(p, g))
        return (spot, g) if math.dist(spot, g) <= m else None

    wary = None                                  # a Wary: on trips out of town he keeps clear of the red rings

    def _keep_clear(self, seen, pos, now):
        """New places of the red rings: does the point he is making for still do? (Wary.way_round, Navigator._dstar_goal)"""
        if self.wary is None or pos is None or not self.wary.look(seen, pos, now):
            return
        turned = self.navigator.steer_clear(pos, now)
        self.rec.event("wary", shot=False, pos=pos, who=[(round(x), round(z)) for x, z in self.wary.told], turned=turned)

    def _danger_cells(self) -> dict:
        c = self.cfg
        return {} if self.dangers is None else self.dangers.cells(float(self.db.res), float(c.get("danger_m", 20.0)),
                                                                  float(c.get("danger_radius_m", 60.0)))

    def _is_down(self, frame, pos) -> str | None:
        """
        His health bar at nothing: "down" (keys up, wait: he stands up by himself after some seconds), "dead" (the clone
        window is up), or None. deliver_22: a minute of bumping as a corpse, because the line in the chat wasn't read.
        """
        if not self.cfg.get("flee", True):
            return None
        b, now = bars(frame), time.time()
        if b is None or b[0] > 0:
            if self._down_t is not None and b is not None and b[0] > 0:
                print("\n[danger] he is on his feet again: away from here")
                self._down_t, self._run_away, self._was_down = None, True, True
            return None
        if now < self._down_off:
            return None
        if self._down_t is None:
            self._down_t, self._clone_check_t = now, 0.0
            self.keys.stop_movement()
            print("\n[danger] his health is at nothing: down")
            self.rec.event("down", frame, pos=pos, bars=b)
        if now - self._down_t > 2.0 and self._clone_window_up(frame, wait=6.0, sure=True):
            return "dead"
        if now - self._down_t > float(self.cfg.get("down_max_s", 60.0)):     # (something else lies over the bar)
            self._down_t, self._down_off = None, now + 120.0
            return None
        return "down"

    def _flee(self, pos) -> bool:
        """Back over the ground he has just walked, until nobody hits him any more. False: nowhere to go."""
        from .route import RouteFollower, simplify
        c = self.cfg
        self._run_away, was_down, self._was_down = False, self._was_down, False
        self.attacked_at = pos
        if self.dangers is not None and self.dangers.near(*pos) > 10.0:
            self.dangers.add(*pos)
        track, t0 = list(self._run_track), time.time()
        self.keys.stop_movement()
        if was_down and c.get("stand_command", ""):
            self.keys.chat(c["stand_command"])          # (off: both times he stood up by himself, and typing takes a second)
        for leg in range(3):
            here = self.read_position() or pos
            way = way_back([*track, here], far_m=float(c.get("flee_m", 80.0)) * (leg + 1))
            if not way:
                self.rec.event("flee", pos=here, way=0)
                return leg > 0
            m = sum(math.dist(a, b) for a, b in zip(way, way[1:]))
            print(f"\n[danger] running away: {m:.0f} m back the way he came, to ({way[-1][0]:.0f},{way[-1][1]:.0f})")
            f = RouteFollower(self._flee_look, self.keys, turn_rate_deg_s=float(c.get("standing_turn_deg_s", 42.0)),
                              right_turn_sign=int(c.get("right_turn_sign", -1)), reach_m=3.0, final_reach_m=5.0,
                              speed_m_s=self.max_speed or 5.4, max_burst_s=2.5, settle_s=0.05, max_stuck=6,
                              facing_fn=self.facing, facing_tol_deg=10.0, turn_fn=self._mouse_turn, timeout_s=30.0 + m / 2.5,
                              sleep=time.sleep, clock=time.time,
                              should_stop=lambda: self.should_stop() or self._down_t is not None)
            outcome, info = f.follow(simplify(way, 4.0))
            self.keys.stop_movement()
            quiet = time.time() - self._alarm.last()
            self.rec.event("flee", pos=info.get("pos") or here, way=round(m), outcome=outcome, secs=round(time.time() - t0, 1),
                           quiet_s=round(min(quiet, 999.0), 1))
            print(f"[danger] {outcome} after {time.time() - t0:.0f} s; last hit {quiet:.0f} s ago")
            if outcome != "arrived" or quiet > 8.0:
                break
        return True

    def _flee_look(self):
        """Position, and an eye on his health while he runs."""
        frame = self.screen.grab()
        x, _y, z = self.update_coords(frame)
        lost = self._hurt.look(frame, time.time()) if self._hurt is not None else None
        if lost is not None:
            self._alarm.hit(lost, time.time())
            self.rec.event("hurt", frame, pos=(x, z), lost=lost, bars=bars(frame), fleeing=True)
        b = bars(frame)
        if b is not None and b[0] == 0 and self._down_t is None:
            self._down_t = time.time()                   # (the main loop goes on from here)
            self._clone_check_t = 0.0
        return (x, z) if x is not None else None

    def _tar_blip(self, seen, pos):
        """
        25 Dec proposal (docs/proposals/tar_blip.md, OFF by default): when a ringed radar dot is within
        tar_blip_range_m and he stands still, press the target key (tar_blip_key) once and write down
        what the target frame says. It never attacks, never follows, never opens a window: one press,
        one read, one event - so the runs can say WHO the red rings are before combat is built.
        """
        if not self.cfg.get("tar_blip", False):
            return
        now = time.time()
        moved = math.dist(pos, self._tar_prev[0]) if self._tar_prev and pos is not None and self._tar_prev[0] else 0.0
        self._tar_prev = (pos, now)
        if not target.due(seen, float(self.cfg.get("tar_blip_range_m", 60.0)), moved,
                          now - self._tar_t, float(self.cfg.get("tar_blip_cooldown_s", 30.0))):
            return
        self._tar_t = now
        bearing, metres = min(seen, key=lambda g: g[1])
        key = str(self.cfg.get("tar_blip_key", "tab"))
        print(f"\n[tar] a ringed dot {metres} m off and he stands still: one {key}, then read the target")
        self.keys.tap(key)
        time.sleep(0.6)
        ocr = getattr(getattr(self.hud, "waypoint_reader", None), "ocr", None)
        shot, read = None, {"error": "no screen"}
        try:
            shot = self.screen.grab()
            read = target.read_target(shot, ocr)
            px = PixelHud.target_of(self, shot)      # n57 (Claude 122.3): the target bar off the pixels
            if px is not None:
                read["distance_m"], read["distance_src"] = px, "pixels"
        except Exception as e:  # noqa: BLE001 - a note only: never let it stop a walk
            read = {"error": f"{type(e).__name__}: {e}"}
        self.rec.event("tar_blip", shot, pos=pos, radar_m=metres, bearing=bearing, **read)

    def _heading_by_panel(self, pos):
        """No compass (25 Dec, the second client: no radar ring, 23 wrong headings on one leg): the target's place is
        known and its arrow says where it is from the way he faces, so that is the way he faces."""
        kt = self.navigator.known_target
        if kt is None or pos is None or self.last_deg is None or self.navigator.known_by_estimate:
            return None
        d = math.dist(kt, pos)
        if d < 15.0 or not self._arrow_true(d, 8.0) or abs(d - (self.last_raw_dist or 0.0)) > 3.0 + 0.02 * d:      # near by, or not this waypoint's row
            return None
        a = math.atan2(kt[1] - pos[1], kt[0] - pos[0]) + math.radians(self.last_deg)
        return math.cos(a), math.sin(a)

    def _place_by_look(self):
        """
        Where is it? One look: the panel says how far, the arrow which way from where he faces, the radar which way that
        is. Good to 4 m at 70 m and 12 m at 200 m, and every reading on the way makes it better. Until 25 Dec: ten
        seconds of turning round, then to the arrow, then a first guess. Returns (x, z, metres, Exact direction) or None.
        """
        got = []
        for _ in range(6):
            frame = self.screen.grab()
            x, _y, z = self.update_coords(frame)
            _a, d, _c = self.target_status(frame)
            h = self.true_heading(frame)
            if h is not None and self.last_deg is not None and not self._arrow_true(d):
                a = (self.last_deg + 180.0) % 360.0 - 180.0      # turn to it: then the camera is in line with him
                self.navigator.face(h)
                self.navigator.pivot(1 if a > 0 else -1, abs(a))
                got = []
                continue
            b = self._bearing_seen((x, z) if x is not None else None, h)
            if b is not None and d is not None and self.last_row_exact:
                got.append((x, z, d, b))
            if len(got) >= 2:
                break
            time.sleep(0.1)
        if len(got) < 2 or abs(got[0][2] - got[1][2]) > 2:
            return None
        if abs(math.remainder(got[0][3] - got[1][3], 2 * math.pi)) > math.radians(8.0):
            return None                                          # he is still turning
        return got[1]

    def _right_row(self, rows, best):
        """
        24 Dec 18:05, live, Coronet: three rows named "route_port", two for the terminal, one for the
        pad. He read whichever came nearest the last distance, so the arrow, and with it his heading,
        jumped 130 deg back and forth. On the way to a known place the row is the one with that
        place's distance; if another row could be it too and points elsewhere, there's no arrow.
        """
        goal = self.navigator.known_target
        if goal is None or self.player[0] is None:
            return best.arrow, best
        here = (self.player[0], self.player[2])
        want = math.dist(goal, here)
        # 24 Dec 21:14, Coronet, on the way to the shuttle: for a moment only the terminal's row was read,
        # 15 m for the 10 he had to go, and as the only row it was believed. It pointed behind him, so
        # he turned round, five times. The waypoints set before this one are still up, and he knows where.
        others = [math.dist(p, here) for p in self.waypoints_out if math.dist(p, goal) > 4.0]
        rows = [w for w in rows if w.distance is not None]
        fit = sorted((w for w in rows if abs(w.distance - want) <= 3.0 + 0.03 * want), key=lambda w: abs(w.distance - want))
        if not fit:
            return (None if others or len({w.arrow for w in rows}) > 1 else best.arrow), best
        w = fit[0]
        if len({f.arrow for f in fit if f.arrow}) > 1:
            return None, w
        if len(fit) < 2 and any(abs(w.distance - o) <= abs(w.distance - want) + 1.0 for o in others):
            return None, w                              # it fits the other waypoint just as well
        return w.arrow, w

    waypoints_out = ()              # (x, z) of the waypoints the bot has set and not deleted yet (note_waypoint)

    def note_waypoint(self, x, z):
        """The bot has put a waypoint there: its row stays on the panel until the datapad is cleaned."""
        if not any(math.dist(p, (x, z)) < 1.0 for p in self.waypoints_out):
            self.waypoints_out = [*self.waypoints_out, (float(x), float(z))]

    def read_target_distance(self):
        _, d, _ = self.target_status(self.screen.grab())
        return d

    # =========================================================================
    # Alignment / exploration
    # =========================================================================
    _turn_ok = False                # turn_check passed on this runner (once per process is enough)

    def _use_turn_rate(self, cal):
        """24 Dec: the turn rate belongs to the keys, not to the settings file. The old character's
        arrows turned the camera at 42 deg/s; the new one's number pad 1 / 3 turn him at about 84,
        so every "90 deg" was 180. Every skill reads it from settings.nav."""
        if cal.get("deg_s"):
            self.cfg["standing_turn_deg_s"] = cal["deg_s"]
            self.cfg["running_turn_deg_s"] = cal.get("run_deg_s") or cal["deg_s"]
            if getattr(self, "_yaw", None) is not None:
                self._yaw.rate = math.radians(cal["deg_s"])

    def _steady_arrow(self):
        """The waypoint arrow as degrees clockwise from ahead: two readings the same, or None."""
        from .compass import ARROW_DEG
        seen = []
        for _ in range(6):
            a, _d, _c = self.target_status(self.screen.grab())
            if self.last_deg is not None:
                return self.last_deg
            if a in ARROW_DEG:
                if a in seen:
                    return ARROW_DEG[a]
                seen.append(a)
            time.sleep(0.05)
        return None

    def _measure_turn(self, tap_s=0.5, max_taps=12):
        """
        Tap LEFT and follow the waypoint arrow round: (deg/s, metres moved). deg/s is 0 if the arrow
        doesn't move, None if it can't be read. The arrow only has 8 positions, so one 90 deg turn
        says little about the rate; a turn and a half of readings gives it to about 3%.
        """
        p0, a = self.read_position(), self._steady_arrow()
        if a is None:
            return None, 0.0
        total, pts, moved = 0.0, [(0.0, 0.0)], 0.0
        for k in range(1, max_taps + 1):
            self.keys.tap("LEFT", tap_s)
            time.sleep(0.2)
            b, p = self._steady_arrow(), self.read_position()
            if p and p0:
                moved = math.hypot(p[0] - p0[0], p[1] - p0[1])
            if moved > 2.5:
                break                                   # a sidestep, not a turn
            if b is None:
                continue
            total += (b - a + 180.0) % 360.0 - 180.0    # left turn = the arrow goes clockwise
            a = b
            pts.append((k * tap_s, total))
            if abs(total) >= 540.0 or (k >= 5 and total == 0.0):
                break
        self._test_taps = k
        if len(pts) < 3:
            return (None if moved <= 2.5 else 0.0), moved
        rate = _rate_from_sectors(pts)
        return rate, moved

    _chat_looked = None

    def _shut_chat(self, why, every_s=0.0):
        """25 Dec: with the chat line open his keys are typed instead of pressed (perception/chat_box.py)."""
        now = time.time()
        if every_s and self._chat_looked is not None and now - self._chat_looked < every_s:
            return
        self._chat_looked = now
        try:
            was = chat_box.close(self.screen.grab, self.keys, time.sleep)
        except Exception as e:                          # (a runner without a screen or keys, in tests)
            print(f"[chat] not looked: {e}")
            return
        if was is not False:
            self.rec.event("chat_line", why=why, closed=was is True)

    def _note_load(self):
        """How busy the PC is. 25 Dec: the test suite ran beside a walk, every key came late, and a turn of 90 degrees
        became anything from 69 to 342. The report should say so by itself."""
        try:
            load, cores = os.getloadavg()[0], os.cpu_count() or 1
        except OSError:
            return
        self.rec.event("load", load=round(load, 1), cores=cores)
        if load > 0.6 * cores:
            print(f"[load] the PC is busy: load {load:.1f} on {cores} cores. Keys may come late")

    def turn_check(self):
        """
        Marc, 24 Dec: turn left 90 deg and the waypoint arrow must swing 90 deg to the right (straight
        ahead -> east). It is read as a change, so he needn't face the waypoint first.

        Both the keys and how fast they turn depend on the character's bindings, and in mouse-look
        mode turn keys can sidestep (24 Dec: two runs, 16 min, 18 false bumps). So if there is a
        measured rate for the keys in use, make Marc's turn with it. If that's missing or wrong, tap
        each pair round a full turn to find one that turns him and how fast, then make Marc's turn
        with that. What works is saved for every skill.
        True = turns, False = nothing turns him, None = couldn't tell (no arrow).
        """
        if self._turn_ok or not self.cfg.get("turn_check", True) or self.navigator.mounted:
            return True
        can_switch = hasattr(self.keys, "set_turn_keys")
        base = dict(getattr(self.keys, "turn_keys", None) or {})
        old = {k: self.cfg.get(k) for k in ("standing_turn_deg_s", "running_turn_deg_s")}
        now = (base.get("LEFT", str(self.s.keys.get("LEFT", "left"))),
               base.get("RIGHT", str(self.s.keys.get("RIGHT", "right"))))
        self.keys.stop_movement()
        self.keys.key_up("FORWARD")
        time.sleep(0.3)

        def left_90(names, rate):
            p0, a0 = self.read_position(), self._steady_arrow()
            self.keys.tap("LEFT", 90.0 / rate)
            time.sleep(0.3)
            a1, p1 = self._steady_arrow(), self.read_position()
            moved = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) if p0 and p1 else 0.0
            swing = None if a0 is None or a1 is None else (a1 - a0) % 360
            self.rec.event("turn_check", before=a0, after=a1, swing_deg=swing, moved=moved, keys=names, rate=rate)
            print(f"   [turn check] left 90 with {names[0]} at {rate:.0f} deg/s: the arrow swung {swing}, "
                  f"moved {moved:.1f} m")
            # 8 sectors: a true 90 reads 90, or 45/135 when the arrow sits near a sector edge
            return None if swing is None else 45 <= swing <= 135 and moved <= 2.5

        def done(ok):
            if getattr(self, "_yaw", None) is not None:
                self._yaw._pending = 0.0                # those taps were tests, and some didn't turn him
            self._turn_ok = ok is True
            return ok

        cal = load_turn_cal(self.s) if can_switch else {}
        if cal.get("deg_s") and (cal["LEFT"], cal["RIGHT"]) == now:
            ok = left_90(now, cal["deg_s"])
            if ok is not False:
                return done(ok)
        pairs = [now]
        if can_switch:
            # num4 / num6 turn the camera, what the old character's arrows did (he runs where it
            # points): 43 deg/s. num1 / num3 turn the character: 345 deg/s, a full circle a second
            # (turn_test, 24 Dec), too fast to stop on an exact angle. So those come last.
            pairs += [p for p in (("num4", "num6"), ("left", "right"), ("num1", "num3")) if p != now]
            if now == ("num1", "num3"):
                pairs = pairs[1:] + pairs[:1]
        for look in (False, True):
            if look:
                print("   [turn check] nothing turns him: toggling mouse-look (ALT) and trying again")
                self.keys.press("ALT")
                time.sleep(0.5)
            for pair in pairs:
                if can_switch:
                    self.keys.set_turn_keys(*pair)
                rate, moved = self._measure_turn()
                self.rec.event("turn_measured", keys=pair, deg_s=rate, moved=moved)
                print(f"   [turn check] {pair[0]}: "
                      + ("no arrow" if rate is None else f"{rate:.0f} deg/s, moved {moved:.1f} m"))
                rate = abs(rate) if rate is not None and abs(rate) > 250 else rate    # half a turn a tap: either way
                if rate is None:
                    if look:
                        self.keys.press("ALT")
                    if can_switch:
                        self.keys.turn_keys = base
                    return done(None)
                if moved > 2.5:
                    for _ in range(self._test_taps):    # that was a sidestep: go back where he was
                        self.keys.tap("RIGHT", 0.5)
                    time.sleep(0.3)
                    continue
                if rate < 15.0:
                    continue
                self._use_turn_rate({"deg_s": rate})
                if left_90(pair, rate) is False:        # Marc's turn, with the rate just measured
                    continue
                print(f"   [turn check] {pair[0]} / {pair[1]} turn this character at {rate:.0f} deg/s: "
                      "using that from now on")
                if can_switch:
                    save_turn_keys(self.s, {"LEFT": pair[0], "RIGHT": pair[1]}, deg_s=rate)
                    self._use_turn_rate(load_turn_cal(self.s))
                return done(True)
        self.keys.press("ALT")                          # it wasn't that: put the mode back
        if can_switch:
            self.keys.turn_keys = base
        self.cfg.update({k: v for k, v in old.items() if v is not None})
        return done(False)

    def hard_align(self, direction="N", timeout=10.0):
        """Turn right until the waypoint arrow reads `direction`."""
        print(f"   🔄 Realigning to {direction}...")
        self.keys.stop_movement()
        time.sleep(0.1)
        self.keys.key_down("RIGHT")
        start = time.time()
        last_arrow = None
        while True:
            if self.should_stop():
                self.keys.key_up("RIGHT")
                self.shutdown()
                sys.exit(0)
            arrow, _, _ = self.target_status(self.screen.grab())
            if arrow == direction:
                self.keys.key_up("RIGHT")
                print(f"   ✓ Realigned ({arrow})")
                self.navigator.reset_estimator()
                return True
            if time.time() - start > timeout:
                self.keys.key_up("RIGHT")
                print(f"   ⚠️  Align timeout (last arrow: {arrow}), continuing")
                return False
            if arrow != last_arrow:
                print(f"   ... {arrow}", end="\r", flush=True)
                last_arrow = arrow
            time.sleep(0.05)

    def explore_sweep(self):
        """Quick left/right probe when every recal candidate failed."""
        print("\n[EXPLORE] Sweep...")
        k, c = self.keys, self.cfg
        k.stop_movement()

        def measure(turn_key, label):
            k.key_down(turn_key)
            time.sleep(c["explore_turn_secs"])
            k.key_up(turn_key)
            k.key_down("FORWARD")
            time.sleep(c["explore_hold_secs"])
            k.key_up("FORWARD")
            frame = self.screen.grab()
            _, d, _ = self.target_status(frame)
            x, _, z = self.update_coords(frame)
            if x is not None:
                self.navigator.mark(x, z, CLEAR)
            print(f"   {label}: {d}m")
            return d or 9999

        dl = measure("LEFT", "LEFT")
        k.stop_movement()
        k.key_down("RIGHT")
        time.sleep(c["explore_turn_secs"])
        k.key_up("RIGHT")
        dr = measure("RIGHT", "RIGHT")
        k.stop_movement()

        ret = "RIGHT" if dl <= dr else "LEFT"
        k.key_down(ret)
        time.sleep(c["explore_turn_secs"])
        k.key_up(ret)

    def scan_for_waypoints(self):
        """Turn in steps and list every waypoint seen."""
        print("\n--- EXPLORATION PHASE ---")
        seen = []
        for _ in range(self.cfg["scan_steps"]):
            if self.should_stop():
                sys.exit(0)
            rows = list(self.hud.waypoints(self.screen.grab(), self.should_stop))
            sure = bool(rows) and all(getattr(w, "exact", False) and w.name and w.name != "unknown" for w in rows)
            for wp in rows:
                if not wp.distance:
                    continue
                dup = any(fuzzy_match(s["name"], wp.name, self.cfg["fuzzy_threshold"]) and
                          abs(s["distance"] - wp.distance) < 50 for s in seen)
                if not dup:
                    print(f"  Found: '{wp.name}' ({wp.distance}m)")
                    kind = getattr(wp, "mission", None)
                    seen.append({"name": wp.name, "distance": wp.distance, **({} if kind is None else {"mission": kind})})
            if sure and seen:
                break                       # (the turning is for a different background behind the letters)
            self.keys.tap("RIGHT", duration=self.cfg["scan_turn_time"])
            time.sleep(self.cfg["scan_settle"])
        return seen

    # =========================================================================
    # Main entry
    # =========================================================================
    def choose_vehicle(self):
        print("\n--- VEHICLE SELECT ---")
        vehicles = list(self.vehicle_speeds.items())
        for i, (k, v) in enumerate(vehicles):
            print(f"  {i}: {k:<12} max: {v['max']} m/s")
        default = self.cfg["default_vehicle"]
        choice = input(f"Vehicle [default={default}]: ").strip()
        self.apply_vehicle(vehicles[int(choice)][0]
                           if choice.isdigit() and int(choice) < len(vehicles) else default)

    @staticmethod
    def _own_waypoint(name) -> bool:
        """One the bot set itself (route_..., bot_..., badge_...), however it reads."""
        n = "".join(ch for ch in (name or "").lower() if ch.isalpha())[:5]
        return n.startswith("bot") or any(SequenceMatcher(None, n, w).ratio() >= 0.7 for w in ("route", "badge"))

    def choose_waypoint(self, name: str | None = None, expect_dist: float | None = None):
        """Pick a waypoint. With `name` (harness use) pick it without asking.
        With `expect_dist` (metres, from our position to the target) match on the
        listed distance: SWGEmu ignores the name given to /waypoint and the names
        OCR badly anyway ('Waupoint'), but the distance column reads reliably."""
        waypoints = self.scan_for_waypoints()
        if not waypoints:
            print("No waypoints found.")
            return None
        orange = [w for w in waypoints if w.get("mission")] if getattr(self, "mission_walk", False) else []
        if len(orange) == 1:
            return {**orange[0], "name": name or orange[0]["name"]}
        if expect_dist is not None:
            tol = 25.0 + 0.03 * expect_dist
            close = [wp for wp in waypoints if abs(wp["distance"] - expect_dist) <= tol]
            if close and name:
                # 16 Nov: one row was read twice, as 'Gtan' and 'Grano Work of Mineralogy', both 295 m.
                # 'Gtan' was picked, never matched the panel again, and the bot drove blind. With a
                # name, take the row that reads like it and track it under the name we were given.
                named = [wp for wp in close if fuzzy_match(name, wp["name"], getattr(self, "cfg", {}).get("fuzzy_threshold", 0.5))]
                if named:
                    best = min(named, key=lambda wp: abs(wp["distance"] - expect_dist))
                    return {**best, "name": name}
            if close:
                return min(close, key=lambda wp: abs(wp["distance"] - expect_dist))
            print(f"No waypoint at ~{expect_dist:.0f} m (±{tol:.0f}) in "
                  f"{[(w['name'], w['distance']) for w in waypoints]}")
            return None
        if name is not None:
            for wp in waypoints:
                if wp["name"] == name:
                    return wp
            for wp in waypoints:
                if name.lower() in (wp["name"] or "").lower():      # a row whose name wasn't read is None
                    return wp
            # 25 Dec 09:38: 'ecret Passcodes' (19 m) stood there and 'secret passcodes' was "not found"
            like = [(SequenceMatcher(None, name.lower(), (wp["name"] or "").lower()).ratio(), i) for i, wp in enumerate(waypoints)]
            fit, i = max(like)
            if fit >= 0.75 and sum(f >= fit - 0.1 for f, _ in like) == 1:
                return {**waypoints[i], "name": name}
            # 25 Dec 13:39, Kaadara: 'Priuate Knwtarim Danty' (9 m) beside his own route waypoint, and 'private party
            # invitation' was "not found". If one row on the panel isn't his own, that's the one he was sent to.
            left = [w for w in waypoints if not self._own_waypoint(w["name"])]
            if len(left) == 1 and not self._own_waypoint(name):
                print(f"'{name}' reads '{left[0]['name']}' on the panel ({left[0]['distance']}m): the only row that isn't his own")
                return dict(left[0])
            print(f"Waypoint '{name}' not found in {[w['name'] for w in waypoints]}")
            return None
        print("\n--- WAYPOINTS FOUND ---")
        for i, wp in enumerate(waypoints):
            print(f"  [{i}] '{wp['name']}' ({wp['distance']}m)")
        choice = input("\nSelect ID: ").strip()
        if not choice.isdigit() or int(choice) >= len(waypoints):
            print("Invalid selection.")
            return None
        return waypoints[int(choice)]

    def navigate(self, target_name: str | None = None, expect_dist: float | None = None,
                 target_xz: tuple[float, float] | None = None, stop_dist: float | None = None,
                 sights=()) -> str:
        """
        Drive to a waypoint. Returns the outcome string:
        "arrived", "no_waypoint", "stopped", a stop reason, or "crashed: ...".
        target_name=None asks on the console (scripts/run_navigator.py);
        the harness passes a name and nothing is asked.
        target_xz: the target's real coordinates when known (badge, starport:
        wiki knowledge). D* heads straight there; no estimating, no cross
        exploration. The waypoint is still used for the arrival distance.
        stop_dist: arrive closer than the usual stop distance (a badge's radius).
        sights: what is known of a target without coordinates, from elsewhere: [(x, z, metres, "e" or None)]
        (a mission: what the terminal said). With the panel's distance here that is often a place already.
        """
        c = self.cfg
        if target_name is None:
            self.choose_vehicle()
        if target_xz is not None:
            # 21 Nov: the HUD waypoint window can be closed (a fresh login after the
            # client died), in which case no row is ever read and the scan burns ~10 s
            # turning in place. With the target's real coordinates the run needs no
            # row: the main loop takes the distance from our position (7 Nov fix) and
            # stops by position. The /waypoint row is player-facing convenience; the
            # callers (navigate_to, the unrecorded-port approach) confirm it via the
            # datapad before calling.
            pos = self.read_position()
            d0 = (int(round(math.hypot(target_xz[0] - pos[0], target_xz[1] - pos[1])))
                  if pos is not None else expect_dist)
            target = {"name": target_name or "coords", "distance": d0}
        else:
            target = self.choose_waypoint(target_name, expect_dist)
        if target is None:
            return "no_waypoint"
        by_sights = False
        self.target_name = target["name"]
        if target_xz is None:
            self.navigator.known_target = None                   # (the last walk's: not this row's)
            self.dist_gate.reset(target["distance"] or None)
            look = self._place_by_look()
            if look is not None:
                sights = [*sights, look]
            if sights:
                target_xz = self._place_by_sights(sights, target["distance"], look)
                by_sights = target_xz is not None
        # 28 Nov: where the HUD waypoint the arrow points at really is (the compass needs it).
        # A caller whose D* target differs from the in-game waypoint (find_entrance's ring legs)
        # sets runner.waypoint_xz to the waypoint.
        self._wp_cands = [p for p in (getattr(self, "waypoint_xz", None), target_xz) if p is not None]
        self._wp_xz = self._wp_cands[0] if self._wp_cands else None
        # self._scans is kept across navigate() calls on one runner: find_entrance's 19 legs each
        # scanned at the start (26 scans, ~6.5 of its 25 min), mostly where it had just looked
        print(f"\n🎯  Target: '{self.target_name}' ({target['distance']}m)")
        print(f"   Vehicle: {self.current_vehicle} (max ~{self.max_speed} m/s)")
        print(f"   Corridor: ±{c['corridor_width']}m | Clear mark: {c['clear_hz']}Hz")

        if self.planet != self.base_planet:         # last run ended inside a problem area
            self.area = None
            self.planet = self.base_planet
            self.planner = self._make_planner(self.base_planet, prior=True)
        self.navigator.reset()
        self.navigator.known_target = tuple(target_xz) if target_xz is not None else None
        self.navigator.known_by_estimate = by_sights      # (then the panel's distance keeps an eye on it)
        for x, z, d, way in sights:
            self.navigator.estimator.add_sight(x, z, d, way)
        if target_xz is not None:
            self.borrow_map(self.player[::2] if self.player[0] is not None else None, tuple(target_xz))
        self._stop_override = stop_dist
        self._dismount_spot = None
        self._remounts = 0
        self._last_height, self._height_crops = None, 0
        self._chat_base, self._chat_t, self._chat_job = None, 0.0, None
        self._clone_check_t, self._clone_check_ans = 0.0, False
        self.planner_active = False
        # per-run fields: the harness calls navigate() many times on one runner
        self._end_reason = "stopped"
        self._was_at = None
        self._turn_dead = False
        self._hopping = False
        self._approaching = False
        self._approach_best, self._approach_t, self._approach_off_until = 1e9, 0.0, 0.0
        self.min_dist_seen = self.last_valid_dist = target["distance"]
        self._np_best, self._np_t = float(target["distance"] or 1e9), time.time()
        self._np_cost, self._np_at, self._np_dist_t = None, None, time.time()
        self._goal_in_hole = False
        # 17 Nov: the waypoint was 48 m away (the list said so, the screenshot shows "48m"), but
        # the gate started empty, the first tick read "1", and from then on the true "40" was
        # "repaired" to 0 and "1 m" was arrival: the bot stopped against a wall 40 m short and
        # close_in shuffled along it. Start the gate from the list's reading. It is still settling
        # (a few readings), so if the list itself was the misread, steady readings still win.
        self.dist_gate.reset(target["distance"] if target.get("distance") else None)
        self.close_read_count = 0

        run_id = self.db.start_run(self.planet, self.player[0] or 0, self.player[2] or 0, 0, 0)
        record = c.get("record_runs", True) and not os.environ.get("JEDAI_NO_RECORD")
        self.rec = RunRecorder(self.s.path("debug_dir"), self.target_name, enabled=record,
                               shot_every_s=float(c.get("record_shot_every_s", 5.0)),
                               clock=lambda: time.time())
        self.rec.event("start", target=self.target_name, listed_distance=target["distance"],
                       vehicle=self.current_vehicle, pos=self.player[::2])
        result = "stopped"

        if not getattr(self, "_tabbed_in", False):              # time to switch to the game: once a run is enough
            print(f"⏳  Resuming in {c['tab_in_pause']}s...")
            time.sleep(c["tab_in_pause"])
        self._tabbed_in = True
        self._note_load()
        self._shut_chat("the walk starts")
        if self.turn_check() is False:
            self._end_reason = "turn_keys_dead"
            print("\n[NAV] LEFT/RIGHT don't turn the character: not starting the run")
            self.rec.event("turn_keys_dead", self.screen.grab(), why="turn_check")
            self.shutdown()
            self.rec.close("turn_keys_dead", *self._cells_for_report())
            return "turn_keys_dead"
        print("🧭  Aligning to target...")
        self.keys.stop_movement()
        time.sleep(0.3)
        if not self.mounted and self.mouse_look.start():
            print(f"[mouse] the mouse turns him: {self.mouse_look.deg_px:.3f} degrees a pixel")
            self.rec.event("mouse_look", deg_px=round(self.mouse_look.deg_px, 4))
        elif self.mouse_look.why:
            print(f"[mouse] the keys turn him ({self.mouse_look.why})")
            self.rec.event("mouse_look", why=self.mouse_look.why)
        if target_xz is not None and self.cfg.get("hop_mode", True) and not self.mounted:
            # 24 Dec: 14 s of turning to the arrow, twice, before every walk. With a known target the
            # arrow gives his heading where he stands (_heading_by_edge), and D* turns him.
            self.navigator.reset_estimator()
            self.navigator.face(self.true_heading())
        elif not self.mounted and self._start_by_radar():
            pass
        else:
            self.hard_align("N")
            origin = self.read_position() or (0.0, 0.0)
            if target_xz is None:
                self.navigator.run_cross_exploration(origin)
            self.hard_align("N")
        if self.vision is not None:
            if not self.vision.preload():
                why = getattr(self.vision.depth, "error", "?")
                print(f"\n[vision] depth model won't load, vision map off: {why}")
                self.rec.event("vision_off", why=f"load: {why}")
                self.vision = None
                self.planner.hints = None
            else:
                self._vision_remember()             # 29 Nov: start from what it saw last time
                # 24 Dec: 12 s of zooming and tilting before every walk, also where he never looked round
                # because he knew the ground. The camera goes first person when there's something to scan.
                if self.vision_cfg.get("first_person_always", False):
                    self._vision_first_person(True)
                p0 = self.read_position()
                gap = float(self._scan_cfg().get("min_gap_m", 8.0))
                if self._scan_cfg().get("at_start", True) and not (
                        p0 is not None and any(math.hypot(p0[0] - q[0], p0[1] - q[1]) < gap for q in self._scans)):
                    if self._route_walked(p0, start=True) and self._which_way():
                        print("[vision] the route starts on ground he has walked: no scan needed")
                        self._scans.append((float(p0[0]), float(p0[1])))
                    else:
                        self._scan("start")
        if self.navigator.heading is None and not self._which_way(compass=False):
            self._heading_by_edge()
        if (target_xz is not None and self.navigator.heading is not None and not self.mounted
                and self.cfg.get("hop_mode", True)):
            self._hopping = True        # 24 Dec: he knows which way he faces and which way to go, so turn first.
        else:                           # (Coronet: 4 m the wrong way before every walk)
            self.keys.key_down("FORWARD")

        try:
            arrived = self._main_loop(run_id)
            result = "arrived" if arrived else self._end_reason
        except BaseException as e:
            result = f"crashed: {type(e).__name__}: {e}"
            raise
        finally:
            print("\n\n🧹  Shutting down...")
            self.shutdown()
            if result in ("arrived", "arrived_goal"):
                try:
                    new = self.navigator.remember_way(self._run_track)
                    if new:
                        print(f"[map] the way he came: {new} steps that weren't on the map yet")
                        self.rec.event("way_remembered", steps=new, track=len(self._run_track))
                except Exception as e:  # noqa: BLE001 - never lose an arrival over the map
                    print(f"[map] the way not remembered: {type(e).__name__}: {e}")
            if self.vision is not None:
                if self._fp:
                    self._vision_first_person(False)
                self._vision_save_map()
            if hasattr(self.hud, "reads"):              # how often the pixels were enough (perception/pixel_font.py)
                self.rec.event("hud_reads", shot=False, **self.hud.reads())
            self.rec.close(result, *self._cells_for_report())
        if arrived:
            print("\n\n🏁  SUCCESS!")
        return result

    def _place_by_sights(self, sights, dist, look=None):
        """(x, z) of the target if what is known of it from elsewhere and its distance here pin it down.
        look: what he sees of it himself from here (_place_by_look); alone it is good enough to set off."""
        if look is not None:
            x, z, d, b = look
            est, off = (x + d * math.cos(b), z + d * math.sin(b)), 2.0 * d * math.tan(math.radians(3.5))
            if off > float(self.cfg.get("estimate_confident_m", 25.0)):
                print(f"[EST] the panel and the radar put it at ({est[0]:.0f},{est[1]:.0f}) ±{off:.0f}m: on the way it gets better")
                return None
            said = [s for s in sights if s is not look]
            fits = [s for s in said if abs(math.dist(est, s[:2]) - s[2]) <= off + 5.0]
            if said and len(fits) == len(said):                  # what was known before says the same: finer together
                e = TargetEstimator(dist_sigma_m=1.5, right_turn_sign=int(self.cfg.get("right_turn_sign", -1)))
                for s in sights:
                    e.add_sight(*s)
                e.add((x, z), float(d))
                fine = e.solve()
                if fine is not None and e.rms is not None and e.rms <= 2.0 and math.dist(fine, est) <= 1.5 * off + 3.0:
                    est, off = fine, min(off, e.sigma_m)
            elif said:
                print(f"[EST] what was known of it before doesn't fit what the panel says now: {len(said) - len(fits)} of {len(said)}")
                self.rec.event("sights_dont_fit", said=[tuple(s[:3]) for s in said], look=(x, z, d), est=est)
            print(f"[EST] by the panel and the radar it is at ({est[0]:.0f},{est[1]:.0f}) ±{off:.0f}m")
            return float(est[0]), float(est[1])
        pos = self.read_position()
        if pos is None or not dist or self.mounted:
            return None
        # (on foot the panel is good to a metre: 60 readings in Theed, 1.2 m off at the most)
        e = TargetEstimator(dist_sigma_m=1.5, right_turn_sign=int(self.cfg.get("right_turn_sign", -1)))
        for x, z, d, way in sights:
            e.add_sight(x, z, d, way)
        e.add(pos, float(dist))
        est = e.solve()
        lim = float(self.cfg.get("estimate_known_m", 0.0))
        ok = est is not None and lim > 0 and e.rms is not None and e.rms <= 2.0 and e.sigma_m <= lim and e.baseline() >= 30.0
        if est is not None:
            print(f"[EST] by what was said about it elsewhere it is at ({est[0]:.0f},{est[1]:.0f}) "
                  f"±{e.sigma_m:.0f}m{'' if ok else ': not sure enough, on the way it gets better'}")
        return (float(est[0]), float(est[1])) if ok else None

    def _panel_misread(self, panel, reckoned) -> bool:
        """
        25 Dec 09:34, Kaadara: the panel said 33 m, 24 m, 23 m and was read as "1" every time. The eighth 1 was believed
        and he had "arrived", 18 m short, with a wall in between. When many readings of this walk agree on the place, one
        that is far off them is a misread. (A place that really changed shows in _check_known_estimate all the same.)
        """
        if self.last_row_exact:
            return False
        e = self.navigator.estimator
        if e.sigma_m is None or e.sigma_m > 8.0 or len(e.readings) - e.sights < 8 or self.mounted:
            return False
        # (a lone digit is what a misread two-digit number looks like: held to a tighter limit)
        if abs(panel - reckoned) <= (max(5.0, e.sigma_m) if panel < 10 else max(8.0, 2.0 * e.sigma_m)):
            return False
        self.rec.event("panel_misread", panel=panel, reckoned=reckoned)
        return True

    _end_reason = "stopped"
    _hopping = False                # the last step was a hop: FORWARD is up

    def _settle_position(self):
        """After letting go of FORWARD: wait until the coordinates stop changing (they run behind)."""
        c, t0, last, same = self.cfg, time.time(), None, 0
        time.sleep(float(c.get("hop_settle_s", 0.2)))
        while time.time() - t0 < float(c.get("hop_settle_max_s", 0.9)) and same < 2:
            p = self.read_position()
            same = same + 1 if p is not None and p == last else 1 if p is not None else 0
            last = p
            time.sleep(0.05)
        return time.time() - t0

    _turn_dead = False              # a scan found that the turn keys don't turn the view
    _stop_override = None
    _dismount_spot = None
    _dismount_dist = 0.0
    _remounts = 0
    _approaching = False
    _approach_best = 1e9
    _approach_t = 0.0
    _approach_off_until = 0.0
    turn_rate_deg_s = None

    def _cells_for_report(self):
        """Blocked and clear cells round the run, for the report's map."""
        try:
            xs = [p[0] for p in self._run_track] or [0]
            zs = [p[1] for p in self._run_track] or [0]
            m = 100.0
            cells = self.db.get_cells_in_region(self.planet, min(xs) - m, max(xs) + m,
                                                min(zs) - m, max(zs) + m)
            from .grid_db import BLOCKED
            res = 5
            blocked = [(c["cx"] * res, c["cz"] * res) for c in cells if c["state"] == BLOCKED]
            clear = [(c["cx"] * res, c["cz"] * res) for c in cells if c["state"] == CLEAR]
            return blocked, clear
        except Exception:
            return (), ()

    def _depth_tick(self, frame, pos):
        """Every depth_hints.interval_s while moving with a steady heading: depth -> rays ->
        hint multipliers -> D*. Never raises; a failure turns depth hints off for the run."""
        dh = self.depth_hints
        if dh is None or pos is None or frame is None:
            return
        nav = self.navigator
        now = time.time()
        try:
            if now - self._depth_expire_t >= 10.0:
                self._depth_expire_t = now
                self.planner.note_hints(dh.expire(now))
            if now - self._depth_t < float(self.depth_cfg.get("interval_s", 1.0)):
                return
            if nav.heading is None or not nav.heading_stable() or nav.state != nav.MOVING:
                return                       # rays need to know which way the camera looks
            if float(frame.mean()) < 3.0:
                return                       # black frame (dead display): nothing to see
            self._depth_t = now
            if self.depth_model is None:
                self.depth_model = DepthModel.from_settings(self.s, self.depth_cfg)
            import cv2
            w = int(self.depth_cfg.get("frame_width", 640))
            small = cv2.resize(frame, (w, max(1, int(frame.shape[0] * w / frame.shape[1]))),
                               interpolation=cv2.INTER_AREA) if frame.shape[1] > w else frame
            t0 = time.time()
            rel = self.depth_model.infer(small)
            if rel is None:
                if self.depth_model.error is not None:
                    self.depth_hints = None
                    self.planner.hints = None
                    self.rec.event("depth_hints_off", why=self.depth_model.error)
                return
            rays = column_rays(rel, self.depth_cfg)
            changed = dh.observe_rays(pos, nav.heading, rays, now,
                                      min_range_m=float(self.depth_cfg.get("min_range_m", 2.0)))
            self.planner.note_hints(changed)
            self._depth_frames += 1
            if now - self._depth_log_t >= 30.0:
                self._depth_log_t = now
                blocked = sum(1 for r in rays if r.blocked_at_m is not None)
                self.rec.event("depth_hints", rays=len(rays), blocked_rays=blocked, changed=len(changed),
                               hinted_cells=len(dh), frames=self._depth_frames, ms=(time.time() - t0) * 1000)
        except Exception as e:  # noqa: BLE001 - depth is a nudge; never let it stop the drive
            print(f"\n[depth] error, depth hints off for this run: {type(e).__name__}: {e}")
            self.depth_hints = None
            if self.planner is not None:
                self.planner.hints = None

    # -- vision map (27 Nov) ------------------------------------------------------
    _fp = False                     # the camera is in first person, as the vision map needs it

    def _vision_first_person(self, on: bool):
        """The vision map needs the first-person camera (its calibration is first person)."""
        self._fp = on
        h = self.s.raw.get("harness", {}) or {}
        try:
            if on:
                self.keys.tap("ZOOM_IN", float(h.get("first_person_zoom_in_s", 3.0)))
                from ..perception.camera import apply_first_person_pitch
                time.sleep(0.3)
                apply_first_person_pitch(self.keys, self.vision_cfg)
            else:
                self.keys.tap("ZOOM_OUT", float(h.get("third_person_zoom_out_s", 1.5)))
            time.sleep(0.3)
        except Exception as e:  # noqa: BLE001
            print(f"\n[vision] camera zoom failed: {e}")

    # -- look before moving (28 Nov) ---------------------------------------------------------
    def _scan_cfg(self) -> dict:
        return dict(self.vision_cfg.get("scan", {}) or {})

    def _start_by_radar(self) -> bool:
        """
        A waypoint whose place isn't known (a mission's): turn to where its arrow points and take that for a first
        guess. 25 Dec: that was two alignments and a 2 s run straight ahead, 17 to 20 s, to learn which way he faces.
        """
        nav = self.navigator
        if self.true_heading() is None:
            return False
        self.keys.stop_movement()
        for _ in range(3):
            a = self._steady_arrow()
            if a is None:
                return False
            a = (a + 180.0) % 360.0 - 180.0             # to the right of where he faces
            if abs(a) < 22.5:
                break
            nav.face(self.true_heading())
            nav.pivot(1 if a > 0 else -1, abs(a))
        pos, d, h = self.read_position(), self.read_target_distance(), self.true_heading()
        if pos is None or h is None:
            return False
        nav.reset_estimator()
        nav.face(h)
        nav._anchor(pos)
        if d is not None:
            nav.estimator.add(pos, d, "N", h)
            est = nav.estimator.solve()
            if est is not None:
                nav.target_wx, nav.target_wz = est
                print(f"   He faces {self.facing() or 0.0:.0f} deg. First target guess: ({est[0]:.0f},{est[1]:.0f}) dist={d}m "
                      f"(±{nav.estimator.sigma_m:.0f}m)")
            nav.observe_target(pos, d, None)
        return True

    def _compass(self, max_s: float = 14.0):
        """
        Absolute heading from a waypoint arrow (Marc, 28 Nov: "we can make one"). The arrow
        shows the waypoint's bearing relative to the facing in 8 sectors. Turning right at a
        steady rate, the moment it enters 'N' and the moment it leaves 'N' straddle the exact
        facing-the-waypoint instant; their midpoint is it (reading delays cancel: both edges
        are late by the same amount). The time between them should be one 45 deg sector, a
        check on both the arrow and the turn rate. Any row of the waypoint panel will do, as
        long as its distance says which known position it is (17:31 run: 24 of 31 scans had
        no compass because the row named like the target was some other, stale waypoint).
        Returns (heading now, sector width deg) or (None, why).
        """
        h = self.true_heading()
        if h is not None:
            return h, "radar"
        cands = [c for c in (getattr(self, "_wp_cands", None) or [self._wp_xz]) if c is not None]
        if not cands:
            # 25 Dec 01:25, Theed, a mission's waypoint: he knew where it was to 2 m, by his own measuring, and
            # still "no waypoint position", so not one of 14 looks round was taken. Good to 6 degrees will do.
            nav, e = self.navigator, self.navigator.estimator
            t, d = (nav.target_wx, nav.target_wz), self.last_valid_dist
            if t[0] is not None and t[1] is not None and e.sigma_m is not None and d and e.sigma_m <= 0.1 * d:
                cands = [t]
        if not cands or self._yaw is None:
            return None, "no waypoint position" if not cands else "no tracker"
        pos = self.read_position()
        if pos is None:
            return None, "no position"
        rate = self._yaw.rate                                   # rad/s, standing turn

        def rows():
            try:
                return list(self.hud.waypoints(self.screen.grab(), self.should_stop))
            except Exception:  # noqa: BLE001
                return []

        def readings(d):
            # 2 Dec 17:02 run: the row read 153 for 13 m (the arrow next to it read as a digit,
            # the same misread the drive repairs: repair_extra_digit). The compass compared the raw
            # 153 and found no row, so 4 of 9 stuck scans were skipped. Try the reading with
            # each digit dropped too.
            s = str(int(d))
            out = [float(d)]
            if len(s) >= 2:
                out += [float(s[:i] + s[i + 1:]) for i in range(len(s))]
            return out

        # pick the panel row whose distance matches one of the known positions
        pick, seen = None, rows()
        for w in seen:
            d = getattr(w, "distance", None)
            if d is None or not getattr(w, "arrow", None):
                continue
            for c in cands:
                want = math.hypot(c[0] - pos[0], c[1] - pos[1])
                for dv in readings(d):
                    if want >= 3.0 and abs(dv - want) <= 5.0 + 0.1 * want:
                        if pick is None or abs(dv - want) < pick[2]:
                            pick = (c, dv, abs(dv - want))
        if pick is None:
            return None, "no waypoint row matches a known position"
        wp, wp_d, _ = pick
        tol = 4.0 + 0.05 * wp_d
        near = {w.arrow for w in seen if getattr(w, "arrow", None) and getattr(w, "distance", None) is not None
                and abs(float(w.distance) - wp_d) <= tol}
        if len(near) > 1:                                       # two waypoints about as far, elsewhere
            return None, "two waypoints at that distance"
        self._wp_xz = wp

        def arrow():
            # 24 Dec, live, Yavin 4: the first look read 77 for 7 m, and then every row with the true 7
            # was "another waypoint": 14 s of turning, no compass. The repaired distance counts, and a
            # row whose distance only fits with a digit dropped, when there's one of those.
            got = [(w.arrow, float(w.distance)) for w in rows()
                   if getattr(w, "arrow", None) and getattr(w, "distance", None) is not None]
            true = [(abs(d - wp_d), a) for a, d in got if abs(d - wp_d) <= tol]
            if true:
                return min(true)[1]
            odd = {a for a, d in got if any(abs(v - wp_d) <= tol for v in readings(d))}
            return odd.pop() if len(odd) == 1 else None

        k = self.keys
        k.stop_movement()
        k.key_up("FORWARD")
        time.sleep(0.15)
        a0 = arrow()
        if a0 is None:
            return None, "the matching row has no arrow"
        if a0 == "N":                                          # already facing it: back out left first
            k.key_down("LEFT")
            t0 = time.time()
            while time.time() - t0 < 4.0 and arrow() == "N":
                pass
            k.key_up("LEFT")
            self._note_turn(-1, time.time() - t0)
            time.sleep(0.1)
        k.key_down("RIGHT")
        t0, t_in, t_out, prev, left = time.time(), None, None, None, None
        max_s = min(max_s, math.radians(450.0) / rate)         # once round and a bit: N has gone by
        try:
            while time.time() - t0 < max_s:
                if self.should_stop():
                    return None, "stopped"
                a = arrow()
                t = time.time()
                if a == "N" and prev not in (None, "N") and t_in is None:
                    t_in = t
                elif a == "N":
                    left = None                         # still N: the reading in between was a misread
                elif prev == "N" and t_in is not None and left is None:
                    left = t
                elif left is not None and a is not None:    # and a second one that isn't N
                    if rate * (left - t_in) >= math.radians(25.0):
                        t_out = left
                        break
                    t_in = left = None                  # N for a moment: a misread. Look on
                if a is not None:
                    prev = a
        finally:
            k.key_up("RIGHT")
            t_end = time.time()
            self._note_turn(1, t_end - t0)              # also when it fails, he has turned
        if t_in is None or t_out is None:
            return None, "arrow never crossed N"
        width = math.degrees(rate * (t_out - t_in))
        if not 25.0 <= width <= 70.0:
            return None, f"N sector {width:.0f} deg wide, not ~45"
        dx, dz = wp[0] - pos[0], wp[1] - pos[1]
        n = math.hypot(dx, dz)
        from ..perception.visual_yaw import rotate_heading
        h = rotate_heading((dx / n, dz / n), rate * (t_end - (t_in + t_out) / 2))
        return h, width

    def _note_turn(self, side: int, secs: float):
        """Tell the navigator's own heading about a turn made here. 24 Dec, live, Keren: a compass
        look that failed had turned him 133 deg, nobody counted it, and he walked off with it."""
        try:
            self.navigator.note_turn(side, secs, standing=True)
        except Exception:  # noqa: BLE001
            pass

    def _scan(self, why: str, pos=None):
        """A scan stands still for ~30 s: don't let that count against the no-progress limit
        (28 Nov 18:14: the start scan ate 35 s of leg 1's 45 s and it gave up having barely moved)."""
        t0 = time.time()
        try:
            return self._scan_once(why, pos)
        finally:
            try:                                    # standing still on purpose isn't being stuck
                self.navigator.note_idle(time.time() - t0 + 0.6)
            except Exception:  # noqa: BLE001
                pass
            if getattr(self, "_np_t", None) is not None:
                self._np_t += time.time() - t0

    def _scan_once(self, why: str, pos=None):
        """
        Look before moving (Marc, 28 Nov): stand still, turn a full circle in steps, and put a
        depth frame from every step into the vision map, so D* plans in what's really around
        the bot instead of discovering walls by walking into them. Still frames (validated:
        depth within ~1 m to 12 m), the position fixed, the heading absolute from the compass
        and carried round by the visual turn between steps (28 Nov spin: 351.3 vs 351.0 deg).
        A scan that can't get an absolute heading maps nothing (walls in the wrong place are
        worse than none).
        """
        vm, ty = self.vision, self._yaw
        if vm is None or ty is None:
            return False
        c = self._scan_cfg()
        try:
            pos = self.read_position() or pos
            if pos is None:
                return False
            if not self._fp:
                self._vision_first_person(True)
                ty.heading = None                       # nothing has followed his turns until now
            h, info = self._compass()
            if h is None:
                if ty.heading is None or ty.dead_reckoned:
                    print(f"\n[scan] {why}: no compass ({info}) and no trusted heading: skipped")
                    self.rec.event("scan_skipped", why=why, compass=info)
                    return False
                h, info = ty.heading, f"tracker ({info})"
            ty.yaw.reset()
            ty.heading, ty.source, ty.dead_reckoned, ty._pending = h, "compass", False, 0.0
            step = float(c.get("step_deg", 24.0))
            n = int(math.ceil(360.0 / step))
            secs = math.radians(step) / ty.rate
            settle = float(c.get("settle_s", 0.2))
            p = (float(pos[0]), float(pos[1]))
            cells0, frames0 = len(vm.layer), vm.frames
            start_h = h
            from ..perception.visual_yaw import angle_between, rotate_heading
            self._spin_turned = self._spin_visual = None
            if c.get("mode", "spin") == "spin":
                shots, turned, h, frame, completed = self._scan_spin(ty, h, step)
            else:
                shots, turned, h, frame, completed = self._scan_steps(ty, h, step, n, secs, settle)
            # 24 Dec (new character, default key bindings): RIGHT was a sidestep, the view never
            # moved, and two runs spent 16 min "turning" and filing bumps from a wrong heading.
            # A full circle of key time with no turn in the picture: stop the run and say so.
            if (self._spin_turned is not None and self._spin_visual is not None
                    and abs(math.degrees(self._spin_turned)) >= 300.0
                    and abs(math.degrees(self._spin_visual)) < float(c.get("min_visual_turn_deg", 60.0))):
                self._turn_dead = True
                print(f"\n[scan] {why}: held the turn key for a full circle and the view didn't turn. "
                      f"Check the character's key bindings (Options > Keymap): LEFT/RIGHT must turn")
                self.rec.event("turn_keys_dead", frame, why=why, pos=p,
                               key_turn_deg=round(math.degrees(self._spin_turned), 1),
                               visual_turn_deg=round(math.degrees(self._spin_visual), 1))
                return False
            closure = math.degrees(angle_between(start_h, h)) if h is not None else None
            # 28 Nov 18:37 run: loop errors 10-28 deg (one 44) smeared every wall round the scan
            # spot, and 41 scans stacked into a map of black spokes. Close the loop before mapping:
            # the last frame looks the same way as the first, so matching those two (a tiny turn,
            # many matches) gives the true end heading. Spread the difference over the turn (the
            # drift grows with each step). Can't match them: keep the scan only if it closed.
            fix, how = 0.0, "none"
            y_close = None
            if h is not None and completed and shots and c.get("loop_closure", True):
                try:
                    y_close = ty.yaw.yaw_between(ty.yaw._prep(shots[0][0]), ty.yaw._prep(frame))
                except Exception:  # noqa: BLE001
                    y_close = None
            if completed and getattr(self, "_spin_ring", False):
                how = "radar"                                  # nothing was reckoned: nothing to spread
            elif y_close is not None:
                fix, how = angle_between(h, rotate_heading(start_h, y_close)), "loop closure"
                h = rotate_heading(h, fix)
                ty.heading = h
            elif completed and getattr(self, "_spin_turned", None):
                # can't match the views: trust the key time for the total turn instead
                fix, how = angle_between(h, rotate_heading(start_h, self._spin_turned)), "key time"
                h = rotate_heading(h, fix)
                ty.heading = h
            elif closure is None or abs(closure) > float(c.get("max_loop_err_deg", 12.0)):
                print(f"\n[scan] {why}: loop error {closure} deg, first/last frames don't match: nothing mapped")
                self.rec.event("scan_rejected", why=why, loop_error_deg=closure)
                shots = []
            if abs(math.degrees(fix)) > float(c.get("max_fix_deg", 45.0)):
                print(f"\n[scan] {why}: loop closure moves it {math.degrees(fix):.0f} deg: nothing mapped")
                self.rec.event("scan_rejected", why=why, fix_deg=round(math.degrees(fix), 1))
                shots = []
            fresh = c.get("fresh_map", "local")
            voting = bool(getattr(vm, "voting", False))         # 29 Nov: votes replace the wipe
            if voting:
                fresh = None
            if shots and fresh:                                 # Marc, 28 Nov: each good scan replaces
                if fresh == "all":                              # the map, so errors can't pile up;
                    gone = vm.clear()                           # "local": only within its view
                    cells0 = 0
                else:
                    gone = vm.clear_around(p)
                if gone:
                    self.planner.note_hints(gone)
            if shots and voting:
                vm.begin_scan()
            used = []
            for frame, hs, t in shots:
                hc = rotate_heading(hs, fix * (t / turned)) if turned > 0 else hs
                used.append((frame, hc, t))
                vm._t = -1e9                                    # never throttled inside a scan
                changed = vm.tick(frame, p, hc)
                if changed:
                    self.planner.note_hints(changed)
                vm.last = {}
            if shots and voting:
                changed = vm.end_scan(p)
                if changed:
                    self.planner.note_hints(changed)
            if used and self.vision_cfg.get("save_scan_frames", False):
                self._save_scan_frames(used, p, why, info, fix, how)
            self._vision_poses.append(p)
            self._scans.append(p)
            try:                                               # the navigator's own heading is stale
                self.navigator._seed_heading(h)
                self.navigator._prev_pos = None
            except Exception:  # noqa: BLE001
                pass
            self._save_scan_picture(p)
            cinfo = info if isinstance(info, str) else f"N sector {info:.0f} deg"
            print(f"\n[scan] {why}: {vm.frames - frames0} frames, {len(vm.layer) - cells0:+d} D* cells, "
                  f"compass {cinfo}, loop error {closure if closure is None else round(closure, 1)} deg, "
                  f"fixed {math.degrees(fix):+.1f} deg by {how}")
            self.rec.event("scan", self.screen.grab(), why=why, pos=p, frames=vm.frames - frames0,
                           cells=len(vm.layer) - cells0, compass=info if isinstance(info, str) else round(info, 1),
                           loop_error_deg=None if closure is None else round(closure, 1),
                           fix_deg=round(math.degrees(fix), 1), fixed_by=how,
                           key_turn_deg=(None if self._spin_turned is None else round(math.degrees(self._spin_turned), 1)),
                           visual_turn_deg=(None if self._spin_visual is None else round(math.degrees(self._spin_visual), 1)),
                           align=getattr(vm, "last_align", None))
            return True
        except Exception as e:  # noqa: BLE001 - a scan is a bonus; never stop the run for it
            print(f"\n[scan] {why} failed: {type(e).__name__}: {e}")
            self.rec.event("scan_failed", why=f"{type(e).__name__}: {e}")
            return False

    def _save_scan_frames(self, used, p, why, info, fix, how):
        """scan_NN_frames/ in the run folder (29 Nov): every frame a scan mapped, half size, with
        the position and heading it was mapped at, so scans can be replayed and tuned offline."""
        d = getattr(self.rec, "dir", None)
        if d is None:
            return
        try:
            import json

            import cv2
            out = d / f"scan_{len(self._scans) + 1:02d}_frames"
            out.mkdir(parents=True, exist_ok=True)
            meta = {"pos": [float(p[0]), float(p[1])], "why": why, "fix_deg": round(math.degrees(fix), 2),
                    "fixed_by": how, "compass": info if isinstance(info, str) else float(info), "frames": []}
            for i, (frame, hc, t) in enumerate(used):
                img = frame
                if hasattr(img, "shape") and img.shape[1] > 1280:
                    img = cv2.resize(img, (img.shape[1] // 2, img.shape[0] // 2), interpolation=cv2.INTER_AREA)
                name = f"{i:02d}.jpg"
                cv2.imwrite(str(out / name), img, [cv2.IMWRITE_JPEG_QUALITY, 90])
                hv = hc.tolist() if hasattr(hc, "tolist") else (list(hc) if isinstance(hc, (tuple, list)) else hc)
                meta["frames"].append({"file": name, "heading": hv, "t": float(t)})
            (out / "scan.json").write_text(json.dumps(meta, indent=1))
        except Exception as e:  # noqa: BLE001
            print(f"\n[scan] saving frames failed: {e}")

    def _save_scan_picture(self, p):
        """scan_NN.png in the run folder: what this one scan saw (with fresh_map, the end-of-run
        picture only shows the last scan)."""
        d = getattr(self.rec, "dir", None)
        if d is None or self.vision is None:
            return
        try:
            import cv2

            from .occupancy import render_topdown
            m = float(self.vision_cfg.get("refresh_radius_m", 15)) + 5
            x0, x1, z0, z1 = p[0] - m, p[0] + m, p[1] - m, p[1] + m
            res = self.db.res
            marks = [((c["cx"] + 0.5) * res, (c["cz"] + 0.5) * res, c["state"])
                     for c in self.db.get_cells_in_region(self.planet, x0, x1, z0, z1)]
            img = render_topdown(self.vision.grid, x0, z0, x1, z1, marks=marks, points=[(p[0], p[1], "")])
            cv2.imwrite(str(d / f"scan_{len(self._scans):02d}.png"), img)
        except Exception as e:  # noqa: BLE001
            print(f"\n[scan] picture failed: {e}")

    def _scan_steps(self, ty, h, step, n, secs, settle):
        """The 28 Nov first version: tap, stop, settle, look; n times round."""
        from ..perception.visual_yaw import angle_between
        shots, turned, frame = [], 0.0, None
        for i in range(n + 1):
            if self.should_stop():
                return shots, turned, h, frame, False
            time.sleep(settle)
            frame = self.screen.grab()
            prev = h
            h = ty.update(frame, None)
            if h is None:
                return shots, turned, h, frame, False
            if i:
                turned += angle_between(prev, h) % (2 * math.pi)
            if i < n:                                           # the last frame only closes the loop
                shots.append((frame, h, turned))
                self.keys.tap("RIGHT", secs)
        return shots, turned, h, frame, True

    def _scan_spin(self, ty, h, step):
        """
        One smooth full circle (Marc, 28 Nov: "is it possible to speed up the scan?"): hold RIGHT
        and look all the way round, ~9 s, instead of 20 tap-stop-settle steps (~20 s).
        Headings come from the key clock, not the visual turn: holding the key turns at a steady
        rate, and the visual turn read every spin 30-47 deg long (21:26 run, 32 scans, every
        one needed a fix of -10 to -32 deg). The loop closure (last frame vs first) then takes
        out what's left of the rate error. A depth frame every step_deg; ends a few degrees past
        the start so the last frame closes the loop.
        Sets self._spin_turned (key-time turn) and self._spin_visual (the visual turn over the
        same spin, logged so the visual yaw scale can be checked).
        """
        from ..perception.visual_yaw import angle_between, rotate_heading
        c = self._scan_cfg()
        raw = getattr(self.keys, "_keys", self.keys)            # TurnSpy would count the hold twice
        limit = 2 * math.pi + math.radians(float(c.get("overshoot_deg", 4.0)))
        rate = ty.rate * float(c.get("spin_rate_scale", 1.0))
        hold = limit / rate
        h0 = h
        frame = self.screen.grab()
        hv = ty.update(frame, None) or h
        shots, nxt, completed, visual = [(frame, h0, 0.0)], math.radians(step), False, 0.0
        self._spin_ring = self.true_heading(frame) is not None      # every picture says itself which way it looks
        self._spin_turned = self._spin_visual = None
        raw.key_down("RIGHT")
        t0 = t = time.time()
        try:
            while not self.should_stop():
                frame = self.screen.grab()
                now = time.time()
                ty.note_turn(1, now - t)
                t = now
                prev, hv = hv, ty.update(frame, None)
                if hv is None:
                    break
                visual += angle_between(prev, hv)
                turned = (now - t0) * rate
                if now - t0 >= hold:
                    completed = True
                    break
                if turned >= nxt and turned < 2 * math.pi:
                    ring = self.true_heading(frame) if self._spin_ring else None
                    self._spin_ring = ring is not None
                    shots.append((frame, ring or rotate_heading(h0, turned), turned))
                    nxt += math.radians(step)
        finally:
            raw.key_up("RIGHT")
        t_end = time.time()
        ty.note_turn(1, t_end - t)
        turned = (t_end - t0) * rate
        time.sleep(float(c.get("settle_s", 0.2)))
        h = (self.true_heading() if self._spin_ring else None) or rotate_heading(h0, turned)
        if completed:                                           # the still frame closes the loop
            frame = self.screen.grab()
            prev, hv = hv, ty.update(frame, None)
            if hv is None:
                completed = False
            else:
                visual += angle_between(prev, hv)
                self._spin_turned, self._spin_visual = turned, visual
        ty.heading, ty.source, ty.dead_reckoned = h, "keys", False
        return shots, turned, h, frame, completed

    def _route_progress(self, pos) -> bool:
        """
        Progress along D*'s route, not just straight-line distance (28 Nov 21:26 run: the bot got
        46 m north of the starport door with the ring wall in between; going round meant getting
        no closer for a minute, and no_progress stopped every detour D* chose). True when D*'s
        cost to the goal has dropped by no_progress_m since the last progress AND the bot has
        moved that far from where that was (bumping and replanning on one spot doesn't count).
        New walls raise the cost: that's the new baseline, the clock keeps running.
        """
        c = self.cfg
        if not c.get("no_progress_by_route", True) or pos is None:
            return False
        try:
            if not getattr(self, "planner_active", False) or self.planner is None:
                return False
            cost = self.planner.path_cost() * self.navigator.cell
        except Exception:  # noqa: BLE001
            return False
        if not (cost == cost and cost < 1e8):
            return False
        m = float(c.get("no_progress_m", 5.0))
        if self._np_cost is None or cost > self._np_cost:
            self._np_cost = cost
            if self._np_at is None:
                self._np_at = pos
            return False
        if cost < self._np_cost - m and (
                self._np_at is None or math.hypot(pos[0] - self._np_at[0], pos[1] - self._np_at[1]) >= m):
            self._np_cost, self._np_at = cost, pos
            return True
        return False

    def _dstar_heads_for_goal(self, pos, goal, max_deg=35.0) -> bool:
        """D*'s route, 4+ m out, points within max_deg of the straight line to the goal."""
        try:
            if pos is None or goal is None:
                return True
            pts = self.planner.get_planned_path(max_steps=8)
            if not pts:
                return True
            far = next((q for q in pts if math.hypot(q[0] - pos[0], q[1] - pos[1]) >= 4.0), pts[-1])
            a = math.atan2(far[1] - pos[1], far[0] - pos[0])
            b = math.atan2(goal[1] - pos[1], goal[0] - pos[0])
            d = abs((a - b + math.pi) % (2 * math.pi) - math.pi)
            return math.degrees(d) <= float(max_deg)
        except Exception:  # noqa: BLE001
            return True

    def _route_walked(self, pos, start=False) -> bool:
        """
        Is the next skip_walked_m of D*'s route ground he has walked before? Then a scan can't
        change anything: scans never price walked cells. (24 Dec, 14:02 run: six scans of 10-36 s,
        five of them on ground he had crossed on 2 Dec, in a 251 s trip.)
        """
        m, ev, nav = float(self._scan_cfg().get("skip_walked_m", 12.0)), self.planner.evidence, self.navigator
        if m <= 0 or ev is None or pos is None or not self.cfg.get("hop_mode", True):
            return False
        try:
            if start and not self.planner_active and nav.known_target is not None:
                nav.observe_target((pos[0], pos[1]), math.hypot(nav.known_target[0] - pos[0],
                                                                nav.known_target[1] - pos[1]))
            if not self.planner_active:
                return False
            path = self.planner.get_planned_path(max_steps=int(m / float(self.db.res)) + 1)[1:]
            # 24 Dec, evening: 13 of the last 13 scans were on ground he had walked, 97 s in one walk of
            # 210: one cell he had passed a metre beside was enough. Within a metre counts.
            near = [(0, 0)] + [(dx, dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1) if dx or dz]
            return len(path) >= 1 and all(any(ev.lived_in((n[0] + dx, n[1] + dz)) > 0 for dx, dz in near)
                                          for n in (nav._node(*q) for q in path))
        except Exception as e:  # noqa: BLE001 - then he just looks
            print(f"[vision] route check failed ({type(e).__name__}: {e})")
            return False

    def _heading_by_edge(self) -> bool:
        """
        Which way does he face? Turn left in small steps until the waypoint arrow jumps to its next
        position: at that moment the target is exactly on the line between two sectors, 22.5 deg
        past the old one. Good to ~5 deg in about 2 s (a start scan takes 10-36 s).
        """
        nav, pos = self.navigator, self.read_position()
        if nav.known_target is None or pos is None or self.mounted:
            return False
        dx, dz = nav.known_target[0] - pos[0], nav.known_target[1] - pos[1]
        if math.hypot(dx, dz) < 12.0:
            return False
        a, step = self._steady_arrow(), 5.0
        if a is None:
            return False
        for _ in range(14):
            self.keys.tap("LEFT", step / nav.turn_rate(standing=True))
            self._note_turn(-1, step / nav.turn_rate(standing=True))
            time.sleep(0.1)
            b = self._steady_arrow()
            if b is None:
                return False
            if b != a:
                if (b - a) % 360 != 45:
                    return False                        # jumped: a misread, or it isn't turning like it should
                rel = a + 22.5 + step / 2.0
                f = math.atan2(dz, dx) - int(self.cfg.get("right_turn_sign", -1)) * math.radians(rel)
                nav._seed_heading((math.cos(f), math.sin(f)))
                nav._hvar = 5.0 ** 2
                nav._anchor(pos)
                self.rec.event("heading_by_edge", pos=pos, arrow=b, heading=nav.heading)
                return True
        return False

    def _which_way(self, compass: bool = True) -> bool:
        """His heading without a scan: the arrow's edge (2 s), once more if that was misread, and then the
        compass turn (10 s). 24 Dec 21:46, Mos Eisley: one misread arrow on ground he knew cost a
        whole look round."""
        h, pos = self.true_heading(), self.read_position()
        if h is not None and pos is not None:
            self.navigator.face(h)
            self.navigator._anchor(pos)
            return True
        if self._heading_by_edge() or self._heading_by_edge():
            return True
        if not compass:
            return False
        h, _info = self._compass()
        pos = self.read_position()
        if h is None or pos is None:
            return False
        self.navigator._seed_heading(h)
        self.navigator._anchor(pos)
        return True

    def _look_then_move(self, pos) -> bool:
        """
        Marc, 28 Nov: "scan, plan a course, move to its visual limit, scan again, repeat. I don't
        know why we are still running blind." The 22:07 run bumped 114 times and scanned 28:
        between scans D* drove on through ground nobody had looked at. Now the bot is on a
        leash from its last scan: once it has gone step_m from it, or D*'s next edge_ahead_m
        leads into ground the scans haven't seen, it stops and looks again. Returns True when
        it scanned (the caller skips this tick and carries on with the new map).
        """
        c = self._scan_cfg()
        if not c.get("step_mode", False) or pos is None or self.vision is None or self._yaw is None:
            return False
        nav = self.navigator
        if nav.state != nav.MOVING or not self._scans:
            return False
        p = (float(pos[0]), float(pos[1]))
        last = self._scans[-1]
        gone = math.hypot(p[0] - last[0], p[1] - last[1])
        tried = getattr(self, "_leash_try", None)
        if tried is not None and math.hypot(p[0] - tried[0], p[1] - tried[1]) < 3.0:
            return False                                # a scan just failed here: walk on a bit first
        if self._route_walked(p):
            return False
        why = None
        g = getattr(nav, "_goal_xy", None)
        near_goal = g is not None and math.hypot(g[0] - p[0], g[1] - p[1]) <= float(c.get("skip_near_goal_m", 10.0))
        if gone >= float(c.get("step_m", 8.0)) and not near_goal:
            # (2 Dec run C: a 17 s step scan 1 m from the goal; the last scan already saw it)
            why = "step"
        elif gone >= 3.0:
            try:
                ahead = float(c.get("edge_ahead_m", 4.0))
                pts = [q for q in self.planner.get_planned_path(max_steps=6)
                       if math.hypot(q[0] - p[0], q[1] - p[1]) <= ahead]
                if pts:
                    g = self.vision.grid
                    ci, cj = g.cell([q[0] for q in pts], [q[1] for q in pts])
                    if (g.logodds(ci, cj) == 0.0).any():
                        why = "edge"                    # the route runs off the seen map
            except Exception:  # noqa: BLE001
                pass
        if why is None:
            return False
        self.keys.key_up("FORWARD")
        ok = self._scan(why, p)
        self._leash_try = None if ok else p
        if not self._hopping:                           # (the next hop turns him first)
            self.keys.key_down("FORWARD")
        return bool(ok)

    def _maybe_scan_on_stuck(self, pos):
        """Hit something: look round before the unstick (Marc, 28 Nov: from the first bump, so
        the map fills in wherever it meets an obstacle). Once per spot: not within stuck_gap_m
        (default min_gap_m) of an earlier scan."""
        c = self._scan_cfg()
        self._shut_chat("stuck", every_s=60.0)
        if not c.get("on_stuck", True) or self.vision is None or self._yaw is None or pos is None:
            return
        if self.navigator._recal_cycles < int(c.get("after_stucks", 1)):
            return
        if self._route_walked(pos):
            # on ground he knows a scan can't show anything new. What's wrong there is most often
            # which way he thinks he faces: 2 s instead of 15 to 20
            self._which_way(compass=False)
            return
        gap = float(c.get("stuck_gap_m", c.get("min_gap_m", 8.0)))
        if any(math.hypot(pos[0] - q[0], pos[1] - q[1]) < gap for q in self._scans):
            return
        self._scan("stuck", pos)

    def _start_heading_tracker(self, settings):
        """28 Nov: carry the camera heading through turns from the pictures (VisualYaw) and the
        turn keys (TurnSpy), anchored on the straight walked track. Before this, vision only ran
        after 5 m of straight walking: 14-23% of the moving time in the 28 Nov runs, blind on
        every approach after a turn. vision.visual_heading: false = the old track-only heading."""
        if not self.vision_cfg.get("visual_heading", True) or self.vision is None:
            return
        try:
            from ..perception.visual_yaw import HeadingTracker, TurnSpy, VisualYaw
            vy = VisualYaw(self.vision.camera, mask_boxes=self.vision.boxes,
                           yaw_scale=float(self.vision_cfg.get("yaw_scale", 1.0)))
            rate = float(self.vision_cfg.get("standing_turn_deg_s")
                         or settings.raw.get("navigation", {}).get("standing_turn_deg_s", 42.0))
            self._yaw = HeadingTracker(vy, standing_turn_deg_s=rate)
            self.keys = TurnSpy(self.keys, self._yaw)
            print(f"[runner] visual heading ON (yaw scale {vy.yaw_scale}, turn rate {rate} deg/s)")
        except Exception as e:  # noqa: BLE001 - fall back to the track heading
            print(f"[runner] visual heading OFF, can't start: {type(e).__name__}: {e}")
            self._yaw = None

    def _log_walk_frame(self, frame, pos, spd_pct):
        """29 Nov (Marc): training data for a "will I hit something if I walk on?" model.
        While on foot, a small first-person frame every walk_frames.interval_s goes to
        walk_frames/ in the run folder, with the time (same clock as events.jsonl), position,
        speed and heading. tools/label_walk_frames.py labels them afterwards from what happened
        next: a stuck within ~1.5 s = blocked ahead, a few metres of free walking = clear.
        Never raises; capped per run."""
        if not self._fp:
            return                                      # these are for the first-person view
        c = dict(self.s.raw.get("walk_frames", {}) or {})
        if not c.get("enabled", False) or frame is None or pos is None or self.mounted:
            return
        d = getattr(self.rec, "dir", None)
        if d is None:
            return
        if getattr(self, "_walk_dir", None) != d:              # a new leg: a new run folder
            self._walk_dir, self._walk_n, self._walk_t = d, 0, 0.0
        now = time.time()
        if now - getattr(self, "_walk_t", 0.0) < float(c.get("interval_s", 0.5)):
            return
        n = getattr(self, "_walk_n", 0)
        if n >= int(c.get("max_per_run", 6000)):
            return
        try:
            import json

            import cv2
            out = d / "walk_frames"
            if n == 0:
                out.mkdir(parents=True, exist_ok=True)
            w = int(c.get("width", 640))
            img = frame
            if hasattr(img, "shape") and img.shape[1] > w:
                img = cv2.resize(img, (w, int(img.shape[0] * w / img.shape[1])), interpolation=cv2.INTER_AREA)
            name = f"{n:05d}.jpg"
            cv2.imwrite(str(out / name), img, [cv2.IMWRITE_JPEG_QUALITY, int(c.get("jpeg_quality", 85))])
            nav = self.navigator
            h = nav.heading
            yh = getattr(self._yaw, "heading", None) if self._yaw is not None else None
            rec = {"t": self.rec.t(), "file": name, "pos": [float(pos[0]), float(pos[1])],
                   "speed_pct": None if spd_pct is None else round(float(spd_pct), 3),
                   "state": nav.state, "planet": self.planet,
                   "heading": None if h is None else [round(float(h[0]), 4), round(float(h[1]), 4)],
                   "visual_heading": (None if yh is None else [round(float(v), 4) for v in yh]
                                      if hasattr(yh, "__len__") else round(float(yh), 4))}
            with open(out / "frames.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            self._walk_t, self._walk_n = now, n + 1
        except Exception as e:  # noqa: BLE001
            if not getattr(self, "_walk_err", False):
                print(f"\n[walk_frames] off for this run: {type(e).__name__}: {e}")
                self._walk_err = True
            self._walk_n = 10 ** 9

    def _vision_tick(self, frame, pos):
        """One depth frame into the vision map while moving. The heading comes from the visual
        heading tracker (fed every tick, through pivots), anchored on the straight walked track;
        without the tracker, from the track alone. Never raises; an error turns the vision map
        off for the rest of the run and is logged."""
        vm = self.vision
        if vm is None or pos is None or frame is None or not self._fp:
            return
        nav = self.navigator
        try:
            moving = nav.state == nav.MOVING
            if not moving:
                self._vision_track.clear()              # a stop or pivot breaks the line
            track = self._vision_heading((float(pos[0]), float(pos[1]))) if moving else None
            heading = track
            if self._yaw is not None:
                try:
                    heading = self._yaw.update(frame, track)
                except Exception as e:  # noqa: BLE001 - the tracker is an extra; keep vision going
                    print(f"\n[vision] heading tracker error, back to the track heading: {type(e).__name__}: {e}")
                    self.rec.event("vision_heading_off", why=f"{type(e).__name__}: {e}")
                    self._yaw, heading = None, track
            if not moving or heading is None:
                return
            if not self._scan_cfg().get("map_while_moving", True):
                return                                  # look-then-move: only still scans map
            if float(frame.mean()) < 3.0:
                return                                  # black frame: nothing to see
            t0 = time.time()
            drops = vm.dropped
            changed = vm.tick(frame, (float(pos[0]), float(pos[1])), heading)
            if vm.dropped > drops and vm.dropped <= 3:  # say why the first few frames were dropped
                self.rec.event("vision_drop", frame if vm.dropped == 1 else None,
                               why=vm.last_drop, dropped=vm.dropped, frames=vm.frames)
            if not vm.last and not changed:
                return                                  # throttled or dropped: not this tick
            self.planner.note_hints(changed)
            self._vision_poses.append((float(pos[0]), float(pos[1])))
            now = time.time()
            if now - self._vision_t_log >= 30.0 or (changed and len(changed) > 20):
                self._vision_t_log = now
                self.rec.event("vision_map", frames=vm.frames, dropped=vm.dropped, last=vm.last,
                               cells=len(vm.layer),
                               heading=(dict(self._yaw.stats, source=self._yaw.source)
                                        if self._yaw is not None else "track"),
                               changed=len(changed), ms=round((now - t0) * 1000, 1),
                               depth_ms=getattr(vm.depth, "last_ms", None))
            vm.last = {}
        except Exception as e:  # noqa: BLE001 - the map is a guide; never let it stop the drive
            print(f"\n[vision] error, vision map off for this run: {type(e).__name__}: {e}")
            self.rec.event("vision_off", why=f"{type(e).__name__}: {e}")
            self.vision = None
            if self.planner is not None:
                self.planner.hints = None

    def _vision_heading(self, pos, baseline_m: float = 5.0, max_off_m: float = 1.0, max_age_s: float = 4.0):
        """
        Which way the camera faces, from the track itself: the direction from where the bot was
        at least `baseline_m` ago to where it is now, if every reading in between lies within
        `max_off_m` of that line (it walked straight; first person faces the walking direction).
        28 Nov: the navigator's tick-to-tick heading (2-3 m between whole-metre HUD readings)
        jumps 15-35 deg on a straight plaza run, so its "stable" check almost never passed and
        vision got 2 frames in 64 s. Over 5 m the rounding error is about +-8 deg.
        """
        now = time.time()
        tr = self._vision_track
        if not tr or tr[-1][1] != pos:
            tr.append((now, pos))
        while tr and now - tr[0][0] > max_age_s:
            tr.popleft()
        start = None
        for t, p in reversed(tr):
            if math.hypot(pos[0] - p[0], pos[1] - p[1]) >= baseline_m:
                start = p
                break
        if start is None:
            return None
        dx, dz = pos[0] - start[0], pos[1] - start[1]
        L = math.hypot(dx, dz)
        ux, uz = dx / L, dz / L
        seg = False
        for t, p in tr:
            if p == start:
                seg = True
            if seg and abs(-(p[0] - start[0]) * uz + (p[1] - start[1]) * ux) > max_off_m:
                return None                             # it curved: the facing is uncertain
        return (ux, uz)

    def _vision_memory_file(self, planet):
        return self.s.data_path("vision_maps", f"{planet}.npz")

    def _vision_remember(self, planet=None):
        """Load this planet's saved vision map (once per planet; a planet change saves the old
        one first). 29 Nov (Marc): the bot keeps what it learns about each city."""
        vm = self.vision
        if vm is None or not self.vision_cfg.get("memory", True):
            return
        planet = planet or self.base_planet
        cur = getattr(self, "_vision_planet", None)
        if cur == planet:
            return
        try:
            if cur is not None:
                vm.save(self._vision_memory_file(cur))
            n = vm.load(self._vision_memory_file(planet))
            self._vision_planet = planet
            print(f"[vision] memory: {planet} map loaded ({n} tiles)")
            self.rec.event("vision_memory_loaded", planet=planet, tiles=n)
            if self.planner_active and n:
                self.planner.note_hints(set(vm.layer._mult))
        except Exception as e:  # noqa: BLE001 - never stop a run over the memory file
            print(f"\n[vision] memory load failed: {type(e).__name__}: {e}")
            self._vision_planet = planet

    def _vision_persist(self):
        vm, planet = self.vision, getattr(self, "_vision_planet", None)
        if vm is None or planet is None or not self.vision_cfg.get("memory", True):
            return
        try:
            n = vm.save(self._vision_memory_file(planet))
            self.rec.event("vision_memory_saved", planet=planet, tiles=n)
        except Exception as e:  # noqa: BLE001
            print(f"\n[vision] memory save failed: {type(e).__name__}: {e}")

    def _vision_save_map(self):
        """Top-down picture of what vision mapped this run, with the walked path and the nav DB's
        contact marks: the evidence for every review (vision_map.png in the run folder).
        29 Nov: also saves the planet's vision map (memory for the next run)."""
        self._vision_persist()
        vm, d = self.vision, getattr(self.rec, "dir", None)
        if vm is not None and not self._vision_poses:
            self.rec.event("vision_map_saved", frames=vm.frames, dropped=vm.dropped, cells=len(vm.layer),
                           note="nothing mapped this run")
        if vm is None or d is None or not self._vision_poses:
            return
        try:
            import cv2

            from .occupancy import render_topdown
            xs = [p[0] for p in self._vision_poses]
            zs = [p[1] for p in self._vision_poses]
            m = float(self.vision_cfg.get("refresh_radius_m", 15)) + 5
            x0, x1, z0, z1 = min(xs) - m, max(xs) + m, min(zs) - m, max(zs) + m
            res = self.db.res
            marks = []
            for c in self.db.get_cells_in_region(self.planet, x0, x1, z0, z1):
                marks.append(((c["cx"] + 0.5) * res, (c["cz"] + 0.5) * res, c["state"]))
            img = render_topdown(vm.grid, x0, z0, x1, z1, marks=marks, path=self._vision_poses)
            cv2.imwrite(str(d / "vision_map.png"), img)
            self.rec.event("vision_map_saved", frames=vm.frames, dropped=vm.dropped, cells=len(vm.layer),
                           heading=(dict(self._yaw.stats) if self._yaw is not None else "track"))
        except Exception as e:  # noqa: BLE001
            print(f"\n[vision] map picture failed: {e}")
        finally:
            self._vision_poses = []

    def _main_loop(self, run_id) -> bool:
        c, k, nav = self.cfg, self.keys, self.navigator
        lost_timer, panel_t = None, time.time()       # (panel_t: when the panel's distance was last read)
        lost_runs = 0                 # re-aligns in a row with no distance read in between
        self._run_track, self._crumbs = self._since_last_walk(), []
        if hasattr(self.planner, "new_walk"):
            self.planner.new_walk()
        self._alarm, self._run_away, self._down_t, self.attacked_at = Alarm(), False, None, None
        worse_ticks, look_t = 0, 0.0

        while True:
            if self.should_stop():
                print("\n🛑 Kill key pressed - stopping")
                self._end_reason = "kill key"
                return False

            # 25 Dec: reading the screen takes milliseconds now; ten looks a second are enough
            rest = float(c.get("tick_min_s", 0.0)) - (time.time() - look_t)
            if rest > 0:
                time.sleep(rest)
            look_t = time.time()
            frame = self.screen.grab()
            still = self.screen.still_for() if hasattr(self.screen, "still_for") else 0.0
            if still >= float(c.get("frozen_s", 12.0)):
                k.key_up("FORWARD")
                print(f"\n🧊  The picture hasn't changed for {still:.0f} s: the game has frozen or crashed. Stopping")
                self.rec.event("game_frozen", frame=frame, secs=round(still, 1))
                nav.forget_since(time.time() - still)
                self._end_reason = "game_frozen"
                return False
            px, _, pz = self.update_coords(frame)
            arrow, dist, _ = self.target_status(frame)
            pos = (px, pz) if px is not None else None
            h = self.true_heading(frame)
            self._note_danger(frame, pos, h)
            state = self._is_down(frame, pos)
            if state == "dead":
                print("\n☠️  Killed (health at nothing, the clone window is up): stopping")
                self.rec.event("dead", frame=frame, pos=pos)
                self.attacked_at, self._down_t = pos or self.attacked_at, None
                if pos is not None and self.dangers is not None and self.dangers.near(*pos) > 10.0:
                    self.dangers.add(*pos)
                self._end_reason = "dead"
                return False
            if state == "down":
                nav.hold_stuck(3.0)
                time.sleep(0.5)
                continue
            bad = self._goal_is_dangerous()
            if bad is not None:
                (sx, sz), (gx, gz) = bad
                k.key_up("FORWARD")
                print(f"\n[danger] this leads to ({gx:.0f},{gz:.0f}), {math.dist(*bad):.0f} m from where he was attacked "
                      f"({sx:.0f},{sz:.0f}): not going there")
                self.rec.event("danger_at_goal", frame, pos=pos, goal=(gx, gz), spot=(sx, sz))
                self.attacked_at, self._end_reason = (sx, sz), "danger_at_goal"
                return False
            if self._run_away and pos is not None and not self.mounted and self.cfg.get("flee", True):
                fled = self._flee(pos)
                if self._down_t is not None:              # they got him on the way: see to that first, then run on
                    continue
                if fled:
                    self._end_reason = "attacked"
                    return False
                k.key_down("FORWARD")                     # nowhere to run: at least don't stand still
            nav.face(h if h is not None else self._heading_by_panel(pos))
            nav.panel_bearing = self._bearing_seen(pos, h)
            if pos is not None:
                was, self._was_at = self._was_at, pos
                if was is not None and math.dist(was, pos) > (400.0 if self.mounted else 150.0):
                    # (the coordinate gate has believed it, so several readings agree)
                    print(f"\n[NAV] From ({was[0]:.0f},{was[1]:.0f}) to ({pos[0]:.0f},{pos[1]:.0f}) at once: a shuttle has "
                          f"taken him, or he was cloned. This walk is over")
                    self.rec.event("elsewhere", was=was, pos=pos)
                    self._end_reason = "elsewhere"
                    return False
            kt, nav.dist_reckoned, nav.panel_dist = self.navigator.known_target, dist is None, dist
            if dist is not None:
                panel_t = time.time()
            if kt is not None and pos is not None:
                # FIX (7 Nov): with the target's real coordinates the distance comes
                # from our position, not the OCR'd waypoint list. On the Theed falls
                # run 3,657 of 3,694 waypoint readings were rejected as misreads,
                # so it never registered arriving and wandered off.
                wp_dist, dist = dist, int(round(math.hypot(kt[0] - pos[0], kt[1] - pos[1])))
                if wp_dist is not None and self.navigator.known_by_estimate:
                    if self._panel_misread(wp_dist, dist):
                        nav.dist_reckoned = wp_dist < 10        # (a lone digit says nothing about the place either)
                    else:
                        dist = wp_dist              # worked out from the panel: the panel has the last word
                elif wp_dist is not None and abs(wp_dist - dist) > 25 + 0.05 * dist:
                    # two readings disagree: believe the one nearer the last good distance
                    last = self.last_valid_dist
                    if last is not None and abs(wp_dist - last) < abs(dist - last):
                        dist = wp_dist
                    self.rec.event("wp_dist_disagrees", wp=wp_dist, pos_dist=dist, pos=pos, used=dist)

            elif (dist is None and pos is not None and self.planner_active and nav.est_locked and nav.target_wx is not None
                  and time.time() - panel_t < float(c.get("reckon_s", 60.0))):
                # 25 Dec 08:39, Kaadara: facing a bright wall the panel can't be read. He knew within 25 m where to go
                # and stood there waiting for it, 15 s at a time, looking at that same wall: 157 s of 590.
                d = math.hypot(nav.target_wx - pos[0], nav.target_wz - pos[1])
                if d > 30.0 + 2.0 * float(nav.estimator.sigma_m or 0.0):     # never close enough to "arrive" by it
                    dist = int(round(d))

            # Lost the waypoint
            if dist is None:
                self.rec.tick(frame, pos=pos, height=self.player[1], layer=self.planet, coords_raw=self.last_raw_coords, dist=None,
                              dist_raw=self.last_raw_dist, arrow=arrow, state=nav.state, lost=True)
                if lost_timer is None:
                    lost_timer = time.time()
                elif time.time() - lost_timer > c["ocr_stale_limit"]:
                    print(f"\n⚠️  Lost for {c['ocr_stale_limit']:.0f}s, searching...")
                    k.key_up("FORWARD")
                    lost_runs += 1
                    if lost_runs >= int(c.get("lost_give_up", 4)):
                        # 16 Nov: lost 11 times in a row and still drove on at 16 m/s, 500 m off
                        print(f"\n🛑  Waypoint '{self.target_name}' not read {lost_runs} times running: stopping")
                        self._end_reason = "lost_waypoint"
                        k.stop_movement()
                        return False
                    self.hard_align("N")
                    nav.reset_estimator()
                    k.key_down("FORWARD")
                    lost_timer = None
                time.sleep(c["loop_interval"])
                continue
            lost_timer = None
            lost_runs = 0

            self.last_valid_dist = dist
            self.min_dist_seen = min(self.min_dist_seen, dist)
            if pos is not None:
                self._run_track.append(pos)

            # Combat / death watch (7 Nov: killed by nightspiders while it kept
            # steering). The chat says it plainly; read it every few seconds.
            danger = self._chat_watch(frame)
            if danger == "dead":
                k.key_up("FORWARD")
                print("\n☠️  Killed (chat: slain / clone activation): stopping")
                self.rec.event("dead", frame=frame, pos=pos)
                self._end_reason = "dead"
                return False

            # Watchdog: give up (and keep the recording) if it has got a long way
            # further from the waypoint than its closest point so far
            limit = c.get("abort_if_further_m", 300.0)
            if limit and dist > self.min_dist_seen + limit:
                worse_ticks += 1
                if worse_ticks >= 3:
                    print(f"\n🛑 Watchdog: {dist}m away, {dist - self.min_dist_seen}m further than its "
                          f"closest ({self.min_dist_seen}m). Stopping.")
                    self.rec.event("watchdog", frame=frame, pos=pos, dist=dist, closest=self.min_dist_seen)
                    self._end_reason = "watchdog: going the wrong way"
                    k.key_up("FORWARD")
                    return False
            else:
                worse_ticks = 0
            # 28 Nov: a caller can name a second point that also counts as "there" (find_entrance:
            # the real goal, while D* drives to a ring point). 17:31 run: a ring leg passed 5.0 m
            # from the terminal, inside the 6 m stop, and walked on.
            also = getattr(self, "also_arrive", None)
            if also is not None and pos is not None:
                (gx, gz), gr = also
                if math.hypot(pos[0] - gx, pos[1] - gz) <= gr:
                    print(f"\n🏁 Within {gr:g} m of the real goal ({gx:.0f},{gz:.0f}): stopping here")
                    self.rec.event("arrived_goal", frame=frame, pos=pos, goal=(gx, gz))
                    self._end_reason = "arrived_goal"
                    k.key_up("FORWARD")
                    return False
            if getattr(self.keys, "unanswered", 0) >= 5:
                # 24 Dec: the controller can die mid-run; "No acknowledgement" was printed and the
                # run carried on for minutes with nobody pressing keys, filing bumps
                print("\n[NAV] The key controller has stopped answering: ending the run")
                self.rec.event("controller_dead", frame=frame, pos=pos)
                self._end_reason = "controller_dead"
                return False
            if self._turn_dead:
                self._end_reason = "turn_keys_dead"
                k.key_up("FORWARD")
                return False
            # 20 Nov (Keren): 34 minutes and 143 stucks within ~40 m of a terminal that sat in a
            # hole in the navmesh, and nothing stopped it. No real progress for no_progress_s
            # (much less if the goal is inside a building on the navmesh): stop, say why, and
            # let the chain try another way.
            np_s = float(c.get("no_progress_s", 900) or 0)
            if np_s and self.area is None:            # an area layer (trapped mapping) has its own limits
                if getattr(self, "_goal_in_hole", False):
                    np_s = min(np_s, float(c.get("no_progress_in_building_s", 900)))
                now_np = time.time()
                if dist < self._np_best - float(c.get("no_progress_m", 5.0)):
                    self._np_best, self._np_t = dist, now_np
                    self._np_at, self._np_dist_t = pos, now_np
                elif (now_np - self._np_dist_t < float(c.get("no_progress_route_max_s", 180))
                      and self._route_progress(pos)):
                    # 28 Nov 22:07: uncapped, route progress kept one leg going 26 min in a 35 x 55 m
                    # pocket (each new wall raised D*'s cost, walking lowered it again). A detour
                    # gets this long to start paying off in real distance.
                    self._np_t = now_np
                elif now_np - self._np_t > np_s:
                    why = "goal inside a building on the navmesh, " if getattr(self, "_goal_in_hole", False) else ""
                    print(f"\n🛑 No progress: {why}closest {self._np_best:.0f} m, not {c.get('no_progress_m', 5.0):.0f} m "
                          f"closer in {np_s:.0f} s. Stopping.")
                    self.rec.event("no_progress", frame=frame, pos=pos, dist=dist, closest=self._np_best,
                                   seconds=np_s, goal_in_hole=getattr(self, "_goal_in_hole", False))
                    self._end_reason = "no_progress_in_building" if why else "no_progress"
                    k.key_up("FORWARD")
                    return False
            spd = self.vel_tracker.speed()
            spd_pct = spd / self.max_speed if self.max_speed > 0 else 0

            # 22 Nov (note s9): never assume a mount worked. A "mounted" bot that has been
            # moving at foot pace for mount_confirm_s straight is ON FOOT: the vehicle never
            # came out (a disabled swoop sits in the inventory, silent). v6 rode in this state
            # for 4.5 minutes at 4-6.5 m/s until a krahb caught it.
            self._mount_speed_check(spd)

            # Arrival. On foot the bot can stop where it wants, so "there" is
            # much closer than on a vehicle (Marc, 27 Oct: it called a run
            # successful at 45 m while running).
            stop = c.get("stop_dist_on_foot", 10) if not self.mounted else c["stop_dist"]
            if self._stop_override is not None:
                stop = self._stop_override
            creep = c.get("final_creep_dist_on_foot", 0) if not self.mounted else c["final_creep_dist"]
            # 17 Nov (Marc): it rode the last 50 m on the swoop, overshot the NPC and circled at
            # 16 m/s. When asked to get closer than a vehicle can stop, get off near the target
            # and do the rest on foot. Two readings in a row, so one misread digit doesn't do it.
            near = c.get("dismount_near_m", 50)
            if self.mounted and stop < c["stop_dist"] and near and dist <= near:
                self._near_reads = getattr(self, "_near_reads", 0) + 1
                if self._near_reads >= 2:
                    self._near_reads = 0
                    print(f"\n[NAV] {dist:.0f} m to go: off the vehicle, the last stretch on foot")
                    self.rec.event("dismount_near_target", dist=dist)
                    k.key_up("FORWARD")
                    self.dismount()
                    k.key_down("FORWARD")
                    nav.hold_stuck(3.0)
                    continue
            else:
                self._near_reads = 0
            # Final approach on foot: stop-and-go by the arrow. At ~2 s per
            # decision a runner overshoots a 10 m circle and orbits it; this
            # turns on the spot until the arrow says N, then steps forward.
            approach = c.get("approach_dist_on_foot", 30)
            now = time.time()
            if not self._approaching or dist < self._approach_best:
                self._approach_best, self._approach_t = dist, now
            if self._approaching and now - self._approach_t > float(c.get("approach_stall_s", 6)):
                # not getting closer (something in the way): hand back to D* for a while.
                # 2 Dec run (west door): 20 s here, 4 times, face flat on the same wall, and
                # nothing recorded - D* drove straight back into the approach. Now 6 s, and
                # the stall is a failed move towards the goal, like any stuck.
                self._approach_off_until = now + 30
                self._approaching = False
                try:
                    g = nav._goal_xy
                    if g is not None and pos is not None:
                        gx, gz = g[0] - pos[0], g[1] - pos[1]
                        n = math.hypot(gx, gz) or 1.0
                        if nav._record_fail(pos[0] + 2.0 * gx / n, pos[1] + 2.0 * gz / n, BLOCKED, (pos[0], pos[1])):
                            self.rec.event("approach_stalled", pos=list(pos), secs=round(now - self._approach_t, 1))
                except Exception as e:  # noqa: BLE001
                    print(f"[approach] stall not recorded: {e}")
                k.key_down("FORWARD")
                nav.hold_stuck(2.0)
            # 16 Nov (Marc): approach mode steers by the arrow, straight at the target, so it walked
            # into a wall D* had already planned a way round. Only take over from D* when D*'s own
            # route is about as short as the straight line; otherwise D* keeps driving to the end.
            straight = True
            try:
                if getattr(self, "planner_active", False) and self.planner is not None:
                    # D*'s cost is about 1 per clear cell, more through doubtful ones
                    cost_m = self.planner.path_cost() * nav.cell
                    if cost_m == cost_m and cost_m < 1e8:
                        straight = cost_m <= c.get("approach_max_detour", 1.4) * dist + 6
                    # 2 Dec: a short route isn't a straight one. D* was going round the wall's
                    # end (13 m to go, route ~20 m: "short enough") while the approach walked
                    # the arrow into the wall. Approach only when D* itself heads at the goal.
                    if straight and not self._dstar_heads_for_goal(pos, nav._goal_xy,
                                                                   c.get("approach_max_deg", 35)):
                        straight = False
            except Exception:
                pass
            if self._approaching and not straight:
                self._approaching = False
                k.key_down("FORWARD")
                nav.hold_stuck(2.0)
            if straight and nav.known_target is not None and c.get("hop_mode", True):
                straight = False        # 24 Dec: D* knows the spot and can hop to it; the arrow is +-22 deg
            if (not self.mounted and approach and stop < dist <= approach and straight
                    and now >= self._approach_off_until):
                self._approaching = True
                k.key_up("FORWARD")
                nav.hold_stuck(4.0)                 # stepping, not stuck
                if arrow and arrow != "N":
                    deg = {"NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 135, "W": 90, "NW": 45}.get(arrow, 45)
                    rate = nav.turn_rate(standing=True)     # FORWARD is up (24 Dec: used the running
                    #                                         rate, 100, so 72 deg came out as 30)
                    k.tap("RIGHT" if arrow in ("NE", "E", "SE", "S") else "LEFT", 0.8 * deg / rate)
                else:
                    k.tap("FORWARD", max(0.3, min(1.5, 0.7 * (dist - stop / 2) / max(self.max_speed, 1))))
                self.rec.tick(frame, pos=pos, height=self.player[1], layer=self.planet, dist=dist, arrow=arrow, state="APPROACH")
                print("\r" + self.status_line(arrow, dist, 0, 0, px, pz) + " [approach]", end="", flush=True)
                time.sleep(c["loop_interval"])
                continue
            if self._approaching and dist > approach:
                self._approaching = False
                k.key_down("FORWARD")
                nav.hold_stuck(2.0)
            if dist <= stop:
                nav.hold_stuck(3.0)                 # there, counting readings: not stuck
                self.close_read_count += 1
                if not self.mounted and c.get("stand_to_arrive", True):
                    # 24 Dec: FORWARD stayed down while it counted verify_readings, so on foot it ran
                    # 10 m past the goal, came back, and ran past again
                    k.key_up("FORWARD")
                    self._hopping = True
                    if self.close_read_count < c["verify_readings"]:
                        time.sleep(c["loop_interval"])
                        continue
                if dist <= creep:
                    k.key_up("FORWARD")
                    k.tap("FORWARD", duration=c["creep_pulse_on"])
                    time.sleep(c["creep_pulse_off"])
                if self.close_read_count >= c["verify_readings"]:
                    k.key_up("FORWARD")
                    self.db.complete_run(run_id)
                    self.db.print_stats(self.planet)
                    return True
            else:
                self.close_read_count = 0

            self._depth_tick(frame, pos)
            self._vision_tick(frame, pos)
            self._log_walk_frame(frame, pos, spd_pct)
            if self._look_then_move(pos):
                continue
            if nav.hand_leg(pos):                       # 26 Dec: one hand on the wall till he is out (wall_feel.Hand)
                self._hopping = nav.hops()
                continue
            steer = nav.tick(pos, spd_pct, arrow, dist)
            est = (nav.target_wx, nav.target_wz) if nav.target_wx is not None else None
            self.rec.tick(frame, pos=pos, height=self.player[1], layer=self.planet, coords_raw=self.last_raw_coords, dist=dist,
                          dist_raw=self.last_raw_dist, arrow=arrow, speed=spd, speed_pct=spd_pct,
                          state=nav.state, steer=steer, steer_by=nav.steer_by, heading=nav.heading,
                          off_deg=nav.steer_angle_deg,
                          est=est, est_sigma=nav.estimator.sigma_m, est_locked=nav.est_locked,
                          goal=nav._goal_xy, carrot=nav._carrot, waypoint=nav.last_waypoint,
                          mounted=self.mounted, vehicle=self.current_vehicle)
            # Got off because of an obstacle: once past it, get back on
            # (Marc, 7 Nov: it walked the rest of the way to the next badge).
            # "Past it" = moved away from the spot AND closer to the target, so
            # walking along a long wall doesn't cycle mount/stuck/dismount.
            if (self._dismount_spot is not None and not self.mounted and self.can_mount()
                    and pos is not None and dist is not None
                    and self._remounts < c.get("remount_max_per_run", 3)
                    and dist > c.get("remount_min_dist", 150)
                    and dist < self._dismount_dist - c.get("remount_progress_m", 30)
                    and math.hypot(pos[0] - self._dismount_spot[0], pos[1] - self._dismount_spot[1])
                    > c.get("remount_after_m", 40)):
                self._remounts += 1
                k.key_up("FORWARD")
                self.mount()
                self._dismount_spot = None
                k.key_down("FORWARD")
                continue
            if steer == "TRAPPED":
                k.key_up("FORWARD")
                if not c.get("area_layers", True):
                    # 29 Nov (Marc): an area layer started from an empty map and deleted what the
                    # last visit learned (run 9: 716 cells). Off: end the leg on the main map,
                    # with everything it knows; the next leg starts from that.
                    self._end_reason = "trapped"
                    return False
                if self.enter_area_layer(pos):
                    k.key_down("FORWARD")
                    continue
                self.db.note_area(self.area["id"], f"trapped on its own layer too at {pos}")
                self._end_reason = "trapped"
                return False
            if self.area is not None and pos is not None and math.hypot(
                    pos[0] - self.area["cx"], pos[1] - self.area["cz"]) > self.area["radius"]:
                self.leave_area_layer(pos, f"got out (now {math.hypot(pos[0] - self.area['cx'], pos[1] - self.area['cz']):.0f} m from the centre)")
            if steer == "STOP":
                k.key_up("FORWARD")
            elif steer == "DISMOUNT":
                k.key_up("FORWARD")
                self.dismount()
                self._dismount_spot = pos
                self._dismount_dist = dist
                k.key_down("FORWARD")
            elif steer == "RECAL" and nav.hand_begin(pos):
                k.key_up("FORWARD")
                continue
            elif steer == "RECAL":
                felt = nav.feel_the_wall(pos)           # 25 Dec: along it, pushing: surer than looking, and quicker
                if felt is None:
                    self._maybe_scan_on_stuck(pos)
                else:
                    pos = felt
                result = nav.do_recal(pos)
                if result is True:
                    if nav.hops() and nav._escape is None:
                        self._hopping = True        # it faces the new way: the next look says how far
                        continue
                    k.key_down("FORWARD")
                elif result is False:
                    k.key_up("FORWARD")
                    self.explore_sweep()
                    k.key_down("FORWARD")
            elif steer in ("PIVOT", "HOP") and nav.hops() and not self._hopping:
                # 24 Dec: he was running, so the position read is 1-2 m behind him. Stop, let it
                # settle and decide from where he really is.
                k.key_up("FORWARD")
                nav.cancel_hop()
                nav.note_stopped()
                self._hopping = True
                self._settle_position()
                continue
            elif steer == "PIVOT":
                nav.pivot(nav.pivot_side)
                k.key_down("FORWARD")
            elif steer == "HOP":                        # 24 Dec: turn, run exactly that far, look again
                if nav.hop_turn:
                    nav.pivot(nav.hop_turn)
                k.tap("FORWARD", nav.hop_secs)
                self._settle_position()
            elif steer in (-1, 1) and self.mouse_look.on and not self.mounted:
                deg = min(60.0, 0.9 * nav.steer_angle_deg)
                self.mouse_look.nudge(steer * deg)
                nav.note_turn(steer, deg / nav.turn_rate(standing=False))
            elif steer in (-1, 1):
                secs = nav.turn_tap_secs()
                k.tap("LEFT" if steer < 0 else "RIGHT", secs)
                nav.note_turn(steer, secs)
            if self._hopping and steer in (-1, 0, 1):
                k.key_down("FORWARD")                   # out in the open again: run
            self._hopping = steer == "HOP"

            print("\r" + self.status_line(arrow, dist, spd, spd_pct, px, pz), end="", flush=True)
            time.sleep(c["loop_interval"])

    def status_line(self, arrow, dist, spd, spd_pct, px, pz) -> str:
        nav = self.navigator
        h = f"({nav.heading[0]:.1f},{nav.heading[1]:.1f})" if nav.heading else "(?,?)"
        # FIX: the original formatted px/pz with :.0f and crashed when coords were None
        p = f"({px:.0f},{pz:.0f})" if px is not None and pz is not None else "(?,?)"
        return (f"[{nav.state[:5]:>5}] Dir:{arrow or '---':>3} | Dist:{dist or 0:>5}m | "
                f"Min:{self.min_dist_seen:>5}m | Spd:{spd:.1f}m/s ({spd_pct * 100:.0f}%) | "
                f"Pos:{p} | H:{h} | {self._est_text(nav)}")

    @staticmethod
    def _est_text(nav):
        """Target estimate for the status line: where, how sure, and whether D* follows it."""
        e = nav.estimator
        if nav.target_wx is None or e.sigma_m is None:
            return f"Est: ... ({len(e.readings)} readings)"
        who = "D*" if nav.est_locked else "arrow"
        return f"Est:({nav.target_wx:.0f},{nav.target_wz:.0f})±{e.sigma_m:.0f}m [{who}]"
