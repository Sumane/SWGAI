"""TYPE_SECRET: the value is typed, and never appears in the channel or the output."""

import os

import pytest

from jedai.control import secrets
from jedai.control.controller import MasterController

SECRET = "Hunter2_xyz"


class FakeChannel:
    path = "fake"

    def __init__(self):
        self.written = []

    def write(self, payload):
        self.written.append(payload)
        return True


class FakeInput:
    def __init__(self, fail=False):
        self.typed, self.fail = [], fail

    def press(self, ch):
        if self.fail:
            raise ValueError(f"No keycode for key {ch!r} on this X display")
        self.typed.append(ch)


def _creds(tmp_path, mode=0o600, body=None):
    p = tmp_path / "credentials"
    p.write_text(body if body is not None else f"username=bot\npassword={SECRET}\n")
    os.chmod(p, mode)
    return p


def _controller(inp):
    return MasterController(FakeChannel(), {}, input_backend=inp, key_state=object())


def test_types_password_without_printing_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JEDAI_CREDENTIALS", str(_creds(tmp_path)))
    inp = FakeInput()
    mc = _controller(inp)
    mc.execute({"cmd": "TYPE_SECRET", "field": "password"})
    assert "".join(inp.typed) == SECRET
    assert SECRET not in capsys.readouterr().out
    assert all(SECRET not in str(w) for w in mc.channel.written)


def test_backend_error_does_not_leak(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JEDAI_CREDENTIALS", str(_creds(tmp_path)))
    _controller(FakeInput(fail=True)).execute({"cmd": "TYPE_SECRET", "field": "password"})
    out = capsys.readouterr().out
    assert "typing failed (ValueError)" in out
    assert "'H'" not in out and SECRET not in out


def test_rejects_world_readable_file(tmp_path, monkeypatch):
    monkeypatch.setenv("JEDAI_CREDENTIALS", str(_creds(tmp_path, mode=0o644)))
    with pytest.raises(secrets.SecretError, match="chmod 600"):
        secrets.get("password")


def test_missing_and_unknown_fields(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JEDAI_CREDENTIALS", str(_creds(tmp_path, body="username=bot\npassword=\n")))
    with pytest.raises(secrets.SecretError, match="password is empty"):
        secrets.get("password")
    with pytest.raises(secrets.SecretError, match="unknown"):
        secrets.get("api_key")
    inp = FakeInput()
    _controller(inp).execute({"cmd": "TYPE_SECRET", "field": "password"})
    assert inp.typed == []
    assert "password is empty" in capsys.readouterr().out
