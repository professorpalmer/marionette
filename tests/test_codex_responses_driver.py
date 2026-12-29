"""Codex Responses driver: SSE stream required + pool resolve (mocked HTTP)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

import pytest

from harness import credential_pool as cp
from pmharness.drivers.codex_responses import (
    CodexResponsesDriver,
    _codex_tool_hint_goal,
    _consume_codex_sse,
    _extract_text_and_tools,
    _messages_to_responses_input,
    answer_looks_incomplete,
    responses_input_has_tool_results,
)


@pytest.fixture
def pool_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENAI_CODEX_TOKEN", raising=False)
    cp.clear_pools_for_tests()
    yield tmp_path
    cp.clear_pools_for_tests()



def test_codex_tool_hint_goal_from_arguments():
    assert _codex_tool_hint_goal('{"command":"git status"}', "run_command") == "git status"
    assert _codex_tool_hint_goal(
        '{"goal":"prefer marionette child"}', "run_implement",
    ) == "prefer marionette child"
    assert _codex_tool_hint_goal('{"path":"harness/x.py"}', "read_file") == "harness/x.py"
    assert _codex_tool_hint_goal("{}", "run_command") == ""
    # The Run button sends this text, so a command is whole or absent.
    command = "rm -rf " + "/a" * 200
    assert _codex_tool_hint_goal(json.dumps({"command": command}), "run_command") == command
    assert _codex_tool_hint_goal('{"command":"rm -rf /a', "run_command") == ""



def test_response_from_raw_preserves_commentary_before_tool_call():
    """OpenAI Agents JS #1513 follow-up: replay commentary before the tool."""
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5.6-luna")
    resp = driver._response_from_raw(
        {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "phase": "commentary",
                    "content": [{"type": "output_text", "text": "Checking. "}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": "{}",
                },
            ],
        },
        t0=time.time(),
    )

    assert resp.text == "Checking. "
    assert resp.assistant_phase == "commentary"



def test_response_from_raw_commentary_without_tool_stays_empty():
    """Commentary-only still streams via progress; do not stamp a ledger row."""
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5.6-luna")
    resp = driver._response_from_raw(
        {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "phase": "commentary",
                    "content": [{"type": "output_text", "text": "Checking. "}],
                },
            ],
        },
        t0=time.time(),
    )

    assert resp.text == ""
    assert resp.assistant_phase is None


def test_extract_non_answer_items_do_not_use_mixed_output_text():
    """Structured commentary/analysis must not lose to a mixed output_text blob."""
    commentary_only = {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "phase": "commentary",
                "content": [{"type": "output_text", "text": "Checking. "}],
            },
        ],
        "output_text": "Checking. ",
    }
    text, _, _ = _extract_text_and_tools(commentary_only)
    assert text == ""

    analysis_and_tool = {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "phase": "analysis",
                "content": [{"type": "output_text", "text": "thinking aloud "}],
            },
            {
                "type": "function_call",
                "call_id": "call_1",
                "name": "read_file",
                "arguments": "{}",
            },
        ],
        "output_text": "thinking aloud ",
    }
    text, tools, _ = _extract_text_and_tools(analysis_and_tool)
    assert text == ""
    assert tools[0]["id"] == "call_1"

    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5.6-luna")
    resp = driver._response_from_raw(analysis_and_tool, t0=time.time())
    assert resp.text == ""
    assert resp.assistant_phase is None


def test_messages_to_input_replays_commentary_on_tool_row():
    """Same assistant row carries commentary then function_call then the tool result."""
    inp = _messages_to_responses_input([
        {"role": "user", "content": "inspect"},
        {
            "role": "assistant",
            "content": "Checking. ",
            "phase": "commentary",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
    ])
    assert inp[0]["role"] == "user"
    assert inp[1]["type"] == "message"
    assert inp[1]["phase"] == "commentary"
    assert inp[1]["content"][0]["text"] == "Checking. "
    assert inp[2]["type"] == "function_call"
    assert inp[2]["call_id"] == "call_1"
    assert inp[3]["type"] == "function_call_output"
    assert inp[3]["call_id"] == "call_1"



def test_messages_to_input_emits_input_image_for_multimodal_list():
    """Native vision history must become Responses input_image, not JSON text."""
    data_url = "data:image/png;base64,aaa"
    inp = _messages_to_responses_input([
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "describe this"},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        },
    ])
    assert len(inp) == 1
    parts = inp[0]["content"]
    assert {"type": "input_text", "text": "describe this"} in parts
    assert {"type": "input_image", "image_url": data_url} in parts
    assert not any(
        isinstance(p.get("text"), str) and "image_url" in p.get("text", "")
        for p in parts
        if p.get("type") == "input_text"
    )



def test_consume_sse_hanging_colon_timeout_stays_incomplete():
    """A mid-clause stop like 'Cloudflare's:' must not forge completed."""

    def lines():
        yield b'data: {"type":"response.output_item.added","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        yield b'data: {"type":"response.output_text.delta","item_id":"msg_f","delta":"Cloudflare\'s:"}\n'
        yield b'data: {"type":"response.output_item.done","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        raise TimeoutError("timed out")

    raw = _consume_codex_sse(lines())
    assert raw["status"] == "incomplete"
    assert raw["output_text"].endswith(":")


def test_consume_sse_tool_followup_timeout_does_not_forge_completed():
    """Post-swarm synthesis is a tool-result follow-up; idle-drain must not seal it."""

    def lines():
        yield b'data: {"type":"response.output_item.added","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        yield b'data: {"type":"response.output_text.delta","item_id":"msg_f","delta":"Workers launched Chrome."}\n'
        yield b'data: {"type":"response.output_item.done","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        raise TimeoutError("timed out")

    raw = _consume_codex_sse(lines(), allow_post_answer_idle=False)
    assert raw["status"] == "incomplete"
    assert "Chrome" in raw["output_text"]


def test_answer_looks_incomplete_and_tool_result_input():
    assert answer_looks_incomplete("Cloudflare's:") is True
    assert answer_looks_incomplete("Test received.") is False
    assert responses_input_has_tool_results({
        "input": [{"type": "function_call_output", "call_id": "c1", "output": "ok"}],
    }) is True
    assert responses_input_has_tool_results({
        "input": [{"type": "message", "role": "user", "content": []}],
    }) is False


def test_consume_sse_keepalives_after_answer_complete():
    """Codex SSE comments after a tool-free answer must not hold Still working."""
    item_done = []

    def lines():
        yield b'data: {"type":"response.output_item.added","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        yield b'data: {"type":"response.output_text.delta","item_id":"msg_f","delta":"Test received."}\n'
        yield b'data: {"type":"response.output_item.done","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        yield b": keepalive\n"
        yield b": keepalive\n"
        yield b": keepalive\n"
        yield b'data: {"type":"response.completed","response":{"status":"completed","usage":{}}}\n'

    raw = _consume_codex_sse(lines(), on_stream_item_done=item_done.append)
    assert raw["status"] == "completed"
    assert raw["output_text"] == "Test received."
    assert not raw.get("error")
    # Must finish on keepalives — never reach the late completed event.
    assert any(
        isinstance(d, dict) and d.get("stream_id") == "msg_f" for d in item_done
    )


def test_consume_sse_in_progress_after_answer_text_completes(monkeypatch):
    """Luna keeps the SSE open with JSON in_progress after the answer paints."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        "pmharness.drivers.codex_responses.time.monotonic",
        lambda: clock["now"],
    )

    def lines():
        yield b'data: {"type":"response.output_item.added","item":{"type":"message","phase":"final_answer","id":"msg_f"}}\n'
        yield b'data: {"type":"response.output_text.delta","item_id":"msg_f","delta":"Test received."}\n'
        yield b'data: {"type":"response.in_progress"}\n'
        clock["now"] += 2.5
        yield b'data: {"type":"response.in_progress"}\n'
        yield b'data: {"type":"response.completed","response":{"status":"completed","usage":{}}}\n'
        raise AssertionError("must settle on in_progress, not wait for completed")

    raw = _consume_codex_sse(lines())
    assert raw["status"] == "completed"
    assert raw["output_text"] == "Test received."
    assert not raw.get("error")



def test_consume_sse_interleaved_channels_use_item_identity():
    """Arrival order must never reassign another item's channel."""
    progress = []
    reasoning = []
    answers = []
    item_done = []

    def on_delta(payload):
        if isinstance(payload, dict) and payload.get("channel") == "progress":
            progress.append(payload)
        else:
            answers.append(payload)

    lines = [
        b'data: {"type":"response.output_item.added","output_index":0,"item":{"type":"reasoning","id":"rs_0"}}\n',
        b'data: {"type":"response.reasoning_summary_text.delta","item_id":"rs_0","output_index":0,"delta":"Planning "}\n',
        b'data: {"type":"response.output_item.added","output_index":1,"item":{"type":"message","phase":"commentary","id":"msg_1"}}\n',
        b'data: {"type":"response.output_text.delta","item_id":"msg_1","output_index":1,"delta":"I\'ll inspect "}\n',
        b'data: {"type":"response.reasoning_summary_text.delta","item_id":"rs_0","output_index":0,"delta":"the parser "}\n',
        b'data: {"type":"response.output_text.delta","item_id":"msg_1","output_index":1,"delta":"the stream."}\n',
        b'data: {"type":"response.output_item.added","output_index":2,"item":{"type":"function_call","id":"fc_2","name":"read_file","arguments":"{}"}}\n',
        b'data: {"type":"response.output_item.done","output_index":2,"item":{"type":"function_call","id":"fc_2","name":"read_file","arguments":"{}"}}\n',
        b'data: {"type":"response.output_item.added","output_index":3,"item":{"type":"message","phase":"final_answer","id":"msg_3"}}\n',
        b'data: {"type":"response.output_text.delta","item_id":"msg_3","output_index":3,"delta":"Found it."}\n',
        b'data: {"type":"response.output_item.done","output_index":0,"item":{"type":"reasoning","id":"rs_0"}}\n',
        b'data: {"type":"response.output_item.done","output_index":1,"item":{"type":"message","phase":"commentary","id":"msg_1"}}\n',
        b'data: {"type":"response.output_item.done","output_index":3,"item":{"type":"message","phase":"final_answer","id":"msg_3"}}\n',
        b'data: {"type":"response.completed","response":{"status":"completed","usage":{}}}\n',
    ]
    raw = _consume_codex_sse(
        lines,
        on_delta=on_delta,
        on_reasoning_delta=reasoning.append,
        on_stream_item_done=item_done.append,
    )
    progress_text = "".join(p["text"] for p in progress)
    reasoning_text = "".join(
        (r["text"] if isinstance(r, dict) else r) for r in reasoning
    )
    answer_text = "".join(
        (a["text"] if isinstance(a, dict) else a) for a in answers
    )
    assert progress_text == "I'll inspect the stream."
    assert reasoning_text == "Planning the parser "
    assert answer_text == "Found it."
    assert raw["output_text"] == "Found it."
    # Function-call boundaries must not steal another item's phase.
    assert all(p["stream_id"] == "msg_1" for p in progress)
    assert all(
        (r["stream_id"] if isinstance(r, dict) else "rs_0") == "rs_0"
        for r in reasoning
    )
    assert any(d.get("stream_id") == "fc_2" for d in item_done if isinstance(d, dict))
    assert any(d.get("stream_id") == "msg_1" for d in item_done if isinstance(d, dict))


def test_driver_complete_sends_stream_true(pool_dir, monkeypatch):
    cp.add_oauth_entry(
        "openai-codex",
        access_token="eyJhbGciOiJub25lIn0.eyJodHRwczovL2FwaS5vcGVuYWkuY29tL2F1dGgiOnsiY2hhdGdwdF9hY2NvdW50X2lkIjoiYWNjMSJ9fQ.",
        label="codex-1",
    )
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "low")
    d = CodexResponsesDriver(name="codex", model="gpt-5.5")
    assert d.supports_streaming is True

    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def __iter__(self):
            return iter([
                b'data: {"type":"response.output_text.delta","delta":"ok"}\n',
                b'data: {"type":"response.output_item.done","item":{"type":"message","content":[{"type":"output_text","text":"ok"}]}}\n',
                b'data: {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":1,"output_tokens":1}}}\n',
            ])

    captured = {}

    def fake_urlopen(req, timeout=None):
        assert "chatgpt.com" in req.full_url or "backend-api/codex" in req.full_url
        body = json.loads(req.data.decode("utf-8"))
        captured["body"] = body
        assert body.get("stream") is True
        assert "max_output_tokens" not in body
        assert body.get("reasoning", {}).get("effort") == "low"
        assert body.get("reasoning", {}).get("summary") == "auto"
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    resp = d.complete("ping")
    assert resp.error is None
    assert resp.text == "ok"
    assert captured["body"]["model"] == "gpt-5.5"



class _GoKeepaliveFp:
    """OpenCode Go keepalives reset a long urlopen timeout unless consume arms one."""

    def __init__(self):
        self.timeout = None
        self._n = 0

    def settimeout(self, seconds):
        self.timeout = seconds

    def __iter__(self):
        return self

    def __next__(self):
        if self._n == 0:
            self._n += 1
            return (
                b'data: {"type":"response.reasoning.delta","delta":"worth it? nah."}\n'
            )
        if self.timeout is not None and float(self.timeout) <= 5.0:
            raise TimeoutError("go idle")
        self._n += 1
        if self._n > 40:
            raise AssertionError(
                "consume_codex_sse did not arm a short Go idle timeout"
            )
        return b": keepalive\n"


def test_consume_sse_go_reasoning_keepalives_settle_incomplete():
    raw = _consume_codex_sse(
        _GoKeepaliveFp(),
        chatgpt_backend=False,
        stream_label="OpenCode Responses",
    )
    assert raw["status"] == "incomplete"
    assert raw["status"] != "completed"
    assert "worth it? nah." in str(raw.get("reasoning") or "")
    err = str(raw.get("error") or "").lower()
    assert "opencode responses" in err
    assert "codex" not in err


def _sse_event(payload):
    """One event as a host with `event:` lines sends it: three lines."""
    kind = json.loads(payload)["type"]
    return [("event: %s\n" % kind).encode(), b"data: " + payload.encode() + b"\n", b"\n"]


def test_consume_sse_event_lines_are_not_keepalives():
    """SubQ Savant on OpenCode Go, recorded 2026-12-07: each event has an
    `event:` line and a blank line. Eight such lines inside one tool call are
    not eight keepalives, so the reader gets to `response.completed`."""
    events = [
        '{"type":"response.created","response":{"id":"resp_1"}}',
        '{"type":"response.output_item.added","output_index":0,"item":{"id":"rs_1","type":"reasoning"}}',
        '{"type":"response.output_item.done","output_index":0,"item":{"id":"rs_1","type":"reasoning","summary":[]}}',
        '{"type":"response.output_item.added","output_index":1,"item":{"id":"fc_1","type":"function_call","name":"run_command","call_id":"call_1","arguments":""}}',
        '{"type":"response.function_call_arguments.delta","output_index":1,"item_id":"fc_1","delta":"{\\"command\\": "}',
        '{"type":"response.function_call_arguments.delta","output_index":1,"item_id":"fc_1","delta":"\\"pwd\\"}"}',
        '{"type":"response.function_call_arguments.done","output_index":1,"item_id":"fc_1","arguments":"{\\"command\\": \\"pwd\\"}"}',
        '{"type":"response.output_item.done","output_index":1,"item":{"id":"fc_1","type":"function_call","name":"run_command","call_id":"call_1","arguments":"{\\"command\\": \\"pwd\\"}"}}',
        '{"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":5,"output_tokens":7}}}',
    ]
    lines = [line for event in events for line in _sse_event(event)]

    raw = _consume_codex_sse(
        iter(lines), chatgpt_backend=False, stream_label="OpenCode Responses",
    )

    assert raw["status"] == "completed"
    assert not raw.get("error")
    assert [item["type"] for item in raw["output"]] == ["reasoning", "function_call"]


def test_consume_sse_comment_keepalives_with_no_event_still_stop_the_read():
    lines = _sse_event(
        '{"type":"response.output_item.added","output_index":0,"item":{"id":"m_1","type":"message"}}'
    ) + _sse_event(
        '{"type":"response.output_text.done","output_index":0,"item_id":"m_1","text":"x"}'
    ) + [b": keepalive\n"] * 12 + _sse_event(
        '{"type":"response.completed","response":{"status":"completed"}}'
    )

    raw = _consume_codex_sse(
        iter(lines), chatgpt_backend=False, stream_label="OpenCode Responses",
    )

    assert raw["status"] != "completed"
    assert "did not emit a terminal response" in raw["error"]



class _IterResp:
    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self._lines)


def _muse_responses_driver():
    d = CodexResponsesDriver(
        name="opencode-go:muse-spark-1.2-contributor",
        model="muse-spark-1.2-contributor",
        base_url="https://opencode.ai/zen/go/v1",
        api_key_env="OPENCODE_GO_API_KEY",
        max_tokens=4096,
        chatgpt_backend=False,
    )
    d._key = lambda: "sk-go-test"
    return d



def test_muse_eof_without_terminal_preserves_partial_text(monkeypatch):
    d = _muse_responses_driver()

    def lines():
        yield b'data: {"type":"response.output_text.delta","delta":"partial answer"}\n'
        yield b'data: {"usage":{"input_tokens":2,"output_tokens":1}}\n'
        yield b"data: [DONE]\n"

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _IterResp(lines()))
    resp = d.chat_stream(
        [{"role": "user", "content": "hi"}],
        on_delta=lambda _t: None,
    )
    assert resp.error
    assert "terminal" in resp.error.lower()
    assert "opencode" in resp.error.lower()
    assert "codex" not in resp.error.lower()
    assert resp.text == "partial answer"
    assert resp.meta["finish_reason"] != "completed"
    assert resp.meta.get("stream_started") is True
    assert resp.meta.get("stream_terminal")
    assert resp.meta.get("last_provider_event")


def test_muse_incomplete_max_output_tokens_does_not_continue(monkeypatch):
    """Production-shaped Muse cap: one incomplete stream, no second POST."""
    d = _muse_responses_driver()
    posts = {"n": 0}
    item = {
        "type": "message",
        "id": "msg_cap",
        "phase": "final_answer",
        "content": [{"type": "output_text", "text": "partial muse answer"}],
    }
    terminal = {
        "type": "response.incomplete",
        "response": {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "usage": {
                "input_tokens": 40,
                "output_tokens": 12,
                "cost": 0.02,
            },
            "model": "muse-spark-1.2-contributor",
        },
    }

    def lines():
        yield f'data: {json.dumps({"type":"response.output_item.done","item":item})}\n'.encode()
        yield f'data: {json.dumps(terminal)}\n'.encode()

    def fake_urlopen(*_a, **_k):
        posts["n"] += 1
        return _IterResp(lines())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    resp = d.chat_stream(
        [{"role": "user", "content": "write a long essay"}],
        on_delta=lambda _t: None,
    )
    assert posts["n"] == 1
    assert resp.error
    assert "incomplete" in (resp.error or "").lower()
    assert resp.text == "partial muse answer"
    assert resp.meta["finish_reason"] == "incomplete"
    assert resp.meta["incomplete_reason"] == "max_output_tokens"
    assert resp.meta.get("stream_started") is True
    assert resp.meta.get("stream_terminal")
    assert resp.meta.get("last_provider_event") == "response.incomplete"
    assert resp.tokens_in == 40
    assert resp.tokens_out == 12
    assert resp.meta.get("incomplete_retries") == 0
