"""A used-up quota often names when it clears. Before, the pool benched the
key for a fixed hour: a 10-minute window waited too long, and a 5-hour plan
window got a failed request each hour.
"""
from __future__ import annotations

import datetime
import time

import pytest

from harness import credential_pool as cp
from pmharness.drivers.error_classifier import quota_reset_seconds


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cp.clear_pools_for_tests()
    a = cp.add_api_key("openrouter", "sk-aaa-1111111111", label="a")
    b = cp.add_api_key("openrouter", "sk-bbb-2222222222", label="b")
    clock = [time.time()]
    monkeypatch.setattr(cp.time, "time", lambda: clock[0])
    yield a, b, clock
    cp.clear_pools_for_tests()


def _first():
    return cp.resolve_entry("openrouter", "kimi-k3").access_token


@pytest.mark.parametrize("message,back_after,still_out_at", [
    ("You hit your usage limit. Resets in 10 minutes.", 11 * 60, 9 * 60),
    ("Usage limit reached for this plan. Resets in 5h0m0s", 5 * 3600 + 60, 2 * 3600),
])
def test_quota_bench_follows_the_stated_reset(pool, message, back_after, still_out_at):
    a, b, clock = pool
    start = clock[0]
    cp.report_failure("openrouter", a.id, status_code=429, message=message, model="kimi-k3")
    assert _first() == b.access_token
    clock[0] = start + still_out_at
    assert _first() == b.access_token
    clock[0] = start + back_after
    assert _first() == a.access_token


def test_reset_text_forms():
    now = datetime.datetime(2027, 1, 15, 5, 0, tzinfo=datetime.timezone.utc).timestamp()
    assert quota_reset_seconds("Usage limit reached. Resets in 3h24m21s") == 12261.0
    assert quota_reset_seconds("Try again in 2 hours and 5 minutes.") == 7500.0
    assert quota_reset_seconds("plan limit; resets at 2027-01-15T08:00:00Z", now=now) == 10800.0
    assert quota_reset_seconds("resets in 5s") == 60.0
    assert quota_reset_seconds("try again in 9 days") == 86400.0
    assert quota_reset_seconds("insufficient_quota") is None


def test_reset_clock_time_counts_from_the_mark_not_from_each_check(pool):
    a, b, clock = pool
    start = clock[0]
    when = datetime.datetime.fromtimestamp(start + 10 * 3600, tz=datetime.timezone.utc)
    message = "Plan limit reached; resets at %s" % when.strftime("%Y-%m-%dT%H:%M:%SZ")
    cp.report_failure("openrouter", a.id, status_code=429, message=message, model="kimi-k3")
    clock[0] = start + 6 * 3600
    assert _first() == b.access_token
    clock[0] = start + 10 * 3600 + 60
    assert _first() == a.access_token
