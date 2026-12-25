"""Static game knowledge shipped with the bot (wiki-level: travel points, badge areas)."""

from __future__ import annotations

import json
import math
from pathlib import Path


def resolve_planet(pos, assumed: str, world_points: dict) -> str | None:
    """Which planet the character actually stands on, checked against the known travel points.
    21 Nov: the character was moved to Corellia by hand and settings still said naboo - the
    chain then resolved the nearest NABOO travel point (7.7 km away) and drove there, and the
    navmesh prior was a planet off. Coordinates overlap between planets, so the only signal
    is: a travel point within 500 m on another planet while every point on the assumed planet
    is more than 1.5 km away -> we are there."""
    if pos is None:
        return None
    d_assumed = min((math.hypot(p["x"] - pos[0], p["z"] - pos[1])
                     for p in world_points.get(assumed, {}).get("travel", [])),
                    default=float("inf"))
    if d_assumed <= 1500.0:
        return None
    best_pl, best_d = None, float("inf")
    for pl, w in world_points.items():
        if pl == assumed:
            continue
        for p in w.get("travel", []):
            d = math.hypot(p["x"] - pos[0], p["z"] - pos[1])
            if d < best_d:
                best_pl, best_d = pl, d
    return best_pl if best_d <= 500.0 else None


def load_world_points() -> dict:
    """{planet: {"travel": [...], "badges": [...]}} from world_points.json (x east, z north)."""
    return json.loads(Path(__file__).with_name("world_points.json").read_text())


def nearest_known_point(pos, world_points: dict) -> float:
    """Distance to the closest known travel point on ANY planet (inf if pos is None or the
    point list is empty). 22 Nov: 'no known point within 1.5 km' is what makes a position
    reading inconclusive about the planet - the only case where another signal (the chat's
    'You have entered <city>' line) may decide."""
    if pos is None:
        return float("inf")
    return min((math.hypot(p["x"] - pos[0], p["z"] - pos[1])
                for w in world_points.values() for p in w.get("travel", [])),
               default=float("inf"))


def planet_for_city(city: str, world_points: dict) -> str | None:
    """Which planet the given city is on, matched against the known travel point names
    ('Coronet' -> 'Coronet Starport' -> corellia; 'Bela Vistal' -> 'Bela Vistal Shuttleport
    A'). 22 Nov: after a crash mid-flight the saved planet is stale, and the login chat
    re-sends 'You have entered <city>' - the city name is the ground truth of where we woke
    up. Unknown or ambiguous city: None (never guess a planet)."""
    c = " ".join((city or "").lower().split()).strip(" .,;")
    if not c:
        return None
    hits = set()
    for pl, w in world_points.items():
        for p in w.get("travel", []):
            if c in p["name"].lower():
                hits.add(pl)
    return hits.pop() if len(hits) == 1 else None


def load_clone_routes() -> dict:
    """{planet: {city: {"spawn": [x, z], "waypoints": [[x, z], ...]}}} from clone_routes.json."""
    d = json.loads(Path(__file__).with_name("clone_routes.json").read_text())
    return {k: v for k, v in d.items() if not k.startswith("_")}


def load_travel_ports() -> dict:
    """{planet: {point name: {"terminal": [x, z], "board": [x, z], ...}}} from travel_ports.json."""
    d = json.loads(Path(__file__).with_name("travel_ports.json").read_text())
    return _borrow_walks({k: v for k, v in d.items() if not k.startswith("_")})


def _borrow_walks(ports: dict) -> dict:
    """
    All starports but one are the same building, turned (navigation/twins.py). Where nobody has recorded the way in, take it
    from one where somebody has: Keren's doorway, hall and the walk to the shuttle, laid over this one. 25 Dec, deliver_26:
    Kaadara, the ticket terminal behind the wall, 13 minutes round the building; he had stood in the doorway and turned in
    2 m too early. The fit: his terminal and Keren's 3 m apart, the shuttles 4 m. Only ports without a walk of their own.
    """
    import math
    from ..navigation.twins import turn_between
    full = [(n, e) for ps in ports.values() for n, e in ps.items()
            if e.get("to_entrance") and e.get("entrance") and "capture" in str(e.get("recorded", "")) and e.get("transport")]
    for ps in ports.values():
        for name, e in list(ps.items()):
            if any(e.get(k) for k in ("entrance", "to_entrance", "to_terminal", "to_board")) or len(e.get("terminals") or ()) < 2:
                continue
            for src, w in full:
                turn = turn_between(w, e)
                if turn is None:
                    continue
                c, s_, (ax, az), (bx, bz) = math.cos(turn), math.sin(turn), w["transport"][:2], e["transport"][:2]

                def over(q, c=c, s_=s_, ax=ax, az=az, bx=bx, bz=bz):
                    return [round(bx + c * (q[0] - ax) - s_ * (q[1] - az)), round(bz + s_ * (q[0] - ax) + c * (q[1] - az))]
                ps[name] = {**e, "indoor": True, "entrance": over(w["entrance"]), "walks_from": src,
                            **{k: [over(q) for q in w[k]] for k in ("to_entrance", "to_terminal", "to_board") if w.get(k)},
                            "recorded": f"{e.get('recorded', '')} | walks laid over from {src} ({w['recorded']})"}
                break
    return ports


def load_terminals() -> dict:
    """{planet: {kind: [{"city": .., "stand": [x, z]}, ...]}} from terminals.json."""
    d = json.loads(Path(__file__).with_name("terminals.json").read_text())
    return {k: v for k, v in d.items() if not k.startswith("_")}
