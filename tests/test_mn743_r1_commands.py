"""Confirmed faults of round 1: hooks, secret mask, command files, quality gate."""
from __future__ import annotations

import json
import random
from types import SimpleNamespace

import pytest

from harness import child_env, hooks, quality_gate, secret_vault, workspace_hook_trust
from harness.api import hooks as hooks_api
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

@pytest.mark.parametrize("extra, command", [({}, ["echo", "hi"]), ({"legacy_shell": True}, "echo hi")])
def test_the_reply_of_an_update_shows_the_stored_command(hooks_file, extra, command):
    row = {"id": "h1", "event": "preRun", "command": "echo hi", "enabled": False, **extra}
    hooks_file.write_text(json.dumps({"hooks": [row]}), encoding="utf-8")
    code, reply = hooks_api.post_hooks_update({"id": "h1", "enabled": True}, hooks_api.HooksServices(parse_bool=bool))
    stored = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"][0]
    assert (code, reply) == (200, stored)
    assert (stored["command"], stored["enabled"]) == (command, True)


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


def test_overlapping_secrets_give_the_text_of_mask_secret_values(vault):
    # Each secret overlaps the start of the next, longer one.
    vault("aaaaaaaa", "aabbaabb", "aabbbbaaab", "baaabbabbbab", "bbabaaaaaabbbb")
    rng = random.Random(743)
    values = child_env.SubmittedSecretMask()._values
    for _ in range(1500):
        text = ""
        while len(text) < 40:
            value = rng.choice(values)
            text += rng.choice([value, value[:rng.randrange(len(value))], value[rng.randrange(len(value)):], ".", "ab"])
        want = secret_vault.mask_secret_values(text)
        for size in (1, 3, 7, len(text)):
            assert _masked(text, size) == want, (text, size)


def test_a_repeated_secret_does_not_hold_the_output_back(vault):
    vault("aaaaaaaa", "xyz-0123456789")
    mask = child_env.SubmittedSecretMask()
    assert mask.feed("a" * 800) == "REDACTED" * 100


# --- command files --------------------------------------------------------

def _command(tmp_path, data):
    (tmp_path / "hello.md").write_bytes(data)
    got = CommandStore(str(tmp_path)).get("hello")
    return got.description, got.body


def test_a_command_file_with_a_bom_has_its_description(tmp_path):
    assert _command(tmp_path, b"\xef\xbb\xbfdescription: Hello\nDo it $ARGUMENTS") == ("Hello", "Do it $ARGUMENTS")
    assert _command(tmp_path, b"\xef\xbb\xbfDo it") == ("Do it", "Do it")


@pytest.mark.parametrize("raw, shown", [('"', '"'), ("'", "'"), ('""', ""), ('"Hello"', "Hello"), ("\"it'", "\"it'")])
def test_a_description_of_one_quote_stays(tmp_path, raw, shown):
    assert _command(tmp_path, f"description: {raw}\nDo it".encode("utf-8")) == (shown, "Do it")


# --- quality gate ---------------------------------------------------------

@pytest.fixture
def gates(monkeypatch):
    ran = []

    def run(_cwd, cmd, **_kwargs):
        ran.append(cmd)
        return cmd != "bad", cmd
    monkeypatch.setattr(quality_gate, "run_shell_gate", run)
    monkeypatch.setattr(quality_gate, "workspace_fingerprint", lambda _cwd: str(len(ran)))
    return ran


def test_a_run_of_two_commands_is_one_attempt(gates, tmp_path):
    runner = quality_gate.QualityGateRunner(cmds=["good", "bad"], max_attempts=2)
    got = [runner.run(str(tmp_path)) for _ in range(3)]
    assert [(r.outcome, r.attempts) for r in got] == [("failed", 1), ("budget_halt", 2), ("budget_halt", 2)]
    assert gates == ["good", "bad"] * 2


def test_the_first_failed_run_of_three_commands_asks_for_a_retry(gates, tmp_path):
    session = SimpleNamespace(config=SimpleNamespace(
        repo=str(tmp_path), quality_gate_cmds=["good", "good", "bad"], max_gate_attempts=3))
    result = quality_gate.maybe_run_quality_gates(session, auto_mode=False)
    assert (result.outcome, result.attempts) == ("failed", 1)
    assert session._quality_gate.state.halted is False
