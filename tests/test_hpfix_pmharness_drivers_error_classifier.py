"""A 403 content-policy refusal is not a rejected key."""

from __future__ import annotations

from pmharness.drivers.error_classifier import ErrorClass, classify


def test_a_403_policy_refusal_is_fatal_not_auth():
    msg = "Your request was rejected: violating our usage policy."
    assert classify(403, msg) == ErrorClass.FATAL
    assert classify(403, '{"error":{"code":"content_policy_violation"}}') == ErrorClass.FATAL


def test_a_plain_403_and_401_stay_auth():
    assert classify(403, "Your request was rejected: invalid api key.") == ErrorClass.AUTH
    assert classify(401, "unauthorized") == ErrorClass.AUTH


def test_a_403_upstream_block_stays_retryable():
    assert classify(403, "request blocked by upstream provider") == ErrorClass.RETRYABLE
