#!/usr/bin/env python3
"""
Get to a goal inside a building whose door we don't know, by walking round it (Marc, 28 Nov:
"Allow the bot to use its current capabilities to find the door, I don't care if it needs to go
around the whole starport - I literally did this when I first started playing").

    python scripts/find_entrance.py -95 -4710 --stop 4            # Coronet starport terminal

What a player does, with the navigation we have:
  1. Try to walk to the goal (D*, vision map, walked-cell memory), for a short time.
  2. If it stops making progress, the goal is walled off from this side. Walk to the next point
     on a ring round the goal (a few metres outside where it hit the wall, 20-50 m), a step
     further round.
  3. From there, try the goal again. A probe that gets well inside the ring found a way in, and
     the walk carries on from there. A failed probe backs out to its ring point first. A ring
     point we can't reach is pushed further out, then skipped.
  4. All the way round without getting in: go round the other way on a wider ring, once.
Every probe and leg is a normal navigation run (own debug folder, video-able), and every bump
and walked cell goes into the nav DB, so each probe knows more of the building than the last.
F8 stops it. A summary goes to data/debug_logs/<time>_find_entrance.json.

29 Nov: --mode direct (now the default). Runs 7 and 8: the first straight probe always got
closest; the ring legs aimed at points round the goal and walked the bot away from it (run 8
leg 2: 110 m off). Direct mode just keeps driving at the goal, one long leg after another
(--direct-s without progress ends a leg; bumps carry over between legs, so each leg starts from
everything the last one hit). --mode ring is the old search.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402,F401


class GoalReached(Exception):
    pass


class _Done(Exception):
    """Direct mode finished (result already set)."""


def ring_point(goal, r, ang):
    return (goal[0] + r * math.cos(ang), goal[1] + r * math.sin(ang))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("x", type=float)
    ap.add_argument("z", type=float)
    ap.add_argument("--stop", type=float, default=4.0, help="arrival distance at the goal")
    ap.add_argument("--probe-s", type=float, default=45.0, help="give up a probe after this long without getting closer")
    ap.add_argument("--leg-s", type=float, default=60.0, help="same, for a walk to a ring point")
    ap.add_argument("--step-deg", type=float, default=35.0, help="how far round the ring each step goes")
    ap.add_argument("--max-min", type=float, default=25.0, help="give up after this many minutes")
    ap.add_argument("--mode", choices=("direct", "ring"), default="direct",
                    help="direct: keep driving at the goal (default); ring: the 28 Nov ring search")
    ap.add_argument("--direct-s", type=float, default=300.0,
                    help="direct mode: end a leg after this long without getting closer")
    ap.add_argument("--max-legs", type=int, default=30, help="direct mode: give up after this many legs")
    ap.add_argument("--dir", type=int, default=0, choices=(-1, 0, 1),
                    help="+1 anticlockwise, -1 clockwise (seen from above, north up); 0 = pick")
    a = ap.parse_args()

    from jedai.config import settings
    from jedai.navigation.runner import NavigationRunner

    root = Path(__file__).resolve().parents[1]
    controller = None
    if subprocess.run(["pgrep", "-f", "run_controller.py"], capture_output=True).returncode != 0:
        print("[entrance] starting the key controller")
        controller = subprocess.Popen([sys.executable, str(root / "scripts" / "run_controller.py")],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
    runner = NavigationRunner(settings)
    runner.apply_vehicle(settings.nav.get("foot_vehicle", "running"))
    goal = (a.x, a.z)
    runner.also_arrive = (goal, a.stop)  # any leg that passes within --stop of the goal ends there
    runner.waypoint_xz = goal          # the compass checks this and each leg's target against the
                                       # distance the HUD row shows, and uses whichever matches
    t_end = time.time() + 60 * a.max_min
    log = []
    out = settings.path("debug_dir") / f"{time.strftime('%Y-%m-%d_%H%M%S')}_find_entrance.json"
    base_np = (runner.cfg.get("no_progress_s"), runner.cfg.get("no_progress_m"))

    wp = {"waypoint_row_seen": None, "waypoint_monitor": None}

    def save(result):
        out.write_text(json.dumps({"goal": goal, "result": result, **wp, "legs": log}, indent=1))

    def drive(target, stop, limit_s, kind, **info):
        runner.cfg["no_progress_s"], runner.cfg["no_progress_m"] = limit_s, 3.0
        t0 = time.time()
        res = runner.navigate("route_goto", target_xz=(round(target[0], 1), round(target[1], 1)), stop_dist=stop)
        pos = runner.read_position()
        d = math.hypot(goal[0] - pos[0], goal[1] - pos[1]) if pos else None
        rec = dict(kind=kind, target=[round(target[0], 1), round(target[1], 1)], result=res,
                   secs=round(time.time() - t0), pos=list(pos) if pos else None,
                   goal_dist=round(d, 1) if d is not None else None,
                   run=str(getattr(runner.rec, "dir", "")), **info)
        reached = res == "arrived_goal" or (d is not None and d <= a.stop + 0.5)
        if reached and kind != "probe":
            rec["note"] = "reached the goal during this leg"
        log.append(rec)
        save("running")
        if reached:
            raise GoalReached()                             # ends the search wherever it is
        print(f"\n[entrance] {kind} -> {rec['target']}: {res} in {rec['secs']} s, "
              f"{rec['goal_dist']} m from the goal")
        return res, pos, d

    def stopped(res):
        return res in ("stopped", "turn_keys_dead", "controller_dead") or runner.should_stop() or time.time() > t_end

    print("Switch to the game: starting in 5 s")
    time.sleep(5)
    result = "gave up"
    cmd = (settings.raw.get("harness", {}) or {}).get("waypoint_command")
    # 2 Dec (Marc): runs were piling up route_goto waypoints. Like every go.py run, start clean:
    # delete the bot's own waypoints (bot_/route_/badge_ prefixes only; Marc's are left alone)
    # before setting this run's.
    try:
        from jedai.harness.skills.datapad import CleanWaypoints
        cw = CleanWaypoints(runner, settings).run(None)
        wp["cleaned"] = {"status": cw.status, "reason": cw.reason,
                         "deleted": (cw.data or {}).get("deleted")}
        print(f"[entrance] clean_waypoints: {cw.status} {cw.reason} {(cw.data or {}).get('deleted', '')}")
    except Exception as e:  # noqa: BLE001
        print(f"[entrance] clean_waypoints failed: {e}")
    if cmd:
        # a waypoint on the goal, so the scans' arrow compass has a row it can trust (17:31 run:
        # 24 of 31 scans had no compass: the only route_goto row was a stale one elsewhere)
        # 2 Dec: after a login the on-screen waypoint monitor was off and nothing noticed.
        # Check the row shows; resend once; still nothing: switch the monitor on (Options > Misc).
        try:
            from jedai.harness.skills.hud_monitor import ensure_waypoint_monitor, wait_rows
            line = cmd.format(x=int(round(goal[0])), z=int(round(goal[1])), label="route_goto")
            runner.keys.chat(line)
            seen = bool(wait_rows(runner, time.sleep, 4.0))
            if not seen:
                print("[entrance] no waypoint row on the monitor: sending /waypoint again")
                runner.keys.chat(line)
                seen = bool(wait_rows(runner, time.sleep, 4.0))
            if not seen:
                fix = ensure_waypoint_monitor(runner, settings, check_first=False)
                wp["waypoint_monitor"] = fix
                seen = bool(fix.get("ok"))
                print(f"[entrance] waypoint monitor: {fix}")
            wp["waypoint_row_seen"] = seen
        except Exception as e:  # noqa: BLE001
            print(f"[entrance] couldn't set or check the goal waypoint: {e}")
    try:
        if a.mode == "direct":
            for leg in range(a.max_legs):
                res, pos, d = drive(goal, a.stop, a.direct_s, "probe", leg=leg)
                if res == "arrived":
                    result = "arrived"
                    break
                if stopped(res):
                    result = "stopped (F8 or time limit)"
                    break
            raise _Done()
        res, pos, d = drive(goal, a.stop, a.probe_s, "probe")
        best = d if d is not None else 1e9
        if res == "arrived":
            result = "arrived"
        sign0 = a.dir or 1
        for rnd in range(2):
            if result == "arrived" or stopped(res) or pos is None:
                break
            # the ring runs a few metres outside where the probe hit the wall (a corner of a square
            # building sits 1.4x further out than its walls: the +10 m retry covers that)
            r = min(50.0, max(20.0, best + (8.0 if rnd == 0 else 16.0)))
            ang = math.atan2(pos[1] - goal[1], pos[0] - goal[0])
            sign = sign0 if rnd == 0 else -sign0                    # second round: the other way
            print(f"\n[entrance] round {rnd + 1}: ring {r:.0f} m round the goal, "
                  f"{'anticlockwise' if sign > 0 else 'clockwise'}, from {math.degrees(ang):.0f} deg")
            walked = 0.0
            here = None                                             # the ring point we probed from
            while walked < 2 * math.pi - 1e-6 and not stopped(res):
                back = math.hypot(here[0] - pos[0], here[1] - pos[1]) if (here and pos) else 0.0
                if 6.0 < back <= 20.0:
                    # (28 Nov run: backing out 30-40 m to a stale ring point cost 60-140 s a time)
                    # the probe left us against the wall: back out the way we came first (that
                    # line is known open), like a player stepping back to look along the wall
                    res, pos, d = drive(here, 4.0, a.leg_s, "back")
                    if stopped(res):
                        break
                ang += sign * math.radians(a.step_deg)
                walked += math.radians(a.step_deg)
                reached = False
                for rr in (r, r + 10.0):                            # a ring point inside something: further out
                    p = ring_point(goal, rr, ang)
                    res, pos, d = drive(p, 4.0, a.leg_s, "ring", ring_m=round(rr), ring_deg=round(math.degrees(ang)))
                    if stopped(res):
                        break
                    if res == "arrived" or (pos and math.hypot(p[0] - pos[0], p[1] - pos[1]) < 8.0):
                        reached = True
                        break
                if stopped(res):
                    break
                if d is not None and d < best - 5.0 and pos is not None:
                    # the leg itself got further in than any probe (28 Nov: a back leg passed
                    # 5.7 m from the goal): try the goal from right here
                    best = d
                    res, pos, d = drive(goal, a.stop, a.probe_s * 2, "probe_on")
                    if res == "arrived":
                        result = "arrived"
                        break
                    if stopped(res):
                        break
                if d is not None and d < best:
                    best = d
                if not reached:
                    continue                                        # skip it; back out to `here` next
                here = pos
                res, pos, d = drive(goal, a.stop, a.probe_s, "probe", ring_deg=round(math.degrees(ang)))
                if res == "arrived":
                    result = "arrived"
                    break
                if d is not None and d < best - 5.0:
                    # got further in than ever: keep at it from here (it found the way in, or a
                    # nearer wall to go round) - a tighter ring from where it is now
                    best = d
                    r = min(50.0, max(12.0, d + 6.0))
                    ang = math.atan2(pos[1] - goal[1], pos[0] - goal[0])
                    print(f"\n[entrance] closer than ever ({d:.0f} m): ring now {r:.0f} m, from here")
                    res2, pos2, d2 = drive(goal, a.stop, a.probe_s * 2, "probe_on")
                    res, pos, d = res2, pos2 or pos, d2 if d2 is not None else d
                    if res == "arrived":
                        result = "arrived"
                        break
            if result == "arrived":
                break
        if stopped(res) and result != "arrived":
            result = "stopped (F8 or time limit)"
    except GoalReached:
        result = "arrived"
    except _Done:
        pass
    finally:
        runner.cfg["no_progress_s"], runner.cfg["no_progress_m"] = base_np
        save(result)
        print(f"\n[entrance] {result}: {len(log)} legs, summary {out}")
        runner.shutdown()
        if controller is not None:
            controller.terminate()


if __name__ == "__main__":
    main()
