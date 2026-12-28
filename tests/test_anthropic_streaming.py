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


def test_supports_streaming_flag():
    d = AnthropicDriver("anthropic:claude-opus-4-8", "claude-opus-4-8")
    assert d.supports_streaming is True
    assert callable(d.chat_stream)


def test_chat_stream_emits_text_deltas(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    d = AnthropicDriver("anthropic:claude-opus-4-8", "claude-opus-4-8")

    events = [
        ("message_start", {"type": "message_start",
                            "message": {"usage": {"input_tokens": 10}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": "Hello"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": ", world"}}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                           "usage": {"output_tokens": 5}}),
    ]

    captured = []
    with patch("urllib.request.urlopen", return_value=_sse(events)):
        resp = d.chat_stream([{"role": "user", "content": "hi"}],
                             on_delta=lambda t: captured.append(t))

    assert captured == ["Hello", ", world"]
    assert resp.text == "Hello, world"
    assert resp.error is None
    assert resp.tokens_out == 5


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


def test_a_long_tool_input_is_a_sign_of_life(monkeypatch):
    events = [
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "tool_use", "id": "t", "name": "write_file"}}),
        _delta(type="input_json_delta", partial_json='{"content": "' + "a" * 1500),
        _delta(type="input_json_delta", partial_json='"}'),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {}}),
    ]
    assert _run_with_clock(monkeypatch, _opus56(monkeypatch), events, 3.0) == [
        "Writing the tool input, about 1,515 characters"]
    assert _run_with_clock(monkeypatch, _opus56(monkeypatch), events, 0.1) == []
    # A short input after a long thought needs no line.
    short = [_delta(type="thinking_delta", thinking="", estimated_tokens=100), events[0],
             _delta(type="input_json_delta", partial_json='{"a":1}'), events[-1]]
    assert _run_with_clock(monkeypatch, _opus56(monkeypatch), short, 3.0) == ["Thinking, about 100 tokens"]


def test_only_anthropic_and_the_silent_models_get_the_token_count_beta(monkeypatch):
    beta = "thinking-token-count-2026-05-13"
    assert beta in _opus56(monkeypatch)._headers()["anthropic-beta"]
    assert beta in _opus56(monkeypatch, model="claude-sonnet-5-6")._headers()["anthropic-beta"]
    assert beta not in _opus56(monkeypatch, model="claude-opus-5-5")._headers().get("anthropic-beta", "")
    assert beta not in _opus56(monkeypatch, base_url="https://relay.test/v1")._headers().get("anthropic-beta", "")
    oauth = _opus56(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-oat01-test")
    assert beta in oauth._headers()["anthropic-beta"]


def test_a_refused_token_count_beta_is_left_out_of_the_next_request(monkeypatch):
    import urllib.error

    beta = "thinking-token-count-2026-05-13"
    d = _opus56(monkeypatch)
    sent = []

    def urlopen(req, *a, **k):
        sent.append({name.lower(): value for name, value in req.header_items()}.get("anthropic-beta", ""))
        if beta in sent[-1]:
            text = json.dumps({"error": {"message": f"Unexpected value(s) `{beta}` for the `anthropic-beta` header."}})
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(text.encode()))
        return _sse([_delta(type="text_delta", text="Hi")])

    with patch("urllib.request.urlopen", side_effect=urlopen):
        assert d.chat_stream([{"role": "user", "content": "hi"}]).text == "Hi"
        assert d.chat_stream([{"role": "user", "content": "hi"}]).text == "Hi"
    assert [beta in b for b in sent] == [True, False, False]
