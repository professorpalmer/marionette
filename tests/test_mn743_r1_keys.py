"""Confirmed faults of keys, credential pools and sign-ins (round 1)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

import pytest

from harness import (
    claude_cli_auth, credential_pool as cp, cursor_cli_auth, keys, oauth_anthropic as oa,
    oauth_codex, oauth_nous, secure_files,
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

@pytest.mark.parametrize("module, command", [
    (claude_cli_auth, "claude auth login"), (cursor_cli_auth, "agent login")])
def test_a_sign_in_program_that_does_not_start_is_an_error(monkeypatch, module, command):
    def refuse(*_a, **_k):
        raise PermissionError("cannot exec")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(claude_cli_auth, "resolve_claude_binary", lambda: "/fake/claude")
    monkeypatch.setattr(cursor_cli_auth, "resolve_agent_binary", lambda: "/fake/agent")
    monkeypatch.setattr(cursor_cli_auth, "resolve_agent_exec", lambda _b=None: ["/fake/agent"])
    monkeypatch.setattr(cursor_cli_auth, "keychain_missing_reason", lambda: "")

    reply = module.start_login()

    assert (reply["ok"], reply["launched"]) == (False, False)
    assert "cannot exec" in reply["error"]
    for text in (reply["error"], reply["hint"]):
        assert command in text and "terminal" in text and "browser" not in text


# -- the credential pool ---------------------------------------------------

@pytest.mark.parametrize("lead", [600, 488])  # 488: the cut leaves "Resets in 2".
def test_a_reset_after_the_cut_of_a_long_message_still_counts(lead):
    entry = cp.add_api_key("openai", KEY_A)
    cp.report_failure("openai", entry.id, status_code=402, message="x" * lead + " Resets in 2h")
    assert cp._exhausted_ttl(402, entry.last_error_message) == 2 * 3600


def _expired_sign_in(monkeypatch):
    def reject(_token):
        raise oa.RefreshTokenRejected("HTTP 400")

    monkeypatch.setattr(oa, "refresh_anthropic_tokens", reject)
    return cp.add_oauth_entry("anthropic", access_token=OLD, refresh_token="rt",
                              expires_at_ms=int(time.time() * 1000) - 1000)


def test_a_sign_in_with_a_refused_refresh_token_is_not_used(monkeypatch):
    entry = _expired_sign_in(monkeypatch)
    keys._write_keys({"anthropic": OLD})
    assert os.environ["ANTHROPIC_API_KEY"] == os.environ["ANTHROPIC_TOKEN"] == OLD
    # The driver reads the env when the pool gives nothing.
    with pytest.raises(RuntimeError, match="missing API key"):
        AnthropicDriver("claude", "m")._key()
    assert entry.last_status == cp.STATUS_DEAD
    assert "ANTHROPIC_TOKEN" not in os.environ
    assert keys._read_keys() == {}


def test_a_dead_sign_in_leaves_another_key_in_the_env(monkeypatch):
    _expired_sign_in(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY_A)
    assert AnthropicDriver("claude", "m")._key() == KEY_A


def test_a_refused_sign_in_that_cannot_renew_leaves_the_env(monkeypatch):
    entry = cp.add_oauth_entry("anthropic", access_token=OLD)
    assert AnthropicDriver("claude", "m")._key() == OLD
    assert cp.report_failure("anthropic", entry.id, status_code=401, message="expired") is None
    with pytest.raises(RuntimeError, match="missing API key"):
        AnthropicDriver("claude", "m")._key()


def test_a_sign_in_that_another_process_found_dead_leaves_the_env(home, monkeypatch):
    entry = _expired_sign_in(monkeypatch)
    pool_file = home / "state" / "auth_pool.json"
    stored = json.loads(pool_file.read_text(encoding="utf-8"))
    stored["pools"]["anthropic"][0].update(
        access_token=OLDER, expires_at_ms=entry.expires_at_ms + 1, last_status=cp.STATUS_DEAD)
    _write(pool_file, stored)
    with pytest.raises(RuntimeError, match="missing API key"):
        AnthropicDriver("claude", "m")._key()


def test_the_next_key_replaces_a_sign_in_with_a_refused_refresh_token(monkeypatch):
    _expired_sign_in(monkeypatch)
    cp.add_api_key("anthropic", KEY_B)
    assert AnthropicDriver("claude", "m")._key() == KEY_B
    assert cp._taken.last[1] == KEY_B
    assert os.environ["ANTHROPIC_API_KEY"] == os.environ["ANTHROPIC_TOKEN"] == KEY_B


@pytest.mark.parametrize("status", [401, 402, 403])
def test_a_failure_does_not_offer_a_key_that_rests_for_the_model(status):
    first, second = cp.add_api_key("openai", KEY_A), cp.add_api_key("openai", KEY_B)
    cp.report_failure("openai", second.id, status_code=429, message="slow down", model="m")
    assert cp.report_failure("openai", first.id, status_code=status, message="no", model="m") is None
    assert cp.resolve_entry("openai", "other").runtime_token == KEY_B


# -- stored keys -----------------------------------------------------------

def test_a_placeholder_key_stays_out_of_the_env_when_the_provider_is_turned_on(home):
    keys.set_api_key("openai", "test-abc123")
    keys.set_provider_enabled("openai", True)
    assert "OPENAI_API_KEY" not in os.environ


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


@pytest.mark.parametrize("state_key, left", [(OLD, {}), ("sk-ant-api03-real", {"anthropic": "sk-ant-api03-real"})])
def test_an_old_sign_in_token_leaves_both_key_files(home, state_key, left):
    _write(home / "state" / "keys.json", {"anthropic": state_key})
    _write(home / "keys.json", {"anthropic": OLDER})
    assert keys.forget_stored_sign_in_token("anthropic") is True
    assert keys._read_keys() == left
    assert keys._read_keys_file(str(home / "keys.json")) == {}


def test_a_cleared_key_leaves_the_pool():
    cp.add_api_key("openai", KEY_B)
    keys.set_api_key("openai", KEY_A)
    keys.clear_api_key("openai")
    assert "OPENAI_API_KEY" not in os.environ
    keys.unmark_disconnected("openai")
    # A key that the user added to the pool stays. "Remove" in the list is for it.
    assert [e.runtime_token for e in cp.load_pool("openai").entries()] == [KEY_B]


def test_a_cleared_key_that_the_pool_took_from_the_env_leaves_the_pool(monkeypatch):
    sign_in = cp.add_oauth_entry("anthropic", access_token=OLD, refresh_token="rt")
    cp.load_pool("anthropic").add_entry(cp.PooledCredential(
        provider="anthropic", id="seeded", label="env", auth_type=cp.AUTH_TYPE_API_KEY,
        source="env:ANTHROPIC_API_KEY", access_token=KEY_A))
    keys.clear_api_key("anthropic")
    assert cp.load_pool("anthropic").entries() == [sign_in]


# -- sign-in replies -------------------------------------------------------

@pytest.mark.parametrize("pasted", ["#{state}", "  #{state}", " ", ""])
def test_a_pasted_value_without_a_code_is_not_sent(monkeypatch, pasted):
    sent = []

    def refuse(req, **_k):
        sent.append(req)
        raise OSError("no network in tests")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    sid = oa.start_anthropic_pkce_login()["session_id"]
    pasted = pasted.format(state=oa._pending[sid]["state"])
    reply = oa.complete_anthropic_pkce_login(sid, pasted)
    assert reply["error"] == "authorization code required"
    assert sent == []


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


@pytest.mark.parametrize("body", [400, 401, 403, "{}", "[]"])
def test_a_refusal_of_nous_without_a_reason_is_an_error(answers, body):
    answers.append(body)
    assert oauth_nous.poll_nous_device_login("s")["status"] == "error"


@pytest.mark.parametrize("reason", ["authorization_pending", "slow_down"])
def test_nous_still_waits_for_the_user(answers, reason):
    answers.append(json.dumps({"error": reason}))
    assert oauth_nous.poll_nous_device_login("s")["status"] == "pending"


# -- damaged stores --------------------------------------------------------

@pytest.mark.parametrize("raw", [b"\xef\xbb\xbf", b"\xef\xbb\xbf \r\n"])
def test_a_store_with_only_a_byte_order_mark_is_empty(home, raw):
    path = home / "store.json"
    path.write_bytes(raw)
    assert secure_files.keep_unreadable(str(path)) == ""
    assert sorted(p.name for p in home.iterdir()) == ["state", "store.json"]
