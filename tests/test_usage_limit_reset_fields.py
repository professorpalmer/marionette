from __future__ import annotations

import json

from pmharness.drivers import error_classifier as ec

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
