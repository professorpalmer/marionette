"""Audit fixes for the 2026-12-11 lift range (hpf audit-lift-a3cec247)."""
from __future__ import annotations

import datetime
import json
import shutil
from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.mcp_client import remote_error

from harness.tool_dispatch import SearchOptions
from pmharness.drivers import error_classifier as ec
from pmharness.drivers.openai_compat import OpenAICompatDriver

needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
NOW = datetime.datetime(2026, 12, 3, 5, 0, 0, tzinfo=datetime.timezone.utc).timestamp()


def _session(tmp_path):
    return ConversationalSession(HarnessConfig(repo=str(tmp_path), swarm_adapter="demo",
                                               state_dir=str(tmp_path / ".state")))


# --- managed local transport ------------------------------------------------


# --- stdio MCP client -------------------------------------------------------


def test_a_boolean_error_code_is_no_code():
    assert remote_error("tools/list", {"code": True, "message": "x"}).code is None
    assert remote_error("tools/list", {"code": -32601}).code == -32601


# --- search_files -----------------------------------------------------------

@needs_rg
def test_an_invalid_regex_with_a_newline_is_searched_as_text(tmp_path):
    (tmp_path / "a.txt").write_text("foo(\nbar\n", encoding="utf-8")
    ok, status, lines, note = _session(tmp_path)._search_matching_lines(
        "foo(\nbar", ["."], 50, SearchOptions())
    assert ok and lines, (status, lines)
    assert "plain text" in note



# --- error classifier -------------------------------------------------------


@pytest.mark.parametrize("stamp", ["2026-12-03T10:00:00+05", "2026-12-03T10:00:00 +05:00",
                                   "2026-12-03T10:00:00+0500", "2026-12-03T05:00:00Z"])
def test_a_reset_offset_is_read(stamp):
    assert ec.quota_reset_seconds("quota resets at " + stamp, now=NOW - 3600) == 3600


# --- not reachable today, cheap to close -----------------------------------


# --- round 2: audit of 8160bf7d and of the two long functions ---------------


def test_both_effort_places_are_limited():
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://localhost/v1", api_key_env="",
                                extra_body={"reasoning_effort": "max", "reasoning": {"effort": "max"}},
                                allow_keyless=True)
    driver._effort_state["clamp"] = "high"
    body = driver._prepare_body({"model": "m", "messages": []})
    assert body["reasoning_effort"] == "high" and body["reasoning"] == {"effort": "high"}
    driver._effort_state["drop"] = True
    body = driver._prepare_body({"model": "m", "messages": []})
    assert "reasoning_effort" not in body and "reasoning" not in body


# --- round 3: audit of 4daccb19 ----------------------------------------------


def test_the_strongest_sent_effort_is_recorded():
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://localhost/v1", api_key_env="",
                                extra_body={"reasoning_effort": "low", "reasoning": {"effort": "max"}},
                                allow_keyless=True)
    driver._prepare_body({"model": "m", "messages": []})
    assert driver._effort_state["sent"] == "max"


# --- round 4: audit of e4f2350f ----------------------------------------------


def test_a_class_that_starts_with_a_bracket_compiles():
    from harness.tool_dispatch import _glob_regex

    assert _glob_regex("[!]]x").match("ax") and not _glob_regex("[!]]x").match("]x")


def test_a_reasoning_only_stream_with_no_end_is_incomplete():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    raw = _consume_codex_sse([b'data: {"type":"response.reasoning_summary_text.delta","delta":"think"}\n'])
    assert raw["status"] == "incomplete" and raw["error"]



def test_a_failed_status_on_another_event_keeps_its_error():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    raw = _consume_codex_sse([b'data: {"type":"response.completed","response":{"status":"failed",'
                              b'"error":{"code":429,"message":"slow"}}}\n'])
    assert raw["error"] == "HTTP 429: slow"


# --- round 5: audit of a6c7f4d2 ----------------------------------------------


# --- round 6: audit of 8ea59985 ----------------------------------------------


def test_a_multiline_query_gives_one_row_for_each_line(tmp_path):
    import re
    from harness.tool_dispatch import _file_match_lines

    path = tmp_path / "a.txt"
    path.write_text("ab ab\nc\n", encoding="utf-8")
    assert _file_match_lines(re.compile("ab|c\n"), str(path), "a.txt", True) == ["a.txt:1: ab ab", "a.txt:2: c"]
    assert _file_match_lines(re.compile("x*\n?"), str(path), "a.txt", True) == ["a.txt:1: ab ab", "a.txt:2: c"]



# --- round 7: audit of d7230d90 ----------------------------------------------


# --- release v0.9.709: live probe of harness exec on OpenCode Go Responses ---

def test_a_go_responses_request_with_no_session_id_names_one():
    from pmharness.drivers.codex_responses import CodexResponsesDriver

    driver = CodexResponsesDriver("go", "subq-savant-1.4-free", base_url="https://opencode.ai/zen/go/v1",
                                  api_key_env="OPENCODE_GO_API_KEY")
    body = {"instructions": "sys", "input": [{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}]}
    first = driver._request_headers("tok", body=body)["x-opencode-session"]
    assert first and driver._request_headers("tok", body=body)["x-opencode-session"] == first
    assert driver._request_headers("tok", session_id="s1", body=body)["x-opencode-session"] == "s1"


# --- release v0.9.709: audit of v0.9.708..9c3bf29a ----------------------------

def _humanize(raw):
    return ConversationalSession(HarnessConfig(state_dir=str(__import__("tempfile").mkdtemp())))._humanize_pilot_error(raw)



def test_an_escaped_quote_in_the_message_is_shown_plain():
    text = _humanize('{"error": {"message": "bad \\"x\\" field"}}')
    assert 'bad "x" field' in text and "\\" not in text



def test_a_413_with_no_size_words_is_a_context_overflow(monkeypatch):
    from harness import send_loop

    seen = []

    def fake(session, resp, attempt, timing):
        seen.append(resp.error)
        return send_loop.PROVIDER_ATTEMPT_SETTLE
        yield

    monkeypatch.setattr(send_loop, "iter_overflow_byte_recovery", fake)
    gen = send_loop.iter_provider_attempt_recovery(
        SimpleNamespace(_cancel=None), SimpleNamespace(error="HTTP 413: nginx"), 0, None)
    with pytest.raises(StopIteration):
        next(gen)
    assert seen == ["HTTP 413: nginx"]



# --- release v0.9.709: audit of 9c3bf29a..3c867d71 ----------------------------


@pytest.mark.parametrize("glob,path,hit", [
    ("{[a,b],c}", ",", True),
    ("{a,[}]}", "}", True),
    ("\\*.txt", "*.txt", True),
    ("\\*.txt", "a.txt", False),
    ("a[!x]b", "a/b", False),
    ("[^]]x", "/x", False),
])
def test_the_glob_reads_classes_escapes_and_folders(glob, path, hit):
    from harness.tool_dispatch import _glob_regex

    assert bool(_glob_regex(glob).match(path)) is hit



# --- release v0.9.709: audit of 3c867d71..7bad62fa ----------------------------

def test_a_rotated_key_after_two_strips_is_used(monkeypatch):
    import io
    import urllib.error
    from pmharness.drivers import codex_responses as cr
    from pmharness.drivers import prompt_cache as pc

    driver = cr.CodexResponsesDriver("x", "m", base_url="https://example.test/v1", api_key_env="K")
    monkeypatch.setattr(driver, "_key", lambda: "tok")
    monkeypatch.setattr(pc, "body_has_codex_prompt_cache_extensions", lambda body: "ext" in body)
    monkeypatch.setattr(pc, "codex_prompt_cache_unsupported_error", lambda detail: "ext" in detail)
    monkeypatch.setattr(pc, "strip_codex_prompt_cache_extensions", lambda body: body.pop("ext"))
    monkeypatch.setattr(pc, "mark_codex_prompt_cache_breakpoint_unsupported", lambda *a: None)
    errors = [(400, "reasoning is not supported"), (400, "ext is not supported"), (429, "slow"), (500, "boom")]

    def urlopen(req, timeout=None):
        code, text = errors.pop(0)
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(text.encode()))

    monkeypatch.setattr(cr.http_pool, "urlopen", urlopen)
    monkeypatch.setattr(driver, "_pool_rotate_on_http_error", lambda code, detail: "next")
    body = {"model": "m", "input": [], "reasoning": {"effort": "high"}, "ext": 1}
    _raw, err, _data = driver._one_stream_attempt(body, json.dumps(body).encode(),
                                                  on_delta=None, on_reasoning_delta=None, t0=0.0)
    assert errors == [] and err.error.startswith("HTTP 500")



# --- release v0.9.709: audit of 7bad62fa..5881cd3d ----------------------------

def test_a_stream_that_dies_after_text_is_not_posted_again(monkeypatch):
    import http.client
    from pmharness.drivers import codex_responses as cr
    from pmharness.drivers.base import DriverResponse
    from pmharness.drivers.retry import with_retry

    driver = cr.CodexResponsesDriver("x", "m", base_url="https://example.test/v1", api_key_env="K")
    monkeypatch.setattr(driver, "_key", lambda: "tok")

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            yield b'data: {"type":"response.output_text.delta","delta":"Hello"}\n'
            raise http.client.IncompleteRead(b"")

    posts = []
    monkeypatch.setattr(cr.http_pool, "urlopen", lambda req, timeout=None: posts.append(1) or Resp())
    seen = []
    body = {"model": "m", "input": []}

    def attempt():
        _raw, err, _data = driver._one_stream_attempt(body, json.dumps(body).encode(),
                                                      on_delta=seen.append, on_reasoning_delta=None, t0=0.0)
        return err

    resp = with_retry(attempt, sleep=lambda s: None)
    assert isinstance(resp, DriverResponse) and resp.meta.get("stream_started") and len(posts) == 1
