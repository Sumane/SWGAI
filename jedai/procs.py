"""
Which running programs are THIS bot's own (25 Dec: two characters on one PC, each with its game, controller and repo copy).

Until then a program was known by its name. With a second game up, go.py saw the second bot's key controller, didn't
start its own, and played seven minutes to nobody; and after a crash boot.py would have closed both games. Now: a
controller is ours if it runs this repo's scripts/run_controller.py, a game is ours if it is on our X display.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROC = Path("/proc")


def _pids():
    return sorted((p for p in PROC.glob("[0-9]*")), key=lambda p: int(p.name))


def _args(p: Path) -> list[str]:
    try:
        return (p / "cmdline").read_bytes().decode(errors="replace").rstrip("\0").split("\0")
    except OSError:
        return []


def _env(p: Path, key: str) -> str | None:
    try:
        for kv in (p / "environ").read_bytes().split(b"\0"):
            if kv.startswith(key.encode() + b"="):
                return kv.split(b"=", 1)[1].decode(errors="replace")
    except OSError:
        pass
    return None


def _script(p: Path, args: list[str], name: str) -> Path | None:
    """The full path of the python script `name` that p runs, or None."""
    if not args or "python" not in args[0]:
        return None
    for a in args[1:4]:
        if a.endswith(name) and Path(a).name == name:
            try:
                return (Path(a) if a.startswith("/") else (p / "cwd").resolve() / a).resolve()
            except OSError:
                return None
    return None


def scripts(name: str, root: Path = ROOT) -> list[int]:
    """Pids that run <root>/scripts/<name>, however they were started."""
    want = (Path(root) / "scripts" / name).resolve()
    return [int(p.name) for p in _pids() if _script(p, _args(p), name) == want]


def controllers(root: Path = ROOT) -> list[int]:
    return scripts("run_controller.py", root)


def _display(d: str | None) -> str | None:
    m = re.match(r"^:(\d+)", d or "")
    return m.group(1) if m else None


def clients(display: str) -> list[int]:
    """The game's own processes on this X display. If no running game tells its display (it always did so far), all."""
    mine, other, silent = [], [], []
    for p in _pids():
        args = _args(p)
        try:
            comm = (p / "comm").read_text().strip().lower()
        except OSError:
            continue
        if comm != "swgemu.exe" and re.split(r"[\\/]", args[0] if args else "")[-1].lower() != "swgemu.exe":
            continue                                   # started as SWGEmu.exe, not merely mentioning it
        d = _display(_env(p, "DISPLAY"))
        (silent if d is None else mine if d == _display(display) else other).append(int(p.name))
    return mine if mine or other else silent
