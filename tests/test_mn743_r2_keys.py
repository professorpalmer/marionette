"""Confirmed faults of keys, credential pools and sign-ins (round 2)."""

from __future__ import annotations

import io
import json
import os
import time
import urllib.error
import urllib.request

import pytest

from harness import credential_pool as cp, keys, oauth_codex, oauth_nous

BEARER = "AWS_BEARER_TOKEN_BEDROCK"
SHELL_KEY = "sk-from-the-shell-1234"


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setenv("HARNESS_STATE_DIR", str(folder))
    monkeypatch.setattr(keys, "_KEYS_FILE", str(tmp_path / "keys.json"))
    monkeypatch.setattr(keys, "_DISCONNECTED_FILE", str(tmp_path / "disconnected.json"))
    monkeypatch.setattr(keys, "_ENV_KEY_CACHE", {})
    env_names = {keys.get_env_var_for_reach(name) for name in keys._PERSISTABLE_ENV_PROVIDERS}
    for name in (*env_names, *keys.BEDROCK_ENV_FIELDS, "ANTHROPIC_MODEL", "OPENCODE_API_KEY",
                 "HARNESS_KEY_FILE", "HARNESS_INSPECT"):
        # Set first, so the end of the test also removes what the code sets.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    cp.clear_pools_for_tests()
    yield folder
    cp.clear_pools_for_tests()


# -- the credential pool ---------------------------------------------------

@pytest.mark.parametrize("head, tail", [
    ("resets in 5 m", "onths"),
    ("try again in 3 d", "ecades"),
    # No valid time in full, but the cut text has one, also without its last word.
    ("resets at 2099-12-03 05:00 +05", ":99"),
])
def test_the_cut_of_a_long_message_makes_no_reset(head, tail):
    message = "x" * (499 - len(head)) + " " + head + tail
    assert cp.quota_reset_seconds(message) is None
    assert cp.quota_reset_seconds(message[:500]) is not None
    entry = cp.add_api_key("openai", SHELL_KEY)
    cp.report_failure("openai", entry.id, status_code=402, message=message)
    assert cp._exhausted_ttl(402, entry.last_error_message) == cp.EXHAUSTED_TTL_DEFAULT
    assert entry.last_error_message.startswith("x" * 400)


# -- stored keys -----------------------------------------------------------

def test_a_bedrock_token_of_the_shell_comes_back_beside_a_stored_region(monkeypatch):
    keys._write_keys({"bedrock": {"AWS_REGION": "eu-west-1"}})
    monkeypatch.setenv(BEARER, SHELL_KEY)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    keys.set_provider_enabled("bedrock", False)
    assert BEARER not in os.environ
    keys.set_provider_enabled("bedrock", True)
    assert os.environ[BEARER] == SHELL_KEY
    assert os.environ["AWS_REGION"] == "eu-west-1"


def test_half_of_a_stored_bedrock_pair_does_not_mix_with_the_pair_of_the_shell(monkeypatch):
    keys._write_keys({"bedrock": {"AWS_ACCESS_KEY_ID": "AKIA-stored"}})
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA-shell")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-shell")
    keys.set_provider_enabled("bedrock", False)
    keys.set_provider_enabled("bedrock", True)
    assert os.environ["AWS_ACCESS_KEY_ID"] == "AKIA-shell"
    assert os.environ["AWS_SECRET_ACCESS_KEY"] == "secret-shell"


def test_a_cleared_bedrock_token_does_not_come_back_beside_a_stored_region():
    keys.set_bedrock_credentials({BEARER: SHELL_KEY, "AWS_REGION": "eu-west-1"})
    keys.snapshot_env_keys()
    keys.set_bedrock_credentials({BEARER: ""})
    keys.set_provider_enabled("bedrock", False)
    keys.set_provider_enabled("bedrock", True)
    assert BEARER not in os.environ
    assert os.environ["AWS_REGION"] == "eu-west-1"


def _start_with_key_file(state, monkeypatch, text):
    (state / "live").write_text(text, encoding="utf-8")
    monkeypatch.setenv("HARNESS_KEY_FILE", str(state / "live"))
    monkeypatch.setenv("OPENAI_API_KEY", SHELL_KEY)
    keys.load_api_keys_on_startup("openai")


def test_a_placeholder_key_file_leaves_the_key_of_the_shell(state, monkeypatch):
    _start_with_key_file(state, monkeypatch, "doctor-fake-token")
    assert os.environ["OPENAI_API_KEY"] == SHELL_KEY


@pytest.mark.parametrize("text", ["", " \n"])
def test_an_empty_key_file_leaves_the_key_of_the_shell(state, monkeypatch, text):
    _start_with_key_file(state, monkeypatch, text)
    assert os.environ["OPENAI_API_KEY"] == SHELL_KEY


# -- sign-in replies -------------------------------------------------------

class _Reply(io.BytesIO):
    status = 200


def _answer(monkeypatch, body, status=200):
    raw = body.encode("utf-8")

    def urlopen(req, **_k):
        if status != 200:
            raise urllib.error.HTTPError(req.full_url, status, "no", {}, io.BytesIO(raw))
        return _Reply(raw)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("body", ["[1, 2]", "null", '"text"'])
def test_a_codex_reply_that_is_no_object_is_a_clear_error(monkeypatch, body):
    _answer(monkeypatch, body)
    with pytest.raises(RuntimeError, match="missing required fields"):
        oauth_codex.start_codex_device_login()


@pytest.fixture
def nous_session(monkeypatch):
    monkeypatch.setitem(oauth_nous._pending, "s", {
        "status": "pending", "started_at": time.time(), "expires_in": 900, "user_code": "u",
        "device_code": "d", "portal": "https://portal.invalid"})


@pytest.mark.parametrize("body", [
    "<html>sign in to the wifi</html>", '{"access_token": "secret-token"'])
def test_a_nous_poll_reply_that_is_not_json_is_an_error_status(monkeypatch, nous_session, body):
    _answer(monkeypatch, body)
    reply = oauth_nous.poll_nous_device_login("s")
    assert reply["status"] == "error" and "not a JSON object" in reply["error"]
    assert "secret-token" not in reply["error"]
    assert oauth_nous._pending["s"]["status"] == "error"


def test_a_nous_refusal_still_shows_its_text(monkeypatch, nous_session):
    _answer(monkeypatch, json.dumps({"error": "slow_down"}), status=400)
    assert oauth_nous.poll_nous_device_login("s")["status"] == "pending"
    _answer(monkeypatch, "portal is down", status=503)
    assert "portal is down" in oauth_nous.poll_nous_device_login("s")["error"]


@pytest.mark.parametrize("body", ["null", "<html></html>"])
def test_a_nous_start_reply_that_is_no_object_is_a_clear_error(monkeypatch, body):
    _answer(monkeypatch, body)
    with pytest.raises(RuntimeError, match="missing device_code"):
        oauth_nous.start_nous_device_login()
