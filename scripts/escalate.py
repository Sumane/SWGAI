"""
Leave an escalation for Marc (or, later, the operator): a problem the bot or the
agent can't get past. Same format as Chain.escalate(), so everything that reads
data/live/escalations/ sees one kind of request.

    python scripts/escalate.py <reason> "<what needs doing>" \
        [--tried "what was tried"] [--fix "proposed fix"] [--evidence PATH ...] [--no-screen]

Writes data/live/escalations/<time>_<reason>/request.json (+ screen.jpg, the game
screen now) and one line in data/live/escalations/index.jsonl with status "open".

    python scripts/escalate.py --list                    # open escalations
    python scripts/escalate.py --close <folder> "note"   # Marc: mark one solved
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import _bootstrap  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
ESC = ROOT / "data" / "live" / "escalations"


def open_escalations() -> list[dict]:
    idx = ESC / "index.jsonl"
    if not idx.exists():
        return []
    latest = {}
    for line in idx.read_text().splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        latest[rec.get("dir")] = rec          # a later line for the same folder wins
    return [r for r in latest.values() if r.get("status") == "open"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("reason", nargs="?", help="short_snake_case reason, e.g. badge_not_awarded")
    ap.add_argument("task", nargs="?", help="what needs doing, in a sentence or two")
    ap.add_argument("--tried", default="", help="what was already tried")
    ap.add_argument("--fix", default="", help="proposed fix, with confidence")
    ap.add_argument("--evidence", nargs="*", default=[], help="anomaly folders, logs, screenshots")
    ap.add_argument("--no-screen", action="store_true", help="don't capture the game screen")
    ap.add_argument("--list", action="store_true", help="show open escalations and exit")
    ap.add_argument("--close", metavar="FOLDER", help="mark an escalation closed (Marc)")
    a = ap.parse_args()

    if a.list:
        for r in open_escalations():
            print(f"{r['dir']}: {r.get('reason')}")
        return
    if a.close:
        d = ESC / Path(a.close).name
        req = json.loads((d / "request.json").read_text())
        req.update(status="closed", closed_note=a.reason or "", closed_time=time.time())
        (d / "request.json").write_text(json.dumps(req, indent=1))
        with open(ESC / "index.jsonl", "a") as fh:
            fh.write(json.dumps({"dir": d.name, "reason": req.get("reason"), "status": "closed"}) + "\n")
        print(f"closed: {d.name}")
        return
    if not a.reason or not a.task:
        ap.error("reason and task are required")

    reason = re.sub(r"[^a-z0-9_]+", "_", a.reason.lower()).strip("_")
    d = ESC / f"{time.strftime('%Y%m%d_%H%M%S')}_{reason}"
    d.mkdir(parents=True, exist_ok=True)
    req = {"reason": reason, "task": a.task, "status": "open", "time": time.time(),
           "by": "agent", "tried": a.tried, "proposed_fix": a.fix, "evidence": a.evidence}
    if not a.no_screen:
        try:
            import cv2
            from jedai.config import settings
            from jedai.perception.screen import Screen
            cv2.imwrite(str(d / "screen.jpg"), Screen.from_settings(settings).grab(),
                        [cv2.IMWRITE_JPEG_QUALITY, 90])
        except Exception as e:  # noqa: BLE001  (game not running, no display...)
            req["screenshot_error"] = f"{type(e).__name__}: {e}"
    (d / "request.json").write_text(json.dumps(req, indent=1))
    with open(ESC / "index.jsonl", "a") as fh:
        fh.write(json.dumps({"dir": d.name, "reason": reason, "status": "open"}) + "\n")
    print(f"escalated: {d}")


if __name__ == "__main__":
    main()
