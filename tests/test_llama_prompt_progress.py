"""llama-server prompt-read progress keeps a local stream alive."""

from __future__ import annotations

import json
import urllib.request

from pmharness.drivers import openai_compat
from pmharness.drivers.openai_compat import (
    OpenAICompatDriver,
)


def _line(payload: dict) -> bytes:
    return ("data: " + json.dumps(payload) + "\n").encode("utf-8")


def _progress(done: int, total: int = 40960) -> dict:
    return {
        "choices": [],
        "prompt_progress": {"total": total, "cache": 0, "processed": done, "time_ms": 10},
    }


def _llama_driver() -> OpenAICompatDriver:
    return OpenAICompatDriver(
        name="llama-cpp:qwen",
        model="qwen",
        base_url="http://127.0.0.1:8080/v1",
        api_key_env="LLAMA_CPP_API_KEY",
    )



def test_chat_stream_turns_progress_into_rate_limited_notices(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(openai_compat.time, "monotonic", lambda: clock["t"])

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            for done, step in ((0, 0.0), (4096, 0.5), (8192, 1.6), (16384, 1.0), (40960, 3.0)):
                clock["t"] += step
                yield _line(_progress(done))
            yield _line({"choices": [{"delta": {"content": "pong"}, "finish_reason": "stop"}]})
            yield b"data: [DONE]\n"

    sent = {}

    def fake_urlopen(req, timeout=None):
        sent["body"] = json.loads(req.data.decode("utf-8"))
        return _Stream()

    monkeypatch.setenv("LLAMA_CPP_API_KEY", "local")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    notices = []
    resp = _llama_driver().chat_stream(
        [{"role": "user", "content": "ping"}],
        on_delta=lambda _t: None,
        on_wait_notice=notices.append,
    )
    assert sent["body"]["return_progress"] is True
    assert resp.error is None and resp.text == "pong"
    # t=1000 (0%), 1000.5 dropped, 1002.1 (20%), 1003.1 dropped, 1006.1 (100%).
    assert notices == [
        "Reading prompt: 0 of 40960 tokens (0%)",
        "Reading prompt: 8192 of 40960 tokens (20%)",
        "Reading prompt: 40960 of 40960 tokens (100%)",
    ]
