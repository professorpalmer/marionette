"""Cursor CLI auth helper: status / login guidance with mocked subprocess."""

from __future__ import annotations

import json

import pytest

from harness import cursor_cli_auth as auth


@pytest.fixture(autouse=True)
def _isolate_cursor_cli_env(monkeypatch):
    monkeypatch.delenv("CURSOR_CLI_LOGIN", raising=False)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    auth.invalidate_status_cache()


def test_get_status_missing_binary(monkeypatch):
    auth.invalidate_status_cache()
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: None)
    st = auth.get_status(refresh=True)
    assert st["installed"] is False
    assert st["authenticated"] is False
    assert st["auth_kind"] == "cursor_account"
    assert "not found" in (st.get("error") or "").lower() or "Install" in (st.get("error") or "")


def test_get_status_logged_in_json(monkeypatch):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    auth.invalidate_status_cache()

    class Proc:
        returncode = 0
        stdout = json.dumps({"loggedIn": True, "email": "u@example.com"})
        stderr = ""

    monkeypatch.setattr(auth, "_run_agent", lambda *a, **k: Proc())
    st = auth.get_status(refresh=True)
    assert st["installed"] is True
    assert st["authenticated"] is True
    assert st["label"] == "u@example.com"


def test_get_status_not_logged_in_text(monkeypatch):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    auth.invalidate_status_cache()

    class Proc:
        returncode = 0
        stdout = "Not logged in. Run `agent login`."
        stderr = ""

    monkeypatch.setattr(auth, "_run_agent", lambda *a, **k: Proc())
    st = auth.get_status(refresh=True)
    assert st["authenticated"] is False



def test_get_status_api_key_counts_when_login_missing(monkeypatch):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    auth.invalidate_status_cache()

    class Proc:
        returncode = 0
        stdout = json.dumps({
            "status": "unauthenticated",
            "isAuthenticated": False,
        })
        stderr = ""

    monkeypatch.setattr(auth, "_run_agent", lambda *a, **k: Proc())
    monkeypatch.setenv("CURSOR_API_KEY", "key_live_test")
    st = auth.get_status(refresh=True)
    assert st["authenticated"] is True
    assert st["auth_kind"] == "cursor_api_key"
    assert st["label"] == "API key"



def test_start_login_missing_binary(monkeypatch):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: None)
    res = auth.start_login()
    assert res["ok"] is False
    assert res["launched"] is False


def test_start_login_launches(monkeypatch):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    monkeypatch.setattr(auth, "resolve_agent_exec", lambda _b=None: ["/fake/node", "/fake/index.js"])
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append({"cmd": cmd, "kwargs": kwargs})
        class P:
            pass
        return P()

    monkeypatch.setattr(auth.subprocess, "Popen", fake_popen)
    res = auth.start_login()
    assert res["ok"] is True
    assert res["launched"] is True
    assert res["auth_kind"] == "cursor_account"
    assert calls and calls[0]["cmd"] == ["/fake/node", "/fake/index.js", "login"]
    assert "trust" in (res.get("hint") or "").lower()
    assert "browser" in (res.get("hint") or "").lower()



def test_ensure_workspace_trusted(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    monkeypatch.setattr(auth, "prewarm_agent", lambda: None)
    captured = {}

    class Proc:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def run(args, **kwargs):
        captured["args"] = args
        return Proc()

    monkeypatch.setattr(auth, "_run_agent", run)
    res = auth.ensure_workspace_trusted(str(tmp_path))
    assert res["ok"] is True
    assert res["trusted"] is True
    assert res["workspace"] == str(tmp_path.resolve())
    assert "--trust" in captured["args"]
    assert "--print" in captured["args"]
    assert "--workspace" in captured["args"]
    assert str(tmp_path.resolve()) in captured["args"]


def test_ensure_workspace_trusted_missing_dir(monkeypatch):
    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    res = auth.ensure_workspace_trusted("/no/such/workspace/path")
    assert res["trusted"] is False
    assert res["ok"] is False


def test_ensure_workspace_trusted_timeout_is_soft(monkeypatch, tmp_path):
    """Cold-start trust must not raise — Sign in already succeeded in the UI."""
    import subprocess

    monkeypatch.setattr(auth, "resolve_agent_binary", lambda: "/fake/agent")
    warmed = []

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="agent", timeout=20)

    monkeypatch.setattr(auth, "_run_agent", boom)
    monkeypatch.setattr(auth, "prewarm_agent", lambda: warmed.append(1))
    res = auth.ensure_workspace_trusted(str(tmp_path))
    assert res["trusted"] is False
    assert "timed out" in (res.get("error") or "").lower()
    assert warmed == [1]



def test_parse_agent_models_text():
    sample = """Available models

auto - Auto (default)
composer-2.5 - Composer 2.5
cursor-grok-4.5-high - Cursor Grok 4.5
gpt-5.5-high - GPT-5.5 1M High

Tip: use --model <id>
"""
    ids = auth._parse_agent_models_text(sample)
    assert "auto" not in ids
    assert ids == [
        "composer-2.5",
        "cursor-grok-4.5-high",
        "gpt-5.5-high",
    ]



# An expired Cursor CLI status never blocks the caller on a Node spawn.


def test_keychain_guard_blocks_cli_under_a_home_without_keychains(tmp_path, monkeypatch):
    """A test or probe HOME has no login keychain. Starting the Agent CLI there
    makes macOS show a modal "Keychain Not Found" dialog for "cursor-user"."""
    import subprocess
    import sys

    from harness import cursor_cli_auth
    from pmharness.drivers.cursor_cli import keychain_missing_reason

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    reason = keychain_missing_reason()
    assert reason and "Library/Keychains" in reason

    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or None)
    monkeypatch.setattr(cursor_cli_auth, "resolve_agent_binary", lambda: "/fake/agent")
    with pytest.raises(FileNotFoundError):
        cursor_cli_auth._run_agent(["models"])
    assert cursor_cli_auth.list_models(live=True) == cursor_cli_auth.list_models()
    assert calls == []

    (tmp_path / "Library" / "Keychains").mkdir(parents=True)
    assert keychain_missing_reason() is None
