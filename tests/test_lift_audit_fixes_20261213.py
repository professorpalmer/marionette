"""Faults that the 2026-12-13 lift audit confirmed in the functions the lifts touched."""
from __future__ import annotations

import shutil
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.mcp_client import mcp_wire_tool_name
from harness.pilot import PilotAction, PilotTurn
from harness.search_hints import PROBE_CASE_INSENSITIVE
from harness.tool_discovery import mcp_tool_is_usable, mcp_tools_from_list_result

GOOD = {"type": "object", "properties": {"q": {"type": "string"}}}


def test_a_lone_surrogate_in_a_tool_name_gets_a_wire_name():
    tools = mcp_tools_from_list_result("srv", {"tools": [{"name": "a.\ud800", "inputSchema": GOOD},
                                                         {"name": "ok", "inputSchema": GOOD}]})
    assert [t.name for t in tools] == ["a.\ud800", "ok"]
    assert mcp_wire_tool_name("srv", "a.\ud800").startswith("a__")


def test_list_valued_properties_below_the_top_level_are_refused():
    nested = {"type": "object", "properties": {"q": {"type": "object", "properties": ["a", "b"]}}}
    assert not mcp_tool_is_usable("srv", "t", nested)


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
@pytest.mark.parametrize("query", ["foo$", "foo\nbar"])
def test_the_casing_probe_reads_crlf_files_like_the_search(tmp_path, query):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_bytes(b"Foo\r\nBar\r\n")
    session = ConversationalSession(HarnessConfig(repo=str(repo), swarm_adapter="demo",
                                                  state_dir=str(tmp_path / "state")))
    assert session._ripgrep_probe_count(shutil.which("rg"), query, ["."], PROBE_CASE_INSENSITIVE) == 1


def test_a_removed_duplicate_dispatch_does_not_shift_the_read_guard():
    import harness.send_loop_actions as m

    session = SimpleNamespace(
        _turn_guard_state=None, _cancel=threading.Event(), _steer_pending=False,
        _history=[], _pending_advisor_warnings=[],
        _append_action_result=MagicMock(),
        _check_and_inject_steer=MagicMock(return_value=iter(())),
        _turn_economy=SimpleNamespace(enforce_tool_batch=lambda msgs: None),
        config=SimpleNamespace(repo="", swarm_adapter="local", no_delegation=False),
        pilot=MagicMock(),
        _do_read_file=lambda act: (True, "ok", "data"),
    )
    acts = [
        PilotAction(kind="run_implement", goal="fix the parser bug in module x"),
        PilotAction(kind="run_implement", goal="fix the parser bug in module x"),
        PilotAction(kind="read_file", path="a.py"),
    ]
    events = list(m.execute_turn_actions(
        session, turn=PilotTurn(say="", thinking="", actions=acts),
        user_message="read a.py", is_native=True, plan=True,
        counters={"action_seq": 0, "swarms": 0, "demo_swarms": 0},
        step=0, turn_findings=[],
    ))
    results = [e.data for e in events if e.kind == "action_result"]
    assert results[-1].get("error") is None
    assert "Read 4 chars from a.py" in str(results[-1].get("artifacts"))


def test_distinct_symbol_goals_both_dispatch():
    from harness.pilot_guards import dedupe_dispatch_actions, normalize_objective_key

    acts = [PilotAction(kind="run_implement", goal="port the parser to C++"),
            PilotAction(kind="run_implement", goal="port the parser to C#")]
    assert len(dedupe_dispatch_actions(acts)) == 2
    assert normalize_objective_key('Fix "auth" (now)!') == normalize_objective_key("fix auth now")


def test_a_null_schema_type_is_refused():
    assert not mcp_tool_is_usable("srv", "t", {"type": None, "properties": {}})


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
def test_a_lone_cr_does_not_split_a_ripgrep_row(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_bytes(b"needle one\rtail\n")
    session = ConversationalSession(HarnessConfig(repo=str(repo), swarm_adapter="demo",
                                                  state_dir=str(tmp_path / "state")))
    ok, _status, lines, _note = session._ripgrep_matching_lines(shutil.which("rg"), "needle", ["."])
    assert ok
    assert len(lines) == 1 and lines[0].endswith("a.txt:1:needle one\rtail")


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
@pytest.mark.parametrize("fixed", [False, True])
def test_a_long_first_line_of_a_multiline_match_shows_the_match(tmp_path, fixed):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("x" * 900 + " NEEDLE\nnext line\n", encoding="utf-8")
    session = ConversationalSession(HarnessConfig(repo=str(repo), swarm_adapter="demo",
                                                  state_dir=str(tmp_path / "state")))
    ok, _status, lines, _note = session._ripgrep_matching_lines(
        shutil.which("rg"), "NEEDLE\nnext", ["."], fixed=fixed)
    assert ok
    assert "NEEDLE" in lines[0]
