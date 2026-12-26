"""
Chains: several skills in a row for one goal, so a test starts from wherever
the character is instead of someone walking it into place (Marc, 16 Nov:
"string together the systems we have built").

Each step goes through the skill log like a harness step. A chain stops at the
first step that fails and says which, so a person can step in and rerun.
"""

from __future__ import annotations

import json
import math
import os
import re
import time

from ..data import load_terminals, load_travel_ports, load_world_points
from ..control.keys import stop_file
from ..navigation.turning import turn_by
from .cards import next_steps
from .skill import Result
from .skills.datapad import title_match
from .skills.travel import match_point, nearest_point


def norm_city(s: str) -> str:
    """'Dee'ja Peak Shuttleport' / "dee'ja peak" -> 'deejapeakshuttleport' / 'deejapeak'."""
    return re.sub(r"[^a-z]", "", (s or "").lower())


def listed_pay(mission: dict, chat: int | None = None) -> int | None:
    """What the terminal said a mission pays: in the list ("payment") and again in its details ("reward"). 26 Dec: the
    list read 374, the details 57. Where they differ the chat decides, and without it the details, which stand alone
    beside their own label."""
    in_list, in_details = mission.get("payment"), mission.get("reward")
    if chat is not None and chat in (in_list, in_details):
        return chat
    return in_details or in_list


class Chain:
    clock = staticmethod(time.time)

    def __init__(self, registry, state, log, settings, read_position, say=print):
        self.registry, self.state, self.log, self.settings = registry, state, log, settings
        self.read_position, self.say = read_position, say
        self.steps: list[tuple[str, Result]] = []
        self.reboots = 0
        self._waiting = None                       # (skill, the decision whose outcome it is)
        self._mission_choice = None                # the mission he's on, as a decision that waits for its outcome (log.py)

    def step(self, skill: str, why: str, **args) -> Result:
        if stop_file():
            self.say(f"[chain] stop file: not starting {skill}")
            return Result("failed", "stopped_by_file")
        self.say(f"[chain] {len(self.steps) + 1}. {skill}: {why}")
        res = self.log.run_logged(self.registry.get(skill), self.state, "chain", **args)
        self.steps.append((skill, res))
        if self._waiting is not None and self._waiting[0] == skill:
            self._waiting[1].end(res.ok, res.reason)
            self._waiting = None
        self.say(f"[chain]    -> {res.status} {res.reason}")
        if not res.ok and res.data is not None and next_steps(skill, res.reason):
            res.data.setdefault("next", next_steps(skill, res.reason))      # (a hint for whoever decides; cards.py)
        if not res.ok and skill != "boot" and self._crashed(res):
            # 25 Dec 02:47: the client crashed half-way through a delivery. Start it again; what he was on
            # is still held on the server, and whoever called carries on from there.
            self.reboots += 1
            self.say(f"[chain] the game has crashed ({self.reboots})")
            up = self.reboots <= self.MAX_REBOOTS and self.boot().ok
            return Result("failed", "game_crashed", {**(res.data or {}), "failed_step": skill, "recovered": up})
        self._deaf_looks = self._deaf_looks + 1 if self._is_deaf(res) else 0 if skill in self.WINDOW_SKILLS else self._deaf_looks
        if self._deaf_looks >= 2 and self.reboots < self.MAX_REBOOTS and "boot" in self.registry.names():
            # 25 Dec, twice: right after the second character's game was started this one's took no click and no
            # key any more (the picture went on). Nothing woke it, a fresh start did. The caller tries again.
            self.reboots, self._deaf_looks = self.reboots + 1, 0
            self.say(f"[chain] the game doesn't react to mouse or keys: starting it afresh ({self.reboots})")
            up = self.boot(restart=True)
            if not up.ok:
                return Result("failed", "game_deaf", {**(res.data or {}), "failed_step": skill})
        if not res.ok and skill != "recover_from_death" and self._died(res):
            # a step failed because we died: clone and walk out, then report the failure
            self.state.set("dead", True)
            rec = self.step("recover_from_death", f"died during {skill}")
            self.state.set("dead", not rec.ok)
            return Result("failed", "dead", {**(res.data or {}), "failed_step": skill, "recovered": rec.ok})
        return res

    MAX_REBOOTS = 2
    WINDOW_SKILLS = ("held_missions", "abort_missions", "clean_waypoints")
    _deaf_looks = 0                                 # window skills in a row whose window took no click and no key

    @staticmethod
    def _is_deaf(res: Result) -> bool:
        return not res.ok and (res.reason == "data_tab_wont_open" or "could_not_close" in ((res.data or {}).get("anomalies") or []))


    def _crashed(self, res: Result) -> bool:
        """Only asked when a step has failed: is the game itself gone? (The picture stands still, to the pixel.)"""
        if res.reason == "game_frozen":
            return True
        if "boot" not in self.registry.names() or str(res.reason).startswith("precondition"):
            return False
        try:
            s = self.registry.get("boot").runner.screen
            if s.still_for() < 1.0:                    # (it has just been looking at a moving one)
                s.grab()
                if s.still_for() == 0.0:
                    return False
            return bool(self.registry.get("boot")._picture_is_dead())
        except Exception:
            return False

    def _then(self, skill: str, reason: str, choice: str) -> None:
        """What he does after a step has failed, as a decision. The next step of that name is its outcome."""
        options = next_steps(skill, reason)
        options = options if choice in options else options + [choice]
        self._waiting = (choice, self.log.decide(f"after {skill}: {reason}", options, options.index(choice), self.state))

    def _died(self, res: Result) -> bool:
        """Only asked when a step has failed: did it fail because we're dead?"""
        if res.reason == "dead":
            return True
        try:
            return bool(self.registry.get("recover_from_death").is_dead())
        except Exception:
            return False

    def boot(self, **args) -> Result:
        """From the desktop (or any login screen) into the world. No death check on failure:
        before the world loads there's nothing to be dead in. A failure is escalated."""
        self.say(f"[chain] {len(self.steps) + 1}. boot: get into the game")
        res = self.log.run_logged(self.registry.get("boot"), self.state, "chain", **args)
        self.steps.append(("boot", res))
        self.say(f"[chain]    -> {res.status} {res.reason}")
        if not res.ok:
            self.escalate(f"boot_{res.reason}", "Get from the current screen into the game world as the "
                          "configured character. Log in with keys.type_secret(), never by reading credentials.",
                          **(res.data or {}))
        return res

    def start(self, keep_missions=()) -> Result | None:
        """Every run starts clean (Marc, 16 Nov): no /find waypoint, none of the bot's old ones.
        keep_missions (20 Nov, Marc: "continue from mid-way"): titles a resume run is about to
        continue; they are not aborted and their waypoint row doesn't count as a stale one.
        Returns a failed Result if the waypoints couldn't be cleaned (the run must not go on), else None."""
        if self.settings.raw.get("harness", {}).get("wait_for_quiet_pc", False):
            self.wait_for_a_quiet_pc()
        # dead from the last run (16 Nov: killed, then Ctrl+C)? One look for the clone window;
        # recovery only runs if it's really up.
        if self.is_dead():
            self.state.set("dead", True)
            rec = self.step("recover_from_death", "the clone window is up at the start")
            self.state.set("dead", not rec.ok)
        self.runner_chat("/find clear")
        # a mission left from an earlier run goes first: its waypoint isn't in the datapad's
        # Waypoints tab, it goes when the mission is aborted on the Data tab (16 Nov)
        self.abort_held(skip=keep_missions)
        res = self.clean_waypoints("start of the run", all_active=True, keep=keep_missions)
        if res is not None and not res.ok:
            return res
        # 22 Nov (note s17.1, Marc): the disabled-vehicle destroy step is OUT of the chain.
        # Its "once, else retry next run" design ran again on 22 Nov 21:37 and destroyed the
        # x31 landspeeder, a spare (the swoop had already gone at 19:55). An irreversible
        # action is never a self-heal (rule 10, AGENTS.md): it comes back only on Marc's
        # explicit OK. The skill itself (datapad.DestroyVehicle) stays, unused.
        return None

    def wait_for_a_quiet_pc(self, limit_s: float = 180.0, every_s: float = 15.0, sleep=time.sleep) -> float:
        """25 Dec, deliver_20: the test suite ran beside the walk and every key came late. Heavy work first, then the
        run. Waits while the load is over 90% of the cores (at most limit_s); returns the seconds waited. (deliver_24 stood
        there for ten minutes at 60%: two games and the model alone are 7 to 9 on 12 cores.)"""
        cores, waited = os.cpu_count() or 1, 0.0
        while waited < limit_s:
            try:
                load = os.getloadavg()[0]
            except OSError:
                break
            if load <= 0.9 * cores or stop_file():
                break
            if waited == 0.0:
                self.say(f"[chain] the PC is busy (load {load:.1f} on {cores} cores): waiting until it is quiet")
            sleep(every_s)
            waited += every_s
        return waited

    def resume_of(self) -> dict | None:
        """The previous run's unfinished delivery, if it's still held on the datapad:
        {"title": <as read now>, "leg": "pickup"|"destination"}. The leg is where the run died
        (state.mission_resume, set by deliver()); the title is re-read from the datapad because
        the stored one is OCR text. Nothing held: cleared, and the run starts fresh."""
        r = self.state.get("mission_resume") or {}
        if not r.get("title") or "held_missions" not in self.registry.names():
            return None
        res = self.step("held_missions", "is the previous run's mission still held?")
        if not res.ok:
            res = self.step("held_missions", f"that look failed ({res.reason}): once more")
        if not res.ok:
            # 25 Dec 02:59: the datapad didn't open (the client was dead), that was taken for "not held", and a
            # mission already picked up was dropped. Not seen isn't gone: carry on with it, the panel will tell.
            self.say(f"[chain] couldn't look whether {r['title']!r} is still held: taking it that it is")
            return {"title": r["title"], "leg": r.get("leg", "pickup")}
        held = (res.data or {}).get("missions", [])
        hit = next((h for h in held if title_match(h, r["title"])), None)
        if hit is None:
            self.say(f"[chain] {r['title']!r} is no longer held: starting fresh")
            self.state.set("mission_resume", None)
            return None
        self.state.set("mission_resume", {"title": hit, "leg": r.get("leg", "pickup")})
        self.say(f"[chain] resuming {hit!r} (leg: {r.get('leg', 'pickup')})")
        return {"title": hit, "leg": r.get("leg", "pickup")}

    def _not_held(self, title: str) -> bool:
        """True only if the datapad opened and doesn't list it. Not seen isn't gone."""
        if "held_missions" not in self.registry.names():
            return False
        look = self.step("held_missions", f"is {title!r} still held?")
        return look.ok and not any(title_match(h, title) for h in (look.data or {}).get("missions", []))

    def resume_keep(self, goal: str, dry_run: bool) -> dict | None:
        """The unfinished delivery this run must not drop, if it's still held
        (20 Nov, Marc: "continue from mid-way"): go.py passes its title to start()
        so the run's abort_missions leaves it alone. Every goal keeps it — goto,
        travel and friends included; only an explicit abort (or a dry run) drops
        everything. (20 Nov: go.py consulted resume_of() only for deliver, so a
        goto run dropped 'Jawzas were spacefarers!' mid-resume.)"""
        if dry_run or goal in ("abort", "recover") or self.is_dead():
            return None
        return self.resume_of()

    def is_dead(self) -> bool:
        """One look for the clone window (no OCR of anything else)."""
        try:
            return bool(self.registry.get("recover_from_death").is_dead())
        except Exception:
            return False

    def _pos(self):
        pos = self.read_position()
        if pos is not None:
            self.state.set_position(self.settings.planet, pos[0], pos[1])
        return pos

    # -- goals ----------------------------------------------------------------
    def abort_held(self, also=(), skip=()) -> None:
        """Abort the missions the bot knows it holds, plus any named in `also` (names still on the panel).
        skip: titles to leave alone (a resume run's mission)."""
        if "abort_missions" not in self.registry.names():
            return
        skip = list(skip)

        def _keep(t: str) -> bool:
            return any(title_match(t, s) for s in skip) if skip else False

        held = [t for t in list(self.state.get("active_missions", []) or []) + list(also)
                if t and t != "?" and not _keep(t)]
        if not held:
            return
        res = self.step("abort_missions", f"drop the mission(s) left from an earlier run: {held}",
                        titles=held, keep=skip)
        if res.ok:
            self.state.set("active_missions", [t for t in (self.state.get("active_missions", []) or []) if _keep(t)])

    def _showing(self) -> list:
        try:
            return [nm or "?" for nm, _ in self.registry.get("find_nearest")._hud_waypoints()]
        except Exception:
            return []

    def clean_waypoints(self, why: str, tries: int = 4, all_active: bool = False, keep=()) -> Result | None:
        """Delete the bot's waypoints, and keep at it (Marc, 16 Nov): if it fails, turn a quarter
        round so there's a different background behind the datapad for the OCR, and try again.
        After `tries` it gives up (logged) and the run carries on; it never stops the run.
        keep: mission titles whose waypoint row on the panel is expected and must not be
        treated as a stale one (a resume run)."""
        if "clean_waypoints" not in self.registry.names():
            return None
        res = None
        for n in range(tries):
            # all_active (the start of a run; Marc, 16 Nov: always a fresh start): every waypoint
            # showing on the HUD panel goes too, whoever made it. Not mid-run: then the panel
            # holds the mission's own waypoint.
            showing = [nm for nm in self._showing() if nm != "?"] if all_active else []
            res = self.step("clean_waypoints", why if n == 0 else f"{why} (try {n + 1}, turned for a different background)",
                            extra=showing)
            if res.reason == "stopped_by_file":
                return res
            if res.ok and all_active:
                left = [nm for nm in self._showing()
                        if nm != "?" and not any(title_match(nm, t) for t in keep)]
                if left:                                  # said done, but the panel isn't empty
                    self.say(f"[chain] still on the panel after cleaning: {left}")
                    # not a datapad waypoint, so most likely a mission's: abort a mission named like it
                    self.abort_held(also=left, skip=keep)
                    left = [nm for nm in self._showing()
                            if nm != "?" and not any(title_match(nm, t) for t in keep)]
                    if left:
                        res = Result("failed", "panel_not_empty", {"left": left})
            if res.ok:
                return res
            try:
                run = self.registry.get("clean_waypoints").runner
                turn_by(run.keys, 90.0, rate=float(self.settings.nav.get("standing_turn_deg_s", 42)),
                        facing=getattr(run, "facing", None), sleep=time.sleep)
            except Exception as e:
                self.say(f"[chain] couldn't turn for another try: {e}")
        # 24 Dec: one or two rows of his own that won't go aren't worth a run: he knows where they point
        # (runner.waypoints_out, _right_row). More than that and the panel does become unreadable.
        left = (res.data or {}).get("left") if res is not None and res.reason == "panel_not_empty" else None
        if left and len(left) <= 2 and all(re.match(r"\W*(route|bot|badge)", nm.lower()) for nm in left):
            self.say(f"[chain] {left} won't go: carrying on with it on the panel")
            return Result("ok", "some_left", {"left": left})
        # Marc, 16 Nov: left alone the waypoint list fills up and the panel becomes unreadable, so
        # this stops the run and is handed up to be fixed by hand (the VLM operator, or Marc).
        self.say(f"[chain] waypoints still not cleaned after {tries} tries: stopping and escalating")
        where = self.escalate("waypoints_not_cleaned",
                              "Open the datapad (Ctrl+D), Waypoints tab, and delete every waypoint whose name starts "
                              "bot_, route_ or badge_ (right-click it, Destroy, confirm Yes). Close the datapad.",
                              tries=tries, last=res.reason if res else None)
        return Result("failed", "waypoints_not_cleaned", {"escalation": where})

    def escalate(self, reason: str, task: str, **info) -> str | None:
        """Something the scripts can't fix: leave a request for an operator (the local VLM, or a
        person) in data/live/escalations/<time>_<reason>/ - request.json and the screen as it is."""
        import json
        import time as _t
        from pathlib import Path
        try:
            skill = self.registry.get("clean_waypoints")
            root = Path(skill._dir()).parent / "escalations"
            d = root / f"{_t.strftime('%Y%m%d_%H%M%S')}_{reason}"
            d.mkdir(parents=True, exist_ok=True)
            try:
                import cv2
                cv2.imwrite(str(d / "screen.jpg"), skill.runner.screen.grab(), [cv2.IMWRITE_JPEG_QUALITY, 90])
            except Exception as e:
                info["screenshot_error"] = str(e)
            req = {"reason": reason, "task": task, "status": "open", "time": _t.time(),
                   "steps": [(n, r.status, r.reason) for n, r in self.steps[-8:]], **info}
            (d / "request.json").write_text(json.dumps(req, indent=1, default=str))
            with open(root / "index.jsonl", "a") as fh:
                fh.write(json.dumps({"dir": d.name, "reason": reason, "status": "open"}) + "\n")
            self.say(f"[chain] ESCALATED '{reason}': {d}")
            return str(d)
        except Exception as e:
            self.say(f"[chain] couldn't write the escalation for {reason}: {e}")
            return None

    def recover_if_dead(self) -> Result | None:
        """For `go.py recover` only: the chains don't check up front, a failed step does (step())."""
        rec = self.registry.get("recover_from_death")
        if self.state.get("dead", False) or rec.is_dead():
            self.state.set("dead", True)
            res = self.step("recover_from_death", "the clone window is up")
            self.state.set("dead", not res.ok)
            return res
        return None

    def go_to(self, x: float, z: float, label: str, stop: float = 5.0, mount_over_m: float = 150.0) -> Result:
        """Get within `stop` metres of (x, z) with the outdoor navigator; mount first if it's far."""
        pos = self._pos()
        if pos is None:
            return Result("failed", "no_position")
        d = math.hypot(x - pos[0], z - pos[1])
        if d <= stop:
            return Result("ok", "already_there", {"dist": round(d, 1)})
        h = self.settings.raw.get("harness", {})
        if d > mount_over_m and h.get("mount_key") and not self.state.get("mounted", False):
            self.step("mount", f"{d:.0f} m to go")          # a failed mount isn't fatal: walk
        return self.step("navigate_to", f"{d:.0f} m to {label} ({x:.0f}, {z:.0f})", x=x, z=z, label=label, stop=stop)

    PORT_M = 85.0                # so far out from the middle of a starport its outer wall may stand

    def port_around(self, pos):
        """The starport he is inside of (or right beside), if its door is known: its entry, or None."""
        near = [(math.dist(pos, p["transport"][:2]), n, p) for n, p in load_travel_ports().get(self.settings.planet, {}).items()
                if p.get("indoor") and p.get("to_entrance") and p.get("transport") and p.get("terminal")]
        d, name, port = min(near, default=(1e9, None, None), key=lambda q: q[0])
        return {**port, "name": name} if d <= self.PORT_M else None

    def leave_port(self, port) -> Result:
        """
        Out by the door. 26 Dec, Bestine: four walks and 40 minutes along the west wall of the starport, the side nearest to
        where he wanted to go; its only door is in the east. A starport is a ring: first to the terminal, then the recorded
        way in, backwards, and ten metres clear of the door.
        """
        way = [tuple(q) for q in reversed(port["to_entrance"])]
        door, mid, term = way[-1], port["transport"][:2], tuple(port["terminal"])
        pos = self._pos()
        out = math.dist(door, mid)
        if pos is None:
            return Result("failed", "no_position")
        if math.dist(pos, mid) >= out + 4.0:
            return Result("ok", "outside")
        points = []
        if math.dist(pos, door) > math.dist(term, door):
            # still on the landing side. bens_hut_1e: straight at the terminal, and the wall of the hall was between. So by the
            # recorded walk from the landing place if he is at it, and to a point well inside the hall: his map knows the rest
            land = [tuple(q) for q in port.get("to_terminal") or ()]
            i = min(range(len(land)), key=lambda k: math.dist(pos, land[k]), default=None)
            if i is not None and math.dist(pos, land[i]) <= 12.0:
                for q in land[i:]:
                    if math.dist(q, points[-1] if points else pos) >= 9.0 and math.dist(q, term) >= 9.0:
                        points.append(q)
            points.append(min(way, key=lambda q: abs(math.dist(q, term) - 12.0)))
        for q in way:
            if math.dist(q, points[-1] if points else pos) >= 9.0 and math.dist(q, door) >= 4.0:
                points.append(q)
        k = (out + 12.0) / out
        points += [door, (mid[0] + (door[0] - mid[0]) * k, mid[1] + (door[1] - mid[1]) * k)]
        for i, (x, z) in enumerate(points, 1):
            res = self.go_to(x, z, "route_out", stop=4.0, mount_over_m=float("inf"))
            if not res.ok and res.reason != "outside_radius":
                return Result(res.status, res.reason, {**(res.data or {}), "leaving": port["name"], "point": i, "of": len(points)})
        return Result("ok", "outside")

    BADGE_MAX_M = 900.0         # further than this he has to fly nearer first

    WILD_MAX_M = 4000.0

    def badge(self, key: str, planet: str | None = None, walk: bool = False, wild: bool = False) -> Result:
        """
        Go and get one exploration badge on the planet he's on. Only ones marked as inside a city (Marc,
        24 Dec: "only do ones within city limits so as not to get the bot killed"), and only from close
        by: a long way overland leaves the city, however civilised both ends are. Earned = the game said
        so in the chat.
        wild: this one trip may leave the city (Marc, 26 Dec: "Ok, bens hut. If it fails, he needs more preparation").
        Said for each trip on the command line, never a setting.
        """
        here = self.settings.planet
        if planet and planet != here:
            return Result("failed", "wrong_planet", {"badge": key, "planet": planet, "here": here})
        b = next((b for b in load_world_points().get(here, {}).get("badges", []) if b["key"] == key), None)
        if b is None:
            return Result("failed", "unknown_badge", {"badge": key, "here": here})
        if not b.get("city") and not wild:
            return Result("failed", "badge_outside_city", {"badge": key})
        if self.state.has_badge(key):
            return Result("ok", "already_have_it", {"badge": key})
        pos = self._pos()
        if pos is None:
            return Result("failed", "no_position")
        d = math.hypot(b["x"] - pos[0], b["z"] - pos[1])
        if d > (self.WILD_MAX_M if wild else self.BADGE_MAX_M):
            return Result("failed", "badge_too_far", {"badge": key, "dist": round(d)})
        port = self.port_around(pos) if wild else None
        if port is not None:
            res = self.leave_port(port)
            if not res.ok:
                return Result(res.status, "port_not_left", {**(res.data or {}), "why": res.reason, "badge": key})
        if not walk and d > 150.0 and self.settings.raw.get("harness", {}).get("mount_key") \
                and not self.state.get("mounted", False):
            self.step("mount", f"{d:.0f} m to go")
        runner = None
        if wild and "navigate_to" in (self.registry.names() if getattr(self, "registry", None) else ()):
            from ..navigation.flee import Wary                 # out there he keeps clear of the red rings on the radar
            runner = self.registry.get("navigate_to").runner
            runner.wary = Wary(towns=[(p["x"], p["z"]) for p in load_world_points().get(here, {}).get("travel", [])],
                               blocks=[(*port["transport"][:2], self.PORT_M - 10.0)] if port is not None else ())
        try:
            res = self.step("navigate_to", f"{d:.0f} m to {key}", x=b["x"], z=b["z"], label=key, radius=b["radius"])
        finally:
            if runner is not None:
                runner.wary = None
        if not res.ok and self._died(res):
            return Result("failed", "dead", {"badge": key})
        if res.ok:
            self.state.add_badge(key)
        return Result(res.status, res.reason, {**(res.data or {}), "badge": key})

    def travel(self, to: str, start: str | None = None, clean: bool = True, walk_approach: bool = False,
               to_planet: str | None = None, have_ticket: bool = False) -> Result:
        """Wherever we are: (clone if dead,) get to a ticket terminal, buy, board, arrive.
        walk_approach=True: approach the terminal on foot, never mount (20 Nov: the Theed Falls water
        edge trapped a swoop 250 m from its own terminal, while a walk crossed it in 89 s).
        to_planet: the destination planet (interplanetary, 20 Nov); omitted, `to` is resolved
        on the current planet, then on the others.
        have_ticket: a ticket is already held - the skill skips buying (29 Nov)."""
        tk = {"have_ticket": True} if have_ticket else {}
        planet = self.settings.planet
        all_points = load_world_points()
        points = all_points.get(planet, {}).get("travel", [])
        ports = load_travel_ports().get(planet, {})
        if to_planet:
            dest_planet = to_planet
            dest = match_point(all_points.get(to_planet, {}).get("travel", []), to)
            if dest is None:
                return Result("failed", "unknown_destination", {"to": to, "planet": to_planet})
        else:
            dest = match_point(points, to)
            dest_planet = planet
            if dest is None:
                hits = {pl: match_point(w.get("travel", []), to)
                        for pl, w in all_points.items() if pl != planet}
                hits = {pl: p for pl, p in hits.items() if p is not None}
                if not hits:
                    return Result("failed", "unknown_destination", {"to": to})
                if len(hits) > 1:
                    return Result("failed", "ambiguous_destination",
                                  {"to": to, "planets": sorted(hits),
                                   "use": "travel --to-planet <planet>"})
                dest_planet = next(iter(hits))
                dest = hits[dest_planet]
        pos = self._pos()
        if pos is None:
            return Result("failed", "no_position")
        dst_say = f"{dest['name']} ({dest_planet})" if dest_planet != planet else dest["name"]
        # the departure port: the one named, else the nearest we know where to stand at;
        # off-planet trips depart only from ports that fly interplanetary lines
        known = {n: p for n, p in ports.items() if p.get("terminal") and n != dest["name"]}
        if dest_planet != planet:
            known = {n: p for n, p in known.items()
                     if next((p for p in points if p["name"] == n), {}).get("interplanetary")}
        if start:
            sp = match_point([p for p in points if p["name"] in known], start)
            if sp is None:
                if start in ports and ports[start].get("terminal"):
                    return Result("failed", "port_not_interplanetary",
                                  {"start": start, "to": dest["name"],
                                   "interplanetary_ports": sorted(known)})
                return Result("failed", "unknown_start", {"start": start, "known": sorted(known)})
            name = sp["name"]
        else:
            if not known:
                # 21 Nov (Corellia): a planet with no recorded terminals yet (travel_ports
                # learns them from captures). If we stand at a known travel point, let the
                # travel skill take the departure itself: it drives to the port point and the
                # game's "too far from the terminal / the shuttle" makes it walk a different
                # side until it works. The interplanetary check is the skill's too.
                pt = nearest_point(points, pos[0], pos[1], within=150.0)
                if pt is None or (dest_planet != planet and not pt.get("interplanetary")):
                    return Result("failed", "no_interplanetary_port" if dest_planet != planet else "no_recorded_port",
                                  {"known_ports": sorted(ports)})
                self.say(f"[chain] travel to {dst_say} from {pt['name']} "
                         f"(unrecorded port: the skill handles the departure)")
                res = self.step("travel_to", f"{pt['name']} -> {dest['name']}", to=dest["name"],
                                to_planet=dest_planet if dest_planet != planet else None, **tk)
                if res.ok and clean:
                    cleaned = self.clean_waypoints("delete the route waypoint")
                    if cleaned is not None and not cleaned.ok:
                        return cleaned
                return res
            name = min(known, key=lambda n: math.hypot(known[n]["terminal"][0] - pos[0], known[n]["terminal"][1] - pos[1]))
        tx, tz = known[name]["terminal"]
        self.say(f"[chain] travel to {dst_say} from {name} (terminal at {tx}, {tz}; we're at {pos})")
        # (short: "route_vreni_island_shuttle" wraps over three lines in the datapad, and wasn't recognised)
        label = "route_walk"
        # Already at this port (just arrived, or inside the starport)? Then the
        # travel skill walks to the terminal itself, along the recorded walk if
        # there is one: the outdoor navigator is no use inside a building.
        walks = [w for w in (known[name].get("to_entrance"), known[name].get("to_terminal")) if w]
        near_walk = min((math.hypot(p[0] - pos[0], p[1] - pos[1]) for w in walks for p in w), default=1e9)
        entrance = known[name].get("entrance")
        mount_over = float("inf") if walk_approach else 150.0
        if have_ticket and (known[name].get("board") or known[name].get("near_pad")) \
                and math.hypot(tx - pos[0], tz - pos[1]) <= 150.0:
            # 24 Dec 18:11, Coronet: ticket in hand, 45 m from the shuttle, and he set off for the
            # ticket terminal 100 m away. Nothing to buy: the skill drives to the shuttle from here.
            res = Result("ok", "at_the_port")
        elif known[name].get("indoor") and entrance:
            # 20 Nov (Keren): an indoor starport is a hole in the city navmesh. Arriving by land,
            # the swoop stopped 38 m from the terminal on the far side of the outer wall; the
            # walk-in aimed D* straight at the terminal and it crawled along the wall for 34 min
            # (143 stucks). "Near" means nothing through a wall: unless we're already on the
            # recorded walk (just off the shuttle), go to the doorway on the outdoor map first,
            # then the travel skill follows the recorded walk from there.
            # 24 Dec (Keren, just landed, 8 m from the recorded walk): the navmesh was asked whether
            # he was inside, said no, and he was sent to the street door on an empty map. Now the
            # recorded walks go into his own map as walked ground and he drives with that, so near
            # the walk is near enough. Outside against the hall's plain wall (21 Nov, the junk
            # market) a few failed steps send him round by the door, which is on the map too.
            if near_walk <= 10:
                res = Result("ok", "at_the_port")
            else:
                self.say(f"[chain] {name} is indoor: in by the doorway at {entrance[0]}, {entrance[1]}")
                tx, tz, label = entrance[0], entrance[1], label + "_door"
                res = self.go_to(tx, tz, label, stop=4.0, mount_over_m=mount_over)
        elif math.hypot(tx - pos[0], tz - pos[1]) <= 40 or near_walk <= 25:
            res = Result("ok", "at_the_port")
        else:
            res = self.go_to(tx, tz, label, stop=5.0, mount_over_m=mount_over)
        if not res.ok and res.reason == "dead" and (res.data or {}).get("recovered"):
            # killed on the way and cloned (step() did that): set off again, once
            res = self.go_to(tx, tz, label, stop=5.0)                     # (the doorway, if indoor)
        if not res.ok:
            return res
        if dest_planet != planet:
            res = self.step("travel_to", f"{name} -> {dest['name']} ({dest_planet})",
                            to=dest["name"], to_planet=dest_planet, **tk)
        else:
            res = self.step("travel_to", f"{name} -> {dest['name']}", to=dest["name"], **tk)
        if res.ok and clean:
            cleaned = self.clean_waypoints("delete the route waypoint")
            if cleaned is not None and not cleaned.ok:
                return cleaned                                             # arrived, but the run stops here
        return res

    def find(self, what: str, dry_run: bool = False, walk_limit_m: float = 1500.0, _hopped: bool = False,
             _avoid_known: bool = False) -> Result:
        """Get to the closest <what>, wherever on the planet it is.
        /find -> the waypoint panel gives "<City> (<Category>)" and the distance.
          over walk_limit_m: shuttle to that city's port, /find again (once)
          otherwise (or already shuttled): follow the waypoint, then /tar for the last few metres.
        No /find for this kind (or none on the planet): /tar from here, else the nearest place we know."""
        res = self.step("find_nearest", f"closest {what}", what=what, dry_run=dry_run, straight_m=10.0)
        if dry_run or (res.ok and res.reason != "waypoint"):
            return res
        # "waypoint_not_read" (16 Nov: 9 m from /find's waypoint, and single-digit distances don't
        # read): not the end if we know a place of this kind ourselves - handled below like "none_in_range"
        if not res.ok and res.reason not in ("none_in_range", "waypoint_not_read"):
            return self._beside(what, res)
        if not res.ok and res.reason == "waypoint_not_read":
            if (res.data or {}).get("nearest_known") is None:
                return res
            self.runner_chat("/find clear")
        data = res.data or {}
        wp, place = data.get("waypoint"), data.get("nearest_known")
        pos = self._pos()
        known_near = place is not None and place.get("dist", 1e9) <= walk_limit_m
        pick = None
        if res.ok and known_near:
            pick = self.log.decide("which_place", [f"known: {place['name']}, {place['dist']:.0f} m",
                                                   f"/find: {(wp or {}).get('name')}, {(wp or {}).get('dist')} m"],
                                   1 if _avoid_known else 0, self.state, why=what)
        if res.ok and known_near and not _avoid_known:
            # 16 Nov: /find led to a wall with no terminal behind it. A place we've stood at and
            # used ourselves is better ground truth than /find's waypoint: go there.
            self.say(f"[chain] we know a {what} {place['dist']:.0f} m away at ({place['x']:.0f}, {place['z']:.0f}) "
                     f"({place.get('source', 'known')}): going there, not to /find's waypoint")
            self.runner_chat("/find clear")
            res = self.go_to(place["x"], place["z"], f"route_{what}", stop=4.0)
            if res.ok:
                res = self._beside(what, self.step("find_nearest", f"closest {what}, at the place we know", what=what, near=True, straight_m=10.0))
                if res.ok:
                    pick.end(True)
                    return res
            pick.end(False, res.reason)
            self.say(f"[chain] the known {what} didn't work out ({res.reason}): trying /find's waypoint")
            return self.find(what, walk_limit_m=walk_limit_m, _hopped=_hopped, _avoid_known=True)
        if res.ok:
            dist, city = wp["dist"], wp.get("city", "")
            self.say(f"[chain] /find: {wp.get('name', what)} ({city}), {dist} m away")
            if dist > walk_limit_m and not _hopped:
                # another city: by shuttle, not across open country (no combat yet)
                port = self.port_in(city, dist, pos, known=place)
                if port is None:
                    return Result("failed", "no_port_in_city", {**data, "city": city})
                self.say(f"[chain] shuttle to {port['name']}")
                self.runner_chat("/find clear")
                res = self.travel(port["name"])
                if not res.ok:
                    return res
                return self.find(what, walk_limit_m=walk_limit_m, _hopped=True)
            h = self.settings.raw.get("harness", {})
            if dist > 150 and h.get("mount_key") and not self.state.get("mounted", False):
                self.step("mount", f"{dist} m to go")          # a failed mount isn't fatal: walk
            res = self.step("follow_waypoint", f"the /find waypoint, {dist} m", expect=dist, stop=8.0)
            pick.end(res.ok, res.reason) if pick is not None else None
            self.runner_chat("/find clear")
        elif place is not None:
            self.say(f"[chain] no {what} found from here; nearest known: {place['name']} "
                     f"at ({place['x']:.0f}, {place['z']:.0f}), {place['dist']} m")
            if place["dist"] > walk_limit_m:
                if pos is None or _hopped:
                    return Result("failed", "nearest_known_too_far", {**data, "hint": "take a shuttle to that city first"})
                hop = self._shuttle_towards(place["x"], place["z"], place["dist"], data)
                if hop is None:
                    return Result("failed", "nearest_known_too_far", {**data, "hint": "take a shuttle to that city first"})
                if not hop.ok:
                    return hop
                return self.find(what, walk_limit_m=walk_limit_m, _hopped=True)
            res = self.go_to(place["x"], place["z"], f"route_{what}", stop=4.0)
        else:
            return Result("failed", "none_found", data)
        if not res.ok:
            return res
        res = self._beside(what, self.step("find_nearest", f"closest {what}, now we're beside it", what=what, near=True, straight_m=10.0))
        if not res.ok and wp is not None:
            # nothing to target where /find pointed: remember the spot so it can be reviewed
            duds = self.state.get("find_duds", []) or []
            duds.append({"what": what, "waypoint": wp.get("name"), "pos": self._pos(), "reason": res.reason})
            self.state.set("find_duds", duds[-50:])
            self.say(f"[chain] /find's waypoint for {what} had nothing to target ({res.reason}): logged as a dud")
        return res

    def _beside(self, what: str, res: Result) -> Result:
        """He sees it and has measured where it is, but something stands between them: D* there, then the last look again."""
        est = (res.data or {}).get("estimate")
        if res.ok or res.reason != "not_reached" or not est or est[2] > 1.5 or "navigate_to" not in self.registry.names():
            return res
        self.say(f"[chain] the {what} is at ({est[0]:.0f}, {est[1]:.0f}) by his own measuring, not a straight walk from here: D* there")
        got = self.go_to(est[0], est[1], f"route_{what}", stop=4.0)
        if not got.ok:
            return res
        self.clean_waypoints(f"delete the route_{what} waypoint")
        return self.step("find_nearest", f"closest {what}, from the other side", what=what, near=True)

    def talk(self, what: str, say=()) -> Result:
        """Go to the closest <what> (junk, trainer_artisan ...) and talk: see what he offers, or give these answers."""
        res = self.find(what)
        if not res.ok:
            return res
        from ..navigation.places import kind_info
        return self.step("converse", f"talk to the {what}" + (f": {', '.join(say)}" if say else ": see what he offers"),
                         who=kind_info(what)["target"] or what, say=list(say))

    def port_in(self, city: str, dist: float, pos, known: dict | None = None) -> dict | None:
        """The travel point in `city` (from the waypoint's name) to shuttle to. A city can have
        several: the one nearest a place of this kind we already know in that city, else the
        one whose distance from here is nearest the waypoint's (a rough guess: ~100 m apart at 4 km)."""
        import difflib
        points = load_world_points().get(self.settings.planet, {}).get("travel", [])
        key = norm_city(city)
        if not key:
            return None
        same = [p for p in points if norm_city(p["name"]).startswith(key)
                or difflib.SequenceMatcher(None, norm_city(p["name"])[:len(key)], key).ratio() >= 0.75]
        if not same:
            return None
        if known and key in norm_city(known.get("name", "")) and "x" in known:
            return min(same, key=lambda p: math.hypot(p["x"] - known["x"], p["z"] - known["z"]))
        if pos is None:
            return same[0]
        return min(same, key=lambda p: abs(math.hypot(p["x"] - pos[0], p["z"] - pos[1]) - dist))

    def _shuttle_towards(self, x: float, z: float, dist: float, data: dict) -> Result | None:
        """Shuttle to the travel point nearest (x, z). None if no port is nearer to it than we are."""
        points = load_world_points().get(self.settings.planet, {}).get("travel", [])
        port = min(points, key=lambda p: math.hypot(p["x"] - x, p["z"] - z), default=None)
        if port is None or math.hypot(port["x"] - x, port["z"] - z) >= dist:
            return None
        self.say(f"[chain] nearest port to ({x:.0f}, {z:.0f}): {port['name']}")
        self.runner_chat("/find clear")
        return self.travel(port["name"])

    # -- delivery missions (16 Nov) ----------------------------------------------------
    def _walk_limit(self) -> float:
        """Furthest a mission may take him on foot. 24 Dec (Marc: "so as not to get the bot killed"): 1500 m is
        out of the city and through whatever lives there; further than this he flies to a port nearer to it."""
        return float(self.settings.raw.get("harness", {}).get("mission_walk_limit_m", 1500.0))

    def deliver(self, dry_run: bool = False, walk_limit_m: float | None = None, resume: dict | None = None) -> Result:
        """Take a delivery mission and finish it: terminal -> pickup NPC -> (shuttle) -> destination NPC.
        resume (20 Nov, Marc: "continue from mid-way"): {"title", "leg"} from resume_of() — the
        previous run's mission is still held, so skip terminal+take and go straight to the leg
        the run died at. state.mission_resume records the leg while the mission is in flight
        (pickup -> destination), and is cleared when it completes."""
        walk_limit_m = self._walk_limit() if walk_limit_m is None else walk_limit_m
        if resume is None:
            if not dry_run and "abort_missions" in self.registry.names():
                # one mission at a time (16 Nov: a failed run left one, the next run took a second
                # and two mission waypoints confused the panel). Its failure doesn't stop the run.
                self.abort_held()                  # normally nothing: start() has already done it
            res = self.mission(dry_run=dry_run)
            if dry_run or not res.ok:
                return res
            mission = (res.data or {}).get("mission") or {}
            title = mission.get("title", "")
            rows = (res.data or {}).get("missions") or []
            self._mission_choice = self.log.decide(
                "which_mission", rows, next((i for i, r in enumerate(rows) if r.get("title") == title
                                             and r.get("payment") == mission.get("payment")), None), self.state,
                why=self.settings.raw.get("harness", {}).get("mission_prefer", "short"))
            self.state.set("active_missions", (self.state.get("active_missions", []) or []) + [title])
            self.state.set("mission_resume", {"title": title, "leg": "pickup"})
            self.say(f"[chain] mission: {title!r}, destination {mission.get('destination_m')} m {mission.get('destination_dir')}")
            leg0 = "pickup"
        else:
            title, leg0 = resume["title"], resume.get("leg", "pickup")
            # what the terminal said about it when it was taken (how far, which way)
            mission = next((dict(m) for m in reversed(self.state.get("missions", []) or [])
                            if title_match(m.get("title"), title)), {})
            mission["title"] = title
            self.state.set("active_missions", [t for t in (self.state.get("active_missions", []) or [])
                                               if not title_match(t, title)] + [title])
            self.say(f"[chain] resuming {title!r} at the {leg0} leg (taken on an earlier run)")
        res = self._mission_leg(title, mission, leg0, walk_limit_m)
        if not res.ok:
            return res
        if res.reason != "completed" and leg0 == "pickup":
            # pickup done, destination not yet: the next run resumes from there
            self.state.set("mission_resume", {"title": title, "leg": "destination"})
            res = self._mission_leg(title, mission, "destination", walk_limit_m)
        if res.ok and res.reason == "picked_up":
            # 25 Dec (deliver_21): the first pickup hadn't been one, this was it. He holds the goods now and the
            # waypoint shows the way: that's no failed delivery, on to the destination (once).
            # 25 Dec (deliver_27): "picked up" with no new waypoint, and the reward was already in the bank. With no
            # distance to go to, the datapad says which it was: a mission that isn't held any more is delivered.
            if not isinstance((res.data or {}).get("waypoint_after"), int) and self._not_held(title):
                self.say(f"[chain] {title!r} isn't held any more: it was the destination, delivered")
                res = Result("ok", "completed", {**(res.data or {}), "result": "completed", "told_by": "datapad"})
            else:
                self.say("[chain] that was the pickup, not the destination: on to the destination")
                res = self._mission_leg(title, mission, "destination", walk_limit_m)
        if res.ok and res.reason == "completed":
            # The game pays what the terminal listed. 25 Dec (deliver_21): listed 55, paid 55, read off the chat as 50.
            chat = (res.data or {}).get("reward")
            listed = listed_pay(mission, chat)
            if listed and (chat is None or resume is None and chat != listed):
                res = Result(res.status, res.reason, {**(res.data or {}), "reward": listed, "reward_from": "terminal"})
            self.say(f"[chain] mission complete: {title!r}, reward {(res.data or {}).get('reward')} cr")
            self.state.set("missions_done", int(self.state.get("missions_done", 0) or 0) + 1)
            self.state.set("active_missions", [t for t in (self.state.get("active_missions", []) or [])
                                               if not title_match(t, title)])
            self.state.set("mission_resume", None)
        elif res.ok:
            return Result("failed", "not_completed", {**(res.data or {}), "mission": mission})
        return res

    FAILS_IN_A_ROW = 3
    DECLINES = 8                    # so many missions he may turn down in one run before it counts against him
    TOO_CLOSE_M = 80.0              # a goal this near to where he was attacked is where they are

    def deliver_many(self, count: int, max_min: float | None = None, resume: dict | None = None,
                     walk_limit_m: float | None = None) -> Result:
        """Deliveries one after another, and what they pay (CAPABILITIES P8: "10 in a row unattended;
        credits/hour logged"). One that fails is picked up once from where it was, then dropped for a new
        one. Stops when dead, after FAILS_IN_A_ROW failures in a row, or when max_min is up (never half-way
        through a mission). Every try is a line in data/live/missions/deliveries.jsonl."""
        t0, paid, done, tries, row, last = self.clock(), 0, 0, 0, 0, None
        path = self.settings.path("data_dir") / "live" / "missions" / "deliveries.jsonl"
        resumed_before, going_on, declined = False, None, 0
        while done < count:
            if max_min is not None and self.clock() - t0 >= max_min * 60.0:
                self.say(f"[chain] {max_min:.0f} minutes are up")
                break
            t1, tries = self.clock(), tries + 1
            self.say(f"[chain] delivery {done + 1} of {count} (try {tries}, {paid} credits so far)")
            res = self.deliver(resume=resume, walk_limit_m=walk_limit_m)
            d = res.data or {}
            going_on.end(res.ok, res.reason) if going_on is not None else None
            going_on = None
            ok = res.ok and res.reason == "completed"
            secs = self.clock() - t1
            if ok:
                done, row, paid = done + 1, 0, paid + int(d.get("reward") or 0)
            else:
                row += 1
            if self._mission_choice is not None and (ok or resumed_before):       # (failed once: it gets a second go)
                self._mission_choice.end(ok, res.reason, credits=d.get("reward") if ok else 0)
                self._mission_choice = None
            rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "planet": self.settings.planet, "pos": self._pos(),
                   "ok": ok, "reason": res.reason, "paid": d.get("reward") if ok else None, "secs": round(secs),
                   "resumed": bool(resume), "title": (d.get("mission") or {}).get("title") or d.get("title")}
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a") as f:
                    f.write(json.dumps(rec, default=str) + "\n")
            except OSError as e:                         # (the disk is nearly full: the log isn't worth a run)
                self.say(f"[chain] delivery log not written: {e}")
            self.say(f"[chain] {'paid ' + str(rec['paid']) if ok else 'failed: ' + res.reason} after {secs:.0f} s")
            last = res
            if ok:
                resume, resumed_before = None, False
                continue
            if self.is_dead() or res.reason == "dead":
                self.state.set("dead", True)
                self.state.set("mission_resume", None)       # the next run doesn't go back there by itself
                break
            if stop_file():
                break
            if res.reason == "game_crashed":
                if not d.get("recovered"):
                    break
                row, resumed_before = row - 1, False         # not the mission's fault
            if row >= self.FAILS_IN_A_ROW:
                self.say(f"[chain] {row} failures in a row: stopping")
                break
            # 25 Dec (deliver_22, 23): killed 28 m from the pickup, and the next run took the same mission up again and
            # walked back to them. Attacked near where it goes: another mission. Elsewhere: once more, by another way.
            hit, to = d.get("attacked_at"), d.get("target")
            if hit is not None and (to is None or math.dist(hit, to) <= self.TOO_CLOSE_M):
                self.say(f"[chain] attacked at ({hit[0]:.0f}, {hit[1]:.0f}), close to where this mission goes: dropping it")
                declined += 1
                if res.reason == "danger_at_goal" and declined <= self.DECLINES:      # turned down in time: that's no failure
                    row -= 1
                resumed_before = True
            resume = None if resumed_before else self.resume_of()
            resumed_before = resume is not None
            going_on = self.log.decide("after_a_failed_delivery", ["the same mission again", "drop it, take another"],
                                       0 if resume else 1, self.state, why=res.reason)
            if resume is None:
                self.state.set("mission_resume", None)
                blocked = self.start()                   # drops the mission and cleans up, as a new run does
                if blocked is not None:
                    last = blocked
                    break
        hours = max(1e-6, (self.clock() - t0) / 3600.0)
        data = {"done": done, "of": count, "tries": tries, "credits": paid, "minutes": round(hours * 60, 1),
                "credits_per_hour": round(paid / hours)}
        self.say(f"[chain] {done} of {count} deliveries, {paid} credits in {hours * 60:.0f} min "
                 f"({data['credits_per_hour']}/h)")
        if done >= count or (done and row == 0):
            return Result("ok", "", data)
        return Result("failed", last.reason if last is not None else "no_time", data)

    def _sights(self, title: str, mission: dict, leg: str) -> list:
        """What is known of where this leg goes: [(x, z, metres, direction or None)]. The terminal said how far
        and which way, and an earlier try read the distance from a few spots (25 Dec: after 15 minutes he knew
        the place to 2 m, and the next run started from nothing)."""
        out, at = [], mission.get("taken_at")
        far, way = ("start_m", "start_dir") if leg == "pickup" else ("destination_m", "destination_dir")
        if at and mission.get(far) and at.get("planet", self.settings.planet) == self.settings.planet:
            out.append((at["x"], at["z"], mission[far], mission.get(way)))
        old = self.state.get("mission_sights") or {}
        if old.get("leg") == leg and title_match(old.get("title"), title):
            out += [(x, z, d, None) for x, z, d in old.get("at", [])]
        return out

    def _fits_the_mission(self, d: int, mission: dict, leg: str) -> int:
        """
        The panel's distance against what the terminal said when he took it. 25 Dec 01:01, Theed: pickup 189 m
        to the east, the panel's "189m" read as 1898 (the arrow beside it taken for an 8), and off he went to
        fly to the other side of the city. The terminal's list is read off a dark window, and it counts.
        """
        exp, at, pos = mission.get("start_m" if leg == "pickup" else "destination_m"), mission.get("taken_at"), self._pos()
        if not exp or not at or pos is None:
            return d
        tol = 40.0 + 0.1 * exp + math.hypot(pos[0] - at["x"], pos[1] - at["z"])     # he has moved since
        if abs(d - exp) <= tol:
            return d
        s = str(d)
        cut = [int(s[:i] + s[i + 1:]) for i in range(len(s))] if len(s) > 1 else []
        cut = [c for c in cut if abs(c - exp) <= tol]
        if cut:
            fixed = min(cut, key=lambda c: abs(c - exp))
            self.say(f"[chain] the panel says {d} m, the terminal said {exp}: that's {fixed} with a digit too many")
            return fixed
        self.say(f"[chain] the panel says {d} m, the terminal said {exp}")
        return d

    def _mission_leg(self, title: str, mission: dict, leg: str, walk_limit_m: float, hopped: bool = False) -> Result:
        npc = self.registry.get("mission_npc")
        d = npc.panel_dist(title)
        if not isinstance(d, int):
            return Result("failed", "mission_waypoint_not_read", {"title": title, "leg": leg, "panel": d})
        if not getattr(npc, "panel_exact", False):
            d = self._fits_the_mission(d, mission, leg)
        self.say(f"[chain] {leg}: '{title}' waypoint {d} m")
        if d > walk_limit_m:
            if hopped:
                return Result("failed", "mission_target_still_far", {"title": title, "leg": leg, "dist": d})
            port = self.port_for_mission(d, mission, self._pos())
            if port is None:
                return Result("failed", "no_port_for_mission", {"title": title, "leg": leg, "dist": d})
            self.say(f"[chain] {leg} is {d} m away: shuttle to {port['name']}")
            names = [p["name"] for p in load_world_points().get(self.settings.planet, {}).get("travel", [])]
            pick = self.log.decide("which_port", names, names.index(port["name"]) if port["name"] in names else None, self.state,
                                   why=f"{leg} {d} m away")
            res = self.travel(port["name"])
            if not res.ok:
                pick.end(False, res.reason)
                return res
            left = npc.panel_dist(title)
            pick.end(isinstance(left, int) and left <= walk_limit_m, "" if isinstance(left, int) else "not_read", left_m=left)
            return self._mission_leg(title, mission, leg, walk_limit_m, hopped=True)
        # 16 Nov (Marc): the navigator brings us to 10 m (D* round whatever is in the way); the
        # last stretch is close_in's: stop-and-go by the arrow. If close_in can't get round
        # something, the navigator has one more go from where we are, then close_in again.
        # 25 Dec: with the panel read off its pixels D* knows the spot to a metre or two and can go all the way: at Kaadara
        # it had him 9 m off with a clear way round, and close_in, which has no map, ran into a railing three times.
        near = 4.0 if getattr(npc, "panel_exact", False) else 10.0
        h = self.settings.raw.get("harness", {})
        sights = self._sights(title, mission, leg)
        target = None
        for attempt in range(2):
            if d > near + 4 or attempt:
                if d > 150 and h.get("mount_key") and not self.state.get("mounted", False):
                    self.step("mount", f"{d} m to go")
                res = self.step("follow_waypoint", f"'{title}' ({leg}), {d} m" + (" (again: close_in was blocked)" if attempt else ""),
                                expect=None if attempt else d, label=title, mission=True, stop=4.0 if attempt else near, **({"sights": sights} if sights else {}))
                target = res.data.get("target") or target
                if res.data.get("seen_from"):
                    self.state.set("mission_sights", {"title": title, "leg": leg, "at": res.data["seen_from"]})
                    sights = self._sights(title, mission, leg)
                if not res.ok:
                    return res
            if self.state.get("mounted", False) and "dismount" in self.registry.names():
                self.step("dismount", "the last stretch and the talk are on foot")
            if "close_in" not in self.registry.names():
                break
            res = self.step("close_in", f"the last metres to '{title}' ({leg})", title=title, stop_m=5.0)
            if res.ok:
                break
            if res.reason not in ("blocked", "too_far") or attempt:
                return res
            self._then("close_in", res.reason, "follow_waypoint")
        res = self.step("mission_npc", f"talk to the {leg} NPC", title=title, leg=leg, first=target is not None)
        if res.ok or res.reason != "npc_not_talked" or target is None:
            return res
        # 17 Nov (Marc): "something is blocking us from following or reaching the target: revert
        # to D*". Couldn't talk to him from beside the waypoint = there's something between us
        # (a wall, a terrace edge, a railing), whatever it is. If the navmesh shows he's on another
        # level, its route round to his level is the quick way; otherwise, or if that walk fails,
        # D* to his exact spot, on foot, marking whatever it bumps, then talk again.
        lvl = None
        # (27 Nov, Marc: the navmesh is out, completely. This was the last thing still using it.)
        if "level_route" in self.registry.names() and self.settings.raw.get("planner", {}).get("navmesh_prior", False):
            lvl = self.step("level_route", f"the {leg} NPC may be on another level: go round by the navmesh", goal=target)
            if lvl.ok:
                again = self.step("mission_npc", f"talk to the {leg} NPC, from his level", title=title, leg=leg)
                if again.ok:
                    return again
        if self.state.get("mounted", False) and "dismount" in self.registry.names():
            self.step("dismount", "D* to the NPC on foot")
        self._then("mission_npc", res.reason, "navigate_to")
        nv = self.step("navigate_to", f"something between us and the {leg} NPC: D* to his spot "
                       f"({target[0]:.0f}, {target[1]:.0f})", x=target[0], z=target[1], label="route_npc", stop=3.0)
        if not nv.ok:
            return nv
        # 17 Nov: route_npc stayed on the panel and was taken for the mission's next row
        self.clean_waypoints("delete the route_npc waypoint")
        return self.step("mission_npc", f"talk to the {leg} NPC again, after D*", title=title, leg=leg)

    _COMPASS = {"n": (0, 1), "ne": (0.7071, 0.7071), "e": (1, 0), "se": (0.7071, -0.7071),
                "s": (0, -1), "sw": (-0.7071, -0.7071), "w": (-1, 0), "nw": (-0.7071, 0.7071)}

    def port_for_mission(self, dist: float, mission: dict, pos) -> dict | None:
        """The travel point to shuttle to for a mission target `dist` m away (the waypoint panel).
        The details window said "Destination: 6937m to the E" from where the mission was taken:
        the port nearest that spot, among those about the right distance from here."""
        points = load_world_points().get(self.settings.planet, {}).get("travel", [])
        if not points or pos is None:
            return None
        est = None
        at, dm, dd = mission.get("taken_at"), mission.get("destination_m"), mission.get("destination_dir")
        if at and dm and dd in self._COMPASS:
            ux, uz = self._COMPASS[dd]
            est = (at["x"] + ux * dm, at["z"] + uz * dm)
        tol = 300 + 0.08 * dist
        ring = [p for p in points if abs(math.hypot(p["x"] - pos[0], p["z"] - pos[1]) - dist) <= tol]
        if est is not None:
            return min(ring or points, key=lambda p: math.hypot(p["x"] - est[0], p["z"] - est[1]))
        if not ring:
            return None
        return min(ring, key=lambda p: abs(math.hypot(p["x"] - pos[0], p["z"] - pos[1]) - dist))

    def runner_chat(self, text: str) -> None:
        """A chat command through whichever skill holds the keys (the chain itself has none)."""
        try:
            self.registry.get("find_nearest").runner.keys.chat(text)
        except Exception as e:
            self.say(f"[chain] couldn't send {text!r}: {e}")

    def mission(self, dry_run: bool = False) -> Result:
        """Find the closest mission terminal and take a delivery mission."""
        res = self.find("mission", dry_run=False)
        if not res.ok:
            return res
        res = self.step("take_mission", "open the terminal, pick a delivery, accept", dry_run=dry_run)
        if res.reason == "terminal_too_far":
            # the game said so itself: walk right up to it (the find skill works out where it is
            # from three distance readings) and ask again, once
            near = self.step("find_nearest", "the terminal says we're too far: walk right up to it",
                             what="mission", near=True, use_range=3.0)
            if not near.ok:
                return near
            res = self.step("take_mission", "open the terminal again", dry_run=dry_run)
        return res
