#!/usr/bin/env python3
"""
Replay saved scans (scan_NN_frames/ from save_scan_frames) through the vision map offline, to tune
scan votes and alignment without the game (29 Nov). Needs the depth model (GPU), like a real run.

    python tools/replay_scans.py data/debug_logs/2026-11-29_113536_route_goto
    python tools/replay_scans.py <run> [<run> ...] --out replay.png --max-deg 12 --max-shift 1.5

Builds the map twice from the same frames: alignment off and alignment on (with the settings'
votes block, overridden by the flags). Writes the two maps side by side and prints, for each:
wall cells, strong walls (3+ scans agree) and, with alignment, the rotation/shift chosen per scan.
More strong walls and fewer weak ones = scans agreeing = less smear.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import _bootstrap  # noqa: E402,F401


def scans_in(run: Path):
    for d in sorted(run.glob("scan_*_frames")):
        meta = json.loads((d / "scan.json").read_text())
        yield d, meta


def build(settings, runs, align_cfg, d_res):
    import cv2

    from jedai.navigation.vision_map import VisionMapper
    vm = VisionMapper.from_settings(settings, d_res)
    vm.preload()
    vm.align.update(align_cfg)
    poses, aligns = [], []
    for run in runs:
        for d, meta in scans_in(run):
            pos = tuple(meta["pos"])
            vm.begin_scan()
            for f in meta["frames"]:
                img = cv2.imread(str(d / f["file"]))
                h = f["heading"]
                h = tuple(h) if isinstance(h, list) else h
                vm._t = -1e9
                vm.tick(img, pos, h)
            vm.end_scan(pos)
            poses.append(pos)
            aligns.append((d.name, vm.last_align))
    return vm, poses, aligns


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", default="replay_scans.png")
    ap.add_argument("--max-deg", type=float)
    ap.add_argument("--max-shift", type=float)
    ap.add_argument("--min-gain", type=float)
    a = ap.parse_args()

    import cv2
    import numpy as np

    from jedai.config import settings
    from jedai.navigation.occupancy import render_topdown

    runs = [Path(r) for r in a.runs]
    if not any(True for r in runs for _ in scans_in(r)):
        print("no scan_NN_frames/ folders in those runs (save_scan_frames was off?)")
        return 1
    v = dict((settings.raw.get("vision", {}) or {}).get("votes", {}) or {})
    if not v.get("enabled"):
        print("vision.votes.enabled is false in settings: replay compares voted maps, turn it on")
        return 1
    d_res = float(settings.raw.get("planner", {}).get("resolution_m", 2.0))
    on = {"enabled": True}
    for k, val in (("max_deg", a.max_deg), ("max_shift_m", a.max_shift), ("min_gain", a.min_gain)):
        if val is not None:
            on[k] = val
    imgs = []
    for name, cfg in (("align OFF", {"enabled": False}), ("align ON", on)):
        vm, poses, aligns = build(settings, runs, cfg, d_res)
        xs, zs = [p[0] for p in poses], [p[1] for p in poses]
        m = vm.radius + 5
        x0, x1, z0, z1 = min(xs) - m, max(xs) + m, min(zs) - m, max(zs) + m
        W = vm.grid.window(x0, z0, x1, z1)[0]
        walls, strong = int((W > 0.9).sum()), int((W > 2.4).sum())
        print(f"{name}: {len(poses)} scans, wall cells {walls}, strong (3+ scans) {strong}, "
              f"strong share {strong / max(walls, 1):.2f}")
        if cfg.get("enabled"):
            used = [x for _, x in aligns if x and x.get("used")]
            print(f"  aligned {len(used)} of {len(aligns)} scans")
            for n, x in aligns:
                print(f"   {n}: {x}")
        img = render_topdown(vm.grid, x0, z0, x1, z1, path=poses)
        cv2.putText(img, f"{name}: walls {walls} strong {strong}", (8, 24), cv2.FONT_HERSHEY_SIMPLEX,
                    0.7, (0, 200, 255), 2)
        imgs.append(img)
    h = max(i.shape[0] for i in imgs)
    imgs = [cv2.copyMakeBorder(i, 0, h - i.shape[0], 0, 10, cv2.BORDER_CONSTANT, value=(255, 255, 255)) for i in imgs]
    cv2.imwrite(a.out, np.hstack(imgs))
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
