"""A used-up quota often names when it clears. Before, the pool benched the
key for a fixed hour: a 10-minute window waited too long, and a 5-hour plan
window got a failed request each hour.
"""
from __future__ import annotations

import time

import pytest

from harness import credential_pool as cp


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
