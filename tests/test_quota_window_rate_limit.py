from __future__ import annotations

"""A quota on a per-minute or per-second window is a rate limit.

Vertex AI answers a per-minute token quota with 429 "Quota exceeded for
..._tokens_per_minute...". It clears in a minute, so a headless run must
wait it out, and the key must not be benched as a used-up plan. A billing
or per-day quota stays terminal.
"""

from pmharness.drivers.error_classifier import ErrorClass, classify, is_quota_message

VERTEX_MINUTE = (
    'HTTP 429: {"error": {"code": 429, "message": "Quota exceeded for '
    "aiplatform.googleapis.com/generate_content_input_tokens_per_minute_per_base_model "
    'with base model: gemini-4-neon. Please submit a quota increase request.", '
    '"status": "RESOURCE_EXHAUSTED"}}'
)
GEMINI_API_MINUTE = (
    "HTTP 429: You exceeded your current quota. Quota exceeded for metric: "
    "generativelanguage.googleapis.com/generate_content_free_tier_input_token_count, "
    'limit: 250000. "quotaId": "GenerateContentInputTokensPerModelPerMinute-FreeTier". '
    "Please retry in 33s."
)
GEMINI_API_DAY = (
    "HTTP 429: You exceeded your current quota. Quota exceeded for metric: "
    'generativelanguage.googleapis.com/generate_content_free_tier_requests. "quotaId": '
    '"GenerateRequestsPerDayPerProjectPerModel-FreeTier".'
)
OPENAI_BILLING = "HTTP 429: You exceeded your current quota, please check your plan and billing details."


def test_per_minute_quota_is_a_rate_limit():
    for body in (VERTEX_MINUTE, GEMINI_API_MINUTE):
        assert not is_quota_message(body)
        assert classify(429, body) is ErrorClass.RATE_LIMIT
        assert classify(None, body) is not ErrorClass.QUOTA


def test_billing_and_daily_quota_stay_terminal():
    for body in (GEMINI_API_DAY, OPENAI_BILLING):
        assert is_quota_message(body)
        assert classify(429, body) is ErrorClass.QUOTA


def test_request_larger_than_the_minute_limit_still_compacts():
    body = ("HTTP 429: Request too large for gpt-4o in organization org-x on tokens per min (TPM): "
            "Limit 30000, Requested 45000. The input or output tokens must be reduced.")
    assert classify(429, body) is ErrorClass.CONTEXT_OVERFLOW


def test_headless_run_waits_out_a_per_minute_quota(monkeypatch):
    from pmharness.drivers.base import DriverResponse
    from pmharness.drivers.retry import RATE_LIMIT_WAIT_ENV, with_retry

    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, "1800")
    calls, waits = [], []

    def fn():
        calls.append(1)
        if len(calls) <= 6:
            return DriverResponse(text="", error=VERTEX_MINUTE)
        return DriverResponse(text="ok")

    result = with_retry(fn, sleep=waits.append)
    assert result.text == "ok" and not result.error
    assert len(calls) == 7 and sum(waits) > 0
