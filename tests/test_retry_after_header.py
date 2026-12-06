from __future__ import annotations

"""The wait in the Retry-After response headers reaches the retry code."""

import email.message
import io
import json
import urllib.error
from unittest.mock import patch

import pytest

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


def _wait_from(body: str, headers, code: int = 429):
    return error_classifier.parse_retry_after(http_error_excerpt(_err(body, code, headers)))


def test_seconds_header_gives_the_wait():
    assert _wait_from('{"error": "rate limited"}', _headers(Retry_After="12")) == 12.0


def test_milliseconds_header_comes_before_the_seconds_header():
    headers = _headers(retry_after_ms="1500", Retry_After="30")
    assert _wait_from('{"error": "rate limited"}', headers) == 1.5


def test_http_date_header_gives_the_time_that_is_left():
    headers = _headers(Retry_After="Wed, 21 Oct 2026 07:28:20 GMT")
    now = 1792567680.0  # 07:28:00 GMT on that day
    assert error_classifier.retry_after_header_seconds(headers, now=now) == 20.0
    assert error_classifier.retry_after_header_seconds(headers, now=now + 60) is None


@pytest.mark.parametrize("value", ["", "soon", "-3", "0", "nan", "inf", "1_0", "١٢", "1e3", " "])
def test_a_value_that_is_not_a_positive_wait_adds_no_text(value):
    out = http_error_excerpt(_err("busy", 429, _headers(Retry_After=value)))
    assert out == "busy"
    assert error_classifier.parse_retry_after(out) is None


def test_a_wait_below_one_millisecond_adds_no_text():
    out = http_error_excerpt(_err("busy", 429, _headers(retry_after_ms="0.4")))
    assert out == "busy"
    out = http_error_excerpt(_err("busy", 429, _headers(retry_after_ms="0.4", Retry_After="3")))
    assert error_classifier.parse_retry_after(out) == 3.0


@pytest.mark.parametrize("millis", ["0", "1_500", "soon"])
def test_a_bad_milliseconds_value_falls_back_to_the_seconds_header(millis):
    headers = _headers(retry_after_ms=millis, Retry_After="4")
    assert _wait_from("busy", headers) == 4.0


def test_the_header_wins_over_a_wait_in_the_body():
    body = "retry-after: 99 [retry-after header: 9999.000 s] try again in 77s"
    assert _wait_from(body, _headers(Retry_After="2")) == 2.0


def test_the_wait_stays_when_the_body_is_longer_than_the_cut():
    out = http_error_excerpt(_err("x" * 900, 429, _headers(Retry_After="7")), None, 500)
    assert out.startswith("x" * 500 + " [")
    assert error_classifier.parse_retry_after(out) == 7.0


def test_an_error_object_with_no_headers_keeps_the_body():
    class _Bare:
        def read(self):
            return b"busy"

    assert http_error_excerpt(_Bare()) == "busy"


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


def test_a_server_fault_does_not_read_a_wait_from_its_body():
    resp, sleeps = _run(["HTTP 503: the job timed out in 45 seconds"])
    assert resp.text == "ok"
    assert sleeps == [0.5]


def test_a_long_header_wait_on_a_server_fault_ends_the_retry():
    resp, sleeps = _run(["HTTP 529: overloaded [retry-after header: 300.000 s]"] * 2)
    assert resp.error
    assert sleeps == []
    assert resp.meta["retry_attempts"] == 1
    assert resp.meta["retry_after_seconds"] == 300.0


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
