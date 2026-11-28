"""
Capture first-person frames with an exact pose, for camera calibration and the depth bake-off
(27 Nov 2026, docs/VISION_NAV_PLAN.md).

Stop-and-go: the character stands still for every frame, the HUD position is read with the HUD
on, then the HUD is hidden (Shift+Ctrl+H) for the clean frame and shown again. So every frame
has a position you can trust, and nothing of the HUD in the picture.

    python scripts/vision_capture.py spin  --label coronet_hall          # turn on the spot, ~400 deg
    python scripts/vision_capture.py walk  --label coronet_south --steps 12
    python scripts/vision_capture.py bump  --label wall_touch            # walk until a wall stops you
    python scripts/vision_capture.py still --label here                  # one frame

Before: the game is in the world and the controller is running (`python scripts/go.py boot`),
no go.py run active, character on foot, nothing in front for `walk`. Face where you want to
go first (walk goes straight ahead, no steering).
Saves data/vision/captures/<time>_<mode>_<label>/: NNNN.jpg (HUD off, full size) and
frames.jsonl (one line each: file, t, pos [x, z], y, mode, step, plus turn/walk seconds).
Ends in third person again (unless --stay-first-person). F8 stops it like any run.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time

import _bootstrap  # noqa: F401
import cv2

from jedai.config import settings

HUD_KEYS = list(settings.raw.get("game", {}).get("hud_toggle_keys", ["shift", "ctrl", "h"]))
H = settings.raw.get("harness", {}) or {}


def go_running() -> bool:
    try:
        out = subprocess.run(["pgrep", "-af", "scripts/go.py"], capture_output=True, text=True).stdout
        return any("vision_capture" not in ln for ln in out.splitlines() if ln.strip())
    except Exception:  # noqa: BLE001
        return False


class Rig:
    def __init__(self, a):
        from jedai.control.channel import CommandChannel
        from jedai.control.keys import KeyClient, kill_pressed
        from jedai.perception.hud import CoordinateReader
        from jedai.perception.screen import Screen

        self.a = a
        self.keys = KeyClient(CommandChannel(settings.path("command_file")))
        self.screen = Screen.from_settings(settings)
        self.coords = CoordinateReader.from_settings(settings)
        self._kill = lambda: kill_pressed(settings.kill_key, settings)
        self.out = settings.path("data_dir") / "vision" / "captures" / \
            f"{time.strftime('%Y%m%d_%H%M%S')}_{a.mode}_{a.label}"
        self.out.mkdir(parents=True, exist_ok=True)
        self.log = open(self.out / "frames.jsonl", "a")
        self.n = 0
        self.hud_hidden = False

    def check_kill(self):
        if self._kill():
            raise KeyboardInterrupt("F8")

    def pos(self, tries: int = 4):
        """(x, z, y) from the HUD, the median of a few reads (rejects a misread digit)."""
        xs, zs, ys = [], [], []
        for _ in range(tries):
            x, y, z = self.coords.read(self.screen.grab())
            if x is not None and z is not None:
                xs.append(float(x))
                zs.append(float(z))
                ys.append(float(y) if y is not None else float("nan"))
            time.sleep(0.1)
        if not xs:
            return None
        med = lambda v: sorted(v)[len(v) // 2]   # noqa: E731
        return med(xs), med(zs), med(ys)

    def hud(self, show: bool):
        if self.hud_hidden == (not show):
            return
        self.keys.tap_multi(HUD_KEYS)
        self.hud_hidden = not show
        time.sleep(self.a.settle)

    def frame(self, pos, step, **extra):
        self.check_kill()
        img = self.screen.grab()
        name = f"{self.n:04d}.jpg"
        cv2.imwrite(str(self.out / name), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        rec = {"file": name, "t": time.time(), "mode": self.a.mode, "step": step,
               "pos": None if pos is None else [pos[0], pos[1]],
               "y": None if pos is None else pos[2], "w": img.shape[1], "h": img.shape[0], **extra}
        self.log.write(json.dumps(rec) + "\n")
        self.log.flush()
        self.n += 1
        return rec

    def posed_frame(self, step, **extra):
        """Stand still, read the HUD, hide it, grab, show it."""
        time.sleep(self.a.stop_settle)
        self.hud(True)
        p = self.pos()
        self.hud(False)
        rec = self.frame(p, step, **extra)
        self.hud(True)
        return rec

    def first_person(self):
        self.keys.tap("ZOOM_IN", float(H.get("first_person_zoom_in_s", 3.0)))
        time.sleep(0.5)
        from jedai.perception.camera import apply_first_person_pitch
        done = apply_first_person_pitch(self.keys, settings.raw.get("vision", {}) or {})
        if done:
            print(f"[capture] camera pitch: {', '.join(done)}")

    def third_person(self):
        self.keys.tap("ZOOM_OUT", float(H.get("third_person_zoom_out_s", 1.5)))

    def close(self):
        try:
            self.keys.key_up("FORWARD")
            self.hud(True)
            if not self.a.stay_first_person:
                self.third_person()
        finally:
            self.log.close()


def run_spin(r: Rig, a):
    start = r.pos()
    print(f"start {start}")
    r.hud(False)                         # standing still: no pose needed between frames
    steps = a.steps or int(math.ceil(a.spin_deg / (a.turn_secs * float(r_standing_rate()))))
    for i in range(steps + 1):
        r.frame(start, i, turn_secs=a.turn_secs)
        if i < steps:
            r.keys.tap("RIGHT", a.turn_secs)
            time.sleep(a.stop_settle)
    r.hud(True)
    end = r.pos()
    moved = None if not (start and end) else math.hypot(end[0] - start[0], end[1] - start[1])
    print(f"{steps + 1} frames, end {end}, moved {moved if moved is None else round(moved, 2)} m "
          "(should be ~0: a spin is on the spot)")


def r_standing_rate():
    return float(settings.nav.get("standing_turn_deg_s", 42))


def run_walk(r: Rig, a):
    prev = None
    for i in range(a.steps + 1):
        rec = r.posed_frame(i, walk_secs=a.walk_secs)
        p = rec["pos"]
        if prev and p:
            print(f"  step {i}: moved {math.hypot(p[0] - prev[0], p[1] - prev[1]):.1f} m to {p}")
        prev = p
        if i < a.steps:
            r.keys.tap("FORWARD", a.walk_secs)


def run_bump(r: Rig, a):
    """Walk forward in short steps until the position stops changing twice: touching a wall."""
    prev, still = None, 0
    for i in range(a.steps or 40):
        rec = r.posed_frame(i, walk_secs=a.walk_secs)
        p = rec["pos"]
        if prev and p and math.hypot(p[0] - prev[0], p[1] - prev[1]) < 0.3:
            still += 1
            if still >= 2:
                r.posed_frame(i + 1, walk_secs=0.0, contact=True)
                print(f"contact at {p} after {i + 1} steps")
                return
        else:
            still = 0
        prev = p
        r.keys.tap("FORWARD", a.walk_secs)
    print("no contact: nothing stopped the walk")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["spin", "walk", "bump", "still"])
    ap.add_argument("--label", default="x")
    ap.add_argument("--steps", type=int, default=0, help="spin: frames (default: enough for --spin-deg); "
                    "walk: steps (default 10); bump: max steps (40)")
    ap.add_argument("--spin-deg", type=float, default=420.0, help="spin past 360 so the loop closes")
    ap.add_argument("--turn-secs", type=float, default=0.3, help="RIGHT held per spin step (~13 deg at 42 deg/s)")
    ap.add_argument("--walk-secs", type=float, default=0.5, help="FORWARD held per walk step")
    ap.add_argument("--settle", type=float, default=0.25, help="wait after a HUD toggle")
    ap.add_argument("--stop-settle", type=float, default=0.5, help="wait after moving, before reading")
    ap.add_argument("--no-zoom", action="store_true", help="already in first person")
    ap.add_argument("--face-deg", type=float, default=0.0,
                    help="turn this many degrees on the spot first (+ right, - left), at the calibrated rate")
    ap.add_argument("--stay-first-person", action="store_true")
    a = ap.parse_args()
    if a.mode == "walk" and not a.steps:
        a.steps = 10
    if go_running():
        sys.exit("a go.py run is active: one bot run at a time (AGENTS.md). Wait for it to finish.")
    r = Rig(a)
    print(f"saving to {r.out}")
    try:
        if not a.no_zoom:
            r.first_person()
        if a.face_deg:
            cam_file = settings.path("data_dir") / "vision" / "camera.json"
            cam = json.loads(cam_file.read_text()) if cam_file.exists() else {}
            rate = float(cam.get("standing_turn_deg_s") or r_standing_rate())
            r.keys.tap("RIGHT" if a.face_deg > 0 else "LEFT", abs(a.face_deg) / rate)
            time.sleep(0.8)
            print(f"turned {a.face_deg:+.0f} deg ({abs(a.face_deg) / rate:.2f} s at {rate:.1f} deg/s)")
        {"spin": run_spin, "walk": run_walk, "bump": run_bump,
         "still": lambda r, a: r.posed_frame(0)}[a.mode](r, a)
    except KeyboardInterrupt as e:
        print(f"stopped: {e}")
    finally:
        r.close()
    print(f"{r.n} frames in {r.out}")


if __name__ == "__main__":
    main()
