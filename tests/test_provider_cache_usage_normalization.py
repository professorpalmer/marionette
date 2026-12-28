"""Hermetic provider cache-usage normalization + provenance coverage.

Covers the shared token-usage seam aliases, OpenAICompatDriver metadata,
Bedrock Converse camelCase cache fields, and Anthropic TTL provenance.
No live API calls.
"""

from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

import pytest

from pmharness.drivers.anthropic import (
    AnthropicDriver,
)
from pmharness.drivers.bedrock import (
    BedrockDriver,
)
from pmharness.drivers.openai_compat import OpenAICompatDriver
import pmharness.drivers.retry


@pytest.fixture(autouse=True)
def mock_retry_sleep(monkeypatch):
    orig = pmharness.drivers.retry.with_retry

    def _wrapped(fn, **kwargs):
        kwargs["sleep"] = lambda _x: None
        return orig(fn, **kwargs)

    monkeypatch.setattr(pmharness.drivers.retry, "with_retry", _wrapped)


# ---------------------------------------------------------------------------
# Shared seam aliases
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# OpenAICompatDriver
# ---------------------------------------------------------------------------


def _fake_json_response(payload: dict):
    raw = json.dumps(payload).encode("utf-8")

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return raw

    return FakeResponse()


def _capturing_openai_response(monkeypatch, captured):
    def mock_urlopen(req, timeout=None):
        captured.update(json.loads(req.data.decode("utf-8")))
        return _fake_json_response({
            "choices": [{
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        })

    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)


def _capturing_openai_stream(monkeypatch, captured):
    sse = (
        'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":1,"completion_tokens":1}}\n\n'
        "data: [DONE]\n\n"
    )

    class FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def __iter__(self):
            for line in sse.splitlines(keepends=True):
                yield line.encode("utf-8")

    def mock_urlopen(req, timeout=None):
        captured.update(json.loads(req.data.decode("utf-8")))
        return FakeStream()

    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)



def test_openai_compat_gpt_5_streaming_tools_disable_reasoning_effort(monkeypatch):
    driver = OpenAICompatDriver(
        name="openai:gpt-5.6-luna",
        model="gpt-5.6-luna",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        enable_reasoning=True,
    )
    driver._key = lambda: "fake-key"
    captured = {}
    _capturing_openai_stream(monkeypatch, captured)

    response = driver.chat_stream(
        [{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "noop", "parameters": {}}}],
        on_delta=lambda _text: None,
    )

    assert response.error is None
    assert captured["reasoning_effort"] == "none"
    assert "reasoning" not in captured


def test_openai_compat_gpt_5_extra_body_cannot_reintroduce_rejected_fields(monkeypatch):
    driver = OpenAICompatDriver(
        name="openai:gpt-5.6-luna",
        model="gpt-5.6-luna",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        max_tokens=8000,
        extra_body={
            "temperature": 0.2,
            "max_tokens": 99,
            "reasoning": {"max_tokens": 1024},
        },
    )
    driver._key = lambda: "fake-key"
    captured = {}
    _capturing_openai_response(monkeypatch, captured)

    response = driver.complete("hi", system="sys")

    assert response.error is None
    assert captured["max_completion_tokens"] == 8000
    assert "max_tokens" not in captured
    assert "temperature" not in captured
    assert "reasoning" not in captured



def test_openai_compat_gpt_5_tools_omit_reasoning_disable(monkeypatch):
    driver = OpenAICompatDriver(
        name="openai:gpt-5.6-luna",
        model="gpt-5.6-luna",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        enable_reasoning=True,
    )
    driver._key = lambda: "fake-key"
    driver._omit_reasoning_disable = True
    captured = {}
    _capturing_openai_response(monkeypatch, captured)

    response = driver.chat(
        [{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "noop", "parameters": {}}}],
    )

    assert response.error is None
    assert "reasoning_effort" not in captured
    assert "reasoning" not in captured



def test_openai_compat_usage_meta_reads_alias_shapes(monkeypatch):
    driver = OpenAICompatDriver(
        name="openai-test",
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
    )
    driver._key = lambda: "fake-key"

    shapes = [
        {
            "prompt_tokens": 200,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 150},
            "expected_read": 150,
            "expected_write": None,  # write field absent → omitted
        },
        {
            "prompt_tokens": 300,
            "completion_tokens": 12,
            "cached_input_tokens": 180,
            "cacheWriteInputTokens": 40,
            "expected_read": 180,
            "expected_write": 40,
        },
        {
            "input_tokens": 400,
            "output_tokens": 8,
            "input_tokens_details": {
                "cachedInputTokens": 220,
                "cacheWriteInputTokens": 30,
            },
            "expected_read": 220,
            "expected_write": 30,
        },
        {
            "prompt_tokens": 500,
            "completion_tokens": 9,
            "cacheReadInputTokenCount": 310,
            "expected_read": 310,
            "expected_write": None,
        },
    ]

    for shape in shapes:
        expected_read = shape["expected_read"]
        expected_write = shape["expected_write"]
        usage = {
            k: v
            for k, v in shape.items()
            if k not in ("expected_read", "expected_write")
        }
        expected_tin = int(
            usage.get("prompt_tokens") or usage.get("input_tokens") or 0
        )

        def mock_urlopen(req, timeout=None, _usage=usage):
            return _fake_json_response(
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": _usage,
                }
            )

        monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)
        resp = driver.complete("hi", system="sys")
        assert resp.meta["cache_read_tokens"] == expected_read
        if expected_write is None:
            assert "cache_write_tokens" not in resp.meta
        else:
            assert resp.meta["cache_write_tokens"] == expected_write
        assert resp.meta["raw_usage"] == usage
        # Full prompt total is not inflated when cache is a subset.
        assert resp.tokens_in == expected_tin



# ---------------------------------------------------------------------------
# Bedrock
# ---------------------------------------------------------------------------



def test_bedrock_turn_to_response_preserves_raw_and_camelcase_cache():
    driver = BedrockDriver(
        name="bedrock:claude",
        model="anthropic.claude-sonnet-4-20250514-v1:0",
    )
    raw_usage = {
        "inputTokens": 10,
        "outputTokens": 3,
        "cacheReadInputTokenCount": 90,
        "cacheWriteInputTokens": 10,
    }
    turn = SimpleNamespace(
        text="hi",
        tool_calls=[],
        finish_reason="end_turn",
        usage=raw_usage,
    )
    resp = driver._turn_to_response(turn, latency_ms=1.0)
    assert resp.tokens_in == 110
    assert resp.tokens_out == 3
    assert resp.meta["cache_read_tokens"] == 90
    assert resp.meta["cache_write_tokens"] == 10
    assert resp.meta["raw_usage"] == raw_usage


# ---------------------------------------------------------------------------
# Anthropic TTL provenance
# ---------------------------------------------------------------------------



def test_anthropic_driver_meta_surfaces_ttl_provenance(monkeypatch):
    driver = AnthropicDriver(
        name="claude-test",
        model="claude-3-haiku-20240307",
        api_key_env="ANTHROPIC_API_KEY",
        enable_prompt_cache=True,
    )
    driver._key = lambda: "fake-key"
    monkeypatch.delenv("HARNESS_ANTHROPIC_CACHE_TTL", raising=False)

    def mock_urlopen(req, timeout=None):
        payload = {
            "content": [{"type": "text", "text": "ok"}],
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_creation_input_tokens": 80,
                "cache_read_input_tokens": 10,
            },
            "stop_reason": "end_turn",
        }
        return _fake_json_response(payload)

    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)
    resp = driver.complete("hi", system="sys")
    assert resp.meta["cache_write_tokens"] == 80
    assert resp.meta["cache_read_tokens"] == 10
    assert resp.meta["cache_write_1h_tokens"] == 80
    assert resp.meta["cache_write_ttl_basis"] == "inferred"
    assert resp.meta["cache_write_basis"] == "provider"
    assert resp.meta["cache_read_basis"] == "provider"
    assert resp.meta["raw_usage"]["cache_creation_input_tokens"] == 80
    assert "cache_creation" not in resp.meta["raw_usage"]


# ---------------------------------------------------------------------------
# OpenAI-compat: omit absent cache fields; keep explicit zeros; served_model
# ---------------------------------------------------------------------------
