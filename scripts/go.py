"""
Do one goal from wherever the character is, chaining the skills we have.
Every run starts with /find clear + clean_waypoints. Death is only checked when
a step fails; if we're dead then, the clone is taken and the run stops.

    python scripts/go.py travel "Keren Starport"                    # from the nearest port we know
    python scripts/go.py travel "Keren Starport" --from "Theed Shuttle B"
    python scripts/go.py travel "Coronet Starport" --to-planet corellia   # interplanetary
    python scripts/go.py goto -4991 4072                            # just get somewhere (outdoors)
    python scripts/go.py badge badge_bela_vistal_fountain --walk    # an exploration badge on this planet, in a city
    python scripts/go.py recover                                    # clone and walk out, if dead
    python scripts/go.py find mission --dry-run                     # /tar mission and report what's there and how far
    python scripts/go.py find bank                                  # walk up to the closest bank terminal
    python scripts/go.py mission --dry-run                          # go to a mission terminal, read the list, take nothing
    python scripts/go.py mission                                    # ...and take a delivery mission
    python scripts/go.py abort [--dry-run]                          # drop every mission we hold (datapad, Data tab)
    python scripts/go.py deliver                                    # take one and finish it: pickup, (shuttle), drop-off
    python scripts/go.py deliver --count 10 --max-min 90            # ten in a row: what they pay, credits an hour
    python scripts/go.py boot                                       # start the game if needed, log in, enter the world
    python scripts/go.py waypoint-monitor                           # make sure the HUD waypoint monitor is on (Options > Misc)
    python scripts/go.py talk junk                                  # go to the closest junk dealer, see what he offers, leave
    python scripts/go.py observe                                    # one look: where he is, bars, panel, windows, mission. Presses nothing
    python scripts/go.py --boot deliver                             # boot first (if not in the world), then the goal

Starts the key controller itself if it isn't running. F8 stops it. You can
take over at any point; rerun the command and it carries on from where the
character is. Logs: data/harness/logs/<time>/skills.jsonl, navigation runs in
data/debug_logs/, step screenshots in data/live/{recover,travel}/.
"""
import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402,F401


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boot", action="store_true", help="get into the game first (login, character select)")
    sub = ap.add_subparsers(dest="goal", required=True)
    sub.add_parser("boot")
    t = sub.add_parser("travel"); t.add_argument("to"); t.add_argument("--from", dest="start")
    t.add_argument("--to-planet", dest="to_planet", default=None,
                   help="destination planet (interplanetary); omit to resolve on the current planet")
    t.add_argument("--walk", action="store_true", help="walk the terminal approach, never mount")
    t.add_argument("--have-ticket", dest="have_ticket", action="store_true",
                   help="a ticket for this trip is already held: don't buy another, go straight to "
                        "boarding (29 Nov: the server sells one per /purchaseTicket, 300 cr for 3)")
    g = sub.add_parser("goto"); g.add_argument("x", type=float); g.add_argument("z", type=float)
    g.add_argument("--stop", type=float, default=5.0)
    g.add_argument("--walk", action="store_true", help="walk there, never mount (swoops can't cross water edges)")
    b = sub.add_parser("badge"); b.add_argument("key")
    b.add_argument("--wild", action="store_true", help="outside the city, up to 4 km: only a badge Marc has said yes to")
    b.add_argument("--planet", default=None, help="the planet it's on: refuses if he is on another")
    b.add_argument("--walk", action="store_true", help="walk there, never mount")
    sub.add_parser("recover")
    sub.add_parser("observe", help="one look at everything, printed and saved (data/live/observe/); presses nothing")
    sub.add_parser("waypoint-monitor", help="set a bot waypoint here and make sure the HUD monitor shows it")
    f = sub.add_parser("find"); f.add_argument("what"); f.add_argument("--dry-run", action="store_true")
    sub.add_parser("tour", help="open and close inventory, character sheet and skills, a picture of each (data/live/tour/)")
    q = sub.add_parser("radar", help="zoom the radar in step by step, a picture at each range (data/live/radar/)")
    q.add_argument("--leave", type=int, default=512, help="the range to leave it at, in metres")
    tk = sub.add_parser("talk", help="go to the closest one (junk, trainer_artisan, ...) and see what he offers")
    tk.add_argument("what"); tk.add_argument("--say", nargs="*", default=[], help="answers to give, in order (never one that costs)")
    td = sub.add_parser("tend", help="support character only: first aid on a friend standing near")
    td.add_argument("who"); td.add_argument("--kind", choices=("wound", "damage"), default="wound")
    td.add_argument("--casts", type=int, default=8)
    fr = sub.add_parser("frog", help="support character only: the blue frog's windows (stand at it)")
    fr.add_argument("who"); fr.add_argument("--say", nargs="*", default=[], help="lines to pick, in order; none: only look")
    m = sub.add_parser("mission"); m.add_argument("--dry-run", action="store_true")
    ab = sub.add_parser("abort"); ab.add_argument("--dry-run", action="store_true")
    dl = sub.add_parser("deliver"); dl.add_argument("--dry-run", action="store_true")
    dl.add_argument("--count", type=int, default=1, help="this many deliveries in a row")
    dl.add_argument("--prefer", choices=("short", "rich"), default=None,
                    help="short = the lowest pay on the list (this city), rich = the highest (another city, by shuttle)")
    dl.add_argument("--max-min", type=float, default=None, help="don't start another one after this many minutes")
    a = ap.parse_args()

    from pathlib import Path
    from jedai.config import save_planet, settings
    from jedai.data import load_world_points, nearest_known_point, planet_for_city, resolve_planet
    from jedai.harness.chain import Chain
    from jedai.harness.log import SkillLog
    from jedai.harness.skills import default_registry
    from jedai.harness.state import WorldState
    from jedai.navigation.runner import NavigationRunner
    from jedai.perception.hud import cpu_fallbacks
    from jedai.procs import controllers

    root = Path(__file__).resolve().parents[1]
    controller = None
    booting = a.goal == "boot" or a.boot
    if booting:
        pass                                   # the boot skill starts the controller once the game's display is up
    elif not controllers(root):                # ours: the second character's repo has its own (25 Dec)
        print("[go] starting the key controller")
        controller = subprocess.Popen([sys.executable, str(root / "scripts" / "run_controller.py")],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
    hdir = settings.path("harness_dir")
    state = WorldState(hdir / "world_state.db")
    state.set("planet", settings.planet)
    since = settings.raw.get("harness", {}).get("badges_since")
    if since:                                  # badges on record from an earlier character don't count
        state.badges_since = time.mktime(time.strptime(str(since), "%Y-%m-%d %H:%M"))
    runner = NavigationRunner(settings)
    mounted = bool(state.get("mounted", False))
    # 22 Nov (note s9): a disabled vehicle is a permanent fact - no profile, no key press
    if state.get("vehicle_disabled") is not None:
        since = (state.get("vehicle_disabled") or {}).get("since")
        runner.vehicle_disabled = float(since) if since else time.time()
        mounted = False
        print("[go] vehicle disabled (a previous run found it never comes) - on foot for this run")
    runner.apply_vehicle(settings.nav.get("default_vehicle", "swoop") if mounted
                         else settings.nav.get("foot_vehicle", "running"))
    log = SkillLog(hdir / "logs")
    chain = Chain(default_registry(runner, state, settings), state, log, settings, runner.read_position)
    if not booting:
        print("Switch to the game: starting in 5 s")
        time.sleep(5)
    try:
        booted = chain.boot() if booting else None
        # 21 Nov: the character can be moved by hand (Marc logged in and moved it) while the bot
        # only persists the planet after its OWN interplanetary flight - settings.planet was
        # "naboo" for a character standing at Coronet, and the chain drove 7.7 km to Keren's
        # doorway on the wrong planet's coordinates. Standing at a known travel point of another
        # planet fixes it: corrected planet becomes the base (navmesh prior, travel preflight).
        if booted is None or booted.ok:
            pos = runner.read_position()
            corrected = resolve_planet(pos, settings.planet, load_world_points())
            source = "standing at a travel point of that planet"
            if corrected is None and booted is not None and pos is not None \
                    and booted.data.get("entered_city") \
                    and nearest_known_point(pos, load_world_points()) > 1500.0:
                # 22 Nov: a crash between take-off and landing leaves the saved planet
                # stale (the bot persists it only after its OWN landing). When the position
                # is nowhere near a known point of any planet, the chat line
                # 'You have entered <city>' is the ground truth of where we woke up.
                entered = booted.data["entered_city"]
                corrected = planet_for_city(entered, load_world_points())
                source = f"the chat says 'You have entered {entered}'"
            if corrected is not None:
                print(f"[go] planet corrected {settings.planet} -> {corrected} "
                      f"({source}; saved for the next runs)")
                save_planet(corrected)
                settings.raw["game"]["planet"] = corrected
                state.set("planet", corrected)
                runner.set_base_planet(corrected, pos)
        blocked = None
        resume = None
        if a.goal in ("observe", "tour", "radar"):
            pass                               # look, don't touch: no clean-up, no datapad
        elif booted is None or booted.ok:
            # 20 Nov (Marc: "continue from mid-way"): a delivery died mid-run? If the mission is
            # still held on the datapad, don't drop it: start() keeps it and deliver() resumes it.
            # Every goal keeps it (goto/travel included, 20 Nov: a goto run dropped one).
            if a.goal != "recover":
                resume = chain.resume_keep(a.goal, getattr(a, "dry_run", False))
            blocked = chain.start(keep_missions=[resume["title"]] if resume else ()) \
                if a.goal != "recover" else None
        if booted is not None and not booted.ok:
            res = booted                       # couldn't get into the game: escalated
        elif blocked is not None:
            res = blocked                      # couldn't start clean: escalated, nothing else is tried
        elif a.goal == "boot":
            res = booted
        elif a.goal == "observe":
            from jedai.harness.observe import look_and_save, say
            obs, where = look_and_save(runner, state, settings)
            print("\n" + say(obs))
            res = f"saved: {where}"
        elif a.goal == "tour":
            from jedai.harness.tour import tour
            res = ", ".join(f"{t['window']}: {'ok' if t['opened'] else 'no'}" for t in tour(runner, settings))
        elif a.goal == "radar":
            from jedai.harness.radar_zoom import look
            res = f"radar pictures: {look(runner, settings, leave=a.leave)['ranges']}"
        elif a.goal == "travel":
            res = chain.travel(a.to, start=a.start, walk_approach=a.walk, to_planet=a.to_planet,
                               have_ticket=a.have_ticket)
        elif a.goal == "find":
            res = chain.find(a.what, dry_run=a.dry_run)
        elif a.goal == "talk":
            res = chain.talk(a.what, a.say)
        elif a.goal == "tend":
            res = chain.step("tend", f"first aid ({a.kind}) for {a.who}", who=a.who, kind=a.kind, casts=a.casts)
        elif a.goal == "frog":
            res = chain.step("frog", "the blue frog: " + (", ".join(a.say) or "only look"), who=a.who, say=a.say)
        elif a.goal == "mission":
            res = chain.mission(dry_run=a.dry_run)
        elif a.goal == "abort":
            res = chain.step("abort_missions", "drop every mission we hold", dry_run=a.dry_run, probe=True)
        elif a.goal == "deliver":
            if a.prefer:
                settings.raw.setdefault("harness", {})["mission_prefer"] = a.prefer
            res = chain.deliver_many(a.count, max_min=a.max_min, resume=resume) if a.count > 1 and not a.dry_run \
                else chain.deliver(dry_run=a.dry_run, resume=resume)
        elif a.goal == "waypoint-monitor":
            # a bot_ waypoint where we stand (clean_waypoints removes bot_ rows next run), then the
            # check: rows showing = on; none = Options > Misc > checkbox, verified, else put back
            from jedai.harness.skills.hud_monitor import ensure_waypoint_monitor
            pos = runner.read_position()
            if pos is None:
                res = "no position read: can't set a test waypoint"
            else:
                h = settings.raw.get("harness", {})
                runner.keys.chat(h["waypoint_command"].format(x=pos[0], z=pos[1], label="bot_wpcheck"))
                time.sleep(1.5)
                res = f"waypoint monitor: {ensure_waypoint_monitor(runner, settings)}"
                chain.clean_waypoints("remove the monitor check's bot_wpcheck")   # don't leave it piling up
        elif a.goal == "goto":
            res = chain.go_to(a.x, a.z, "route_goto", stop=a.stop,
                              mount_over_m=float("inf") if a.walk else 150.0)
        elif a.goal == "badge":
            res = chain.badge(a.key, planet=a.planet, walk=a.walk, wild=a.wild)
        else:
            res = chain.recover_if_dead() or "not dead: nothing to do"
        print(f"\n[go] {res}")
        for i, (skill, r) in enumerate(chain.steps, 1):
            print(f"   {i}. {skill}: {r.status} {r.reason}")
        fallbacks = cpu_fallbacks()
        if fallbacks:
            print(f"   ! hud_cpu_fallback: {len(fallbacks)} YOLO model(s) dropped to CPU this run: "
                  + "; ".join(f"{f['model']} ({f['error']})" for f in fallbacks))
    finally:
        runner.shutdown()
        log.close()
        if controller is not None:
            controller.terminate()


if __name__ == "__main__":
    main()
