"""Faults of keys, sign-ins and the platform lock that the Blood port found."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from harness import (
    claude_cli_auth, credential_pool as cp, cursor_cli_auth, keys, oauth_anthropic as oa,
    oauth_codex, oauth_nous, oauth_xai, platform_config, secure_files,
)
from harness.api.platform import PlatformServices, post_bedrock, post_platform

OLD, NEW = "sk-ant-oat01-old", "sk-ant-oat01-new"
HOUR_MS = 3_600_000
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX only")


def _now_ms() -> int:
    return int(time.time() * 1000)


@pytest.fixture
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
    monkeypatch.setattr("harness.auto_registry.sync_agentic_registry_safe", lambda: None)
    for name in (*keys.BEDROCK_ENV_FIELDS, "ANTHROPIC_API_KEY", "ANTHROPIC_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    cp.clear_pools_for_tests()
    yield root
    cp.clear_pools_for_tests()


def _write(path, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data)
    path.write_text(text, encoding="utf-8")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _copies(folder, name):
    return [p.read_text(encoding="utf-8") for p in folder.glob(name + ".unreadable-*")]


def _sign_in(**kw):
    fields = {"access_token": OLD, "refresh_token": "rt-1", "label": "a",
              "expires_at_ms": _now_ms() - 1000}
    return cp.add_oauth_entry("anthropic", **{**fields, **kw})


def _token_server(monkeypatch, *replies):
    """Each request to the token server takes the next raw reply. Returns the bodies."""
    sent, left = [], list(replies)

    def urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        return io.BytesIO(left.pop(0).encode("utf-8"))

    monkeypatch.setattr(oa.urllib.request, "urlopen", urlopen)
    return sent


def _edit_disk(home, change) -> None:
    """Another process changes the pool file."""
    store = _read(home / "state" / "auth_pool.json")
    change(store)
    _write(home / "state" / "auth_pool.json", store)


# -- the renewal of a sign-in ---------------------------------------------

@pytest.mark.parametrize("odd", ['"x"', "[1]", "1e999", "-5"])
def test_an_odd_lifetime_does_not_lose_the_new_token(home, monkeypatch, odd):
    _token_server(monkeypatch, '{"access_token": "%s", "refresh_token": "rt-2", "expires_in": %s}' % (NEW, odd))
    entry = _sign_in()

    assert cp.resolve_entry("anthropic").runtime_token == NEW

    assert entry.refresh_token == "rt-2"
    assert entry.expires_at_ms > _now_ms() + HOUR_MS // 2


def test_a_first_sign_in_with_an_odd_lifetime_is_saved(home, monkeypatch):
    _token_server(monkeypatch, "[]", '{"access_token": "%s", "refresh_token": "rt", "expires_in": "x"}' % NEW)
    sid = oa.start_anthropic_pkce_login()["session_id"]
    assert oa.complete_anthropic_pkce_login(sid, "code")["status"] == "done"
    assert cp.peek_token("anthropic") == NEW


@pytest.mark.parametrize("module, poll, session", [
    (oauth_nous, oauth_nous.poll_nous_device_login, {"portal": "https://portal.invalid"}),
    (oauth_xai, oauth_xai.poll_xai_device_login, {"token_endpoint": "https://token.invalid"}),
    (oauth_codex, oauth_codex.poll_codex_device_login, {"device_auth_id": "d"}),
])
def test_a_device_sign_in_with_an_endless_lifetime_is_saved(home, monkeypatch, module, poll, session):
    for name in ("NOUS_API_KEY", "XAI_API_KEY", "XAI_OAUTH_TOKEN", "OPENAI_CODEX_TOKEN"):
        monkeypatch.setenv(name, "")
    reply = {"access_token": "tok-1234567890", "expires_in": float("inf"),
             "authorization_code": "c", "code_verifier": "v"}
    http = "_http_json" if module is oauth_codex else "_http_form"
    monkeypatch.setattr(module, http, lambda *a, **k: (200, reply))
    monkeypatch.setitem(module._pending, "s", {
        "status": "pending", "started_at": time.time(), "expires_in": 900,
        "device_code": "d", "user_code": "u", **session})
    assert poll("s")["status"] == "done"


def test_a_list_from_the_token_server_goes_to_the_second_address(home, monkeypatch):
    sent = _token_server(monkeypatch, "[]", '{"access_token": "%s", "expires_in": 60}' % NEW)
    assert oa.refresh_anthropic_tokens("rt-1")["access_token"] == NEW
    assert len(sent) == 2


def test_a_provider_that_refuses_each_new_token_ends_the_renewals(home, monkeypatch):
    spent = []

    def refresh(token):
        spent.append(token)
        return {"access_token": f"{NEW}-{len(spent)}", "refresh_token": "rt", "expires_in": 3600}

    monkeypatch.setattr(oa, "refresh_anthropic_tokens", refresh)
    entry = _sign_in(expires_at_ms=_now_ms() + HOUR_MS)
    cp.add_api_key("anthropic", "sk-ant-api03-second-key")

    for _ in range(20):
        token = cp.report_failure("anthropic", entry.id, status_code=401, message="no")
        if token == "sk-ant-api03-second-key":
            break

    assert token == "sk-ant-api03-second-key"
    assert len(spent) == 1


def test_calls_that_run_at_the_same_time_share_one_renewal(home, monkeypatch):
    spent = []

    def refresh(token):
        spent.append(token)
        return {"access_token": NEW, "refresh_token": "rt-2", "expires_in": 3600}

    monkeypatch.setattr(oa, "refresh_anthropic_tokens", refresh)
    entry = _sign_in(expires_at_ms=_now_ms() + HOUR_MS)
    all_have_the_old_token = threading.Barrier(5)

    def call(_):
        assert cp.resolve_entry("anthropic").runtime_token == OLD
        all_have_the_old_token.wait(10)
        return cp.report_failure("anthropic", entry.id, status_code=401, message="revoked")

    with ThreadPoolExecutor(5) as threads:
        assert list(threads.map(call, range(5))) == [NEW] * 5
    assert spent == ["rt-1"]
    assert cp.has_healthy_credential("anthropic")


def test_a_save_that_failed_is_done_with_the_next_request(home, monkeypatch):
    monkeypatch.setattr(oa, "refresh_anthropic_tokens",
                        lambda t: {"access_token": NEW, "refresh_token": "rt-2", "expires_in": 3600})
    _sign_in()
    pool_file = home / "state" / "auth_pool.json"

    def no_disk(src, dst):
        raise OSError("no space")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", no_disk)
        assert cp.resolve_entry("anthropic").runtime_token == NEW
    assert _read(pool_file)["pools"]["anthropic"][0]["refresh_token"] == "rt-1"

    cp.resolve_entry("anthropic")
    assert _read(pool_file)["pools"]["anthropic"][0]["refresh_token"] == "rt-2"


# -- two processes and one pool file --------------------------------------

def _renewed_elsewhere(expires_at_ms):
    def change(store):
        store["pools"]["anthropic"][0].update(
            access_token=NEW, refresh_token="rt-2", expires_at_ms=expires_at_ms)
    return change


def test_a_save_keeps_the_newer_token_of_another_process(home, monkeypatch):
    entry = _sign_in()
    monkeypatch.setenv("ANTHROPIC_API_KEY", OLD)
    _edit_disk(home, _renewed_elsewhere(_now_ms() + HOUR_MS))

    cp.add_api_key("openai", "sk-openai-1234567890")

    stored = _read(home / "state" / "auth_pool.json")["pools"]["anthropic"][0]
    assert (stored["access_token"], stored["refresh_token"]) == (NEW, "rt-2")
    assert entry.runtime_token == NEW
    assert os.environ["ANTHROPIC_API_KEY"] == NEW


def test_a_renewal_with_a_short_life_is_the_newer_token_for_all(home, monkeypatch):
    monkeypatch.setattr(oa, "refresh_anthropic_tokens",
                        lambda t: {"access_token": NEW, "refresh_token": "rt-2", "expires_in": 60})
    entry = _sign_in(expires_at_ms=_now_ms() + 8 * HOUR_MS)
    other_process = cp.PooledCredential.from_store_dict("anthropic", entry.to_store_dict())

    assert cp.report_failure("anthropic", entry.id, status_code=401, message="revoked") == NEW
    pool_file = home / "state" / "auth_pool.json"
    assert _read(pool_file)["pools"]["anthropic"][0]["refresh_token"] == "rt-2"

    cp.clear_pools_for_tests()
    cp._pools["anthropic"] = cp.CredentialPool("anthropic", [other_process])
    cp.add_api_key("openai", "sk-openai-1234567890")
    assert _read(pool_file)["pools"]["anthropic"][0]["refresh_token"] == "rt-2"


def test_the_newest_refresh_token_is_spent_when_its_access_token_is_over(home, monkeypatch):
    spent = []

    def refresh(token):
        spent.append(token)
        if token != "rt-2":
            raise oa.RefreshTokenRejected("HTTP 400")
        return {"access_token": "sk-ant-oat01-third", "refresh_token": "rt-3", "expires_in": 3600}

    monkeypatch.setattr(oa, "refresh_anthropic_tokens", refresh)
    _sign_in(expires_at_ms=_now_ms() - HOUR_MS)
    _edit_disk(home, _renewed_elsewhere(_now_ms() - 1000))

    assert cp.resolve_entry("anthropic").runtime_token == "sk-ant-oat01-third"
    assert spent == ["rt-2"]


def test_a_removed_key_stays_removed_when_another_process_saves(home):
    entry = cp.add_api_key("openai", "sk-openai-1234567890")
    pool_file = home / "state" / "auth_pool.json"
    other_process = cp._pools["openai"]
    cp.clear_pools_for_tests()
    assert cp.remove_entry("openai", entry.id)
    cp.clear_pools_for_tests()

    # The other process still has the key in its memory, and saves.
    cp._pools["openai"] = other_process
    cp.add_api_key("groq", "gsk-1234567890")

    assert _read(pool_file)["pools"]["openai"] == []
    assert other_process.entries() == []


# -- what the pool file shows ---------------------------------------------

@posix_only
def test_the_pool_file_and_the_kept_copy_are_private_from_the_first_byte(home, monkeypatch):
    # With no chmod after the write, only the mode at the creation counts.
    monkeypatch.setattr(os, "chmod", lambda *a, **k: None)
    old_mask = os.umask(0o022)
    try:
        cp.add_api_key("openai", "sk-openai-1234567890")
        _write(home / "keys.json", '{"openai": "sk-secret",')
        copy = secure_files.keep_unreadable(str(home / "keys.json"))
    finally:
        os.umask(old_mask)
    for path in (str(home / "state" / "auth_pool.json"), copy):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_the_words_of_a_provider_stay_out_of_the_file_with_encrypted_sessions(home):
    pool_file = home / "state" / "auth_pool.json"
    entry = cp.add_api_key("openai", "sk-openai-1234567890")
    said = "Usage limit reached. Resets in 3h. Your text: my secret"
    cp.report_failure("openai", entry.id, status_code=429, message=said)
    assert "my secret" in pool_file.read_text(encoding="utf-8")

    (home / "state" / "seal").mkdir()
    _write(home / "state" / "seal" / "config.json", {"key_id": "ab", "enabled": True})
    cp.report_failure("openai", entry.id, status_code=429, message=said)

    assert "my secret" not in pool_file.read_text(encoding="utf-8")
    stored = _read(pool_file)["pools"]["openai"][0]["last_error_message"]
    assert cp._exhausted_ttl(429, stored) == 3 * 3600


def test_one_refusal_counts_no_use_of_the_next_key(home):
    first, second, third = [cp.add_api_key("openai", f"sk-openai-{i}-1234567890") for i in range(3)]
    cp.set_strategy("openai", cp.STRATEGY_ROUND_ROBIN)
    assert cp.resolve_entry("openai") is first
    shown = cp.report_failure("openai", first.id, status_code=402, message="pay")
    # As a driver does: it takes the key again after the report.
    assert cp.resolve_entry("openai").runtime_token == shown
    assert second.request_count + third.request_count == 1


# -- Bedrock and stored keys ----------------------------------------------

BEARER = "AWS_BEARER_TOKEN_BEDROCK"


@pytest.mark.parametrize("body", [{"action": "clear"}, {BEARER: ""}])
def test_a_cleared_bedrock_key_does_not_come_back_from_the_old_file(home, body):
    _write(home / "keys.json", {"bedrock": {BEARER: "stub"}, "openai": "sk-stays"})
    assert post_bedrock(body)[0] == 200
    assert "bedrock" not in keys._read_keys()
    assert _read(home / "keys.json") == {"openai": "sk-stays"}


def test_a_cleared_bedrock_key_does_not_come_back_when_bedrock_is_turned_on(home):
    keys.set_bedrock_credentials({BEARER: "stub"})
    keys.snapshot_env_keys()
    keys.clear_bedrock_credentials()
    keys.set_provider_enabled("bedrock", True)
    assert keys.get_bedrock_status()["has_key"] is False


def test_a_cleared_key_and_an_old_sign_in_copy_leave_the_old_file(home):
    _write(home / "keys.json", {"openai": "sk-old-1234567890", "anthropic": OLD})
    keys.clear_api_key("openai")
    assert keys.forget_stored_sign_in_token("anthropic")
    assert keys._read_keys() == {}


# The environment of Windows can hold half of a surrogate pair.
@pytest.mark.parametrize("bad", ["a\0b", pytest.param("a\ud800b", marks=posix_only)])
def test_a_key_that_the_environment_cannot_hold_is_not_saved(home, bad):
    status, reply = post_bedrock({BEARER: bad})
    assert status == 400 and reply["error"]
    with pytest.raises(ValueError):
        keys.set_api_key("openai", bad)
    assert keys._read_keys() == {}
    assert post_bedrock({"AWS_REGION": "us-east-1"})[0] == 200


@pytest.mark.parametrize("bedrock", [{BEARER: "a\0b"}, "a\0b"])
def test_a_saved_key_with_a_nul_does_not_stop_the_start(home, bedrock):
    _write(home / "state" / "keys.json", {
        "bedrock": bedrock, "openai": "a\0b", "groq": "gsk-1234567890"})
    keys.load_api_keys_on_startup("openai")
    assert os.environ["GROQ_API_KEY"] == "gsk-1234567890"
    keys.set_provider_enabled("openai", True)
    assert keys.hydrate_reach_key("openai") is False
    assert "OPENAI_API_KEY" not in os.environ
    assert post_bedrock({"AWS_REGION": "us-east-1"})[0] == 200


# -- damaged choices of the user ------------------------------------------

def test_a_damaged_disconnected_file_is_kept(home):
    damaged = '["openai", "bedrock"'
    _write(home / "state" / "disconnected.json", damaged)
    keys.clear_bedrock_credentials()
    assert _copies(home / "state", "disconnected.json") == [damaged]
    assert keys.get_disconnected() == {"bedrock"}


@pytest.mark.parametrize("text", ['["openai", {}]', '["openai", 1]', '﻿["openai"]'])
def test_a_readable_disconnected_file_keeps_its_names(home, text):
    _write(home / "state" / "disconnected.json", text)
    keys.mark_disconnected("groq")
    assert keys.get_disconnected() == {"openai", "groq"}


def _toggle(path):
    return post_platform({"name": "cursor", "enabled": False}, PlatformServices(
        get_platform_json_path=lambda: str(path),
        write_platform_json_atomic=platform_config.write_platform_config_atomic,
        get_platform_adapters=dict, diag=lambda *a, **k: None))


def test_a_damaged_platform_file_is_kept(home):
    damaged = '{"disabled": ["codex"], '
    _write(home / "platform.json", damaged)
    assert _toggle(home / "platform.json")[0] == 200
    assert _copies(home, "platform.json") == [damaged]


def test_a_platform_file_with_a_byte_order_mark_keeps_its_choices(home):
    path = home / "platform.json"
    _write(path, '﻿{"disabled": ["codex"]}')
    assert platform_config.read_platform_config(str(path)) == {"disabled": ["codex"]}
    assert _toggle(path)[0] == 200
    assert _read(path)["disabled"] == ["codex", "cursor"]


# -- the programs of the vendors ------------------------------------------

@pytest.fixture
def started(home, monkeypatch):
    """The environments of the vendor programs. No program starts."""
    envs = []

    def run(cmd, **kw):
        envs.append(kw.get("env") or dict(os.environ))
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", run)
    monkeypatch.setattr(claude_cli_auth, "resolve_claude_binary", lambda: "/fake/claude")
    monkeypatch.setattr(cursor_cli_auth, "resolve_agent_binary", lambda: "/fake/agent")
    monkeypatch.setattr(cursor_cli_auth, "resolve_agent_exec", lambda _b=None: ["/fake/agent"])
    monkeypatch.setenv("HARNESS_TOKEN", "server-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("CURSOR_API_KEY", "")
    monkeypatch.setenv("CURSOR_CLI_LOGIN", "key_pasted")
    return envs


def test_vendor_programs_get_no_foreign_key(home, started):
    (home.parent / "Library" / "Keychains").mkdir(parents=True)
    claude_cli_auth.start_login()
    claude_cli_auth.logout()
    cursor_cli_auth.start_login()
    cursor_cli_auth.logout()
    assert len(started) == 4
    for env in started:
        assert "HARNESS_TOKEN" not in env and "OPENAI_API_KEY" not in env
        assert env["PATH"] == os.environ["PATH"]
    # The key that the user saved as Cursor CLI counts as a key, so the program gets it.
    assert [env.get("CURSOR_API_KEY") for env in started[2:]] == ["key_pasted"] * 2


def test_cursor_sign_in_does_not_start_without_a_keychain(started, monkeypatch):
    monkeypatch.setattr("sys.platform", "darwin")
    reply = cursor_cli_auth.start_login()
    assert started == []
    assert reply["launched"] is False and "Library/Keychains" in reply["error"]


def test_a_plain_list_of_cursor_models_is_read(monkeypatch):
    monkeypatch.setattr(cursor_cli_auth, "resolve_agent_binary", lambda: "/fake/agent")
    monkeypatch.setattr(cursor_cli_auth, "_run_agent",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, '["composer-9", {"id": "x-1"}]', ""))
    assert cursor_cli_auth.list_models(live=True) == ["composer-9", "x-1"]
