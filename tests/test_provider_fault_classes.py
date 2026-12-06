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


@pytest.mark.parametrize("status", [None, 429])
def test_a_token_throttle_is_a_rate_limit_and_not_a_context_overflow(status):
    assert classify(status, _BEDROCK_THROTTLE) == ErrorClass.RATE_LIMIT


def test_a_request_above_the_per_minute_limit_stays_a_context_overflow():
    text = (
        "Request too large for gpt-6 on tokens per min (TPM): Limit 30000, "
        "Requested 45000. Visit the rate limits page."
    )
    assert classify(429, text) == ErrorClass.CONTEXT_OVERFLOW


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


def test_a_cut_connection_text_does_not_change_a_client_error():
    assert classify(400, "connection closed by the validator") == ErrorClass.FATAL


@pytest.mark.parametrize(
    "status,text",
    [
        (500, "model requires more system memory (12.1 GiB) than is available (7.9 GiB)"),
        (500, "CUDA out of memory. Tried to allocate 2.00 GiB"),
        (None, "llama_model_load: failed to allocate buffer"),
        (503, "unable to allocate 4096 MiB for the context"),
    ],
)
def test_a_model_server_with_no_memory_is_not_retried(status, text):
    assert classify(status, text) == ErrorClass.FATAL
    assert not error_classifier.is_retryable(classify(status, text))


def test_a_server_fault_with_other_text_stays_retryable():
    assert classify(500, "internal server error") == ErrorClass.RETRYABLE


def test_the_gemini_retry_delay_is_read_from_the_body():
    body = (
        'HTTP 429: {"error": {"message": "Quota exceeded for metric. Please retry in '
        '34.07s.", "details": [{"retryDelay": "34s"}]}}'
    )
    assert parse_retry_after(body) == 34.07
    assert parse_retry_after('{"details": [{"retryDelay": "12s"}]}') == 12.0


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


@pytest.mark.parametrize("call,encode", _CALLS)
def test_a_malformed_response_stop_with_no_reply_is_sent_again(monkeypatch, call, encode):
    d = _driver(monkeypatch)
    replies = [_stop("MALFORMED_RESPONSE"), _GOOD]
    sent = []

    def fake(req, timeout=None):
        sent.append(req)
        return encode(replies.pop(0))

    with patch("urllib.request.urlopen", side_effect=fake):
        resp = call(d)
    assert len(sent) == 2
    assert resp.error is None
    assert resp.text == "hi"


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


def test_a_malformed_function_call_stop_is_not_sent_again(monkeypatch):
    d = _driver(monkeypatch)
    sent = []

    def fake(req, timeout=None):
        sent.append(req)
        return _json(_stop("MALFORMED_FUNCTION_CALL"))

    with patch("urllib.request.urlopen", side_effect=fake):
        resp = d.chat([{"role": "user", "content": "x"}])
    assert len(sent) == 1
    assert resp.error is None
    assert resp.meta["finish_reason"] == "MALFORMED_FUNCTION_CALL"


def test_a_malformed_response_stop_after_text_keeps_the_text(monkeypatch):
    d = _driver(monkeypatch)
    sent = []

    def fake(req, timeout=None):
        sent.append(req)
        return _sse([
            {"candidates": [{"content": {"parts": [{"text": "part"}], "role": "model"}}]},
            _stop("MALFORMED_RESPONSE"),
        ])

    with patch("urllib.request.urlopen", side_effect=fake):
        resp = d.chat_stream([{"role": "user", "content": "x"}])
    assert len(sent) == 1
    assert resp.error is None
    assert resp.text == "part"
