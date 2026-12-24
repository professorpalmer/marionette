"""Confirmed faults of the drivers, round 1."""
from __future__ import annotations

import io
import json
import sys
import urllib.request
from types import SimpleNamespace

import pytest

from harness import credential_pool, vision
from harness.codegraph_inject import wrap_slice
from harness.keys import mark_disconnected
from harness.pilot_replacement import prepare_replacement
from harness.providers import build_pilot
from pmharness.drivers import http_pool
from pmharness.drivers.bedrock import BedrockDriver, encode_eventstream_message
from pmharness.drivers.claude_cli import ClaudeCliDriver, consume_stream_json
from pmharness.drivers.codex_responses import CodexResponsesDriver
from pmharness.drivers.cursor_cli import CursorCliDriver, _messages_to_prompt
from pmharness.drivers.openai_compat import OpenAICompatDriver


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


def test_a_new_pilot_knows_which_tool_results_are_aged(tmp_path):
    old = SimpleNamespace(harness_session_id="s", _tool_results_aged={"call_0"})
    new = SimpleNamespace(harness_session_id="s")
    prepare_replacement(old, new, "s", str(tmp_path), None, actions_snapshot=None)
    assert new._tool_results_aged == {"call_0"}
    assert new._tool_results_aged is not old._tool_results_aged


def test_spaces_around_a_spec_do_not_change_the_provider(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    plain, spaced = build_pilot("openai:gpt-5.5"), build_pilot(" openai:gpt-5.5\n")
    assert (type(spaced), spaced.model, spaced.name) == (type(plain), "gpt-5.5", plain.name)
    assert spaced.base_url == plain.base_url


def test_the_reasoning_of_an_image_reader_is_not_the_text_of_the_image(monkeypatch, tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setenv("READER_KEY", "k")
    content = [{"type": "reasoning", "text": "let me think"}, {"type": "text", "text": "A cat."}]
    reply = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(reply))
    sidecar = vision.OpenAICompatVisionSidecar(
        model="m", base_url="https://example.invalid", api_key_env="READER_KEY")
    assert sidecar.transcribe(str(image)).text == "A cat."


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


@pytest.mark.parametrize("usage", [
    CONVERSE_USAGE,
    {"prompt_tokens": 320, "completion_tokens": 5, "cached_tokens": 100, "cache_write_tokens": 20},
])
def test_a_bedrock_reply_counts_the_cache_once(usage):
    driver = BedrockDriver("t", "us.anthropic.claude-sonnet-4-5-20250929-v1:0")
    turn = SimpleNamespace(text="ok", tool_calls=[], finish_reason="end_turn", usage=usage)
    assert driver._turn_to_response(turn, latency_ms=1.0).tokens_in == 320


def _claude_lines(*messages) -> list:
    return [json.dumps({"type": "assistant", "message": {
        "id": message_id, "content": [{"type": "text", "text": text}]}}) for message_id, text in messages]


@pytest.mark.parametrize("messages,deltas", [
    ([("a", "Yes"), ("b", "Yes")], ["Yes", "Yes"]),
    ([(None, "Yes"), (None, "Yes")], ["Yes", "Yes"]),
    ([("a", "I say Yes"), ("b", "Yes")], ["I say Yes", "Yes"]),
    ([("a", "Yes"), ("b", "Yes, it is")], ["Yes", "Yes, it is"]),
    # The same message again, with the same text or more, is not new text.
    ([("a", "Yes"), ("a", "Yes"), ("a", "Yes, it is")], ["Yes", ", it is"]),
])
def test_claude_keeps_a_later_message_with_the_same_text(messages, deltas):
    got: list = []
    parsed = consume_stream_json(_claude_lines(*messages), on_delta=got.append)
    assert (parsed["text"], got) == ("".join(deltas), deltas)


def test_a_provider_that_is_turned_off_gives_codex_no_pool_token(monkeypatch):
    monkeypatch.setenv("OPENAI_CODEX_TOKEN", "")
    credential_pool.add_api_key("openai-codex", "pool-token")
    monkeypatch.setenv("OPENAI_CODEX_TOKEN", "")
    driver = CodexResponsesDriver("t", "gpt-5.5")
    assert driver._key() == "pool-token"
    monkeypatch.setenv("OPENAI_CODEX_TOKEN", "")
    mark_disconnected("openai-codex")
    with pytest.raises(RuntimeError, match="missing Codex OAuth token"):
        driver._key()
    assert driver._pool_entry_id is None


SPAM = ("INVALID TOOL CALL 'x': unknown native tool name: x"
        "\n\nHost guidance: This tool call failed. Describe this check as failed.")


@pytest.mark.parametrize("role", ["assistant", "system"])
@pytest.mark.parametrize("words", ["invalid tool call", "unknown native tool name"])
def test_cursor_keeps_a_message_that_only_names_the_error(role, words):
    text = f"The log says {words}, so I changed the parser."
    prompt = _messages_to_prompt(
        [{"role": role, "content": text}, {"role": "user", "content": SPAM},
         {"role": "tool", "content": "a result"}, {"role": "user", "content": "go on"}], None, lean=True)
    assert text in prompt and "go on" in prompt
    assert "Host guidance" not in prompt and "a result" not in prompt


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


def test_a_blank_line_does_not_cut_the_injected_context_for_cursor():
    codegraph, _symbols = wrap_slice("#### a.py\n```python\nx = 1\n\n    y = 2\n```\n\n#### b.py\nlast symbol")
    wiki = ("WIKI HAS ALREADY BEEN QUERIED FOR THIS TURN. Relevant notes are below.\n\n"
            "### Wiki grounding (auto-injected)\n- Page: first note\n\n## Wiki heading\n\nsecond note")
    system = "\n\n".join([
        "skills of the pilot", codegraph, wiki, "## Connected MCP tools\ntool list", "more tools",
        "PILOT IDENTITY (authoritative)", "PRODUCT WORKERS: agentic", "TURN POLICY: x"])
    prompt = _messages_to_prompt([{"role": "user", "content": "hi"}], system)
    for text in ("x = 1\n\n    y = 2", "last symbol", "first note", "## Wiki heading", "second note"):
        assert text in prompt
    for text in ("skills of the pilot", "tool list", "more tools", "PILOT IDENTITY", "PRODUCT WORKERS", "TURN POLICY"):
        assert text not in prompt


def test_a_long_injected_context_for_cursor_is_still_cut():
    codegraph, _symbols = wrap_slice("\n\n".join(["line " * 100] * 40))
    prompt = _messages_to_prompt([{"role": "user", "content": "hi"}], codegraph)
    assert "[truncated]" in prompt and prompt.count("line ") < 2_000


@pytest.mark.parametrize("address", [
    "http://example.invalid/v 1?key=secret", "http://example.invalid/café?key=secret",
    "https://example.invalid:port/v1?key=secret"])
def test_a_bad_address_is_not_blamed_on_the_proxy(monkeypatch, address):
    proxies = {"http": "http://127.0.0.1:9", "https": "http://127.0.0.1:9"}
    monkeypatch.setattr(urllib.request, "getproxies", lambda: proxies)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _h: False)
    # Python refuses the address before it connects to this proxy.
    monkeypatch.setattr(http_pool, "_redirect_safe_opener",
                        urllib.request.build_opener(urllib.request.ProxyHandler(proxies)))
    for call in (http_pool.urlopen, http_pool.urlopen_once):
        with pytest.raises(ValueError) as caught:
            call(urllib.request.Request(address), timeout=2)
        assert str(caught.value) == "the address of the request is not valid"


@pytest.mark.parametrize("base_url,is_openrouter", [
    ("https://openrouter.ai/api/v1", True),
    ("https://notopenrouter.ai/v1", False),
    ("http://proxy.local/openrouter.ai/v1", False),
])
def test_only_openrouter_gets_the_openrouter_fields(base_url, is_openrouter):
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}]
    driver = OpenAICompatDriver("t", "google/gemini-3-pro", base_url, "", allow_keyless=True)
    body = driver._prepare_body({"model": driver.model, "messages": messages}, session_id="s1")
    assert (body.get("session_id") == "s1") is is_openrouter
    assert ("usage" in body) is is_openrouter
    assert ("cache_control" in json.dumps(body)) is is_openrouter
