"""
One look at everything: the snapshot a decision is made on (CAPABILITIES 5.1, ROLES task A2).

    obs = observe(runner, state, settings)      # one screenshot, about 1 s (one OCR pass)
    python scripts/go.py observe                # prints it; data/live/observe/last.json + last.jpg

Every part is read on its own: one that fails is None and named in obs["unread"], the rest stands. Nothing is
pressed or clicked. Only what a player sees on the screen, plus what the bot noted down itself (WorldState).
"""
from __future__ import annotations

import math
import time

from ..data import load_world_points
from ..navigation import places
from ..perception.chat import read_chat_lines
from .skills.boot import classify_screen
from .skills.datapad import find_phrase, find_text, ocr_boxes, title_match
from .skills.mission import browser_window, detail_window
from .skills.recover import clone_window

BAR_ROWS = {"health": (24, (0, 0, 250)), "action": (32, (5, 250, 5)), "mind": (40, (245, 0, 0))}   # y at 2560x1440, BGR


def bar_lengths(frame) -> dict:
    """How long the three bars top left are, in pixels at 2560 wide ({"health": 335, ...}), None if not there."""
    h, w = frame.shape[:2]
    kx, ky, out = w / 2560, h / 1440, {}
    for name, (y, colour) in BAR_ROWS.items():
        row = frame[min(h - 1, int(round(y * ky))), int(28 * kx):int(636 * kx)].astype(int)
        good = (abs(row - colour).sum(axis=1) < 150)
        n = 0
        for i in range(len(good)):                          # (a pixel or two may be off: a cursor, a jpg edge)
            if not good[i] and not good[i:i + 4].any():
                break
            n = i + 1
        out[name] = int(round(n / kx)) if n > 8 * kx else None
    return out


def bar_shares(lengths: dict, full: dict) -> tuple[dict, dict]:
    """
    ({"health": 0.0-1.0}, longest seen so far). A full bar isn't the whole width of its window: each is drawn as long as
    the character has points (335, 432 and 479 px for Sumane Larif on 24 Dec). So full = the longest ever seen.
    """
    full = {k: max(int(full.get(k) or 0), int(v or 0)) for k, v in lengths.items()}
    return {k: round(v / full[k], 2) if v and full[k] else None for k, v in lengths.items()}, full


def open_windows(boxes, frame_h: int = 1440) -> list[str]:
    """Which windows are open, by their titles and questions. The top one last where that is known."""
    out = []
    if find_text(boxes, "datapad") is not None:
        out.append("datapad")
    if browser_window(boxes, frame_h) is not None:
        out.append("mission_browser")
    if detail_window(boxes, frame_h) is not None:
        out.append("mission_details")
    if find_text(boxes, "select destination") is not None:
        out.append("ticket_choice")
    if find_phrase(boxes, "ticket purchase complete") is not None:
        out.append("ticket_bought")
    if clone_window(boxes) is not None:
        out.append("clone")
    if classify_screen(boxes) == "crashed":            # Wine's box over the dead client's last picture (25 Dec)
        out.append("crash_box")
    if find_text(boxes, "really destroy") is not None or find_phrase(boxes, "are you sure") is not None:
        out.append("confirm")
    return out


def target_bar(boxes, frame_shape):
    """{"name", "metres"} of what is targeted (top right), or None."""
    h, w = frame_shape[:2]
    line = sorted((b[0], t) for t, b in boxes if b[0] >= 0.74 * w and b[3] <= 0.035 * h)
    got = places.parse_target(" ".join(t for _x, t in line)) if line else None
    return {"name": got[0], "metres": got[1]} if got else None


def mission_record(state) -> dict | None:
    """What is known of the delivery he holds: title, phase, pay, where from, how far. None if there is none."""
    r = (state.get("mission_resume") or {}) if state is not None else {}
    if not r.get("title"):
        return None
    m = next((x for x in reversed(state.get("missions", []) or []) if title_match(x.get("title"), r["title"])), {})
    seen = state.get("mission_sights") or {}
    return {"title": r["title"], "phase": "picked_up" if r.get("leg") == "destination" else "accepted",
            "next": "take it to the destination" if r.get("leg") == "destination" else "fetch it at the pickup",
            "payment": m.get("payment"), "taken_at": m.get("taken_at"), "pickup_m": m.get("start_m"),
            "destination_m": m.get("destination_m"),
            "distance_read_from": seen.get("at") if seen.get("leg") == r.get("leg") else None}


def compass(heading) -> int | None:
    """0 = north, 90 = east, from a unit vector (x east, z north)."""
    return None if heading is None else int(round(math.degrees(math.atan2(heading[0], heading[1])))) % 360


def observe(runner, state=None, settings=None, frame=None) -> dict:
    """See the module's text. Returns plain data (json)."""
    settings = settings or runner.s
    frame = runner.screen.grab() if frame is None else frame
    unread, obs = [], {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "planet": settings.planet}

    def part(name, fn, default=None):
        try:
            v = fn()
        except Exception as e:  # noqa: BLE001 - one unreadable corner must not cost the whole look
            print(f"[observe] {name}: {type(e).__name__}: {e}")
            v = None
        if v is None:
            unread.append(name)
            v = default
        obs[name] = v
        return v

    ocr = getattr(getattr(runner.hud, "waypoint_reader", None), "ocr", None)
    boxes = part("_boxes", lambda: ocr_boxes(ocr, frame) if ocr is not None else None, [])
    obs.pop("_boxes")
    xyz = part("_xyz", lambda: runner.hud.read_coords(frame), (None, None, None))
    obs.pop("_xyz")
    unread[:] = [u for u in unread if not u.startswith("_")]
    obs["pos"] = None if xyz[0] is None or xyz[2] is None else [float(xyz[0]), float(xyz[2])]
    obs["height"] = None if xyz[1] is None else float(xyz[1])
    unread += [k for k in ("pos", "height") if obs[k] is None]

    def near():
        pts = load_world_points().get(settings.planet, {}).get("travel", [])
        if not pts or obs["pos"] is None:
            return None
        p = min(pts, key=lambda q: math.dist((q["x"], q["z"]), obs["pos"]))
        return {"port": p["name"], "metres": int(round(math.dist((p["x"], p["z"]), obs["pos"])))}
    part("nearest_port", near)
    nav = getattr(runner, "navigator", None)
    obs["facing"] = compass(getattr(nav, "heading", None))      # (as far as the last walk left it; None = not known)
    obs["mounted"] = bool(getattr(runner, "mounted", False))
    part("panel", lambda: [{"name": w.name, "metres": w.distance, "arrow": getattr(w, "arrow", None)}
                           for w in runner.hud.waypoints(frame, runner.should_stop)], [])
    obs["target"] = target_bar(boxes, frame.shape)
    obs["windows"] = open_windows(boxes, frame.shape[0])
    obs["dead"] = "clone" in obs["windows"]
    lengths = part("bars", lambda: bar_lengths(frame), {})
    if state is not None and lengths:
        obs["bars"], full = bar_shares(lengths, state.get("bars_full") or {})
        state.set("bars_full", full)
    region = settings.raw.get("harness", {}).get("screen_regions", {}).get("chat")
    part("chat", lambda: read_chat_lines(frame, ocr, region)[-6:] if ocr is not None and region else None, [])
    if state is not None:
        obs["mission"] = mission_record(state)
        obs["missions_done"] = int(state.get("missions_done", 0) or 0)
        obs["badges"] = len(state.badges())
        obs["vehicle_disabled"] = state.get("vehicle_disabled") is not None
    obs["unread"] = unread
    return obs


def say(obs: dict) -> str:
    """The snapshot in a few lines, for a person or a language model."""
    p, m, b = obs.get("pos"), obs.get("mission"), obs.get("bars") or {}
    near = obs.get("nearest_port") or {}
    out = [f"{obs['planet']}, {'(%.0f, %.0f)' % tuple(p) if p else 'position not read'}"
           + (f", height {obs['height']:.0f}" if obs.get("height") is not None else "")
           + (f", {near['metres']} m from {near['port']}" if near else "")
           + (", THE GAME HAS CRASHED" if "crash_box" in (obs.get("windows") or []) else "")
           + (", mounted" if obs.get("mounted") else "") + (", DEAD (clone window)" if obs.get("dead") else "")]
    if any(v is not None for v in b.values()):
        out.append("bars: " + ", ".join(f"{k} {v:.0%}" for k, v in b.items() if isinstance(v, float)))
    out.append("panel: " + ("; ".join(f"{w['name']} {w['metres']} m {w['arrow'] or ''}".strip() for w in obs.get("panel") or [])
                            or "no waypoints"))
    if obs.get("target"):
        out.append(f"target: {obs['target']['name']} ({obs['target']['metres']} m)")
    if obs.get("windows"):
        out.append("open: " + ", ".join(obs["windows"]))
    if m:
        out.append(f"mission: {m['title']!r}, {m['phase']}, pays {m['payment']}: {m['next']}")
    if obs.get("chat"):
        out.append("chat: " + " | ".join(obs["chat"][-3:]))
    if obs.get("unread"):
        out.append("not read: " + ", ".join(obs["unread"]))
    return "\n".join(out)


def look_and_save(runner, state, settings, folder=None):
    """observe(), and keep it: <folder>/last.json and last.jpg (half size), one line in log.jsonl. (snapshot, folder)"""
    import json

    import cv2
    folder = folder or (getattr(settings, "live_dir", None) or settings.path("data_dir") / "live") / "observe"
    folder.mkdir(parents=True, exist_ok=True)
    frame = runner.screen.grab()
    obs = observe(runner, state, settings, frame=frame)
    (folder / "last.json").write_text(json.dumps(obs, indent=1, default=str))
    cv2.imwrite(str(folder / "last.jpg"), cv2.resize(frame, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA),
                [cv2.IMWRITE_JPEG_QUALITY, 80])
    with open(folder / "log.jsonl", "a") as f:
        f.write(json.dumps(obs, default=str) + "\n")
    return obs, folder
