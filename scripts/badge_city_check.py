"""
Cross-reference the exploration-badge coordinates in jedai/data/world_points.json
against the Core3 navmesh dumps (paths.navmesh_dir).

A badge that sits inside a `*_city_*` navmesh is reachable without leaving city
limits (hard rule: stay in cities). Inside a `*_region_*` navmesh is a small
POI pocket (usually shuttle-adjacent, but technically outside a city). On open
terrain it is wilderness.

Usage:  python scripts/badge_city_check.py [--navmesh-dir DIR]

Prints one line per badge: planet, key, badge_id, coords, where it sits
(city/region name or "wilderness (NN m from <nearest mesh>)"), and the distance
to the nearest navmesh vertex.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jedai.navigation import navmesh  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--navmesh-dir", default=None, help="override paths.navmesh_dir")
    args = ap.parse_args()

    folder = Path(args.navmesh_dir) if args.navmesh_dir else None
    if folder is None:
        from jedai.config import settings
        folder = settings.path("navmesh_dir")

    wp = json.loads((ROOT / "jedai" / "data" / "world_points.json").read_text())

    files: dict[str, list[Path]] = {}
    for p in sorted(folder.iterdir()):
        if p.is_file() and not p.name.startswith("."):
            files.setdefault(p.name.split("_", 1)[0], []).append(p)

    # per planet: list of (name, kind, (stacked xz points))
    meshes: dict[str, list[tuple[str, str, np.ndarray]]] = {}
    for planet, plist in files.items():
        acc = []
        for p in plist:
            nm = navmesh.load(str(p))
            pts = np.vstack([poly[:, :2] for poly in nm.polys])
            kind = "city" if "_city_" in p.name else "region"
            acc.append((p.name, kind, pts))
        meshes[planet] = acc

    for planet, data in wp.items():
        for b in data.get("badges", []):
            bx, bz = float(b["x"]), float(b["z"])
            radius = float(b.get("radius", 30.0))
            inside: list[str] = []
            best = None  # (dist, name, kind)
            for name, kind, pts in meshes.get(planet, []):
                if (pts[:, 0].min() - radius <= bx <= pts[:, 0].max() + radius
                        and pts[:, 1].min() - radius <= bz <= pts[:, 1].max() + radius):
                    # exact test via the per-poly containment (reload for the point test)
                    nm = navmesh.load(str(folder / name))
                    if navmesh.polys_at(nm, bx, bz, near_m=0.0):
                        inside.append(f"{kind}:{name}")
                d = float(np.min(np.hypot(pts[:, 0] - bx, pts[:, 1] - bz)))
                if best is None or d < best[0]:
                    best = (d, name, kind)
            if inside:
                where = "IN " + " + ".join(inside)
            else:
                d, name, kind = best
                where = f"wilderness ({d:.0f} m from {kind} {name})"
            print(f"{planet:10s} {b['key']:32s} id={b['badge_id']:3d} "
                  f"({bx:8.1f},{bz:8.1f}) r{radius:3.0f}  {where}")


if __name__ == "__main__":
    main()
