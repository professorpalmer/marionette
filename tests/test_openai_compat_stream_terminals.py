"""Fail-closed OpenAI chat Completions stream terminals.

Shared parser contract for Ox Alpha / OpenRouter / OpenCode Go hosts.
Hermetic except for owned loopback-socket deadline tests; no external network.
"""
from __future__ import annotations

import http.client
import io
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

import pmharness.drivers.openai_compat as openai_compat
from pmharness.drivers.openai_compat import (
    OpenAICompatDriver,
    _consume_openai_chat_sse,
)


def _driver(base_url="https://api.openai.com/v1", model="gpt-4o"):
    d = OpenAICompatDriver(
        name="t",
        model=model,
        base_url=base_url,
        api_key_env="TEST_OAI_KEY",
    )
    d._key = lambda: "fake-key"
    return d


class _SseResp:
    def __init__(self, lines):
        self._lines = list(lines)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self._lines)


class _OwnedReadSocket:
    def __init__(self, released=None):
        self.released = released
        self.shutdown_calls = 0

    def settimeout(self, _seconds):
        return None

    def shutdown(self, _how):
        self.shutdown_calls += 1
        if self.released is not None:
            self.released.set()


def _data(payload) -> bytes:
    return ("data: " + json.dumps(payload) + "\n").encode("utf-8")


def _run_stream(monkeypatch, driver, lines, **kwargs):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: _SseResp(lines),
    )
    return driver.chat_stream(
        [{"role": "user", "content": "hi"}],
        on_delta=kwargs.get("on_delta") or (lambda _t: None),
        on_reasoning_delta=kwargs.get("on_reasoning_delta"),
        on_tool_hint=kwargs.get("on_tool_hint"),
        tools=kwargs.get("tools"),
    )



@pytest.mark.parametrize("answer,with_tool", [("", True), ("Answer", False), ("", False)])
def test_deepseek_sse_reasoning_never_becomes_spoken_answer(monkeypatch, answer, with_tool):
    from harness.send_loop_phases import resolve_emit_say_texts

    reasoning = "fixture private planning"
    delta = {"content": answer}
    if with_tool:
        delta["tool_calls"] = [{"index": 0, "id": "call-1", "type": "function", "function": {
            "name": "read_file", "arguments": '{"path":"fixture.txt"}',
        }}]
    seen = []
    resp = _run_stream(monkeypatch, _driver(model="deepseek-flash"), [
        _data({"choices": [{"delta": {"reasoning_content": reasoning}}]}),
        _data({"choices": [{"delta": delta, "finish_reason": "tool_calls" if with_tool else "stop"}]}),
        b"data: [DONE]\n",
    ], on_reasoning_delta=seen.append)
    assert "".join(seen) == reasoning
    assert resolve_emit_say_texts(cleaned_say_text=resp.text or "", resp=resp) == (answer, "", "")
    if with_tool:
        assert resp.meta["tool_calls"][0]["function"]["name"] == "read_file"



def test_incremental_reasoning_then_full_snapshot_does_not_double(monkeypatch):
    first = "A hashmap stores "
    rest = "key-value pairs with O(1) lookup."
    full = first + rest
    seen = []
    lines = [
        _data({"choices": [{"delta": {"reasoning_content": first}}]}),
        _data({"choices": [{"delta": {"reasoning_content": rest}}]}),
        _data({"choices": [{"delta": {
            "reasoning_content": full,
            "content": "ok",
        }, "finish_reason": "stop"}]}),
        b"data: [DONE]\n",
    ]
    resp = _run_stream(monkeypatch, _driver(), lines, on_reasoning_delta=seen.append)
    assert resp.error is None
    assert "".join(seen) == full
    assert resp.meta.get("reasoning") == full
    assert resp.meta.get("reasoning_content") == full



def test_finish_reason_length_continues_then_stops(monkeypatch):
    first = [
        _data({"choices": [{"delta": {"content": "hello"}, "finish_reason": "length"}]}),
        b"data: [DONE]\n",
    ]
    second = [
        _data({"choices": [{"delta": {"content": " world"}, "finish_reason": "stop"}]}),
        b"data: [DONE]\n",
    ]
    queue = [first, second]

    def urlopen(*_a, **_k):
        return _SseResp(queue.pop(0))

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    resp = _driver().chat_stream(
        [{"role": "user", "content": "hi"}],
        on_delta=lambda _t: None,
    )
    assert resp.error is None
    assert resp.text == "helloworld"
    assert resp.meta["finish_reason"] == "stop"
    assert resp.meta.get("length_continues") == 1



def test_partial_eof_without_done_or_finish_is_incomplete(monkeypatch):
    lines = [
        _data({"choices": [{"delta": {"content": "partial"}}]}),
    ]
    resp = _run_stream(monkeypatch, _driver(), lines)
    assert resp.error
    assert resp.text == "partial"
    assert resp.meta["stream_terminal"] == "incomplete"
    assert resp.meta["finish_reason"] == ""
    assert resp.meta["stream_started"] is True



def test_malformed_sse_is_not_silent_success(monkeypatch):
    lines = [
        b"data: not-json{{{{\n",
        b"data: [1, 2, 3]\n",
        b"data: [DONE]\n",
    ]
    resp = _run_stream(monkeypatch, _driver(), lines)
    assert resp.error
    assert resp.text == ""
    assert resp.meta["malformed_sse_chunks"] == 2
    assert resp.meta["stream_terminal"] == "empty"



def test_truncated_args_with_tool_calls_finish_still_withheld(monkeypatch):
    lines = [
        _data({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "id": "call_1",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path": "x',
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }),
        b"data: [DONE]\n",
    ]
    resp = _run_stream(monkeypatch, _driver(), lines)
    assert resp.error
    assert "truncated" in resp.error.lower() or "tool" in resp.error.lower()
    assert resp.meta["finish_reason"] == "tool_calls"
    assert resp.meta["stream_terminal"] == "incomplete"
    assert resp.meta["tool_calls"] == []
    assert resp.meta["incomplete_tool_calls"][0]["function"]["name"] == "read_file"


def test_opencode_go_retries_incomplete_tool_stream_without_reemitting_text(monkeypatch):
    """A Go relay cutoff may emit text/name, then no complete tool JSON.

    The retry is silent so the first visible announcement is not duplicated;
    only the complete second response may reach the action parser.
    """
    first = [
        _data({"choices": [{"delta": {"content": "Fanning out..."}}]}),
        _data({"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "call_partial",
            "type": "function",
            "function": {"name": "run_parallel", "arguments": '{"goals": ['},
        }]}, "finish_reason": "tool_calls"}]}),
        b"data: [DONE]\n",
    ]
    second = {
        "choices": [{
            "message": {"content": "", "tool_calls": [{
                "id": "call_recovered",
                "type": "function",
                "function": {"name": "run_parallel", "arguments": '{"goals": []}'},
            }]},
            "finish_reason": "tool_calls",
        }],
        "usage": {"prompt_tokens": 4, "completion_tokens": 3},
    }

    class _JsonResp:
        def __init__(self, payload):
            self._data = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    calls = []

    def urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        calls.append(body)
        if body.get("stream"):
            return _SseResp(first)
        return _JsonResp(second)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    seen = []
    resp = _driver(
        base_url="https://opencode.ai/zen/go/v1", model="deepseek-flash",
    ).chat_stream(
        [{"role": "user", "content": "do the protocol test"}],
        tools=[{"type": "function", "function": {
            "name": "run_parallel", "parameters": {"type": "object"},
        }}],
        on_delta=seen.append,
    )

    assert len(calls) == 2
    assert calls[0]["stream"] is True
    assert "stream" not in calls[1]
    assert seen == ["Fanning out..."]
    assert resp.error is None
    assert resp.text == ""
    assert resp.meta["tool_calls"][0]["function"]["name"] == "run_parallel"
    assert resp.meta["incomplete_retry_recovered"] is True



def test_empty_reasoning_content_field_is_preserved_in_sync_response(monkeypatch):
    class _JsonResp:
        def read(self):
            return json.dumps({
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "ok",
                        "reasoning_content": "",
                    },
                    "finish_reason": "stop",
                }],
            }).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _JsonResp())
    resp = _driver(model="deepseek-flash").chat(
        [{"role": "user", "content": "hi"}],
    )

    assert resp.meta["reasoning"] == ""
    assert resp.meta["reasoning_content"] == ""


def test_duplicate_and_out_of_order_index_assembly(monkeypatch):
    lines = [
        _data({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 1,
                        "id": "call_b",
                        "function": {"name": "beta", "arguments": ""},
                    }],
                },
            }],
        }),
        _data({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "id": "call_a",
                        "function": {"name": "alpha", "arguments": ""},
                    }],
                },
            }],
        }),
        _data({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 1,
                        "function": {"arguments": '{"b":2}'},
                    }],
                },
            }],
        }),
        _data({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "function": {"arguments": '{"a":1}'},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }),
        b"data: [DONE]\n",
    ]
    resp = _run_stream(monkeypatch, _driver(), lines)
    assert resp.error is None
    tool_calls = resp.meta["tool_calls"]
    assert [tc["id"] for tc in tool_calls] == ["call_a", "call_b"]
    assert tool_calls[0]["function"]["arguments"] == '{"a":1}'
    assert tool_calls[1]["function"]["arguments"] == '{"b":2}'



def _run_chat(monkeypatch, driver, payload):
    class _JsonResp:
        def __init__(self, body):
            self._data = json.dumps(body).encode("utf-8")

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: _JsonResp(payload),
    )
    return driver.chat([{"role": "user", "content": "hi"}])



def test_chat_tool_calls_truncated_is_error(monkeypatch):
    resp = _run_chat(monkeypatch, _driver(), {
        "choices": [{
            "message": {
                "content": "",
                "tool_calls": [{
                    "id": "c1",
                    "function": {"name": "read_file", "arguments": '{"path":'},
                }],
            },
            "finish_reason": "tool_calls",
        }],
        "usage": {},
    })
    assert resp.error
    assert resp.meta["tool_calls"] == []
    assert resp.meta["incomplete_tool_calls"]
    assert resp.meta["stream_terminal"] == "incomplete"


def test_chat_legacy_function_call_is_executable(monkeypatch):
    resp = _run_chat(monkeypatch, _driver(), {
        "choices": [{
            "message": {
                "content": "",
                "function_call": {"name": "read_file", "arguments": "{}"},
            },
            "finish_reason": "function_call",
        }],
        "usage": {},
    })
    assert resp.error is None
    assert resp.meta["stream_terminal"] == "tool_calls"
    assert resp.meta["tool_calls"][0]["function"]["name"] == "read_file"


def test_host_overlays_remain_on_the_request(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured[req.full_url] = json.loads(req.data.decode("utf-8"))
        return _SseResp([
            _data({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}),
            b"data: [DONE]\n",
        ])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    tools = [{"type": "function", "function": {"name": "run_command", "parameters": {}}}]

    go = _driver("https://opencode.ai/zen/go/v1", "ox-alpha-free")
    go.chat_stream([{"role": "user", "content": "hi"}], tools=tools, on_delta=lambda _t: None)
    go_body = captured[f"{go.base_url}/chat/completions"]
    assert "stream_options" not in go_body
    assert "parallel_tool_calls" not in go_body

    router = _driver("https://openrouter.ai/api/v1", "stealth/ox-alpha")
    router.chat_stream(
        [{"role": "user", "content": "hi"}], tools=tools, on_delta=lambda _t: None,
    )
    or_body = captured[f"{router.base_url}/chat/completions"]
    assert or_body["parallel_tool_calls"] is True
    assert or_body["stream_options"] == {"include_usage": True}



def test_llama_cpp_requests_and_drains_trailing_usage(monkeypatch):
    captured = {}

    class _LazySse:
        def __init__(self):
            self._sock = _OwnedReadSocket()
            self._tail = io.BytesIO(
                b"\n"
                + _data({
                    "choices": [],
                    "usage": {
                        "prompt_tokens": 3741,
                        "completion_tokens": 32768,
                        "prompt_tokens_details": {"cached_tokens": 2622},
                    },
                })
                + b"\ndata: [DONE]\n\n"
            )

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield _data({
                "choices": [{"delta": {"content": "pong"}, "finish_reason": "stop"}],
            })

        def settimeout(self, _seconds):
            return None

        def read1(self, size):
            return self._tail.read(size)

    def fake_urlopen(req, timeout=None):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _LazySse()

    monkeypatch.setenv("LLAMA_CPP_API_KEY", "local-test-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    driver = OpenAICompatDriver(
        name="llama-cpp:qwen38-cyber",
        model="qwen38-cyber",
        base_url="http://127.0.0.1:8080/v1",
        api_key_env="LLAMA_CPP_API_KEY",
        extra_body={"stream_options": {"include_usage": True, "future": "ok"}},
    )
    resp = driver.chat_stream(
        [{"role": "user", "content": "ping"}],
        on_delta=lambda _t: None,
    )
    assert captured["body"]["stream_options"] == {
        "include_usage": True,
        "future": "ok",
    }
    assert resp.error is None
    assert resp.text == "pong"
    assert resp.tokens_in == 3741
    assert resp.tokens_out == 32768
    assert resp.meta["cache_read_tokens"] == 2622
    assert resp.meta["raw_usage"]["completion_tokens"] == 32768
    assert resp.meta["finish_reason"] == "stop"
    assert resp.meta["stream_terminal"] == "stop"
    assert resp.meta["saw_done"] is False



@pytest.mark.parametrize("tail", [b"", b"\ndata: [DONE]\n\n", b"\ndata: not-json\n\n"])
def test_llama_cpp_missing_or_malformed_usage_preserves_finish(monkeypatch, tail):
    class _Tail:
        def __init__(self):
            self._sock = _OwnedReadSocket()
            self.tail = io.BytesIO(tail)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield _data({
                "choices": [{"delta": {"content": "partial"}, "finish_reason": "length"}],
            })

        def settimeout(self, _seconds):
            return None

        def read1(self, size):
            return self.tail.read(size)

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Tail())
    driver = OpenAICompatDriver(
        name="llama-cpp:qwen",
        model="qwen",
        base_url="http://127.0.0.1:8080/v1",
        api_key_env="UNUSED",
        max_tokens=0,
    )
    resp = driver.chat_stream(
        [{"role": "user", "content": "ping"}], on_delta=lambda _t: None,
    )
    assert resp.meta["finish_reason"] == "length"
    assert resp.meta["stream_terminal"] == "length"
    assert resp.error
    assert resp.tokens_in == 0
    assert resp.tokens_out == 0



def test_llama_cpp_httpresponse_chunk_header_is_absolutely_bounded(monkeypatch):
    client, server = socket.socketpair()
    stop = threading.Event()

    terminal = _data({
        "choices": [{"delta": {"content": "pong"}, "finish_reason": "stop"}],
    }) + b"\n"

    def serve():
        with server:
            try:
                server.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: text/event-stream\r\n"
                    b"Transfer-Encoding: chunked\r\n"
                    b"Connection: close\r\n\r\n"
                    + f"{len(terminal):x}\r\n".encode("ascii")
                    + terminal
                    + b"\r\n"
                )
                for _ in range(100):
                    if stop.wait(0.01):
                        return
                    server.sendall(b"1")
            except OSError:
                return

    server_thread = threading.Thread(target=serve, daemon=True)
    server_thread.start()
    raw_response = http.client.HTTPResponse(client)
    raw_response.begin()
    monkeypatch.setattr(openai_compat, "_LLAMA_CPP_USAGE_TAIL_SECONDS", 0.05)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: raw_response)
    driver = OpenAICompatDriver(
        name="llama-cpp:qwen",
        model="qwen",
        base_url="http://127.0.0.1:8080/v1",
        api_key_env="UNUSED",
    )
    started = time.monotonic()
    try:
        resp = driver.chat_stream(
            [{"role": "user", "content": "ping"}], on_delta=lambda _t: None,
        )
        elapsed = time.monotonic() - started
    finally:
        stop.set()
        client.close()
        server_thread.join(timeout=2.0)

    assert not server_thread.is_alive()
    assert elapsed < 0.3
    assert resp.error is None
    assert resp.text == "pong"
    assert resp.meta["finish_reason"] == "stop"
    assert not any(
        thread.name == "llama-cpp-usage-tail-deadline"
        for thread in threading.enumerate()
    )


@pytest.mark.parametrize("rejected_param", [
    "stream_options",
    "stream_options.include_usage",
    "include_usage",
])
def test_llama_cpp_stream_options_400_falls_back_once_and_stays_omitted(
    monkeypatch, rejected_param,
):
    bodies = []

    class _JsonResponse:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({
                "choices": [{
                    "message": {"content": "fallback", "tool_calls": []},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1},
            }).encode("utf-8")

    def fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        bodies.append(body)
        if len(bodies) == 1:
            detail = json.dumps({
                "error": {
                    "param": rejected_param,
                    "message": "unsupported stream_options value secret-value",
                },
            }).encode("utf-8")
            raise urllib.error.HTTPError(
                req.full_url, 400, "bad", {}, io.BytesIO(detail),
            )
        if body.get("stream") is True:
            return _SseResp([
                _data({
                    "choices": [{
                        "delta": {"content": "next"},
                        "finish_reason": "stop",
                    }],
                }),
            ])
        return _JsonResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    driver = OpenAICompatDriver(
        name="llama-cpp:qwen",
        model="qwen",
        base_url="http://127.0.0.1:8080/v1",
        api_key_env="UNUSED",
    )
    first = driver.chat_stream(
        [{"role": "user", "content": "ping"}], on_delta=lambda _t: None,
    )
    second = driver.chat_stream(
        [{"role": "user", "content": "again"}], on_delta=lambda _t: None,
    )

    assert len(bodies) == 3
    assert bodies[0]["stream_options"]["include_usage"] is True
    assert bodies[1].get("stream") is not True
    assert "stream_options" not in bodies[1]
    assert bodies[2]["stream"] is True
    assert "stream_options" not in bodies[2]
    assert first.text == "fallback"
    assert first.meta["recovery_attempted"] is True
    assert first.meta["retry_attempts"] == 2
    assert first.meta["omitted_provider_controls"] == ["stream_options"]
    assert second.text == "next"
    assert second.meta["omitted_provider_controls"] == ["stream_options"]
    assert "secret-value" not in json.dumps(first.meta)
    fresh_driver = OpenAICompatDriver(
        name="llama-cpp:fresh",
        model="qwen",
        base_url="http://127.0.0.1:8080/v1",
        api_key_env="UNUSED",
    )
    assert fresh_driver._build_chat_body([], stream=True)["stream_options"] == {
        "include_usage": True,
    }




def test_stop_finish_with_complete_tool_calls_is_executable():
    """llama.cpp/Qwen often emit delta.tool_calls then finish_reason=stop."""
    def _lines():
        yield _data({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "id": "call_wiki",
                        "type": "function",
                        "function": {
                            "name": "query_wiki",
                            "arguments": '{"question":"prior findings on example service"}',
                        },
                    }, {
                        "index": 1,
                        "id": "call_fetch",
                        "type": "function",
                        "function": {
                            "name": "web_fetch",
                            "arguments": '{"url":"https://example.com/docs"}',
                        },
                    }],
                },
                "finish_reason": "stop",
            }],
        })
        n = 0
        while True:
            n += 1
            if n > 50:
                raise AssertionError("parser waited for [DONE] after stop+tools")
            yield b": keepalive\n"

    parsed = _consume_openai_chat_sse(_lines(), end_on_finish=True)
    assert parsed["error"] is None
    assert parsed["finish_reason"] == "stop"
    assert parsed["stream_terminal"] == "tool_calls"
    names = [tc["function"]["name"] for tc in parsed["tool_calls"]]
    assert names == ["query_wiki", "web_fetch"]
    assert parsed["saw_done"] is False
