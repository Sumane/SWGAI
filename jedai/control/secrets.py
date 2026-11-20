"""
Game login credentials, kept outside the repo.

File: ~/.config/jedai/credentials (or the path in $JEDAI_CREDENTIALS), chmod 600:

    username=...
    password=...

Only the master controller reads it (the TYPE_SECRET command), so the values never
go through the command channel, a log, a screenshot note or a model's prompt.
Nothing in this module prints or returns a value in an error message.
Values are taken as written after the '=', with spaces at either end removed.

Check the file without showing anything secret:

    python -m jedai.control.secrets
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

FIELDS = ("username", "password")
DEFAULT_PATH = "~/.config/jedai/credentials"


class SecretError(RuntimeError):
    """A problem with the credentials file. The message never contains a value."""


def credentials_path() -> Path:
    return Path(os.environ.get("JEDAI_CREDENTIALS", DEFAULT_PATH)).expanduser()


def _check_permissions(p: Path) -> None:
    if os.name != "posix":
        return
    if p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SecretError(f"{p} can be read by other users: run  chmod 600 {p}")


def load(path: str | Path | None = None) -> dict:
    p = Path(path).expanduser() if path else credentials_path()
    if not p.is_file():
        raise SecretError(f"no credentials file at {p} (copy config/credentials.example there)")
    _check_permissions(p)
    out = {}
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise SecretError(f"{p} line {n}: expected key=value")
        key, value = line.split("=", 1)
        out[key.strip().lower()] = value.strip()
    return out


def get(field: str, path: str | Path | None = None) -> str:
    if field not in FIELDS:
        raise SecretError(f"unknown credentials field {field!r} (expected one of {FIELDS})")
    value = load(path).get(field, "")
    if not value:
        raise SecretError(f"{field} is empty in {Path(path).expanduser() if path else credentials_path()}")
    return value


def _main() -> int:
    try:
        creds = load()
    except SecretError as e:
        print(f"[secrets] {e}")
        return 1
    ok = True
    for f in FIELDS:
        present = bool(creds.get(f))
        print(f"[secrets] {f}: {'set' if present else 'MISSING'}")
        ok = ok and present
    print(f"[secrets] {credentials_path()}: permissions OK")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_main())
