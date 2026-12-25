"""
The on-screen waypoint monitor (the HUD window that lists waypoints with their distances).

2 Dec (Marc): after a login the monitor was off, and nothing in the bot noticed: navigation
went by position, but the compass and every "is the row there?" check lose their only source.
The switch is buried in Options (Ctrl+O) > Misc > "Onscreen Waypoint Monitor"
(found by the agent, 2 Dec: checkbox at about (0.21, 0.125) of the 2560x1440 screen).

The checkbox state can't be read reliably from pixels, and an empty monitor looks the same as
a closed one. So the check only runs when a waypoint is known to exist (we just set one):
  - rows on the panel: the monitor is on, nothing to do;
  - no rows: click the checkbox once, close Options, look again;
  - rows now: fixed;
  - still none: the click was wrong (or the row really isn't there): click it again so the
    setting is as we found it, and log an anomaly with the screenshots.
Leave "Show Arrows to Waypoints Onscreen" OFF: the arrows are drawn in the 3D view and would
end up in the vision scans and the walk-frame training data.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def panel_rows(runner):
    """Named waypoint rows on the HUD monitor right now ([] if unreadable)."""
    try:
        frame = runner.screen.grab()
        return [w for w in runner.hud.waypoints(frame, runner.should_stop)
                if w.name and w.name != "unknown"]
    except Exception as e:  # noqa: BLE001
        print(f"[wp-monitor] panel not read: {e}")
        return []


def wait_rows(runner, sleep, secs=4.0, step=1.0):
    """Poll the panel for up to `secs`; the rows, or []."""
    n = max(1, int(round(secs / step)))
    for _ in range(n):
        rows = panel_rows(runner)
        if rows:
            return rows
        sleep(step)
    return panel_rows(runner)


def _centre(b):
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def monitor_label(boxes):
    """The 'Onscreen Waypoint Monitor' label box. Not the 'Show Arrows to Waypoints Onscreen'
    one: that line contains 'waypoints onscreen', never 'monitor'."""
    for text, b in boxes:
        t = text.replace(" ", "")
        if "arrow" in t:
            continue
        if "waypointmonitor" in t or "onscreenwaypoint" in t:
            return b
    return None


def checkbox_point(label, frame_shape, fallback=(0.21, 0.125)):
    """Where to click. The agent measured the box at `fallback` (screen fractions). With the
    label read, trust the measured spot only if it sits on the label's line and left of it
    (or on it: clicking the label text may toggle too); else click just left of the label."""
    h, w = frame_shape[:2]
    fx, fy = int(fallback[0] * w), int(fallback[1] * h)
    if label is None:
        return (fx, fy), "measured"
    x1, y1, x2, y2 = label
    lh = max(8, y2 - y1)
    if y1 - lh <= fy <= y2 + lh and x1 - 6 * lh <= fx <= x2:
        return (fx, fy), "measured"
    return (int(x1 - 1.2 * lh), (y1 + y2) // 2), "label"


OPTION_TABS = ("graphics", "terrain", "sound", "combat", "chat", "chat color", "alarm", "afk", "interface",
               "controls", "misc")


def misc_tab(boxes, frame_shape):
    """Where the Misc tab of the open Options window is, or None when Options isn't open. 24 Dec 23:38: the
    tab read "hisc", and the monitor stayed off for two legs. It's the last tab, one step below Controls:
    any two tabs that were read say where."""
    from difflib import SequenceMatcher

    from .datapad import find_text
    b = find_text(boxes, "misc")
    if b is not None:
        return _centre(b)
    seen = {}
    for text, b in boxes:
        t = text.strip().lower()
        for i, tab in enumerate(OPTION_TABS):
            if abs(len(t) - len(tab)) <= 1 and SequenceMatcher(None, t, tab).ratio() >= 0.7:
                seen.setdefault(i, _centre(b))
    # the tabs are one column: keep those within a tab's width of the median
    if len(seen) >= 3:
        xs = sorted(x for x, _y in seen.values())
        mid = xs[len(xs) // 2]
        col = {i: c for i, c in seen.items() if abs(c[0] - mid) <= 0.02 * frame_shape[1]}
        if len(OPTION_TABS) - 1 in col:
            return col[len(OPTION_TABS) - 1]
        if len(col) >= 3:
            (i0, a), (i1, z) = min(col.items()), max(col.items())
            step = (z[1] - a[1]) / (i1 - i0)
            if step > 0:
                return mid, int(round(z[1] + step * (len(OPTION_TABS) - 1 - i1)))
    return None


class WaypointMonitor:
    def __init__(self, runner, settings, sleep=time.sleep):
        self.runner, self.settings, self.sleep = runner, settings, sleep
        self.h = (settings.raw.get("harness", {}) or {})
        self.dir = ROOT / "data" / "live" / "wp_monitor" / time.strftime("%Y%m%d_%H%M%S")
        self._step = 0
        self.shots = []

    def _ocr(self):
        return getattr(getattr(self.runner.hud, "waypoint_reader", None), "ocr", None)

    def _look(self, label):
        from .datapad import ocr_boxes
        frame = self.runner.screen.grab()
        ocr = self._ocr()
        boxes = ocr_boxes(ocr, frame) if ocr is not None else []
        try:
            import cv2
            self.dir.mkdir(parents=True, exist_ok=True)
            self._step += 1
            name = f"{self._step:02d}_{label}"
            cv2.imwrite(str(self.dir / f"{name}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            (self.dir / f"{name}.json").write_text(json.dumps([[t, b] for t, b in boxes], indent=0))
            self.shots.append(name)
        except Exception:  # noqa: BLE001
            pass
        return frame, boxes

    def _close(self, boxes, shape=None):
        from .datapad import find_text
        done = find_text(boxes, "done")
        if done:
            self.runner.keys.click(*_centre(done))
        elif shape is not None:
            # 24 Dec 23:50: "Done" wasn't read, ESC closed the window, and ESC is Cancel: the box he had just
            # ticked was empty again. Done is where it was measured (2560x1440, fractions of the screen).
            fx, fy = tuple(self.h.get("options_done_button", (0.3607, 0.8175)))
            self.runner.keys.click(int(fx * shape[1]), int(fy * shape[0]))
            self.sleep(0.8)
            _f, again = self._look("closed")
            if misc_tab(again, shape) is not None:
                self.runner.keys.press("ESC")               # still open: don't leave it in the way
        else:
            self.runner.keys.press("ESC")
        self.sleep(1.0)

    def toggle(self):
        """Options > Misc > click the monitor checkbox > Done. Returns how it clicked, or None
        if Options or the Misc tab didn't show."""
        from .datapad import find_text
        keys = self.runner.keys
        keys.combo(*self.h.get("options_keys", ["CTRL", "o"]))
        self.sleep(1.5)
        frame, boxes = self._look("options")
        misc = misc_tab(boxes, frame.shape)
        if misc is None:
            print("[wp-monitor] Options didn't show a Misc tab")
            if boxes and find_text(boxes, "done", "options", "controls", "graphics"):
                self._close(boxes)
            else:
                keys.press("ESC")
                self.sleep(0.8)
            return None
        keys.click(*misc)
        self.sleep(1.0)
        frame, boxes = self._look("misc")
        label = monitor_label(boxes)
        pt, how = checkbox_point(label, frame.shape,
                                 tuple(self.h.get("waypoint_monitor_box", (0.21, 0.125))))
        print(f"[wp-monitor] clicking the monitor checkbox at {pt} ({how}"
              f"{', label read' if label else ', label not read'})")
        keys.click(*pt)
        self.sleep(0.6)
        frame, boxes = self._look("clicked")
        self._close(boxes, frame.shape)
        return how

    def _anomaly(self, reason, **info):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        root = ROOT / "data" / "live" / "anomalies"
        d = root / f"{stamp}_wp_monitor_{reason}"
        d.mkdir(parents=True, exist_ok=True)
        rec = {"time": stamp, "skill": "waypoint_monitor", "reason": reason, "dir": str(d),
               "shots": str(self.dir), **info}
        (d / "anomaly.json").write_text(json.dumps(rec, indent=1, default=str))
        with open(root / "index.jsonl", "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
        print(f"[wp-monitor] anomaly '{reason}' logged: {d}")

    def ensure(self, check_first=True):
        """Call with a waypoint known to exist. Returns a dict:
        ok, via ('already' | 'toggled_on' | None), detail."""
        if not self.h.get("waypoint_monitor_fix", True):
            return {"ok": bool(panel_rows(self.runner)), "via": None, "detail": "fix disabled"}
        if check_first and wait_rows(self.runner, self.sleep, 2.0):
            return {"ok": True, "via": "already", "detail": ""}
        if self._ocr() is None:
            return {"ok": False, "via": None, "detail": "no OCR reader"}
        print("[wp-monitor] a waypoint exists but the monitor shows no rows: switching it on")
        how = self.toggle()
        if how is None:
            self._anomaly("options_not_found")
            return {"ok": False, "via": None, "detail": "options/misc not found"}
        if wait_rows(self.runner, self.sleep, 4.0):
            print("[wp-monitor] monitor on: rows showing")
            return {"ok": True, "via": "toggled_on", "detail": how}
        # the click didn't bring rows: put the setting back the way we found it
        print("[wp-monitor] still no rows after the click: clicking it back, logging an anomaly")
        self.toggle()
        self._anomaly("no_rows_after_toggle", click=how)
        return {"ok": False, "via": None, "detail": f"no rows after toggle ({how})"}


def ensure_waypoint_monitor(runner, settings, sleep=time.sleep, check_first=True):
    return WaypointMonitor(runner, settings, sleep).ensure(check_first=check_first)
