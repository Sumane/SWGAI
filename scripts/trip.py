"""
Several flights in a row, one command, and it can pick up where it stopped.

    python scripts/trip.py --name big_trip "Keren Starport@naboo" "Narmle Starport@rori" \\
        "Keren Starport@naboo" "Coronet Starport@corellia" "Yavin IV Mining Outpost@yavin4"
    python scripts/trip.py --name big_trip                  # carry on with the legs not done yet
    python scripts/trip.py --name big_trip --status         # just show where it is

A leg can also be a badge inside a city, near the port he has just landed at: badge_bela_vistal_fountain@corellia.

Or a walk inside the city he is in: "walk:Theed Shuttle C@naboo" (to that port's ticket terminal, or its door) and
"find:bank@naboo" (the closest one). With --go-on a walk that fails doesn't end the trip: that is the benchmark
(CAPABILITIES P4: 20 legs in Theed, 18 arrive, median 2 stops or fewer); tools/legs.py says how it went.

Each leg is one `go.py travel <port> --to-planet <planet> --walk` in its own process (a crash in one
doesn't take the rest down), up to --tries times. If a try bought the ticket and then failed, the next
one uses it instead of buying another. Progress is saved after every try in data/live/trips/<name>.json,
every try's full output next to it. Stops at once when there's no money, he's dead, or F8 was pressed.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STOP = ("not enough money", "short_funds", "unknown_destination", "port_not_interplanetary", "'dead'", "kill key",
        "stopped_by_user", "turn_keys_dead", "badge_outside_city", "badge_too_far", "unknown_badge", "wrong_planet", "stopped_by_file")


def parse_leg(text: str) -> dict:
    to, sep, planet = text.partition("@")
    if not sep or not to.strip() or not planet.strip():
        raise SystemExit(f"a leg is <port>@<planet>, not {text!r}")
    return {"to": to.strip(), "planet": planet.strip().lower(), "done": False, "ticket": False, "tries": []}


def spot_of(port: str, planet: str) -> tuple[float, float]:
    """Where to walk for a port: its door if it's a building, else its ticket terminal (travel_ports.json)."""
    ports = json.loads((ROOT / "jedai" / "data" / "travel_ports.json").read_text()).get(planet, {})
    p = ports.get(port) or {}
    at = (p.get("entrance") if p.get("indoor") else None) or p.get("terminal")
    if not at:
        raise SystemExit(f"no recorded spot for {port!r} on {planet}: {sorted(n for n, q in ports.items() if q.get('terminal'))}")
    return float(at[0]), float(at[1])


def is_walk(leg: dict) -> bool:
    return leg["to"].startswith(("walk:", "find:"))


def read_result(out: str) -> dict:
    """What go.py said: {"ok", "line", "ticket"}. The last '[go] Result(...)' line counts."""
    lines = re.findall(r"^\[go\] (Result\(.*)$", out, re.M)
    line = lines[-1] if lines else ""
    ok = line.startswith("Result(status='ok'")
    # A run that was killed or crashed has no result line. It only sets off for the pad once the ticket
    # is bought (24 Dec 16:54: a killed try had bought one, and the next bought another).
    ticket = bool(re.search(r"'ticket_bought': True", line)
                  or re.search(r"^\[travel\] (ticket bought|(pad|board): aiming|drive \d+ to the (pad|board))", out, re.M))
    return {"ok": ok, "line": line[:600], "ticket": ticket and not ok}


def go_command(leg: dict) -> list[str]:
    go = [sys.executable, str(ROOT / "scripts" / "go.py")]
    if leg["to"].startswith("badge_"):
        return [*go, "badge", leg["to"], "--planet", leg["planet"], "--walk"]
    if leg["to"].startswith("walk:"):
        x, z = spot_of(leg["to"][5:].strip(), leg["planet"])
        return [*go, "goto", f"{x:g}", f"{z:g}", "--walk"]
    if leg["to"].startswith("find:"):
        return [*go, "find", leg["to"][5:].strip()]
    return [*go, "travel", leg["to"], "--to-planet", leg["planet"], "--walk"] + (["--have-ticket"] if leg["ticket"] else [])


def run_go(leg: dict, log: Path, timeout_s: float, quiet_s: float = 540.0, cmd=None, every_s: float = 5.0) -> str:
    """One try. Stopped after timeout_s, or when it hasn't printed a word for quiet_s (24 Dec 22:10, Keren: it
    hung before the first step, and only a 25 min limit was watching). He waits 7 min for a shuttle at most."""
    cmd = cmd or go_command(leg)
    with open(log, "w") as f:
        f.write("$ " + " ".join(cmd) + "\n")
        f.flush()
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUNBUFFERED": "1"},
                             # started from a background shell SIGINT is ignored, and so it was by the try
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        t0 = last = time.monotonic()
        size, why = -1, None
        while why is None:
            try:
                p.wait(timeout=every_s)
                break
            except subprocess.TimeoutExpired:
                now, n = time.monotonic(), log.stat().st_size
                if n != size:
                    size, last = n, now
                if now - t0 >= timeout_s:
                    why = f"stopped after {timeout_s:.0f} s"
                elif now - last >= quiet_s:
                    why = f"stopped: silent for {quiet_s:.0f} s"
        if why:
            # SIGINT first: Python then says where it was hanging, and go.py lets go of the keys on its way out
            for sig, wait in ((signal.SIGINT, 15), (signal.SIGTERM, 15), (signal.SIGKILL, 10)):
                p.send_signal(sig)
                try:
                    p.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
            f.write(f"\n[trip] {why}\n")
    return log.read_text(errors="replace")


def show(trip: dict):
    for i, leg in enumerate(trip["legs"], 1):
        secs = sum(t["secs"] for t in leg["tries"])
        mark = "done" if leg["done"] else "skipped" if leg.get("skipped") else "ticket held" if leg["ticket"] else "to do"
        print(f"  {i}. {leg['to']} ({leg['planet']}): {mark}, {len(leg['tries'])} tries, {secs / 60:.1f} min")


def main(argv=None, go=run_go) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("legs", nargs="*")
    ap.add_argument("--name", required=True)
    ap.add_argument("--tries", type=int, default=3)
    ap.add_argument("--max-min", type=float, default=25.0, help="longest one try may take")
    ap.add_argument("--quiet-min", type=float, default=9.0, help="a try that prints nothing for this long is hanging")
    ap.add_argument("--go-on", action="store_true", help="a walk that fails is written down and the next leg starts from there")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dir", default=str(ROOT / "data" / "live" / "trips"))
    a = ap.parse_args(argv)
    folder = Path(a.dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{re.sub(r'[^A-Za-z0-9_-]', '_', a.name)}.json"
    trip = json.loads(path.read_text()) if path.exists() else None
    if trip is None:
        if not a.legs:
            raise SystemExit(f"no trip called {a.name} yet: give its legs")
        trip = {"name": a.name, "started": time.time(), "legs": [parse_leg(x) for x in a.legs]}
        for leg in trip["legs"]:
            go_command(leg)                             # (a port nobody knows is said now, not after nine legs)
    elif a.legs and [(x["to"], x["planet"]) for x in map(parse_leg, a.legs)] != \
            [(x["to"], x["planet"]) for x in trip["legs"]]:
        raise SystemExit(f"{a.name} exists with other legs: use another --name")

    def save():
        path.write_text(json.dumps(trip, indent=1))
    save()
    if a.status:
        show(trip)
        return 0
    for i, leg in enumerate(trip["legs"], 1):
        tries = 0
        while not leg["done"] and not leg.get("skipped"):
            if tries >= a.tries and (leg["to"].startswith("badge_") or (a.go_on and is_walk(leg))):
                # one badge that won't come isn't worth the rest of the trip: the next leg starts from here
                print(f"[trip] leg {i}: no {leg['to']} after {tries} tries, on to the next")
                leg["skipped"] = True
                save()
                break
            if tries >= a.tries:
                print(f"[trip] leg {i} failed {tries} times: stopping. Run the same command to try again.")
                show(trip)
                return 1
            tries += 1
            print(f"[trip] leg {i}/{len(trip['legs'])}: {leg['to']} ({leg['planet']}), try {tries}"
                  f"{', ticket held' if leg['ticket'] else ''}", flush=True)
            t0 = time.time()
            log = folder / f"{path.stem}_leg{i}_{time.strftime('%H%M%S')}.log"
            out = go(leg, log, a.max_min * 60.0, a.quiet_min * 60.0)
            r = read_result(out)
            leg["done"] = r["ok"]
            leg["ticket"] = False if r["ok"] else (leg["ticket"] or r["ticket"])
            leg["tries"].append({"at": t0, "secs": round(time.time() - t0, 1), "result": r["line"], "log": log.name})
            save()
            print(f"[trip]   {'arrived' if r['ok'] else 'failed'} after {time.time() - t0:.0f} s: {r['line'][:200]}",
                  flush=True)
            if not r["ok"] and any(s in r["line"] for s in STOP):
                print("[trip] trying again won't help with that: stopping")
                show(trip)
                return 2
    trip["finished"] = time.time()
    save()
    print(f"[trip] {a.name} finished: {len(trip['legs'])} legs in "
          f"{(trip['finished'] - trip['started']) / 60:.0f} min")
    show(trip)
    return 0


if __name__ == "__main__":
    sys.exit(main())
