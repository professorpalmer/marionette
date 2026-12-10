from __future__ import annotations

"""A per-minute quota in a body with no HTTP status is a rate limit.

A Vertex mid-stream error frame has no numeric code. The quota clears in a
minute, so with_retry must wait it out instead of giving up.
"""

from pmharness.drivers.error_classifier import ErrorClass, classify

VERTEX_MINUTE = "Quota exceeded for aiplatform.googleapis.com/online_prediction_tokens_per_minute"


def test_statusless_per_minute_quota_is_a_rate_limit():
    assert classify(None, VERTEX_MINUTE) is ErrorClass.RATE_LIMIT


def test_statusless_tpm_quota_is_a_rate_limit():
    assert classify(None, "Quota exceeded (TPM) for model gemini-x") is ErrorClass.RATE_LIMIT


def test_same_text_with_429_stays_a_rate_limit():
    assert classify(429, VERTEX_MINUTE) is ErrorClass.RATE_LIMIT


def test_statusless_daily_quota_stays_quota():
    body = "Quota exceeded for aiplatform.googleapis.com/online_prediction_requests_per_day"
    assert classify(None, body) is ErrorClass.QUOTA


def test_statusless_unknown_text_stays_fatal():
    assert classify(None, "tokens per minute counter reset") is ErrorClass.FATAL
