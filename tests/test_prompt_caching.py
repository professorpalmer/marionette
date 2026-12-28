import json
import urllib.request
import urllib.error
import pytest

from pmharness.drivers.openai_compat import OpenAICompatDriver
from pmharness.drivers.anthropic import AnthropicDriver
import pmharness.drivers.retry


@pytest.fixture(autouse=True)
def mock_retry_sleep(monkeypatch):
    orig_with_retry = pmharness.drivers.retry.with_retry
    def mock_with_retry(fn, **kwargs):
        kwargs["sleep"] = lambda x: None
        return orig_with_retry(fn, **kwargs)
    monkeypatch.setattr(pmharness.drivers.retry, "with_retry", mock_with_retry)



def test_openai_compat_chat_stream_prompt_caching(monkeypatch):
    driver = OpenAICompatDriver(
        name="openai-test",
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY"
    )
    driver._key = lambda: "fake-key"

    def mock_urlopen(req, timeout=None):
        chunks = [
            {"choices": [{"delta": {"content": "Hello "}}]},
            {"choices": [{"delta": {"content": "world!"}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 40,
                    "cost": 0.0042,
                    "prompt_tokens_details": {
                        "cached_tokens": 85
                    }
                }
            }
        ]
        
        lines = []
        for chunk in chunks:
            lines.append(f"data: {json.dumps(chunk)}\n".encode("utf-8"))
        lines.append(b"data: [DONE]\n")

        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def __iter__(self):
                return iter(lines)
            def read(self):
                return b"".join(lines)
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)

    deltas = []
    resp_stream = driver.chat_stream(
        messages=[{"role": "user", "content": "Hello"}],
        system="system prompt",
        on_delta=lambda d: deltas.append(d)
    )

    assert "".join(deltas) == "Hello world!"
    assert resp_stream.meta.get("cache_read_tokens") == 85
    assert resp_stream.meta.get("provider_cost_usd") == pytest.approx(0.0042)



def _mk_driver():
    return AnthropicDriver(
        name="claude-x", model="claude-x",
        base_url="https://api.anthropic.com/v1",
        api_key_env="ANTHROPIC_API_KEY", enable_prompt_cache=True,
    )


def _openai_tool(name: str = "x"):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "desc",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }


def _marker_on(msg):
    c = msg.get("content")
    if isinstance(c, list):
        for b in c:
            if isinstance(b, dict) and b.get("cache_control"):
                return b["cache_control"]
    return None



def test_env_5m_drops_ttl_on_stable_and_history_markers(monkeypatch):
    monkeypatch.setenv("HARNESS_ANTHROPIC_CACHE_TTL", "5m")
    d = _mk_driver()
    msgs = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "second"},
    ]
    body = d._build_body(msgs, tools=[_openai_tool()], system="sys")

    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "ttl" not in body["system"][0]["cache_control"]
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "ttl" not in body["tools"][-1]["cache_control"]
    # History markers also lose ttl under the 5m/off override.
    assert _marker_on(body["messages"][-1]) == {"type": "ephemeral"}
    assert "ttl" not in _marker_on(body["messages"][-1])
    assert _marker_on(body["messages"][-2]) == {"type": "ephemeral"}
    assert "ttl" not in _marker_on(body["messages"][-2])
