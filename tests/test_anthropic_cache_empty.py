"""Prompt-cache markers must never land on an empty text block.

Real report: after enabling history prefix caching, Anthropic returned
HTTP 400 'cache_control cannot be set for empty text blocks' -- the marker was
placed on a message whose text was empty. This guards that an empty / whitespace
last message does not get a cache_control marker (which 400s the whole request).

Also: native AnthropicDriver must walk history markers back to cache carriers
(shared ``history_cache_carriers``) so empty/whitespace tails do not waste the
≤2 history breakpoint slots.

Hermetic: builds the request body directly, no network.
"""
from pmharness.drivers.anthropic import AnthropicDriver


def _driver():
    return AnthropicDriver("claude", "claude-opus-4-8", enable_prompt_cache=True)



def _marker_on(msg):
    content = msg.get("content")
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("cache_control"):
                return blk["cache_control"]
    return None


def _count_message_cache_markers(body) -> int:
    n = 0
    for m in body.get("messages", []):
        if _marker_on(m) is not None:
            n += 1
    return n



def test_native_empty_tail_preserves_four_breakpoint_budget():
    """system + last-tool + two walked-back history carriers ≤ 4."""
    d = _driver()
    tools = [{
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "desc",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }]
    msgs = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
        {"role": "user", "content": "c"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "\t"},
    ]
    body = d._build_body(msgs, tools=tools, system="SYS")
    n = 0
    if isinstance(body.get("system"), list):
        n += sum(1 for b in body["system"] if isinstance(b, dict) and b.get("cache_control"))
    n += _count_message_cache_markers(body)
    for t in body.get("tools") or []:
        if isinstance(t, dict) and t.get("cache_control"):
            n += 1
    assert n <= 4
    assert body["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert _marker_on(body["messages"][1]) is not None  # assistant b
    assert _marker_on(body["messages"][2]) is not None  # user c
    assert len(body["messages"]) == 3
