from __future__ import annotations

import json

from pmharness.drivers import error_classifier as ec
from pmharness.drivers.base import DriverResponse
from pmharness.drivers.retry import with_retry

NOW = 1_800_000_000.0


def _body(**error):
    return "HTTP 429: " + json.dumps({"error": dict({"type": "usage_limit_reached"}, **error)})


def test_codex_usage_limit_resets_at_gives_the_wait(monkeypatch):
    monkeypatch.setattr(ec.time, "time", lambda: NOW)
    msg = _body(message="The usage limit has been reached", plan_type="pro", resets_at=int(NOW + 3600))
    assert ec.classify(429, msg) == ec.ErrorClass.RATE_LIMIT
    assert ec.parse_retry_after(msg) == 3600.0
    assert ec.retry_at_text(msg, now=NOW) == " Try again at 2027-01-15 09:00:00 UTC."


def test_resets_in_seconds_and_millisecond_and_iso_instants(monkeypatch):
    monkeypatch.setattr(ec.time, "time", lambda: NOW)
    assert ec.parse_retry_after(_body(resets_in_seconds=1800)) == 1800.0
    assert ec.parse_retry_after(_body(resets_at=int((NOW + 600) * 1000))) == 600.0
    assert ec.parse_retry_after(_body(reset_at="2027-01-15T09:00:00Z")) == 3600.0


def test_a_bad_field_does_not_hide_a_usable_one(monkeypatch):
    monkeypatch.setattr(ec.time, "time", lambda: NOW)
    assert ec.parse_retry_after(_body(resets_in_seconds=-5, resets_at=int(NOW + 90))) == 90.0
    assert ec.parse_retry_after(_body(reset_at="n/a", resets_at=int(NOW + 90))) == 90.0
    assert ec.parse_retry_after(_body(resets_at=1)) is None
    assert ec.parse_retry_after('{"resets_at": 1e400}') is None


def test_a_stated_retry_after_wins_over_the_reset_field(monkeypatch):
    monkeypatch.setattr(ec.time, "time", lambda: NOW)
    assert ec.parse_retry_after('HTTP 429: retry-after: 12 {"resets_in_seconds": 99}') == 12.0


def test_with_retry_settles_at_once_on_a_long_usage_limit(monkeypatch):
    msg = _body(resets_in_seconds=3 * 3600)
    calls = []

    def call():
        calls.append(1)
        return DriverResponse(text="", error=msg)

    resp = with_retry(call, sleep=lambda s: None)
    assert len(calls) == 1
    assert resp.meta["retry_after_seconds"] == 3 * 3600


def test_a_response_size_cap_is_not_context_overflow():
    for msg in (
        "Response payload too large",
        "Response: body size exceeds 50331648 bytes",
        "Response decoded body exceeds 50331648 bytes",
    ):
        for status in (400, None):
            assert ec.classify(status, msg) == ec.ErrorClass.FATAL, (status, msg)


def test_request_byte_caps_keep_context_overflow():
    for msg in (
        "decoded body exceeds 50331648 bytes",
        "Request payload too large",
        "MCP tool response payload too large",
        "function_response.response payload too large",
    ):
        assert ec.classify(400, msg) == ec.ErrorClass.CONTEXT_OVERFLOW, msg
