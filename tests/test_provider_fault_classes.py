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


def test_too_many_tokens_per_minute_is_a_rate_limit():
    assert classify(429, "Too many tokens processed per minute") == ErrorClass.RATE_LIMIT
    assert classify(400, "Too many tokens in the prompt") == ErrorClass.CONTEXT_OVERFLOW


@pytest.mark.parametrize("text", [
    "Input too long: model context limit 1048576 tokens exceeded",
    "This text request is too large for the model's configured input limit.",
    "[400001] Input tokens (1185478) exceed the model context limit 1048576",
])
def test_an_opencode_go_overflow_text_is_a_context_overflow(text):
    assert classify(400, text) == ErrorClass.CONTEXT_OVERFLOW


@pytest.mark.parametrize("status", [402, 429])
def test_an_empty_balance_is_a_quota(status):
    assert classify(status, "Insufficient Balance") == ErrorClass.QUOTA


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


@pytest.mark.parametrize("text", [
    "retry after 30 requests", "try again in 5", "rate limit hit", "retry-after: 1,000",
])
def test_a_number_that_is_not_a_wait_gives_no_wait(text):
    assert parse_retry_after(text) is None


def test_a_token_throttle_with_a_client_status_is_a_rate_limit():
    assert classify(400, _BEDROCK_THROTTLE) == ErrorClass.RATE_LIMIT
    bare = "Too many tokens, please wait before trying again."
    assert classify(None, bare) == ErrorClass.RATE_LIMIT


def test_a_throttle_text_does_not_change_an_auth_or_quota_fault():
    assert classify(401, "throttling") == ErrorClass.AUTH
    text = "ThrottlingException: you exceeded your current quota"
    assert classify(429, text) == ErrorClass.QUOTA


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


@pytest.mark.parametrize(
    "status,text",
    [
        (401, "invalid api key"),
        (401, "invalid api key (status=503)"),
        (401, '{"error":{"message":"Incorrect API key provided: sk-...5001","code":"invalid_api_key"}}'),
        (401, "Unauthorized"),
        (401, '{"error":"token expired","request_id":"req_500abc"}'),
        (403, "request id 5031234 forbidden"),
        (403, "You exceeded your current quota. Too many requests."),
    ],
)
def test_a_wrapped_status_does_not_hide_a_rejected_key(status, text):
    assert classify(status, "HTTP %d: %s" % (status, text)) == ErrorClass.AUTH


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


@pytest.mark.parametrize("call,encode", _CALLS)
def test_a_stop_with_null_content_is_an_empty_reply(monkeypatch, call, encode):
    d = _driver(monkeypatch)
    payload = {"candidates": [{"finishReason": "SAFETY", "content": None}]}
    with patch("urllib.request.urlopen", side_effect=lambda req, timeout=None: encode(payload)):
        resp = call(d)
    assert resp.error is None
    assert resp.text == ""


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


@pytest.mark.parametrize("text", _MEDIA_OR_SIZE_LIMITS)
def test_a_cap_on_images_or_request_bytes_is_a_context_overflow(text):
    assert classify(400, text) == ErrorClass.CONTEXT_OVERFLOW


@pytest.mark.parametrize("status,text,expected", [
    (429, "Too many requests", ErrorClass.RATE_LIMIT),
    (400, "Request body too large for gpt-4.1 model. Max size: 8000 tokens.", ErrorClass.FATAL),
    (400, "response size exceeds the limit", ErrorClass.FATAL),
    (400, "tools[0].description content length exceeds maximum allowed", ErrorClass.FATAL),
    (400, "request size parameter page_size exceeds the maximum of 100", ErrorClass.FATAL),
    (400, "the message size limit is not a byte cap", ErrorClass.FATAL),
    (400, "payload below the minimum of 3 items", ErrorClass.FATAL),
    (401, "Too many images in request: 35 > 30", ErrorClass.AUTH),
])
def test_a_text_that_is_not_a_media_or_byte_cap_keeps_its_class(status, text, expected):
    assert classify(status, text) == expected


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
