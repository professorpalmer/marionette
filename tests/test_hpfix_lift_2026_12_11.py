"""Audit fixes for the 2026-12-11 lift range (hpf audit-lift-a3cec247)."""
from __future__ import annotations

import datetime
import json
import shutil
import sys
import textwrap
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.mcp_client import McpError, StdioMcpClient, remote_error
from harness.reasoning_effort import rejected_effort_levels, weaker_listed_level

from harness.tool_dispatch import SearchOptions, _is_regex_parse_failure
from pmharness.drivers import error_classifier as ec
from pmharness.drivers.codex_responses import responses_error_text
from pmharness.drivers.openai_compat import OpenAICompatDriver

needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
NOW = datetime.datetime(2026, 12, 3, 5, 0, 0, tzinfo=datetime.timezone.utc).timestamp()


def _session(tmp_path):
    return ConversationalSession(HarnessConfig(repo=str(tmp_path), swarm_adapter="demo",
                                               state_dir=str(tmp_path / ".state")))


# --- managed local transport ------------------------------------------------

def test_managed_transport_keeps_what_the_server_refused(monkeypatch):
    from harness.managed_local_driver import ManagedLocalDriver

    class Manager:
        @contextmanager
        def request_scope(self, spec):
            yield SimpleNamespace(model="qwen", base_url="http://localhost:1234/v1")

    driver = ManagedLocalDriver(manager=Manager(), spec="local:managed/qwen", name="local",
                                model="qwen", base_url="http://localhost/v1", api_key_env="",
                                extra_body={"top_k": 20})
    seen = []

    def request(transport, *a, **k):
        seen.append((transport._omit_stream_options, dict(transport.extra_body)))
        transport._omit_stream_options = True
        transport.extra_body.pop("top_k", None)
    monkeypatch.setattr(OpenAICompatDriver, "complete", request)
    driver.complete("one")
    driver.complete("two")
    assert seen == [(False, {"top_k": 20}), (True, {})]


# --- stdio MCP client -------------------------------------------------------

def test_a_missing_cwd_is_named(tmp_path):
    client = StdioMcpClient("s", sys.executable, ["-c", "pass"], cwd=str(tmp_path / "gone"))
    with pytest.raises(McpError, match="working directory not found"):
        client.start()


def test_a_null_result_is_an_empty_dict(tmp_path):
    script = tmp_path / "srv.py"
    script.write_text(textwrap.dedent('''
        import json, sys
        for line in sys.stdin:
            msg = json.loads(line)
            if "id" not in msg:
                continue
            result = {"capabilities": {"tools": {}}} if msg["method"] == "initialize" else None
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
            sys.stdout.flush()
    '''), encoding="utf-8")
    client = StdioMcpClient("s", sys.executable, [str(script)])
    client.start()
    try:
        assert client.call_tool("t", {}) == {}
    finally:
        client.stop()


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


def test_the_python_engine_anchors_each_line_in_a_multiline_query(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("x\nfoo\nbar\ny\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, _status, lines, _note = _session(tmp_path)._search_matching_lines(
        "^foo\nbar$", ["."], 50, SearchOptions())
    assert ok and lines


def test_a_path_error_is_not_a_regex_error():
    path_error = ("ripgrep failed with code 2: rg: x regex parse error: IO error for operation "
                  "on x regex parse error: No such file or directory (os error 2)")
    regex_error = "ripgrep failed with code 2: rg: regex parse error:\n    (?:foo()\n    ^\nerror: unclosed group"
    assert not _is_regex_parse_failure((False, "exception", path_error, ""))
    assert _is_regex_parse_failure((False, "exception", regex_error, ""))


@needs_rg
def test_a_form_feed_does_not_split_a_row(tmp_path):
    (tmp_path / "a.txt").write_text("alpha NEEDLE\x0cbeta\n", encoding="utf-8")
    ok, _s, lines, _n = _session(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["a.txt"])
    assert ok and len(lines) == 1 and lines[0].startswith("a.txt:1:")


@needs_rg
def test_a_path_that_starts_with_a_dash_is_a_path(tmp_path):
    (tmp_path / "-c.txt").write_text("NEEDLE\n", encoding="utf-8")
    ok, status, lines, _n = _session(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["-c.txt"])
    assert ok, (status, lines)
    assert lines == ["-c.txt:1:NEEDLE"]


# --- error classifier -------------------------------------------------------

def test_a_rate_window_is_not_a_wait():
    text = "HTTP 429: 100 requests within 30 seconds; resets in 3 hours"
    assert ec.retry_at_text(text, now=NOW) == " Try again at 2026-12-03 08:00:00 UTC."


@pytest.mark.parametrize("stamp", ["2026-12-03T10:00:00+05", "2026-12-03T10:00:00 +05:00",
                                   "2026-12-03T10:00:00+0500", "2026-12-03T05:00:00Z"])
def test_a_reset_offset_is_read(stamp):
    assert ec.quota_reset_seconds("quota resets at " + stamp, now=NOW - 3600) == 3600


# --- not reachable today, cheap to close -----------------------------------

def test_an_empty_nested_message_does_not_hide_the_top_one():
    assert responses_error_text({"message": "slow down", "code": "429",
                                 "error": {"message": None}}) == "HTTP 429: slow down"


def test_a_unicode_digit_code_does_not_crash():
    assert responses_error_text({"code": "²", "message": "m"}) == "²: m"


def test_joined_level_tokens_are_not_levels():
    assert rejected_effort_levels("reasoning_effort unsupported; supported levels: extra-high, max_plus") == ()


def test_the_strongest_lower_level_wins_in_any_order():
    assert weaker_listed_level("max", ("xhigh", "low")) == "xhigh"


def test_a_dropped_nested_effort_leaves_extra_body_alone():
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://localhost/v1", api_key_env="",
                                extra_body={"reasoning": {"effort": "max"}}, allow_keyless=True)
    driver._effort_state["drop"] = True
    body = driver._prepare_body({"model": "m", "messages": []})
    assert "reasoning" not in body
    assert driver.extra_body == {"reasoning": {"effort": "max"}}


# --- round 2: audit of 8160bf7d and of the two long functions ---------------

def test_a_command_that_cannot_start_is_an_mcp_error(tmp_path):
    script = tmp_path / "srv.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o644)
    client = StdioMcpClient("s", str(script))
    with pytest.raises(McpError, match="cannot start"):
        client.start()


def test_a_cwd_that_is_a_file_is_named(tmp_path):
    (tmp_path / "f").write_text("x", encoding="utf-8")
    client = StdioMcpClient("s", sys.executable, ["-c", "pass"], cwd=str(tmp_path / "f"))
    with pytest.raises(McpError, match="working directory not found"):
        client.start()


def test_a_reply_of_exactly_the_cap_is_read(monkeypatch):
    import io
    from harness import mcp_client

    monkeypatch.setattr(mcp_client, "MCP_MAX_RESPONSE_BYTES", 10)
    client = StdioMcpClient("s", "x")
    client._proc = SimpleNamespace(stdout=io.StringIO("a" * 10 + "\n" + "b" * 11 + "\n"))
    assert client._readline_bounded() == "a" * 10 + "\n"
    with pytest.raises(McpError, match="exceeded"):
        client._readline_bounded()


@needs_rg
def test_the_hidden_probe_skips_a_nested_git_folder(tmp_path):
    from harness.search_hints import PROBE_HIDDEN

    (tmp_path / "sub" / ".git").mkdir(parents=True)
    (tmp_path / "sub" / ".git" / "config").write_text("NEEDLE\n", encoding="utf-8")
    assert _session(tmp_path)._ripgrep_probe_count(shutil.which("rg"), "NEEDLE", ["."], PROBE_HIDDEN) == 0


def test_a_double_star_glob_matches_no_folder_in_the_python_engine(tmp_path, monkeypatch):
    (tmp_path / "src" / "deep").mkdir(parents=True)
    (tmp_path / "src" / "a.ts").write_text("NEEDLE\n", encoding="utf-8")
    (tmp_path / "src" / "deep" / "b.ts").write_text("NEEDLE\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, _s, lines, _n = _session(tmp_path)._search_matching_lines(
        "NEEDLE", ["."], 50, SearchOptions.parse({"glob": "src/**/*.ts"}))
    assert ok and sorted(l.split(":")[0] for l in lines) == ["src/a.ts", "src/deep/b.ts"]


def test_a_killed_ripgrep_is_a_failure(tmp_path, monkeypatch):
    import subprocess as sp

    monkeypatch.setattr(sp, "run", lambda *a, **k: SimpleNamespace(returncode=-9, stdout="", stderr=""))
    ok, status, _lines, _n = _session(tmp_path)._ripgrep_matching_lines("rg", "NEEDLE", ["."])
    assert not ok and status == "exception"


def test_the_transport_keeps_the_request_guard(monkeypatch):
    from harness.managed_local_driver import ManagedLocalDriver

    driver = ManagedLocalDriver(manager=None, spec="local:managed/qwen", name="local",
                                model="qwen", base_url="http://localhost/v1", api_key_env="")
    guard = lambda data: None
    driver._request_body_observer = guard
    assert driver._transport()._request_body_observer is guard


def test_a_temporarily_unavailable_model_is_transient():
    session = ConversationalSession(HarnessConfig(state_dir=str(__import__("tempfile").mkdtemp())))
    text = session._humanize_pilot_error("HTTP 503: model is temporarily unavailable, please retry")
    assert "isn't available on your current" not in text
    assert "transient" in text


def test_a_failed_event_with_no_status_is_failed():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    raw = _consume_codex_sse([b'data: {"type":"response.failed","response":{"error":{"code":503,"message":"x"}}}\n'])
    assert raw["status"] == "failed" and raw["error"] == "HTTP 503: x"


def test_a_blank_nested_field_does_not_hide_the_top_one():
    assert responses_error_text({"message": "m", "code": "429",
                                 "error": {"message": "  ", "code": " "}}) == "HTTP 429: m"


def test_an_offset_minute_over_59_is_not_read():
    assert ec.quota_reset_seconds("resets at 2026-12-03T10:00:00+05:75", now=NOW) is None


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

def test_the_transport_keeps_the_metering_tags():
    from harness.managed_local_driver import ManagedLocalDriver

    driver = ManagedLocalDriver(manager=None, spec="local:managed/qwen", name="local",
                                model="qwen", base_url="http://localhost/v1", api_key_env="")
    driver.metering_tags = {"session_id": "s1"}
    assert driver._transport().metering_tags == {"session_id": "s1"}


def test_the_reply_cap_counts_bytes(monkeypatch):
    import io
    from harness import mcp_client

    monkeypatch.setattr(mcp_client, "MCP_MAX_RESPONSE_BYTES", 10)
    client = StdioMcpClient("s", "x")
    client._proc = SimpleNamespace(stdout=io.StringIO("é" * 10 + "\n"))
    with pytest.raises(McpError, match="exceeded"):
        client._readline_bounded()


@pytest.mark.parametrize("glob,expected", [
    ("src/*.py", ["src/y.py"]),
    ("a/**/b/**/c.py", ["a/b/c.py", "a/x/b/c.py", "a/x/b/y/c.py"]),
])
def test_the_python_glob_reads_like_ripgrep(tmp_path, monkeypatch, glob, expected):
    for rel in ("src/y.py", "src/sub/y.py", "a/b/c.py", "a/x/b/c.py", "a/x/b/y/c.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("NEEDLE\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, _s, lines, _n = _session(tmp_path)._search_matching_lines(
        "NEEDLE", ["."], 50, SearchOptions.parse({"glob": glob}))
    assert ok and sorted(l.split(":")[0] for l in lines) == expected


@needs_rg
def test_the_case_probe_reads_an_invalid_regex_as_text(tmp_path):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    (tmp_path / "a.txt").write_text("foo(bar\n", encoding="utf-8")
    assert _session(tmp_path)._ripgrep_probe_count(
        shutil.which("rg"), "FOO(BAR", ["."], PROBE_CASE_INSENSITIVE) == 1


def test_the_post_answer_drain_waits_through_event_lines():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    def event(payload):
        return [b"event: " + payload["type"].encode() + b"\n",
                b"data: " + json.dumps(payload).encode() + b"\n", b"\n"]
    lines = event({"type": "response.output_text.delta", "delta": "Hi"})
    for _ in range(3):
        lines += event({"type": "response.in_progress"})
    lines += event({"type": "response.completed",
                    "response": {"status": "completed", "usage": {"input_tokens": 5, "output_tokens": 1}}})
    raw = _consume_codex_sse(lines)
    assert raw["usage"] == {"input_tokens": 5, "output_tokens": 1}


def test_the_http_prefix_names_the_status():
    session = ConversationalSession(HarnessConfig(state_dir=str(__import__("tempfile").mkdtemp())))
    text = session._humanize_pilot_error("upstream 500 of 600 slots used; HTTP 429: Too many requests")
    assert "rate-limiting" in text


def test_a_blank_message_falls_back_to_the_detail():
    assert responses_error_text({"message": "  ", "detail": "d"}) == "d"


def test_the_strongest_sent_effort_is_recorded():
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://localhost/v1", api_key_env="",
                                extra_body={"reasoning_effort": "low", "reasoning": {"effort": "max"}},
                                allow_keyless=True)
    driver._prepare_body({"model": "m", "messages": []})
    assert driver._effort_state["sent"] == "max"


# --- round 4: audit of e4f2350f ----------------------------------------------

def test_a_json_body_with_no_message_is_not_echoed():
    session = ConversationalSession(HarnessConfig(state_dir=str(__import__("tempfile").mkdtemp())))
    body = '{"detail": {"id": "' + "x" * 2000 + '"}}'
    text = session._humanize_pilot_error(body)
    assert "with no message" in text and len(text) < 400


def test_the_transport_shares_the_omitted_controls():
    from harness.managed_local_driver import ManagedLocalDriver

    driver = ManagedLocalDriver(manager=None, spec="local:managed/qwen", name="local",
                                model="qwen", base_url="http://localhost/v1", api_key_env="")
    driver._omitted_provider_controls.add("top_k")
    assert driver._transport()._omitted_provider_controls == {"top_k"}


def test_a_multiline_row_shows_the_whole_line(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("say foo\nbar\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, _s, lines, _n = _session(tmp_path)._search_matching_lines("foo\nbar", ["."], 50, SearchOptions())
    assert ok and lines == ["a.txt:1: say foo"]


def test_a_class_that_starts_with_a_bracket_compiles():
    from harness.tool_dispatch import _glob_regex

    assert _glob_regex("[!]]x").match("ax") and not _glob_regex("[!]]x").match("]x")


def test_a_reasoning_only_stream_with_no_end_is_incomplete():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    raw = _consume_codex_sse([b'data: {"type":"response.reasoning_summary_text.delta","delta":"think"}\n'])
    assert raw["status"] == "incomplete" and raw["error"]


def test_a_string_error_beats_a_blank_message():
    assert responses_error_text({"message": " ", "error": "quota gone"}) == "quota gone"


def test_a_failed_status_on_another_event_keeps_its_error():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    raw = _consume_codex_sse([b'data: {"type":"response.completed","response":{"status":"failed",'
                              b'"error":{"code":429,"message":"slow"}}}\n'])
    assert raw["error"] == "HTTP 429: slow"


# --- round 5: audit of a6c7f4d2 ----------------------------------------------

@pytest.mark.parametrize("raw", [
    "HTTP 429: model gpt-6 is unavailable: too many requests",
    "HTTP 429: no access to model gpt-6 right now, rate limit reached",
])
def test_a_429_that_names_the_model_is_a_rate_limit(raw):
    session = ConversationalSession(HarnessConfig(state_dir=str(__import__("tempfile").mkdtemp())))
    assert "rate-limiting" in session._humanize_pilot_error(raw)


def test_a_newline_only_match_shows_its_own_line(tmp_path, monkeypatch):
    from harness.tool_dispatch import _file_match_lines
    import re

    path = tmp_path / "a.txt"
    path.write_text("one\n\n\ntwo\n", encoding="utf-8")
    rows = _file_match_lines(re.compile("\n\n"), str(path), "a.txt", True)
    assert rows[0] == "a.txt:1: one"


def test_a_float_code_is_a_status():
    assert responses_error_text({"code": 429.0, "message": "slow"}) == "HTTP 429: slow"


# --- round 6: audit of 8ea59985 ----------------------------------------------

def test_a_stray_number_is_not_a_status():
    session = ConversationalSession(HarnessConfig(state_dir=str(__import__("tempfile").mkdtemp())))
    text = session._humanize_pilot_error("Rate limit exceeded: too many requests, retry in 500 seconds")
    assert "rate-limiting" in text


def test_a_multiline_query_gives_one_row_for_each_line(tmp_path):
    import re
    from harness.tool_dispatch import _file_match_lines

    path = tmp_path / "a.txt"
    path.write_text("ab ab\nc\n", encoding="utf-8")
    assert _file_match_lines(re.compile("ab|c\n"), str(path), "a.txt", True) == ["a.txt:1: ab ab", "a.txt:2: c"]
    assert _file_match_lines(re.compile("x*\n?"), str(path), "a.txt", True) == ["a.txt:1: ab ab", "a.txt:2: c"]


def test_a_very_long_digit_code_does_not_crash():
    assert responses_error_text({"code": "9" * 5000, "message": "m"}).endswith("m")


# --- round 7: audit of d7230d90 ----------------------------------------------

def test_a_long_multiline_row_keeps_the_match_in_view(tmp_path):
    import re
    from harness.tool_dispatch import _file_match_lines

    path = tmp_path / "a.txt"
    path.write_text("x" * 3000 + "NEEDLE\nbar\n", encoding="utf-8")
    rows = _file_match_lines(re.compile("NEEDLE\nbar"), str(path), "a.txt", True)
    assert len(rows) == 1 and "NEEDLE" in rows[0]


@pytest.mark.parametrize("err,text", [
    ({"code": 429, "error": {"code": "rate_limited", "message": "slow"}}, "HTTP 429: slow"),
    ({"code": "42", "message": "got 429 rows"}, "42: got 429 rows"),
    ({"code": 429, "message": "HTTP 429: slow"}, "HTTP 429: slow"),
])
def test_the_code_prefix_reads_both_levels_once(err, text):
    assert responses_error_text(err) == text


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


def test_a_5xx_that_names_a_missing_model_is_not_a_plan_gap():
    assert "API key or plan" not in _humanize("HTTP 503: model gpt-6 does not exist on this replica")


def test_an_escaped_quote_in_the_message_is_shown_plain():
    text = _humanize('{"error": {"message": "bad \\"x\\" field"}}')
    assert 'bad "x" field' in text and "\\" not in text


def test_a_popen_type_error_is_an_mcp_error(tmp_path):
    client = StdioMcpClient("s", "true", args=[1], cwd=str(tmp_path))
    with pytest.raises(McpError, match="cannot start"):
        client.start()


def test_a_request_after_the_reader_failed_inside_the_lock_fails_at_once():
    import threading

    client = StdioMcpClient("s", "x")
    client._proc = SimpleNamespace(stdin=None)

    class Lock:
        fired = False

        def __enter__(self):
            # The reader fails between the old check and the waiter add.
            if not Lock.fired:
                Lock.fired = True
                client._fail_pending(RuntimeError("reader died"))
            return self

        def __exit__(self, *exc):
            return False

    client._lock = Lock()
    with pytest.raises(McpError, match="reader died"):
        client._request("tools/list", {}, timeout=0.2)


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


@pytest.mark.parametrize("glob,expected", [
    ("!*.log", ["a.txt", "b.py"]),
    ("*.{txt,py}", ["a.txt", "b.py"]),
])
def test_the_python_glob_reads_negation_and_braces(tmp_path, monkeypatch, glob, expected):
    for name in ("a.txt", "b.py", "c.log"):
        (tmp_path / name).write_text("NEEDLE\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, _s, lines, _n = _session(tmp_path)._search_matching_lines(
        "NEEDLE", ["."], 50, SearchOptions.parse({"glob": glob}))
    assert ok and sorted(l.split(":")[0] for l in lines) == expected


def test_a_caret_class_that_starts_with_a_bracket_compiles():
    from harness.tool_dispatch import _glob_regex

    assert _glob_regex("[^]]x").match("ax") and not _glob_regex("[^]]x").match("]x")


@needs_rg
@pytest.mark.parametrize("query,fixed", [("bar$", False), ("foo\nbar", False), ("x.y(z\nq", True)])
def test_ripgrep_reads_crlf_files_as_the_python_engine(tmp_path, query, fixed):
    (tmp_path / "a.txt").write_bytes(b"foo\r\nbar\r\nend")
    (tmp_path / "b.txt").write_bytes(b"x.y(z\r\nq\r\n")
    result = _session(tmp_path)._ripgrep_matching_lines(
        shutil.which("rg"), query, ["."], SearchOptions(), fixed)
    assert result[0] is True and result[2], result


def test_a_chatgpt_stream_with_a_reasoning_item_only_is_incomplete():
    from pmharness.drivers.codex_responses import _consume_codex_sse

    done = {"type": "response.output_item.done",
            "item": {"type": "reasoning", "id": "r1", "summary": [{"type": "summary_text", "text": "t"}]}}
    raw = _consume_codex_sse([b"data: " + json.dumps(done).encode() + b"\n"], chatgpt_backend=True)
    assert raw["status"] == "incomplete" and raw["error"]


def test_a_litellm_token_budget_is_a_spend_cap():
    text = "ExceededTokenBudget: Current spend for token: 10.1; Max Budget for Token: 10.0"
    assert ec.is_spend_limit_message(text) and ec.classify(400, text) == ec.ErrorClass.QUOTA


def test_the_level_list_ends_at_a_semicolon():
    text = "Unsupported reasoning effort. Supported levels: low, medium, high; you sent max"
    assert rejected_effort_levels(text) == ("low", "medium", "high")


def test_openrouter_is_read_from_the_host():
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://proxy.local/openrouter.ai/v1",
                                api_key_env="", allow_keyless=True)
    body = driver._prepare_body({"model": "m", "messages": []})
    assert "usage" not in body


def test_the_driver_does_not_change_the_callers_extra_body():
    extra = {"top_k": 5}
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://localhost/v1", api_key_env="",
                                extra_body=extra, allow_keyless=True)
    driver.extra_body.pop("top_k")
    assert extra == {"top_k": 5}


# --- release v0.9.709: audit of 9c3bf29a..3c867d71 ----------------------------

def test_a_broken_pipe_on_send_is_an_mcp_error():
    client = StdioMcpClient("s", "x")

    def send(_msg):
        raise BrokenPipeError(32, "Broken pipe")

    client._send = send
    with pytest.raises(McpError, match="cannot send"):
        client._request("tools/list", {}, timeout=0.2)
    assert client._pending == {}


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


def test_a_timeout_after_a_reasoning_item_only_is_not_an_answer():
    import socket
    from pmharness.drivers.codex_responses import _consume_codex_sse

    done = {"type": "response.output_item.done",
            "item": {"type": "reasoning", "id": "r1", "summary": [{"type": "summary_text", "text": "t"}]}}

    def lines():
        yield b"data: " + json.dumps(done).encode() + b"\n"
        raise socket.timeout()

    raw = _consume_codex_sse(lines(), chatgpt_backend=True)
    assert raw["status"] != "completed" and raw["error"]


def test_a_key_error_after_a_reasoning_strip_rotates_the_key(monkeypatch):
    import io
    import urllib.error
    from pmharness.drivers import codex_responses as cr

    driver = cr.CodexResponsesDriver("x", "m", base_url="https://example.test/v1", api_key_env="K")
    monkeypatch.setattr(driver, "_key", lambda: "tok")
    errors = [(400, '{"error": {"message": "reasoning is not supported"}}'), (429, "slow down")]

    def urlopen(req, timeout=None):
        code, text = errors.pop(0)
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(text.encode()))

    rotated = []
    monkeypatch.setattr(cr.http_pool, "urlopen", urlopen)
    monkeypatch.setattr(driver, "_pool_rotate_on_http_error", lambda code, detail: rotated.append(code) or None)
    body = {"model": "m", "input": [], "reasoning": {"effort": "high"}}
    driver._one_stream_attempt(body, json.dumps(body).encode(), on_delta=None, on_reasoning_delta=None, t0=0.0)
    assert rotated == [429]


def test_only_an_opencode_host_gets_the_session_header():
    from pmharness.drivers.codex_responses import CodexResponsesDriver

    driver = CodexResponsesDriver("x", "m", base_url="https://proxy.test/opencode.ai/v1", api_key_env="K",
                                  chatgpt_backend=False)
    headers = driver._request_headers("tok", session_id="s1")
    assert "x-opencode-session" not in headers and headers["User-Agent"] == "pm-harness"


def test_a_dropped_reasoning_field_is_not_sent_again():
    driver = OpenAICompatDriver(name="x", model="m", base_url="http://localhost/v1", api_key_env="",
                                extra_body={"reasoning": {"enabled": True}}, allow_keyless=True)
    driver._drop_optional_field("reasoning")
    assert "reasoning" not in driver._prepare_body({"model": "m", "messages": []})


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


def test_the_session_id_reads_the_responses_user_text():
    from pmharness.drivers.codex_responses import CodexResponsesDriver

    driver = CodexResponsesDriver("go", "m", base_url="https://opencode.ai/zen/go/v1", api_key_env="K",
                                  chatgpt_backend=False)

    def sid(text):
        body = {"instructions": "sys", "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}]}
        return driver._request_headers("tok", body=body)["x-opencode-session"]

    assert sid("chat one") != sid("chat two")


def test_a_trailing_dot_host_is_opencode():
    from pmharness.drivers.prompt_cache import is_opencode_host

    assert is_opencode_host("https://opencode.ai./zen/go/v1")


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


def test_the_text_of_a_single_block_and_a_path_with_slashes():
    from pmharness.drivers.prompt_cache import _content_as_text, is_opencode_host

    assert _content_as_text({"type": "text", "text": "hi"}) == "hi"
    assert is_opencode_host("opencode.ai/zen/go/v1?next=//x")


def test_a_stream_that_dies_after_reasoning_is_not_posted_again(monkeypatch):
    import http.client
    from pmharness.drivers import codex_responses as cr

    driver = cr.CodexResponsesDriver("x", "m", base_url="https://example.test/v1", api_key_env="K")
    monkeypatch.setattr(driver, "_key", lambda: "tok")

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            yield b'data: {"type":"response.reasoning_summary_text.delta","delta":"think"}\n'
            raise http.client.IncompleteRead(b"")

    monkeypatch.setattr(cr.http_pool, "urlopen", lambda req, timeout=None: Resp())
    seen = []
    body = {"model": "m", "input": []}
    _raw, err, _data = driver._one_stream_attempt(body, json.dumps(body).encode(), on_delta=None,
                                                  on_reasoning_delta=seen.append, t0=0.0)
    assert seen and err.meta.get("stream_started")
