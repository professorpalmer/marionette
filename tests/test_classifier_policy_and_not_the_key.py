"""Provider failures that the old status-first rules read wrong.

- A relay sends a content refusal as HTTP 500 (``sensitive_words_detected``).
  A retry gets the same refusal, so it is terminal, not RETRYABLE.
- OpenCode Go answers a request body over 48 MiB with a 400. Compaction fixes
  it, so it is a context overflow, not a fatal 400.
- A 401 or 403 from a CDN challenge page, a region refusal, or a relay that
  could not reach its upstream is not a bad key. The pool must keep the key.
"""
from __future__ import annotations

import pytest

from pmharness.drivers.error_classifier import ErrorClass, classify, key_scoped_failure


@pytest.mark.parametrize("status,body", [
    (500, '{"error":{"code":"sensitive_words_detected","message":"sensitive words detected, please try again"}}'),
    (500, "Error: cyber_policy - the request was blocked"),
    (400, '{"error":{"code":"moderation_blocked"}}'),
    (None, "finish: PROHIBITED_CONTENT"),
    (429, "DataInspectionFailed: input data may contain inappropriate content"),
])
def test_policy_code_is_terminal_whatever_the_status(status, body):
    assert classify(status, body) == ErrorClass.FATAL
    assert not key_scoped_failure(status, body) or status == 429


def test_opencode_go_body_limit_is_a_context_overflow():
    body = "Upstream request failed: [invalid_request_error] decoded body exceeds 50331648 bytes"
    assert classify(400, body) == ErrorClass.CONTEXT_OVERFLOW


@pytest.mark.parametrize("status,body,cls", [
    (403, "<html><title>Attention Required! | Cloudflare</title>... Cloudflare Ray ID: 8f1</html>",
     ErrorClass.FATAL),
    (403, '{"error":{"code":"unsupported_country_region_territory","message":"Country, region, or territory not supported"}}',
     ErrorClass.FATAL),
    (401, "litellm.AuthenticationError: Authentication Error, All connection attempts failed",
     ErrorClass.RETRYABLE),
])
def test_not_the_key_401_403_does_not_bench_the_key(status, body, cls):
    assert classify(status, body) == cls
    assert key_scoped_failure(status, body) is False


def test_a_real_bad_key_still_moves_the_pool():
    assert classify(401, "Incorrect API key provided") == ErrorClass.AUTH
    assert key_scoped_failure(401, "Incorrect API key provided") is True
    assert key_scoped_failure(403, "An active OpenCode Go subscription is required") is True
    assert key_scoped_failure(403, "You do not have access to this model") is False


@pytest.mark.parametrize("status", [402, 429])
def test_policy_refusal_on_402_or_429_is_not_the_key(status):
    body = '{"error": {"code": "content_policy_violation", "message": "Try again."}}'
    assert not key_scoped_failure(status, body)
    assert key_scoped_failure(status, "rate limit exceeded")
