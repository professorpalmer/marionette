"""OpenAI-compat / OpenRouter explicit prompt-cache stamping.

OpenRouter requires EXPLICIT cache_control for Anthropic Claude and Alibaba
Qwen, and Gemini caches nothing through OpenRouter without one. Automatic-cache
models (gpt, grok, …) must NOT get invented markers.
Hermetic: builds request bodies via OpenAICompatDriver._prepare_body, no network.
"""
from __future__ import annotations


from pmharness.drivers.openai_compat import OpenAICompatDriver
from pmharness.drivers.prompt_cache import (
    _can_carry_marker,
)


def _driver(
    model: str,
    *,
    base_url: str = "https://openrouter.ai/api/v1",
    session_id: str | None = None,
) -> OpenAICompatDriver:
    return OpenAICompatDriver(
        name="test",
        model=model,
        base_url=base_url,
        api_key_env="OPENROUTER_API_KEY",
        session_id=session_id,
    )


def _openai_tool(name: str = "read_file") -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "desc",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }


def _sample_body(*, tools: bool = True) -> dict:
    body = {
        "model": "placeholder",
        "messages": [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "second"},
            {"role": "user", "content": "third"},
        ],
        "temperature": 0.0,
        "max_tokens": 100,
    }
    if tools:
        body["tools"] = [_openai_tool("a"), _openai_tool("b")]
        body["tool_choice"] = "auto"
    return body


def _count_cache_markers(body: dict) -> int:
    n = 0
    for m in body.get("messages") or []:
        c = m.get("content")
        if isinstance(c, list):
            n += sum(1 for b in c if isinstance(b, dict) and b.get("cache_control"))
        elif isinstance(c, dict) and c.get("cache_control"):
            n += 1
    for t in body.get("tools") or []:
        if isinstance(t, dict) and t.get("cache_control"):
            n += 1
    return n


def _marker_on_msg(msg: dict):
    c = msg.get("content")
    if isinstance(c, list):
        for b in c:
            if isinstance(b, dict) and b.get("cache_control"):
                return b["cache_control"]
    return None



def test_claude_via_openrouter_stamps_all_1h_including_history():
    d = _driver("anthropic/claude-sonnet-4")
    body = _sample_body()
    d._prepare_body(body, messages=body["messages"], system="You are helpful.")

    sys_msg = body["messages"][0]
    assert _marker_on_msg(sys_msg) == {"type": "ephemeral", "ttl": "1h"}
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}

    # History: last + second-to-last non-system messages also get ttl:1h
    assert _marker_on_msg(body["messages"][-1]) == {"type": "ephemeral", "ttl": "1h"}
    assert _marker_on_msg(body["messages"][-2]) == {"type": "ephemeral", "ttl": "1h"}
    assert _count_cache_markers(body) <= 4


def test_qwen_stamps_ephemeral_without_ttl():
    d = _driver("qwen/qwen3-coder-plus")
    body = _sample_body()
    d._prepare_body(body, messages=body["messages"], system="You are helpful.")

    assert _marker_on_msg(body["messages"][0]) == {"type": "ephemeral"}
    assert "ttl" not in _marker_on_msg(body["messages"][0])
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "ttl" not in body["tools"][-1]["cache_control"]
    # Qwen: stable markers only — no history breakpoints
    assert _marker_on_msg(body["messages"][-1]) is None
    assert _marker_on_msg(body["messages"][-2]) is None



def test_can_carry_marker_skips_empty_envelopes():
    assert _can_carry_marker({"role": "user", "content": "text"}) is True
    assert _can_carry_marker({"role": "assistant", "content": ""}) is False
    assert _can_carry_marker({"role": "assistant", "content": None}) is False
    assert _can_carry_marker({"role": "assistant", "content": "   "}) is False
    assert _can_carry_marker({"role": "tool", "content": ""}) is False
    assert _can_carry_marker({"role": "tool", "content": "result"}) is True
    assert _can_carry_marker({"role": "user", "content": []}) is False
    assert _can_carry_marker(
        {"role": "user", "content": [{"type": "text", "text": "a"}, "raw"]}
    ) is False
    assert _can_carry_marker(
        {"role": "user", "content": [{"type": "text", "text": "   "}]}
    ) is False



def test_gemini_via_openrouter_marks_only_the_message_before_the_newest():
    """Measured on OpenRouter (gemini-3.8-flash, 4 growing steps): no marker
    cached 0 tokens; this marker cached 10.7k-15.4k at 4-5x lower cost and
    survived a 6-minute idle gap. A marker on the newest message (alone or
    with the system one) made OpenRouter bill the prompt twice."""
    d = _driver("google/gemini-3.8-flash")
    body = _sample_body()
    d._prepare_body(body, messages=body["messages"], system="You are helpful.")
    assert _count_cache_markers(body) == 1
    assert _marker_on_msg(body["messages"][-2]) == {"type": "ephemeral"}
    assert _marker_on_msg(body["messages"][-1]) is None
