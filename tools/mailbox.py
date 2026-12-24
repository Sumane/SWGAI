#!/usr/bin/env python3
"""
Mailbox between the local agent and Claude (Marc, 24 Dec: "take me out of the loop").

    python tools/mailbox.py wait                 # block until Claude writes, then print it
    python tools/mailbox.py wait --max-min 20    # give up after 20 min (exit code 3): run it again
    python tools/mailbox.py send report.md       # send a file to Claude ("-" reads stdin)
    python tools/mailbox.py status

Folder: data/live/agent/mailbox/ (git-ignored). to_agent/NNN.md is written by Claude,
to_claude/NNN.md by the agent. A message is complete once its last line is END.
Marc stops everything by creating a file called STOP in that folder (exit code 4).
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

BOX = Path(__file__).resolve().parents[1] / "data" / "live" / "agent" / "mailbox"
TIMEOUT, STOPPED = 3, 4


def number(p: Path) -> int:
    return int(p.stem) if p.stem.isdigit() else 0


def complete(p: Path) -> bool:
    lines = p.read_text(encoding="utf-8", errors="replace").rstrip().splitlines()
    return bool(lines) and lines[-1].strip() == "END"


def last_read(box: Path) -> int:
    try:
        return int((box / ".agent_read").read_text())
    except (OSError, ValueError):
        return 0


def next_message(box: Path):
    """The oldest unread, complete message from Claude, or None."""
    seen = last_read(box)
    for p in sorted((box / "to_agent").glob("*.md"), key=number):
        if number(p) > seen:
            return p if complete(p) else None      # never skip ahead of a half-written one
    return None


def wait(box: Path, max_min: float, poll_s: float = 5.0, sleep=time.sleep, clock=time.time):
    t0 = clock()
    while True:
        if (box / "STOP").exists():
            return STOPPED, None
        p = next_message(box)
        if p is not None:
            text = p.read_text(encoding="utf-8")
            (box / ".agent_read").write_text(str(number(p)))
            return 0, f"--- {p.name} from Claude ---\n{text}"
        if clock() - t0 >= max_min * 60:
            return TIMEOUT, None
        sleep(poll_s)


def send(box: Path, text: str) -> Path:
    out = box / "to_claude"
    out.mkdir(parents=True, exist_ok=True)
    n = max([number(p) for p in out.glob("*.md")] or [0]) + 1
    body = text.rstrip()
    if not body.endswith("\nEND"):
        body += "\nEND"
    tmp = out / f".{n:03d}.tmp"
    tmp.write_text(f"sent {time.strftime('%Y-%m-%d %H:%M')}\n\n{body}\n", encoding="utf-8")
    path = out / f"{n:03d}.md"
    os.replace(tmp, path)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    w = sub.add_parser("wait")
    w.add_argument("--max-min", type=float, default=20.0)
    sub.add_parser("send").add_argument("file")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    (BOX / "to_agent").mkdir(parents=True, exist_ok=True)
    (BOX / "to_claude").mkdir(parents=True, exist_ok=True)
    if a.do == "wait":
        code, text = wait(BOX, a.max_min)
        print(text or {TIMEOUT: "nothing yet: run wait again", STOPPED: "STOP file: Marc has stopped this"}[code])
        return code
    if a.do == "send":
        print(send(BOX, sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8")))
        return 0
    for d in ("to_agent", "to_claude"):
        print(d, " ".join(p.name for p in sorted((BOX / d).glob("*.md"), key=number)) or "-")
    print("read up to", last_read(BOX), "| STOP" if (BOX / "STOP").exists() else "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
