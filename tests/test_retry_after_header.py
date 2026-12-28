from __future__ import annotations

"""The wait in the Retry-After response headers reaches the retry code."""

import email.message
import io
import json
import urllib.error
from unittest.mock import patch


from pmharness.drivers import error_classifier
from pmharness.drivers.base import DriverResponse, http_error_excerpt
from pmharness.drivers.gemini import GeminiDriver
from pmharness.drivers.retry import with_retry


def _headers(**named: str) -> email.message.Message:
    msg = email.message.Message()
    for name, value in named.items():
        msg[name.replace("_", "-")] = value
    return msg


def _err(body: str, code: int, headers) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://example.invalid", code, "busy", headers, io.BytesIO(body.encode("utf-8")),
    )



def test_a_wait_below_one_millisecond_adds_no_text():
    out = http_error_excerpt(_err("busy", 429, _headers(retry_after_ms="0.4")))
    assert out == "busy"
    out = http_error_excerpt(_err("busy", 429, _headers(retry_after_ms="0.4", Retry_After="3")))
    assert error_classifier.parse_retry_after(out) == 3.0



def _run(errors):
    """Return (response, sleeps) for a call that fails with ``errors`` in turn."""
    left = list(errors)
    sleeps = []

    def call():
        if left:
            return DriverResponse(text="", error=left.pop(0))
        return DriverResponse(text="ok")

    with patch("pmharness.drivers.retry.random.uniform", return_value=0.0):
        resp = with_retry(call, sleep=sleeps.append)
    return resp, sleeps


def test_a_server_fault_waits_for_the_header_time():
    resp, sleeps = _run(["HTTP 503: overloaded [retry-after header: 9.000 s]"])
    assert resp.text == "ok"
    assert sleeps == [9.0]



def test_a_driver_request_waits_for_the_header_time(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    sleeps = []
    driver = GeminiDriver("gemini-3.5-flash", "gemini-3.5-flash", sleep=sleeps.append)
    replies = [
        _err('{"error": {"message": "Resource has been exhausted"}}', 429,
             _headers(Retry_After="6")),
        io.BytesIO(json.dumps({
            "candidates": [{"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}],
        }).encode("utf-8")),
    ]

    def fake(req, timeout=None):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    with patch("urllib.request.urlopen", side_effect=fake), \
            patch("pmharness.drivers.retry.random.uniform", return_value=0.0):
        resp = driver.chat([{"role": "user", "content": "hi"}])
    assert resp.text == "hi"
    assert sleeps == [6.0]
