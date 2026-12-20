"""A Responses error event keeps its code, so the retry classifier reads it.

The reader kept only the top-level ``message`` of an ``error`` event. A
nested ``{"error": {...}}`` became a Python dict repr, and a numeric code
on ``response.failed`` was lost, so a 429 or 503 read as a fatal error.
"""

from __future__ import annotations

import json

import pytest

from pmharness.drivers import error_classifier as ec
from pmharness.drivers.codex_responses import _consume_codex_sse
from pmharness.drivers.retry import extract_status


def _error_of(event: dict) -> str:
    raw = _consume_codex_sse([b"data: " + json.dumps(event).encode() + b"\n"])
    assert raw["status"] == "failed"
    return raw["error"]


@pytest.mark.parametrize("event,text,cls", [
    ({"type": "error", "error": {"code": 429, "message": "Too many requests"}},
     "HTTP 429: Too many requests", ec.ErrorClass.RATE_LIMIT),
    ({"type": "error", "code": "503", "message": "upstream overloaded"},
     "HTTP 503: upstream overloaded", ec.ErrorClass.RETRYABLE),
    ({"type": "error", "code": "insufficient_quota", "message": "You exceeded your current quota.",
      "param": None},
     "insufficient_quota: You exceeded your current quota.", ec.ErrorClass.QUOTA),
    ({"type": "response.failed", "response": {"status": "failed",
                                              "error": {"code": 500, "message": "server error"}}},
     "HTTP 500: server error", ec.ErrorClass.RETRYABLE),
])
def test_the_error_code_reaches_the_classifier(event, text, cls):
    err = _error_of(event)
    assert err == text
    # with_retry reads the status from the text, then classifies.
    assert ec.classify(extract_status(err), err) == cls


def test_type_and_param_are_kept():
    err = _error_of({"type": "error", "error": {"type": "invalid_request_error",
                                                "param": "tools[3].name", "message": "bad name"}})
    assert err == "bad name (type: invalid_request_error, param: tools[3].name)"


def test_an_error_with_no_message_gives_a_bounded_json_snippet():
    err = _error_of({"type": "error", "error": {"code": "server_busy", "blob": "x" * 5000}})
    assert err == '{"code": "server_busy", "type": "error"} (fields left out: blob)'
    assert "xxxx" not in err and len(err) <= 800


def test_an_error_with_no_message_does_not_echo_unknown_values():
    # Idea from Prime Agent 0142feb9d (MIT).
    err = _error_of({"type": "error", "sequence_number": 4, "upstream": {
        "request": {"headers": {"x-api-key": "sk-proj-abcdefghijklmnopqrstuvwx",
                                "cookie": "session=zzz"}},
        "body": "user prompt text here"}})
    assert "sk-proj" not in err and "session=zzz" not in err and "prompt text" not in err
    assert '"sequence_number": 4' in err and "fields left out: upstream" in err
