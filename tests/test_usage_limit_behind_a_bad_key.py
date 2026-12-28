"""A used-up plan is named, also when a bad key of the pool gives the last error.

Live case 2026-12-27: the good OpenCode Go key reached its weekly limit, the
pool went on to an older key with no plan, and the turn said "rejected the API
key (authentication failed). Add a new key". No new key was necessary.
"""
from __future__ import annotations

import json
import time
import urllib.request

import pytest

from harness import accounts
from harness import credential_pool as cp
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from tests.test_pool_key_order_and_403 import NO_SUBSCRIPTION, _go_driver, _HTTPError, state  # noqa: F401

# The body and header of the Go gateway (anomalyco/opencode, session-error.test.ts).
GO_LIMIT = json.dumps({
    "type": "error",
    "error": {"type": "GoUsageLimitError", "message": "Go usage limit exceeded"},
    "metadata": {"workspace": "wrk_x", "limitName": "weekly"},
})
MODEL = "kimi-k3.2-flash"


def _session(tmp_path):
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path / "s")))
    s.config.driver = f"opencode-go:{MODEL}"
    return s



@pytest.mark.parametrize("last", [(401, "Invalid API key."), (403, NO_SUBSCRIPTION)])
def test_the_turn_names_the_limit_and_not_the_bad_key(state, tmp_path, monkeypatch, last):
    cp.add_api_key("opencode-go", "sk-good-1111111111", label="new")
    cp.add_api_key("opencode-go", "sk-old-22222222222", label="old")

    def fake_urlopen(req, timeout=None):
        if "sk-good" in req.get_header("Authorization"):
            raise _HTTPError(429, GO_LIMIT)
        raise _HTTPError(*last)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    session = _session(tmp_path)
    # The second turn starts with the good key at rest already.
    for _ in range(2):
        text = session._humanize_pilot_error(_go_driver().complete("hi").error)
        assert "OpenCode Go reached its weekly usage limit" in text
        assert "rejected" not in text and "Add a new key" not in text



def test_a_rate_limited_key_in_front_of_a_bad_key_is_named(state, tmp_path):
    good = cp.add_api_key("opencode-go", "sk-good-1111111111", label="new")
    cp.report_failure("opencode-go", good.id, status_code=429, message="Too many requests", model=MODEL,
                      retry_after=120)
    text = _session(tmp_path)._humanize_pilot_error("HTTP 401: Invalid API key.")
    assert "rate-limiting" in text and "Try again at" in text


def test_the_accounts_row_shows_the_limit_before_the_bad_key(state):
    bad = cp.add_api_key("opencode-go", "sk-old-22222222222", label="old")
    good = cp.add_api_key("opencode-go", "sk-good-1111111111", label="new")
    cp.report_failure("opencode-go", bad.id, status_code=401, message="Invalid API key.")
    cp.report_failure("opencode-go", good.id, status_code=429, message=GO_LIMIT)
    row = accounts.account_row(accounts.find_provider("opencode-go"))
    assert (row.state, row.action) == ("limited", "")
