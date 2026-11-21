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


def load_clone_routes() -> dict:
    """{planet: {city: {"spawn": [x, z], "waypoints": [[x, z], ...]}}} from clone_routes.json."""
    d = json.loads(Path(__file__).with_name("clone_routes.json").read_text())
    return {k: v for k, v in d.items() if not k.startswith("_")}


def load_travel_ports() -> dict:
    """{planet: {point name: {"terminal": [x, z], "board": [x, z], ...}}} from travel_ports.json."""
    d = json.loads(Path(__file__).with_name("travel_ports.json").read_text())
    return {k: v for k, v in d.items() if not k.startswith("_")}


def load_terminals() -> dict:
    """{planet: {kind: [{"city": .., "stand": [x, z]}, ...]}} from terminals.json."""
    d = json.loads(Path(__file__).with_name("terminals.json").read_text())
    return {k: v for k, v in d.items() if not k.startswith("_")}
