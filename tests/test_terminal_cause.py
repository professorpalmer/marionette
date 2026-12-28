"""Pure classifier table for provider / send-loop terminal causes."""
from __future__ import annotations

import pytest

from harness.terminal_cause import (
    TERMINAL_CONTENT_FILTER,
    TERMINAL_INCOMPLETE,
    TERMINAL_LENGTH,
    TERMINAL_NATURAL,
    TERMINAL_PROVIDER_EOF,
    TERMINAL_TOOL_CALLS,
    TERMINAL_TRANSPORT_ERROR,
    TERMINAL_UNSPECIFIED,
    classify_provider_terminal,
    finalize_stop_cause,
    provider_tools_are_executable,
)
from pmharness.drivers.base import DriverResponse


def _resp(text="", error=None, **meta):
    return DriverResponse(text=text, error=error, meta=meta)


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"finish_reason": "stop"}, TERMINAL_NATURAL),
        ({"finish_reason": "tool_calls", "tool_calls": [
            {"id": "c1", "function": {"name": "read_file", "arguments": "{}"}},
        ]}, TERMINAL_TOOL_CALLS),
        ({"finish_reason": "length"}, TERMINAL_LENGTH),
        ({"finish_reason": "content_filter"}, TERMINAL_CONTENT_FILTER),
        ({"finish_reason": "end_turn"}, TERMINAL_NATURAL),
        ({"finish_reason": "max_tokens"}, TERMINAL_LENGTH),
        ({"finish_reason": "tool_use", "tool_calls": [
            {"id": "c1", "function": {"name": "read_file", "arguments": "{}"}},
        ]}, TERMINAL_TOOL_CALLS),
        ({"finish_reason": "completed"}, TERMINAL_NATURAL),
        ({"finish_reason": "incomplete", "incomplete_reason": "max_output_tokens"},
         TERMINAL_LENGTH),
        ({"finish_reason": "incomplete", "incomplete_reason": "content_filter"},
         TERMINAL_CONTENT_FILTER),
        ({"finish_reason": "incomplete"}, TERMINAL_INCOMPLETE),
        ({"finish_reason": "failed"}, TERMINAL_TRANSPORT_ERROR),
        ({"finish_reason": "error"}, TERMINAL_PROVIDER_EOF),
        ({"finish_reason": "STOP"}, TERMINAL_NATURAL),
        ({"finish_reason": "MAX_TOKENS"}, TERMINAL_LENGTH),
        ({"finish_reason": "SAFETY"}, TERMINAL_CONTENT_FILTER),
        ({"finish_reason": "RECITATION"}, TERMINAL_CONTENT_FILTER),
        ({"stream_terminal": "stop"}, TERMINAL_NATURAL),
        ({"stream_terminal": "tool_calls", "tool_calls": [
            {"id": "c1", "function": {"name": "x", "arguments": ""}},
        ]}, TERMINAL_TOOL_CALLS),
        ({"stream_terminal": "length", "finish_reason": "length"}, TERMINAL_LENGTH),
        ({"stream_terminal": "incomplete", "stream_started": True},
         TERMINAL_INCOMPLETE),
        ({"stream_terminal": "incomplete", "incomplete_reason": "max_output_tokens"},
         TERMINAL_LENGTH),
        ({"stream_terminal": "incomplete", "incomplete_reason": "length"},
         TERMINAL_LENGTH),
        ({"stream_terminal": "empty"}, TERMINAL_INCOMPLETE),
        ({"stream_terminal": "error"}, TERMINAL_TRANSPORT_ERROR),
        ({"finish_reason": "stop_sequence"}, TERMINAL_NATURAL),
        ({"finish_reason": "end_turn", "stop_reason": "end_turn"}, TERMINAL_NATURAL),
    ],
)
def test_classifier_table_known_dialects(kwargs, expected):
    classified = classify_provider_terminal(_resp("hello", **kwargs))
    assert classified.cause == expected
    if expected == TERMINAL_NATURAL:
        assert classified.is_affirmative_natural is True
        assert classified.blocks_clean_finalize is False
    else:
        assert classified.is_affirmative_natural is False


def test_missing_and_unknown_never_default_to_natural():
    missing = classify_provider_terminal(_resp("partial", stream_started=True))
    assert missing.cause == TERMINAL_PROVIDER_EOF
    assert missing.is_affirmative_natural is False
    assert missing.blocks_clean_finalize is True

    unknown = classify_provider_terminal(_resp("x", finish_reason="mystery_code"))
    assert unknown.cause == TERMINAL_UNSPECIFIED
    assert unknown.is_affirmative_natural is False
    assert unknown.blocks_clean_finalize is True

    empty = classify_provider_terminal(_resp(""))
    assert empty.cause == TERMINAL_UNSPECIFIED
    assert empty.is_affirmative_natural is False
    assert empty.blocks_clean_finalize is True

    text_only = classify_provider_terminal(_resp("hello there"))
    assert text_only.cause == TERMINAL_UNSPECIFIED
    assert text_only.is_affirmative_natural is False
    assert text_only.blocks_clean_finalize is True
    assert finalize_stop_cause(text_only) == TERMINAL_UNSPECIFIED
    assert finalize_stop_cause(empty) != TERMINAL_NATURAL
    assert finalize_stop_cause(None) == TERMINAL_UNSPECIFIED



def test_truncated_args_in_tool_calls_cannot_execute():
    resp = _resp(
        "",
        finish_reason="tool_calls",
        tool_calls=[{
            "id": "c1",
            "function": {"name": "read_file", "arguments": '{"path":'},
        }],
    )
    assert provider_tools_are_executable(resp) is False
    assert classify_provider_terminal(resp).allows_tool_execution is False
