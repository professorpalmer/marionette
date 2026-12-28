from __future__ import annotations

"""Provider faults that got the wrong class: throttle, relay cut, no memory."""

import io
import json
from unittest.mock import patch

import pytest

from pmharness.drivers import error_classifier
from pmharness.drivers.error_classifier import ErrorClass, classify, parse_retry_after
from pmharness.drivers.gemini import GeminiDriver

_BEDROCK_THROTTLE = "throttlingException: Too many tokens, please wait before trying again."



@pytest.mark.parametrize(
    "text",
    [
        "IncompleteRead(0 bytes read)",
        "RuntimeError('Connection closed')",
        "other side closed",
        "socket hang up",
        "BrokenPipeError(32, 'Broken pipe')",
        "upstream connect error or disconnect/reset before headers",
        "failed to connect to upstream",
        "upstream_error: upstream SSE stream failed",
        "upstream_stream_read_error",
        "The stream was interrupted",
    ],
)
def test_a_cut_connection_with_no_status_is_retryable(text):
    assert classify(None, text) == ErrorClass.RETRYABLE



@pytest.mark.parametrize(
    "text,seconds",
    [
        ("Rate limited. Retry after 5 minutes.", 300.0),
        ("retry after 2 hours", 7200.0),
        ("retry-after: 500ms", 0.5),
        ("Please try again in 1m30s.", 90.0),
        ("try again in 2 hours and 5 minutes", 7500.0),
        ("retry-after: 12", 12.0),
        ("retry after 12.", 12.0),
        ("try again in 8s", 8.0),
        ("retry after 3 seconds", 3.0),
        ("the limit resets in 20 seconds", 20.0),
        ("try again in 1 day", 86400.0),
        ("retry after 1d 2h", 93600.0),
    ],
)
def test_a_wait_in_the_body_is_read_with_its_unit(text, seconds):
    assert parse_retry_after(text) == pytest.approx(seconds)



def _driver(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    return GeminiDriver("gemini-3.5-flash", "gemini-3.5-flash", sleep=lambda _s: None)


def _json(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def _sse(chunks):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    return io.BytesIO(body.encode("utf-8"))


def _stop(reason, parts=None):
    cand = {"finishReason": reason}
    if parts is not None:
        cand["content"] = {"parts": parts, "role": "model"}
    return {"candidates": [cand], "usageMetadata": {"promptTokenCount": 5}}


_GOOD = _stop("STOP", [{"text": "hi"}])
_CALLS = [
    pytest.param(lambda d: d.chat([{"role": "user", "content": "x"}]), _json, id="chat"),
    pytest.param(lambda d: d.complete("x"), _json, id="complete"),
    pytest.param(
        lambda d: d.chat_stream([{"role": "user", "content": "x"}]),
        lambda payload: _sse([payload]), id="stream",
    ),
]


@pytest.mark.parametrize(
    "status,text,expected",
    [
        (401, 'authentication failed (status=503): {"error":"Too many concurrent requests"}',
         ErrorClass.RATE_LIMIT),
        (403, "upstream returned 429 Too Many Requests", ErrorClass.RATE_LIMIT),
        (401, '{"error":{"message":"Too many concurrent requests"}}', ErrorClass.RATE_LIMIT),
        (401, "upstream error: 502 Bad Gateway", ErrorClass.RETRYABLE),
        (403, "auth service unavailable (status=500)", ErrorClass.RETRYABLE),
        (401, "upstream responded with status code 504", ErrorClass.RETRYABLE),
        (401, '{"error":"upstream failure","status": "503"}', ErrorClass.RETRYABLE),
        (403, '{"message":"{\\"status_code\\": \\"429\\"}"}', ErrorClass.RATE_LIMIT),
    ],
)
def test_a_401_or_403_that_wraps_an_upstream_fault_is_transient(status, text, expected):
    message = "HTTP %d: %s" % (status, text)
    assert classify(status, message) == expected
    assert error_classifier.key_scoped_failure(status, message) is False



@pytest.mark.parametrize("call,encode", _CALLS)
def test_a_malformed_response_stop_each_time_ends_as_an_error(monkeypatch, call, encode):
    d = _driver(monkeypatch)
    sent = []

    def fake(req, timeout=None):
        sent.append(req)
        return encode(_stop("MALFORMED_RESPONSE"))

    with patch("urllib.request.urlopen", side_effect=fake):
        resp = call(d)
    assert len(sent) == 4
    assert "MALFORMED_RESPONSE" in resp.error
    assert resp.meta["error_class"] == "retryable"



@pytest.mark.parametrize("call,encode", _CALLS)
def test_a_reply_that_holds_only_an_error_object_is_an_error(monkeypatch, call, encode):
    d = _driver(monkeypatch)
    payload = {"error": {"code": 400, "message": "upstream refused the request"}}
    sent = []

    def fake(req, timeout=None):
        sent.append(req)
        return encode(payload)

    with patch("urllib.request.urlopen", side_effect=fake):
        resp = call(d)
    assert len(sent) == 1
    assert resp.error == "HTTP 400: upstream refused the request"
    assert resp.text == ""


@pytest.mark.parametrize("call,encode", _CALLS)
def test_the_thinking_tokens_count_as_output_tokens(monkeypatch, call, encode):
    d = _driver(monkeypatch)
    payload = dict(_GOOD, usageMetadata={
        "promptTokenCount": 5, "candidatesTokenCount": 3, "thoughtsTokenCount": 40,
    })
    with patch("urllib.request.urlopen", side_effect=lambda req, timeout=None: encode(payload)):
        resp = call(d)
    assert resp.tokens_out == 43
    assert resp.tokens_in == 5


# A cap on images or on request bytes. Before, these were FATAL: the turn
# ended, and the same history images failed the next turn too.
_MEDIA_OR_SIZE_LIMITS = [
    "Invalid data for image - reason too many images in request (max 32)",
    '{"type":"error","error":{"type":"invalid_request_error",'
    '"message":"messages: too many total images in request (max 100)"}}',
    "Too many images in request: 35 > 30",
    "[invalid_request_error] request contains 52 images, exceeding the maximum of 50 allowed per request",
    "Total number of images exceeds the maximum allowed of 20.",
    "[invalid_parameter] Image count exceeds limit: 101 (max: 100)",
    "Exceeded maximum number of images (50) allowed in the request.",
    "The request failed because the number of the input image (54) exceeds the limit (50).",
    "At most 8 image(s) may be provided in one prompt.",
    "Too many PDFs in request: 6 > 3",
    "RequestSize(bytes): 34021227, Limit(bytes): 33554432",
    "request body too large, must be less than 20MB",
    "Request size exceeds the limit of 32MB",
    "decoded body exceeds 50331648 bytes",
    "The message size (31457999 bytes) exceeds 30.000MB limit.",
    "Request rejected: make sure your payload is below 4194304 bytes",
]



def test_a_media_cap_goes_to_the_emergency_compaction_that_drops_history_images():
    from harness.send_loop import PROVIDER_ATTEMPT_RETRY, iter_provider_attempt_recovery
    from pmharness.drivers.openai_compat import DriverResponse

    class Session:
        def __init__(self):
            self._history = [{"role": "user", "content": "x" * 4000}]
            self.compactions = []

        def _maybe_compact_history(self, force=False, emergency=False):
            self.compactions.append((force, emergency))
            self._history = [{"role": "user", "content": "short"}]
            return iter(())

    session = Session()
    resp = DriverResponse(text="", error="HTTP 400: Too many images in request: 35 > 30")
    gen = iter_provider_attempt_recovery(session, resp, 0, None)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        outcome = stop.value
    assert session.compactions == [(True, True)]
    assert outcome == PROVIDER_ATTEMPT_RETRY
