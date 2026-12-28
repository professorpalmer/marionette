"""Prompt-cache affinity: stable harness_session_id → pilot session_id kwarg."""
from __future__ import annotations

import queue
from types import SimpleNamespace


from harness.send_loop_phases import (
    run_stream,
)
from pmharness.drivers.codex_responses import CodexResponsesDriver


def _stream_session(pilot, harness_session_id: str, *, messages=None):
    history = messages or [{"role": "user", "content": "hi"}]
    return SimpleNamespace(
        pilot=pilot,
        harness_session_id=harness_session_id,
        _messages_for_provider=lambda: history,
    )



def test_codex_build_body_sets_prompt_cache_key_from_session_id():
    from pmharness.drivers.codex_responses import _codex_logical_thread_id
    from pmharness.drivers.prompt_cache import durable_codex_prompt_cache_key

    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5")
    body = driver._build_body(
        [{"role": "user", "content": "hello"}],
        session_id="codex-stable-sess",
    )
    expected_key = durable_codex_prompt_cache_key("codex-stable-sess")
    expected_thread = _codex_logical_thread_id(expected_key)
    assert body["prompt_cache_key"] == expected_key
    assert expected_thread and expected_thread != expected_key
    assert body["client_metadata"] == {
        "session_id": expected_key,
        "thread_id": expected_thread,
    }



def test_codex_chat_stream_wires_session_id_to_body(monkeypatch):
    """End-to-end: run_stream session_id → CodexResponsesDriver._build_body."""
    from pmharness.drivers.prompt_cache import durable_codex_prompt_cache_key

    posted: list[dict] = []

    class _CaptureDriver(CodexResponsesDriver):
        def _post_stream(self, body, **kwargs):
            posted.append(body)
            return SimpleNamespace(
                text="ok",
                tokens_in=0,
                tokens_out=0,
                latency_ms=0,
                model=self.name,
                meta={},
            )

    driver = _CaptureDriver(name="openai-codex/test", model="gpt-5")
    session = _stream_session(
        SimpleNamespace(chat_stream=driver.chat_stream, supports_streaming=True),
        "codex-wire-sess",
    )
    q: queue.Queue = queue.Queue()
    run_stream(session, q, [], "sys")
    while not q.empty():
        q.get_nowait()

    assert posted, "expected Codex driver to post a body"
    assert posted[0]["prompt_cache_key"] == durable_codex_prompt_cache_key(
        "codex-wire-sess"
    )
