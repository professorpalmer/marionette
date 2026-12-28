"""Confirmed faults of keys, credential pools and sign-ins (round 2)."""

from __future__ import annotations

import io
import json
import os
import time
import urllib.error
import urllib.request

import pytest

from harness import credential_pool as cp, keys, oauth_nous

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


# -- stored keys -----------------------------------------------------------


def test_a_cleared_bedrock_token_does_not_come_back_beside_a_stored_region():
    keys.set_bedrock_credentials({BEARER: SHELL_KEY, "AWS_REGION": "eu-west-1"})
    keys.snapshot_env_keys()
    keys.set_bedrock_credentials({BEARER: ""})
    keys.set_provider_enabled("bedrock", False)
    keys.set_provider_enabled("bedrock", True)
    assert BEARER not in os.environ
    assert os.environ["AWS_REGION"] == "eu-west-1"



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



@pytest.fixture
def nous_session(monkeypatch):
    monkeypatch.setitem(oauth_nous._pending, "s", {
        "status": "pending", "started_at": time.time(), "expires_in": 900, "user_code": "u",
        "device_code": "d", "portal": "https://portal.invalid"})



def test_a_nous_refusal_still_shows_its_text(monkeypatch, nous_session):
    _answer(monkeypatch, json.dumps({"error": "slow_down"}), status=400)
    assert oauth_nous.poll_nous_device_login("s")["status"] == "pending"
    _answer(monkeypatch, "portal is down", status=503)
    assert "portal is down" in oauth_nous.poll_nous_device_login("s")["error"]
