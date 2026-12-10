"""Anthropic answers an empty credit balance with HTTP 400: that is a used-up quota."""

from __future__ import annotations

from pmharness.drivers.error_classifier import ErrorClass, classify, key_scoped_failure

ANTHROPIC_CREDIT = "Your credit balance is too low to access the Anthropic API."
ANTHROPIC_CREDIT_JSON = (
    '{"type":"error","error":{"type":"invalid_request_error","message":'
    '"Your credit balance is too low to access the Anthropic API. Please go to '
    'Plans & Billing to upgrade or purchase credits."}}'
)


def test_400_credit_balance_is_quota():
    assert classify(400, ANTHROPIC_CREDIT) is ErrorClass.QUOTA
    assert classify(400, ANTHROPIC_CREDIT_JSON) is ErrorClass.QUOTA


def test_400_credit_balance_benches_the_key():
    assert key_scoped_failure(400, ANTHROPIC_CREDIT) is True


def test_plain_400_stays_fatal_and_not_key_scoped():
    assert classify(400, "messages: field required") is ErrorClass.FATAL
    assert key_scoped_failure(400, "messages: field required") is False


def test_400_short_window_quota_stays_fatal():
    body = "Quota exceeded for input_tokens_per_minute"
    assert classify(400, body) is ErrorClass.FATAL
    assert key_scoped_failure(400, body) is False


def test_400_context_overflow_stays_overflow():
    body = "prompt is too long: 210000 tokens > 200000 maximum"
    assert classify(400, body) is ErrorClass.CONTEXT_OVERFLOW
    assert key_scoped_failure(400, body) is False


def test_same_credit_text_on_other_statuses_unchanged():
    assert classify(None, ANTHROPIC_CREDIT) is ErrorClass.QUOTA
    assert classify(429, ANTHROPIC_CREDIT) is ErrorClass.QUOTA
    assert classify(404, ANTHROPIC_CREDIT) is ErrorClass.FATAL
