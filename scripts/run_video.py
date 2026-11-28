#!/usr/bin/env python3
"""
Turn a run's debug folder into a video Marc can scrub through (28 Nov).

    python scripts/run_video.py data/debug_logs/2026-11-28_085313_route_goto
    -> <folder>/run.mp4

Each saved screenshot becomes a frame (held for its real gap, capped), with:
  - top bar: run time, position, state, distance, what happened since the last frame
  - right panel: top-down map of the run so far (track, stuck points,
    blocked / suspect marks, the target), north up, 1 px = 0.25 m by default.
Only reads the folder (shots/, ticks.jsonl, events.jsonl); needs OpenCV only.
"""
import argparse
import json
import math
import os
import re
import sys

import cv2
import numpy as np

W, H, PANEL = 1280, 720, 420


def load_jsonl(path):
    out = []
    if os.path.exists(path):
        for line in open(path):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def describe(e):
    k = e.get("kind")
    if k == "stuck":
        return f"STUCK at {tuple(e.get('pos') or ())}"
    if k == "blocked":
        return f"blocked {tuple(round(v) for v in e['cell'])}"
    if k == "suspect":
        return f"suspect {tuple(round(v) for v in e['cell'])}"
    if k == "unstick":
        return f"unstick {e.get('side')} {e.get('angle')}deg (x{e.get('times_here')})"
    if k == "pivot":
        return f"pivot {e.get('side')} {e.get('angle')}deg"
    if k == "vision_map":
        return f"vision {e.get('frames')} fr, {e.get('dropped')} drop, {e.get('cells')} cells"
    if k in ("dist_repaired", "dist_rejected", "coord_rejected"):
        return None
    return k


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out", default=None)
    ap.add_argument("--fps", type=float, default=8.0)
    ap.add_argument("--speed", type=float, default=4.0, help="playback speed vs real time")
    ap.add_argument("--max-hold", type=float, default=1.0, help="longest one shot is held (s of video)")
    ap.add_argument("--m-per-px", type=float, default=0.25)
    a = ap.parse_args()

    shots_dir = os.path.join(a.folder, "shots")
    shots = sorted(f for f in os.listdir(shots_dir) if f.endswith(".jpg"))
    if not shots:
        sys.exit("no shots in " + shots_dir)
    ticks = load_jsonl(os.path.join(a.folder, "ticks.jsonl"))
    events = load_jsonl(os.path.join(a.folder, "events.jsonl"))
    start = next((e for e in events if e.get("kind") == "start"), {})
    goal = next((t.get("goal") for t in ticks if t.get("goal")), None)

    def shot_t(name):
        m = re.match(r"\d+_(\d+(?:\.\d+)?)s_", name)
        return float(m.group(1)) if m else 0.0

    track = [(t["t"], t["pos"]) for t in ticks if t.get("pos")]
    pts = [p for _, p in track] + ([goal] if goal else [])
    cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2
    cz = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2
    span = max(max(p[0] for p in pts) - min(p[0] for p in pts),
               max(p[1] for p in pts) - min(p[1] for p in pts), 20) + 20
    mpp = max(a.m_per_px, span / (PANEL - 20))

    def to_px(x, z):
        # north up: +z is drawn upwards (flip if your planet's north is -z)
        return (int(PANEL / 2 + (x - cx) / mpp), int(H / 2 - (z - cz) / mpp))

    out = a.out or os.path.join(a.folder, "run.mp4")
    vw = cv2.VideoWriter(out, cv2.VideoWriter_fourcc(*"mp4v"), a.fps, (W + PANEL, H))
    log, ei, ti = [], 0, 0
    for i, name in enumerate(shots):
        t = shot_t(name)
        nxt = shot_t(shots[i + 1]) if i + 1 < len(shots) else t + 1.0
        while ei < len(events) and events[ei].get("t", 0) <= t:
            d = describe(events[ei])
            if d:
                log.append(f"{events[ei]['t']:6.1f}s {d}")
            ei += 1
        while ti + 1 < len(ticks) and ticks[ti + 1].get("t", 0) <= t:
            ti += 1
        tk = ticks[ti] if ticks else {}

        img = cv2.imread(os.path.join(shots_dir, name))
        img = cv2.resize(img, (W, H)) if img is not None else np.zeros((H, W, 3), np.uint8)
        cv2.rectangle(img, (0, 0), (W, 28), (0, 0, 0), -1)
        label = name.split("s_", 1)[-1][:-4]
        cv2.putText(img, f"{t:6.1f}s  {label}  pos={tk.get('pos')}  {tk.get('state')}  dist={tk.get('dist')}"
                    f"  spd={tk.get('speed')}  by={tk.get('steer_by')}",
                    (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)

        pan = np.full((H, PANEL, 3), 24, np.uint8)
        for e in events:
            if e.get("t", 0) > t:
                break
            if e.get("kind") in ("blocked", "suspect"):
                col = (0, 0, 230) if e["kind"] == "blocked" else (0, 160, 255)
                p = to_px(*e["cell"])
                cv2.rectangle(pan, (p[0] - 3, p[1] - 3), (p[0] + 3, p[1] + 3), col, -1)
        seen = [p for tt, p in track if tt <= t]
        for p0, p1 in zip(seen, seen[1:]):
            cv2.line(pan, to_px(*p0), to_px(*p1), (200, 200, 200), 1, cv2.LINE_AA)
        for e in events:
            if e.get("t", 0) > t:
                break
            if e.get("kind") == "stuck" and e.get("pos"):
                cv2.drawMarker(pan, to_px(*e["pos"]), (0, 255, 255), cv2.MARKER_TILTED_CROSS, 8, 1)
        if goal:
            cv2.drawMarker(pan, to_px(*goal), (0, 255, 0), cv2.MARKER_STAR, 14, 2)
        if start.get("pos"):
            cv2.drawMarker(pan, to_px(*start["pos"]), (255, 200, 0), cv2.MARKER_DIAMOND, 10, 2)
        if seen:
            cv2.circle(pan, to_px(*seen[-1]), 5, (255, 255, 255), -1)
        cv2.putText(pan, f"N up  {mpp * 40:.0f} m", (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (180, 180, 180), 1)
        cv2.line(pan, (10, 30), (50, 30), (180, 180, 180), 1)
        cv2.putText(pan, "red=blocked orange=suspect x=stuck *=target", (10, H - 160),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, (180, 180, 180), 1)
        for j, line in enumerate(log[-9:]):
            cv2.putText(pan, line[:52], (10, H - 140 + 15 * j), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                        (230, 230, 230), 1, cv2.LINE_AA)

        frame = np.hstack([img, pan])
        hold = min(a.max_hold, max(0.0, nxt - t) / a.speed)
        for _ in range(max(1, int(round(hold * a.fps)))):
            vw.write(frame)
    vw.release()
    print(f"video: {out}  ({len(shots)} shots)")


if __name__ == "__main__":
    main()
