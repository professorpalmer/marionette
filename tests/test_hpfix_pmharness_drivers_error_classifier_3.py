"""Anthropic answers an empty credit balance with HTTP 400: that is a used-up quota."""

from __future__ import annotations

from pmharness.drivers.error_classifier import ErrorClass, classify

ANTHROPIC_CREDIT = "Your credit balance is too low to access the Anthropic API."
ANTHROPIC_CREDIT_JSON = (
    '{"type":"error","error":{"type":"invalid_request_error","message":'
    '"Your credit balance is too low to access the Anthropic API. Please go to '
    'Plans & Billing to upgrade or purchase credits."}}'
)


def test_400_credit_balance_is_quota():
    assert classify(400, ANTHROPIC_CREDIT) is ErrorClass.QUOTA
    assert classify(400, ANTHROPIC_CREDIT_JSON) is ErrorClass.QUOTA
