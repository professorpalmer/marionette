"""GPT-5.6 Codex prompt-cache: durable key, breakpoint placement, usage, meters.

Hermetic wire-shape / parsing tests.
"""
from __future__ import annotations

import json
from typing import List

import pytest

from pmharness.drivers.codex_responses import CodexResponsesDriver
from pmharness.drivers.prompt_cache import (
    CODEX_CACHE_BOUNDARY_TEXT,
    apply_codex_responses_prompt_cache,
    clear_codex_prompt_cache_breakpoint_memory,
    codex_prompt_cache_breakpoint_enabled,
    codex_prompt_cache_breakpoint_known_unsupported,
    durable_codex_prompt_cache_key,
    mark_codex_prompt_cache_breakpoint_unsupported,
)


@pytest.fixture(autouse=True)
def _clear_codex_breakpoint_memory():
    clear_codex_prompt_cache_breakpoint_memory()
    yield
    clear_codex_prompt_cache_breakpoint_memory()


def _header_value(headers: dict[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _tools() -> list:
    return [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
    ]


def _boundary_breakpoint(body: dict) -> dict | None:
    for item in body.get("input") or []:
        if not isinstance(item, dict):
            continue
        if item.get("role") != "developer":
            continue
        for part in item.get("content") or []:
            if (
                isinstance(part, dict)
                and part.get("text") == CODEX_CACHE_BOUNDARY_TEXT
            ):
                return part.get("prompt_cache_breakpoint")
    return None



def test_breakpoint_gate_auto_and_env(monkeypatch):
    monkeypatch.delenv("HARNESS_PROMPT_CACHE", raising=False)
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "auto")
    assert codex_prompt_cache_breakpoint_enabled("gpt-5.6-sol") is True
    assert codex_prompt_cache_breakpoint_enabled("gpt-5.5") is False

    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "off")
    assert codex_prompt_cache_breakpoint_enabled("gpt-5.6-sol") is False

    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "on")
    assert codex_prompt_cache_breakpoint_enabled("gpt-5.5") is True

    monkeypatch.setenv("HARNESS_PROMPT_CACHE", "0")
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "on")
    assert codex_prompt_cache_breakpoint_enabled("gpt-5.6-sol") is False



def test_build_body_gpt56_places_breakpoint_before_user_history(monkeypatch):
    monkeypatch.delenv("HARNESS_PROMPT_CACHE", raising=False)
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "auto")
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5.6-sol")
    body = driver._build_body(
        [
            {"role": "user", "content": "turn one"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "turn two"},
        ],
        tools=_tools(),
        system="You are Marionette.",
        session_id="sess-cache-1",
    )
    assert body["prompt_cache_key"] == durable_codex_prompt_cache_key("sess-cache-1")
    assert body["prompt_cache_options"] == {"mode": "explicit", "ttl": "30m"}
    assert body["store"] is False
    assert body["stream"] is True
    assert _boundary_breakpoint(body) == {"mode": "explicit"}

    inp = body["input"]
    assert inp[0]["role"] == "developer"
    assert inp[0]["content"][0]["text"] == CODEX_CACHE_BOUNDARY_TEXT
    # Changing user/tool history stays AFTER the stable boundary.
    roles_after = [i.get("role") or i.get("type") for i in inp[1:]]
    assert "user" in roles_after
    assert all(
        not (
            isinstance(part, dict) and part.get("prompt_cache_breakpoint")
        )
        for item in inp[1:]
        if isinstance(item, dict)
        for part in (item.get("content") or [])
    )



def test_stable_key_identical_across_turns_and_pilot_steps(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "auto")
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5.6-terra")
    sid = "chat-affinity-9"
    keys: List[str] = []
    for msgs in (
        [{"role": "user", "content": "a"}],
        [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": "c"},
        ],
        [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": "c"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "file"},
            {"role": "user", "content": "continue"},
        ],
    ):
        body = driver._build_body(msgs, tools=_tools(), session_id=sid)
        keys.append(body["prompt_cache_key"])
        assert _boundary_breakpoint(body) == {"mode": "explicit"}
        # Boundary remains index 0 even as history grows.
        assert body["input"][0]["content"][0]["text"] == CODEX_CACHE_BOUNDARY_TEXT
    assert keys == [keys[0], keys[0], keys[0]]



def test_http_400_strips_breakpoint_and_retries(monkeypatch):
    """Codex backend rejecting prompt_cache_options → strip + retry with key only."""
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "on")
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5.6-sol")
    bodies: list[dict] = []
    captured_headers: list[dict[str, str]] = []
    from pmharness.drivers.codex_responses import _codex_logical_thread_id

    expected_key = durable_codex_prompt_cache_key("retry-sess")
    expected_thread = _codex_logical_thread_id(expected_key)

    class _FakeHTTPError(Exception):
        def __init__(self, code: int, payload: bytes):
            self.code = code
            self._payload = payload

        def read(self):
            return self._payload

    posted = {"n": 0}

    def fake_urlopen(req, timeout=0):  # noqa: ARG001
        body = json.loads(req.data.decode("utf-8"))
        bodies.append(body)
        captured_headers.append(dict(req.headers))
        posted["n"] += 1
        if posted["n"] == 1:
            assert "prompt_cache_options" in body
            raise _FakeHTTPError(
                400,
                b'{"detail":"Unsupported parameter: \'prompt_cache_options\'"}',
            )

        # Second attempt: extensions gone, key retained.
        assert "prompt_cache_options" not in body
        assert body.get("prompt_cache_key")
        assert _boundary_breakpoint(body) is None

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                done = {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                        "output": [],
                    },
                }
                yield f"data: {json.dumps(done)}\n".encode("utf-8")

        return _Resp()

    import urllib.error
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    # Make isinstance checks see our fake as HTTPError for the driver path.
    monkeypatch.setattr(urllib.error, "HTTPError", _FakeHTTPError)
    monkeypatch.setenv("OPENAI_CODEX_TOKEN", "tok-test")

    # Bypass credential pool; use env token.
    monkeypatch.setattr(driver, "_key", lambda: "tok-test")

    body = driver._build_body(
        [{"role": "user", "content": "hi"}],
        session_id="retry-sess",
    )
    assert "prompt_cache_options" in body
    resp = driver._post_stream(body)
    assert resp.error is None
    assert posted["n"] == 2
    assert len(bodies) == 2
    assert len(captured_headers) == 2
    assert expected_thread and expected_thread != expected_key
    for hdrs in captured_headers:
        assert _header_value(hdrs, "session-id") == expected_key
        assert _header_value(hdrs, "thread-id") == expected_thread
        # Native Codex: x-client-request-id = logical thread id (stable).
        assert _header_value(hdrs, "x-client-request-id") == expected_thread
    assert _header_value(captured_headers[0], "session-id") == _header_value(
        captured_headers[1], "session-id"
    )
    assert _header_value(captured_headers[0], "x-client-request-id") == _header_value(
        captured_headers[1], "x-client-request-id"
    )
    # Capability memory: later builds omit the rejected extensions.
    assert codex_prompt_cache_breakpoint_known_unsupported(
        driver.base_url, driver.model,
    )
    next_body = driver._build_body(
        [{"role": "user", "content": "again"}],
        session_id="retry-sess",
    )
    assert next_body["prompt_cache_key"] == expected_key
    assert "prompt_cache_options" not in next_body
    assert _boundary_breakpoint(next_body) is None
    # Receipt diagnostics: initial had explicit breakpoint/options; final stripped.
    pc = (resp.meta or {}).get("prompt_cache") or {}
    assert pc["initial"]["explicit_breakpoint"] is True
    assert pc["initial"]["prompt_cache_options"] == {"mode": "explicit", "ttl": "30m"}
    assert pc["initial"]["prompt_cache_key"] == expected_key
    assert pc["final"]["explicit_breakpoint"] is False
    assert pc["final"]["prompt_cache_options"] is None
    assert pc["final"]["prompt_cache_key"] == expected_key
    assert pc["final"]["prompt_cache_key_present"] is True
    diag_blob = json.dumps(pc)
    assert "Authorization" not in diag_blob
    assert "tok-test" not in diag_blob
    assert "hi" not in diag_blob



def test_build_body_exception_fallback_uses_durable_key(monkeypatch):
    """_build_body except-path must not stamp the raw session id."""
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "off")
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5")
    sid = "fallback-raw-sess"

    def boom(*_a, **_k):
        raise RuntimeError("stamp failed")

    monkeypatch.setattr(
        "pmharness.drivers.prompt_cache.apply_codex_responses_prompt_cache",
        boom,
    )
    body = driver._build_body(
        [{"role": "user", "content": "hi"}],
        session_id=sid,
    )
    assert body["prompt_cache_key"] == durable_codex_prompt_cache_key(sid)
    assert body["prompt_cache_key"] != sid



def test_breakpoint_capability_memory_skips_repeat_extensions(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "on")
    base = "https://chatgpt.com/backend-api/codex"
    model = "gpt-5.6-sol"
    assert not codex_prompt_cache_breakpoint_known_unsupported(base, model)
    mark_codex_prompt_cache_breakpoint_unsupported(base, model)
    body = {
        "model": model,
        "instructions": "sys",
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "hi"}],
            }
        ],
    }
    detail = apply_codex_responses_prompt_cache(
        body, model=model, session_id="mem-sess", base_url=base,
    )
    assert detail["reason"] == "breakpoint_unsupported_cached"
    assert detail["breakpoint"] is False
    assert body["prompt_cache_key"] == durable_codex_prompt_cache_key("mem-sess")
    assert "prompt_cache_options" not in body
    # Different model is unaffected.
    other = {
        "model": "gpt-5.6-terra",
        "input": list(body["input"]),
    }
    other_detail = apply_codex_responses_prompt_cache(
        other, model="gpt-5.6-terra", session_id="mem-sess", base_url=base,
    )
    assert other_detail["breakpoint"] is True
