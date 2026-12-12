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
