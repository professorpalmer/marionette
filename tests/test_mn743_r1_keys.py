"""Confirmed faults of keys, credential pools and sign-ins (round 1)."""

from __future__ import annotations

import io
import json
import os
import time
import urllib.error
import urllib.request

import pytest

from harness import (
    credential_pool as cp, keys, oauth_codex, oauth_nous,
)
from pmharness.drivers.anthropic import AnthropicDriver

OLD, OLDER = "sk-ant-oat01-old", "sk-ant-oat01-older"
KEY_A, KEY_B = "sk-aaaaaaaaaaaaaaaa", "sk-bbbbbbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A real layout in a scratch HOME: ``.pmharness`` with ``state`` in it."""
    root = tmp_path / ".pmharness"
    (root / "state").mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(root / "state"))
    monkeypatch.setattr(keys, "_KEYS_FILE", str(root / "keys.json"))
    monkeypatch.setattr(keys, "_DISCONNECTED_FILE", str(root / "disconnected.json"))
    monkeypatch.setattr(keys, "_ENV_KEY_CACHE", {})
    env_names = {keys.get_env_var_for_reach(name) for name in keys._PERSISTABLE_ENV_PROVIDERS}
    for name in (*env_names, *keys.BEDROCK_ENV_FIELDS, "ANTHROPIC_TOKEN", "OPENCODE_API_KEY",
                 "HARNESS_KEY_FILE", "HARNESS_INSPECT"):
        # Set first, so the end of the test also removes what the code sets.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    cp.clear_pools_for_tests()
    yield root
    cp.clear_pools_for_tests()


def _write(path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


# -- the sign-in programs --------------------------------------------------


# -- the credential pool ---------------------------------------------------



def test_a_refused_sign_in_that_cannot_renew_leaves_the_env(monkeypatch):
    entry = cp.add_oauth_entry("anthropic", access_token=OLD)
    assert AnthropicDriver("claude", "m")._key() == OLD
    assert cp.report_failure("anthropic", entry.id, status_code=401, message="expired") is None
    with pytest.raises(RuntimeError, match="missing API key"):
        AnthropicDriver("claude", "m")._key()



# -- stored keys -----------------------------------------------------------


def test_a_disconnect_that_is_not_saved_is_an_error(home, monkeypatch):
    def refuse(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(keys.os, "replace", refuse)
    with pytest.raises(OSError):
        keys.mark_disconnected("openai")
    assert list((home / "state").iterdir()) == []


@pytest.mark.parametrize("reach, name, stored", [
    ("openrouter", "OPENROUTER_API_KEY", "sk-or-stored-old"),
    ("bedrock", "AWS_BEARER_TOKEN_BEDROCK", {"AWS_BEARER_TOKEN_BEDROCK": "stored-old"}),
])
def test_the_key_file_wins_over_the_stored_key(home, monkeypatch, reach, name, stored):
    _write(home / "state" / "keys.json", {reach: stored, "groq": "gsk-stored"})
    (home / "live").write_text("live-new\n", encoding="utf-8")
    monkeypatch.setenv("HARNESS_KEY_FILE", str(home / "live"))
    keys.load_api_keys_on_startup(reach)
    assert os.environ[name] == "live-new"
    assert os.environ["GROQ_API_KEY"] == "gsk-stored"



# -- sign-in replies -------------------------------------------------------


class _Reply(io.BytesIO):
    status = 200


@pytest.fixture
def answers(monkeypatch):
    """The bodies of the server, in order. An int makes an empty error reply."""
    bodies = []

    def urlopen(req, **_k):
        body = bodies.pop(0)
        if isinstance(body, int):
            raise urllib.error.HTTPError(req.full_url, body, "refused", {}, io.BytesIO(b""))
        return _Reply(body.encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    for module in (oauth_codex, oauth_nous):
        monkeypatch.setitem(module._pending, "s", {
            "status": "pending", "started_at": time.time(), "expires_in": 900, "user_code": "u",
            "device_code": "d", "device_auth_id": "d", "portal": "https://portal.invalid"})
    return bodies


APPROVED = '{"authorization_code": "c", "code_verifier": "v"}'


@pytest.mark.parametrize("bodies", [["[]"], ["not json"]])
def test_an_odd_reply_to_the_codex_poll_is_an_error_status(answers, bodies):
    answers.extend(bodies)
    assert oauth_codex.poll_codex_device_login("s")["status"] == "error"
    assert oauth_codex._pending["s"]["status"] == "error"


@pytest.mark.parametrize("reply", ['["secret-token"]', '{"access_token": "secret-token"'])
def test_an_odd_reply_to_the_codex_exchange_ends_the_session(answers, reply):
    answers.extend([APPROVED, reply])
    result = oauth_codex.poll_codex_device_login("s")
    assert result["status"] == "error" and "secret-token" not in result["error"]
    # The code is spent: the next poll sends nothing.
    assert oauth_codex.poll_codex_device_login("s")["status"] == "error"



# -- damaged stores --------------------------------------------------------


@pytest.mark.parametrize("reach, name", [
    ("openai", "OPENAI_API_KEY"), ("bedrock", "AWS_BEARER_TOKEN_BEDROCK")])
def test_a_placeholder_key_does_not_come_back_from_the_env_cache(monkeypatch, reach, name):
    monkeypatch.setenv(name, "test-abc123")
    keys.set_provider_enabled(reach, False)
    keys.set_provider_enabled(reach, True)
    assert name not in os.environ


def test_a_real_key_comes_back_when_the_provider_is_turned_on(monkeypatch):
    keys.set_api_key("openai", KEY_A)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-the-shell")
    for reach in ("openai", "deepseek"):
        keys.set_provider_enabled(reach, False)
        keys.set_provider_enabled(reach, True)
    assert os.environ["OPENAI_API_KEY"] == KEY_A
    assert os.environ["DEEPSEEK_API_KEY"] == "sk-from-the-shell"
