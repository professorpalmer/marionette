"""Confirmed faults of round 1: hooks, secret mask, command files, quality gate."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness import child_env, hooks, secret_vault, workspace_hook_trust
from harness.command_store import CommandStore


@pytest.fixture
def hooks_file(tmp_path, monkeypatch):
    path = tmp_path / "hooks.json"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(hooks, "_HOOKS_JSON", str(path))
    return path


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "vault"))
    for name in ("PYPI_TOKEN", "TWINE_PASSWORD", "TWINE_USERNAME"):
        monkeypatch.setenv(name, "")

    def put(*values):
        for value in values:
            secret_vault.put_secret("s1", "pypi", "token", value)
    return put


def _masked(text, size):
    mask = child_env.SubmittedSecretMask()
    return "".join([mask.feed(text[i:i + size]) for i in range(0, len(text), size)]) + mask.finish()


# --- hooks ----------------------------------------------------------------


def test_a_hook_gets_valid_json_of_a_large_context(hooks_file, monkeypatch):
    seen = []
    monkeypatch.setattr(hooks, "evaluate_hook_trust", lambda *_a, **_k: workspace_hook_trust.TRUSTED)
    monkeypatch.setattr(hooks.subprocess, "run", lambda *_a, env, **_k: (
        seen.append(env["PMHARNESS_CONTEXT_JSON"]), SimpleNamespace(returncode=0))[1])
    hooks_file.write_text(json.dumps({"hooks": [
        {"id": "h1", "event": "preRun", "command": ["x"], "enabled": True}]}), encoding="utf-8")
    prompts = ["short", "word " * 5000, "\x01\n" * 20000]
    for prompt in prompts:
        context = {"session_id": "s1", "prompt": prompt}
        assert hooks.run_hooks("preRun", context) == [{"id": "h1", "status": "executed"}]
    hooks.run_hooks("preRun", {"session_id": "s1", "rows": ["x"] * 20000})
    assert max(map(len, seen)) <= hooks._MAX_CONTEXT
    small, large, escaped, rows = map(json.loads, seen)
    assert small == {"session_id": "s1", "prompt": "short"}
    for got, prompt in ((large, prompts[1]), (escaped, prompts[2])):
        assert (got["session_id"], got["truncated"]) == ("s1", True)
        assert got["prompt"] and prompt.startswith(got["prompt"])
    assert len(large["prompt"]) > 15000
    assert rows == {"truncated": True}


# --- secret mask ----------------------------------------------------------

def test_a_part_never_shows_the_rest_of_a_longer_secret(vault):
    vault("abcdefgh", "fghijklmnop")
    # One part, so feed itself decides.
    assert child_env.SubmittedSecretMask().feed("abcdefghijklmnop.") == "abcdeREDACTED."
    for size in range(1, 18):
        assert _masked("abcdefghijklmnop.", size) == "abcdeREDACTED."



# --- command files --------------------------------------------------------

def _command(tmp_path, data):
    (tmp_path / "hello.md").write_bytes(data)
    got = CommandStore(str(tmp_path)).get("hello")
    return got.description, got.body



@pytest.mark.parametrize("raw, shown", [('"', '"'), ("'", "'"), ('""', ""), ('"Hello"', "Hello"), ("\"it'", "\"it'")])
def test_a_description_of_one_quote_stays(tmp_path, raw, shown):
    assert _command(tmp_path, f"description: {raw}\nDo it".encode("utf-8")) == (shown, "Do it")


# --- quality gate ---------------------------------------------------------
