"""A key that the provider refuses for its account moves the pool to the next key.

Live case 2026-11-22: the first OpenCode Go key got HTTP 403 "An active
OpenCode Go subscription is required". The pool did not rotate on 403, so two
new keys behind it never got a request, and each turn failed.
"""

from __future__ import annotations

import io
import json
import os
import urllib.error
import urllib.request

import pytest

from harness import accounts
from harness import credential_pool as cp
from harness import keys as keys_mod
from harness.api import providers as api
from pmharness.drivers.openai_compat import OpenAICompatDriver

NO_SUBSCRIPTION = json.dumps({"error": {
    "type": "permission_error",
    "message": "An active OpenCode Go subscription is required to use OpenCode Go models.",
}})


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    for name in ("OPENCODE_GO_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    stored: dict = {}
    monkeypatch.setattr(keys_mod, "_read_keys", lambda: dict(stored))
    monkeypatch.setattr(keys_mod, "_write_keys",
                        lambda k: (stored.clear(), stored.update(k)))
    monkeypatch.setattr(keys_mod, "get_disconnected", lambda: set())
    monkeypatch.setattr(keys_mod, "unmark_disconnected", lambda reach: None)
    cp.clear_pools_for_tests()
    accounts.clear_checks_for_tests()
    yield stored
    cp.clear_pools_for_tests()
    accounts.clear_checks_for_tests()


class _HTTPError(urllib.error.HTTPError):
    def __init__(self, code: int, body: str):
        super().__init__("https://example.test/v1/chat/completions", code, "err",
                         hdrs=None, fp=io.BytesIO(body.encode("utf-8")))


class _Ok:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps({
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }).encode("utf-8")


def _go_driver() -> OpenAICompatDriver:
    return OpenAICompatDriver(name="go", model="deepseek-v4.1-flash",
                              base_url="https://example.test/v1",
                              api_key_env="OPENCODE_GO_API_KEY")



def test_driver_moves_to_the_next_key_on_a_no_subscription_403(state, monkeypatch):
    dead = cp.add_api_key("opencode-go", "sk-dead-aaaaaaaaaaaa")
    good = cp.add_api_key("opencode-go", "sk-good-bbbbbbbbbbbb")
    driver = _go_driver()
    sent = []

    def fake_urlopen(req, timeout=None):
        auth = req.get_header("Authorization") or ""
        sent.append(auth)
        if dead.access_token in auth:
            raise _HTTPError(403, NO_SUBSCRIPTION)
        return _Ok()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    first = driver.complete("ping")
    second = _go_driver().complete("ping")

    assert first.error is None and first.text == "hi"
    assert second.error is None
    # One refused request, then the good key. The next turn starts on the good key.
    assert [dead.access_token in a for a in sent] == [True, False, False]
    assert dead.last_status == cp.STATUS_EXHAUSTED and dead.last_error_code == 403
    assert good.last_status == cp.STATUS_OK



def test_removing_the_last_key_does_not_bring_it_back(state):
    keys_mod.set_api_key("opencode-go", "sk-only-aaaaaaaaaaa")
    only = cp.resolve_entry("opencode-go")

    assert cp.remove_entry("opencode-go", only.id)
    cp.clear_pools_for_tests()  # a restart loads the pool from disk again

    assert "opencode-go" not in state
    assert cp.load_pool("opencode-go").entries() == []
    assert not os.environ.get("OPENCODE_GO_API_KEY")



def test_the_go_check_sends_a_chat_request_because_models_accepts_a_dead_account(state, monkeypatch):
    seen = []

    def fake_http(url, headers, body=None):
        seen.append((url, body))
        return 403, "An active OpenCode Go subscription is required to use OpenCode Go models."

    monkeypatch.setattr(accounts, "_http_status", fake_http)

    status, _ = accounts._probe_request(accounts.find_provider("opencode-go"), "sk-any-aaaaaaaaaaaaa")

    assert status == 403
    url, body = seen[0]
    assert url.endswith("/chat/completions")
    assert body["max_tokens"] == 1 and body["messages"]


def test_one_more_key_through_the_api_goes_last_and_keeps_the_key_file(state):
    from types import SimpleNamespace


    svc = SimpleNamespace(diag=lambda *a, **k: None)
    code, first = api.post_auth_pools_add(
        {"provider": "opencode-go", "api_key": "sk-one-aaaaaaaaaaaa"}, svc)
    code2, second = api.post_auth_pools_add(
        {"provider": "opencode-go", "api_key": "sk-two-bbbbbbbbbbbb", "label": "spare"}, svc)

    assert (code, code2) == (200, 200)
    assert state["opencode-go"] == "sk-one-aaaaaaaaaaaa"
    assert [e["first"] for e in second["entries"]] == [True, False]
    assert second["entries"][1]["label"] == "spare"
    assert second["name"] == "OpenCode Go"


def test_the_pool_listing_names_the_providers_that_take_one_more_key(state):

    code, listing = api.get_auth_pools()

    assert code == 200
    takes = {row["provider"]: row["name"] for row in listing["key_providers"]}
    assert takes["opencode-go"] == "OpenCode Go"
    assert "openrouter" in takes and takes["cursor"] == "Cursor API key"
    # Sign-in only, or a pool that no account row reads.
    assert "openai-codex" not in takes and "gemini" not in takes


def test_the_check_route_returns_the_answer_and_the_pool(state, monkeypatch):

    dead = cp.add_api_key("opencode-go", "sk-dead-aaaaaaaaaaaa")
    monkeypatch.setattr(accounts, "_probe_request", lambda provider, token: (403, "no plan"))

    code, reply = api.post_auth_pools_check({"provider": "opencode-go", "entry_id": dead.id})

    assert code == 200 and reply["ok"] is True
    assert reply["check"] == {**reply["check"], "ok": False, "status": 403, "message": "no plan"}
    assert reply["entries"][0]["usable"] is False
    assert api.post_auth_pools_check({"provider": "opencode-go"})[0] == 400


# Findings of the release audit of this change (hpf, 2026-11-23).



def test_removing_a_sign_in_gives_the_shared_env_var_to_the_key_pool(state, monkeypatch):
    for name in ("XAI_API_KEY", "XAI_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    cp.add_api_key("xai", "xai-key-aaaaaaaaaaaa")
    entry = cp.add_oauth_entry("xai-oauth", access_token="tok-oauth-1234567890",
                               refresh_token="r")
    assert os.environ["XAI_API_KEY"] == "tok-oauth-1234567890"

    assert cp.remove_entry("xai-oauth", entry.id)

    assert os.environ["XAI_API_KEY"] == "xai-key-aaaaaaaaaaaa"


def test_a_forgotten_key_leaves_the_legacy_key_file_too(tmp_path, monkeypatch):
    legacy = tmp_path / "keys.json"
    legacy.write_text(json.dumps({"openrouter": "sk-or-abc", "zai": "zai-keep"}),
                      encoding="utf-8")
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(keys_mod, "legacy_keys_file_path", lambda: str(legacy))

    keys_mod.forget_stored_key("openrouter", "sk-or-abc")

    assert keys_mod._read_keys() == {"zai": "zai-keep"}
    assert json.loads(legacy.read_text(encoding="utf-8")) == {"zai": "zai-keep"}



def test_a_refused_codex_sign_in_is_a_check_result(state, monkeypatch):
    cp.add_oauth_entry("openai-codex", access_token="codex-access",
                       refresh_token="codex-refresh", label="a@example.com")

    def refuse(req, timeout=None):
        raise _HTTPError(401, json.dumps({"error": {"message": "token expired"}}))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    check = accounts.probe_account("openai-codex")["row"]["check"]

    assert (check["ok"], check["status"], check["message"]) == (False, 401, "token expired")
