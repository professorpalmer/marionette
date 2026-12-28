from pmharness.drivers.base import DriverResponse
from pmharness.drivers.retry import with_retry



def test_with_retry_503_then_success():
    calls = []

    def fn():
        calls.append(1)
        if len(calls) == 1:
            return DriverResponse(text="", error="HTTP 503: overloaded")
        return DriverResponse(text="ok")

    resp = with_retry(fn, sleep=lambda x: None)
    assert len(calls) == 2
    assert resp.text == "ok"
    assert resp.meta.get("retry_attempts") == 2



def test_cancel_interrupts_long_retry_after_sleep():
    calls = []
    cancelled = [False]
    sleeps = []

    def nap(seconds):
        sleeps.append(seconds)
        cancelled[0] = True

    resp = with_retry(
        lambda: calls.append(1) or DriverResponse(
            text="", error="HTTP 429: retry after 45 seconds",
        ),
        sleep=nap,
        is_cancelled=lambda: cancelled[0],
    )
    assert calls == [1]
    assert sleeps == [0.1]
    assert resp.error


def test_with_retry_settles_at_once_when_retry_after_exceeds_cap():
    calls = []
    sleeps = []

    def fn():
        calls.append(1)
        return DriverResponse(text="", error="HTTP 429: rate limited, retry-after: 600")

    resp = with_retry(fn, max_attempts=4, sleep=sleeps.append)
    assert len(calls) == 1
    assert sleeps == []
    assert resp.meta["error_class"] == "rate_limit"
    assert resp.meta["retry_after_seconds"] == 600.0



def _rate_limited_then_ok(n_429):
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        if calls["n"] <= n_429:
            return DriverResponse(text="", error="HTTP 429: RESOURCE_EXHAUSTED")
        return DriverResponse(text="ok")

    return fn, calls


def test_rate_limit_budget_waits_out_a_quota_window(monkeypatch):
    # Vertex AI per-minute token quota: 6 rejections in a row, then success.
    monkeypatch.setenv("HARNESS_RATE_LIMIT_WAIT_SECONDS", "1800")
    fn, calls = _rate_limited_then_ok(6)
    slept = []
    resp = with_retry(fn, sleep=slept.append)
    assert resp.error is None and resp.text == "ok"
    assert calls["n"] == 7
    assert slept == [15.0, 30.0, 60.0, 120.0, 120.0, 120.0]
