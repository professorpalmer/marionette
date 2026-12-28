"""llama.cpp reasoning-budget report: captured per step, counted per session."""

from __future__ import annotations

import io
import os
import urllib.request


from pmharness.drivers.openai_compat import OpenAICompatDriver
from tests.test_openai_compat_stream_terminals import _OwnedReadSocket, _data

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _stream(monkeypatch, finish_chunk: dict, tail: dict | None = None):
    class _Sse:
        def __init__(self):
            self._sock = _OwnedReadSocket()
            body = b"\n" + _data(tail) if tail is not None else b""
            self._tail = io.BytesIO(body + b"\ndata: [DONE]\n\n")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield _data({"choices": [{"delta": {"reasoning_content": "hmm"}}]})
            yield _data(finish_chunk)

        def settimeout(self, _seconds):
            return None

        def read1(self, size):
            return self._tail.read(size)

    monkeypatch.setenv("LLAMA_CPP_API_KEY", "local-test-key")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Sse())
    driver = OpenAICompatDriver(
        name="llama-cpp:bonsai", model="bonsai",
        base_url="http://127.0.0.1:8080/v1", api_key_env="LLAMA_CPP_API_KEY",
    )
    return driver.chat_stream([{"role": "user", "content": "go"}], on_delta=lambda _t: None)


def test_force_close_on_the_final_chunk_is_counted(monkeypatch):
    resp = _stream(monkeypatch, {
        "choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20490,
                  "completion_tokens_details": {"reasoning_tokens": 20480}},
        "timings": {"reasoning_budget_exhausted": True, "reasoning_n": 20480},
    })
    assert resp.error is None
    assert resp.meta["stream_performance"] == {
        "reasoning_budget_reported_count": 1,
        "reasoning_budget_exhausted_count": 1,
        "reasoning_tokens": 20480,
    }
