#!/usr/bin/env python3
"""
Replay a capture through the LIVE vision path (VisionMapper, exactly what runner.py calls), with
different HUD masks, and count how much of the wall it maps (28 Nov).

Why: the bake-off (no mask, HUD-off frames) draws the brown wall at contact, but live runs map
almost no walls. With the camera pitched 22.5 deg down, a wall 8-15 m ahead sits in the top
~20% of the frame, exactly where the live HUD mask boxes are (top-left status bar, top-centre
toolbar box made tall by a system-message line). This isolates that.

    python scripts/vision_replay.py ~/jedai-data/vision/captures/20261128_111053_bump_brown_wall

Writes <capture>/replay_<ts>/: one map per variant + replay.md (wall cells within 2 m of the
contact point, frames used/dropped). Loads the depth model once (3060, between runs only).
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import _bootstrap  # noqa: F401
import cv2
import numpy as np

from jedai.config import settings
from jedai.navigation.occupancy import OCC, render_topdown
from jedai.navigation.vision_map import VisionMapper
from jedai.perception.camera import Camera
from jedai.perception.metric_depth import MetricDepth
from vision_bakeoff import load_capture

TIGHT = [  # measured on selftest 20261127_211529/02_first_person_hud.jpg (HUD elements only)
    [0.0, 0.0, 0.25, 0.04],      # status bars, top left
    [0.40, 0.0, 0.60, 0.065],    # toolbar F1-F12, top centre (not the system-message line)
    [0.89, 0.22, 1.0, 0.31],     # waypoint panel
    [0.0, 0.37, 0.11, 0.40],     # "Business" panel
    [0.0, 0.69, 0.10, 0.88],     # empty target frame
    [0.21, 0.80, 0.74, 1.0],     # chat
    [0.0, 0.88, 0.08, 1.0],      # minimap + coords
    [0.88, 0.96, 1.0, 1.0],      # bottom-right icons
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("capture")
    ap.add_argument("--radius", type=float, default=2.0, help="wall cells counted within this of contact")
    a = ap.parse_args()
    folder = Path(a.capture).expanduser()
    recs = [r for r in load_capture(folder) if r.get("pos") and r.get("_heading")]
    if not recs:
        raise SystemExit("no posed frames with a walk heading in " + str(folder))
    contact = next((r["pos"] for r in recs if r.get("contact")), recs[-1]["pos"])
    vcfg = dict(settings.raw.get("vision", {}) or {})
    d_res = float(settings.planner.get("resolution_m", 2))
    cam = Camera.load(settings.path("data_dir") / "vision" / "camera.json")
    md = MetricDepth(vcfg.get("backend", "da2_rel_ground"), device=vcfg.get("device", "cuda"),
                     input_width=int(vcfg.get("width", 640)), settings=settings)
    md.load()
    variants = {"live_mask": vcfg.get("hud_mask_boxes") or [], "tight_mask": TIGHT, "no_mask": []}
    out = folder / f"replay_{time.strftime('%Y%m%d_%H%M%S')}"
    out.mkdir()
    xs = [r["pos"][0] for r in recs]
    zs = [r["pos"][1] for r in recs]
    box = (min(xs) - 15, min(zs) - 15, max(xs) + 15, max(zs) + 15)
    lines = [f"# Vision replay {folder.name}", "", f"contact {contact}, {len(recs)} frames", "",
             "| variant | frames | dropped | wall cells within %.0f m of contact | wall cells total |" % a.radius,
             "|---|---|---|---|---|"]
    imgs = []
    for name, boxes in variants.items():
        md._fit = None                                  # no fit carried over between variants
        vm = VisionMapper(md, cam, d_res, dict(vcfg, hud_mask_boxes=boxes))
        t = 0.0
        for r in recs:
            frame = cv2.imread(str(r["_path"]))
            t += vm.interval + 0.01
            vm.tick(frame, tuple(r["pos"]), r["_heading"], now=t)
        l, gx0, gz0 = vm.grid.window(*box)
        s = vm.grid.classify(l)
        ii, jj = np.nonzero(s == OCC)
        wx = gx0 + (ii + 0.5) * vm.grid.res
        wz = gz0 + (jj + 0.5) * vm.grid.res
        near = int(np.sum(np.hypot(wx - contact[0], wz - contact[1]) <= a.radius))
        lines.append(f"| {name} | {vm.frames} | {vm.dropped} | {near} | {len(ii)} |")
        img = render_topdown(vm.grid, *box, px_per_m=8, path=[tuple(r["pos"]) for r in recs],
                             points=[(contact[0], contact[1], "contact")])
        cv2.putText(img, name, (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)
        cv2.imwrite(str(out / f"{name}_map.png"), img)
        imgs.append(img)
    h = max(i.shape[0] for i in imgs)
    cv2.imwrite(str(out / "all_maps.png"),
                np.hstack([cv2.copyMakeBorder(i, 0, h - i.shape[0], 0, 4, cv2.BORDER_CONSTANT) for i in imgs]))
    lines += ["", "tight_mask boxes:", "", "```", json.dumps(TIGHT), "```"]
    (out / "replay.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nmaps: {out}/all_maps.png")


if __name__ == "__main__":
    main()
