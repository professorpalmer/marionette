"""Tests for AnthropicDriver streaming + native tool-calling parity.

Validates that chat_stream emits text deltas incrementally and assembles the
same text + tool_calls that chat() would, using Anthropic's SSE event protocol."""
import io
import json
from functools import partial
from unittest.mock import patch

from pmharness.drivers.anthropic import AnthropicDriver
from pmharness.drivers.retry import with_retry


def _sse(events):
    """Encode a list of (event_type, data_dict) as an Anthropic SSE byte stream."""
    lines = []
    for _etype, data in events:
        lines.append(f"data: {json.dumps(data)}")
        lines.append("")
    return io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))



def test_chat_stream_preserves_thinking_metadata(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    d = AnthropicDriver("anthropic:claude-opus-4-8", "claude-opus-4-8")
    reasoning = []
    events = [
        ("message_start", {"type": "message_start", "message": {"usage": {}}}),
        ("content_block_delta", {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "Reviewing results."},
        }),
        ("message_delta", {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 2},
        }),
    ]

    with patch("urllib.request.urlopen", return_value=_sse(events)):
        resp = d.chat_stream(
            [{"role": "user", "content": "summarize"}],
            on_reasoning_delta=reasoning.append,
        )

    assert reasoning == ["Reviewing results."]
    assert resp.meta["reasoning"] == "Reviewing results."


def test_chat_stream_assembles_tool_calls(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    d = AnthropicDriver("anthropic:claude-opus-4-8", "claude-opus-4-8")

    events = [
        ("message_start", {"type": "message_start", "message": {"usage": {}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "tool_use", "id": "tu_1",
                                                   "name": "run_command"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "input_json_delta",
                                           "partial_json": '{"command":'}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "input_json_delta",
                                           "partial_json": ' "ls -la"}'}}),
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 8}}),
    ]

    with patch("urllib.request.urlopen", return_value=_sse(events)):
        resp = d.chat_stream([{"role": "user", "content": "list files"}],
                             tools=[{"type": "function", "function": {
                                 "name": "run_command", "description": "run",
                                 "parameters": {"type": "object", "properties": {}}}}])

    tcs = resp.meta["tool_calls"]
    assert len(tcs) == 1
    assert tcs[0]["function"]["name"] == "run_command"
    assert json.loads(tcs[0]["function"]["arguments"]) == {"command": "ls -la"}


def test_chat_stream_handles_error_event(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    d = AnthropicDriver("anthropic:claude-opus-4-8", "claude-opus-4-8")
    events = [("error", {"type": "error",
                         "error": {"type": "overloaded_error", "message": "busy"}})]
    monkeypatch.setattr("pmharness.drivers.anthropic.with_retry",
                        partial(with_retry, sleep=lambda _s: None))
    with patch("urllib.request.urlopen", side_effect=lambda *a, **k: _sse(events)):
        resp = d.chat_stream([{"role": "user", "content": "hi"}])
    assert resp.error and "overloaded_error" in resp.error
    assert resp.meta["retry_attempts"] == 4


def _opus56(monkeypatch, **kw):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-test")
    return AnthropicDriver("anthropic:claude-opus-5-6", kw.pop("model", "claude-opus-5-6"), **kw)


def _delta(**delta):
    return "content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}


def _run_with_clock(monkeypatch, driver, events, step):
    """The status lines of one reply whose events come ``step`` seconds apart."""
    clock = [100.0]

    class Slow(io.BytesIO):
        def __next__(self):
            line = super().__next__()
            clock[0] += step if line.startswith(b"data:") else 0
            return line

    monkeypatch.setattr("pmharness.drivers.anthropic.time.monotonic", lambda: clock[0])
    lines = []
    with patch("urllib.request.urlopen", return_value=Slow(_sse(events).getvalue())):
        resp = driver.chat_stream([{"role": "user", "content": "hi"}], on_wait_notice=lines.append)
    assert resp.error is None
    return lines


def test_silent_thinking_shows_its_progress(monkeypatch):
    events = [
        ("message_start", {"type": "message_start", "message": {"usage": {}}}),
        _delta(type="thinking_delta", thinking=""),
        _delta(type="thinking_delta", thinking="", estimated_tokens=900),
        _delta(type="thinking_delta", thinking="", estimated_tokens=None),
        _delta(type="thinking_delta", thinking="", estimated_tokens=350),
        _delta(type="thinking_delta", thinking="The summary."),
        _delta(type="text_delta", text="Hi"),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {}}),
    ]
    assert _run_with_clock(monkeypatch, _opus56(monkeypatch), events, 3.0) == [
        "Thinking", "Thinking, about 900 tokens", "Thinking, about 900 tokens", "Thinking, about 1,250 tokens"]
    # Fast events do not fill the chat with lines.
    assert _run_with_clock(monkeypatch, _opus56(monkeypatch), events, 0.1) == ["Thinking"]
