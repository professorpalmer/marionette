"""Confirmed faults of the drivers, round 1."""
from __future__ import annotations

import io
import json
import sys
import urllib.request

import pytest

from harness import credential_pool
from pmharness.drivers.bedrock import BedrockDriver, encode_eventstream_message
from pmharness.drivers.claude_cli import ClaudeCliDriver
from pmharness.drivers.cursor_cli import CursorCliDriver


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    credential_pool.clear_pools_for_tests()
    yield
    credential_pool.clear_pools_for_tests()



CONVERSE_USAGE = {"inputTokens": 200, "outputTokens": 5,
                  "cacheReadInputTokens": 100, "cacheWriteInputTokens": 20}


def test_a_bedrock_stream_counts_a_small_cache_in_the_prompt(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "t")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    events = [("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "ok"}}),
              ("metadata", {"usage": CONVERSE_USAGE})]
    data = b"".join(
        encode_eventstream_message({":message-type": "event", ":event-type": kind}, json.dumps(event).encode())
        for kind, event in events)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(data))
    driver = BedrockDriver("t", "us.anthropic.claude-sonnet-4-5-20250929-v1:0")
    reply = driver._chat_stream_converse(
        [{"role": "user", "content": [{"text": "hi"}]}],
        tools=None, on_delta=None, on_reasoning_delta=None, on_tool_hint=None)
    assert (reply.text, reply.tokens_in) == ("ok", 320)
    assert (reply.meta["cache_read_tokens"], reply.meta["cache_write_tokens"]) == (100, 20)




SPAM = ("INVALID TOOL CALL 'x': unknown native tool name: x"
        "\n\nHost guidance: This tool call failed. Describe this check as failed.")



CRASH = """
import json, sys
print(json.dumps({"type": "system", "subtype": "init", "session_id": "native"}))
print(json.dumps({"type": "assistant", "timestamp_ms": 1,
                  "message": {"content": [{"type": "text", "text": "partial"}]}}))
print(json.dumps({"type": "result", "session_id": "native", "result": "partial"}))
sys.stderr.write("it broke")
sys.exit(int(sys.argv[1]))
"""


@pytest.mark.parametrize("make,remembered", [
    (CursorCliDriver, "_native_chat_id"), (ClaudeCliDriver, "_native_session_id")])
@pytest.mark.parametrize("code", [0, 3])
def test_a_program_that_crashes_after_some_text_is_an_error(monkeypatch, make, remembered, code):
    driver = make("t", "composer-2.5")
    monkeypatch.setattr(
        driver, "_build_cmd", lambda *_a, **_k: [sys.executable, "-c", CRASH, str(code)])
    reply = driver.chat([{"role": "user", "content": "hi"}], session_id="s")
    assert reply.text == "partial"
    if code:
        assert reply.error == "it broke" and "finish_reason" not in reply.meta
        assert getattr(driver, remembered) is None
    else:
        assert reply.error is None and getattr(driver, remembered) == "native"
