"""Tests for on-demand tool discovery (search_tools + ToolCatalog)."""
from __future__ import annotations

import json
import tempfile
from typing import Any, Optional

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.mcp_client import McpTool
from harness.pilot import is_invalid_action
from harness.pilot_tool_recovery import parse_native_tool_turn
from harness.tool_discovery import (
    ToolCatalog,
    CORE_WORKER,
)


@pytest.fixture(autouse=True)
def _discovery_on(monkeypatch):
    monkeypatch.setenv("HARNESS_TOOL_DISCOVERY", "1")


def _mcp_tool(server: str, name: str, description: str) -> McpTool:
    return McpTool(
        server=server,
        name=name,
        description=description,
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    )



def test_hidden_mcp_visible_after_activation():
    mcp = [_mcp_tool("github", "create_issue", "Create issue")]
    catalog = ToolCatalog()
    catalog.refresh(mcp_tools=mcp)
    catalog.activate(["github.create_issue"])
    schema = catalog.visible_schema(mcp_tools=mcp)
    names = {t["function"]["name"] for t in schema}
    assert "mcp_github__create_issue" in names


def test_worker_core_excludes_delegation():
    catalog = ToolCatalog()
    catalog.refresh(no_delegation=True)
    schema = catalog.visible_schema(no_delegation=True)
    names = {t["function"]["name"] for t in schema}
    for core in CORE_WORKER:
        assert core in names
    assert "run_implement" not in names
    assert "run_swarm" not in names



class _SearchToolsLoopPilot:
    name = "search-tools-loop-pilot"

    def __init__(self):
        self.calls = 0

    def complete(self, task_prompt: str, *, system: Optional[str] = None) -> Any:
        from pmharness.drivers.openai_compat import DriverResponse
        return DriverResponse(text="")

    def chat(self, messages: list, *, tools: list | None = None, system: str | None = None) -> Any:
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        if self.calls == 1:
            tool_calls = [
                {
                    "id": "tc_search_lsp",
                    "type": "function",
                    "function": {
                        "name": "search_tools",
                        "arguments": json.dumps(
                            {"query": "lsp diagnostics", "activate": ["lsp"]}
                        ),
                    },
                }
            ]
            return DriverResponse(
                text="",
                tokens_out=10,
                latency_ms=1.0,
                meta={"tool_calls": tool_calls, "finish_reason": "tool_calls"},
            )
        return DriverResponse(
            text="Activated lsp via search_tools.",
            tokens_out=8,
            latency_ms=1.0,
            meta={"tool_calls": [], "finish_reason": "stop"},
        )


def test_search_tools_loop_executes_and_activates(monkeypatch):
    monkeypatch.setenv("HARNESS_TOOL_DISCOVERY", "1")
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=tempfile.mkdtemp(),
        repo=tempfile.mkdtemp(),
    )
    session = ConversationalSession(cfg)
    session.pilot = _SearchToolsLoopPilot()

    schema_before = {t["function"]["name"] for t in session._build_visible_tools_schema()}
    assert "lsp" not in schema_before

    events = list(session.send("Find the lsp tool and activate it."))
    action_results = [e for e in events if e.kind == "action_result"]
    assert action_results, "expected at least one action_result event"
    assert not any(e.data.get("error") for e in action_results), (
        "search_tools action_result should not carry error"
    )

    tool_msgs = [m for m in session._history if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert "search_tools returned" in tool_msgs[0]["content"]
    assert "lsp" in tool_msgs[0]["content"].lower()

    schema_after = {t["function"]["name"] for t in session._build_visible_tools_schema()}
    assert "lsp" in schema_after



def _fn_names(schema):
    return {t["function"]["name"] for t in schema}


def _tc(name, args=None, tc_id="tc_lazy"):
    return {
        "id": tc_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(args if args is not None else {"query": "marionette"}),
        },
    }


class _CatalogSession:
    def __init__(self, catalog):
        self._tool_catalog = catalog
        self._history = []
        self._synthetic_tool_call_seq = 0



def test_lazy_activate_first_call_is_not_invalid_tool(monkeypatch):
    monkeypatch.setattr(
        "harness.browser.standalone_browser_available", lambda **_k: True,
    )
    catalog = ToolCatalog()
    catalog.refresh(browser_enabled=True)
    schema = catalog.visible_schema(browser_enabled=True)
    assert "web_search" not in _fn_names(schema)
    session = _CatalogSession(catalog)
    turn, _calls, _content = parse_native_tool_turn(
        "",
        [_tc("web_search", {"query": "marionette tracker"}, tc_id="tc_web")],
        "",
        schema,
        session=session,
    )
    assert len(turn.actions) == 1
    assert turn.actions[0].kind == "web_search"
    assert not is_invalid_action(turn.actions[0])
    assert "web_search" in _fn_names(catalog.visible_schema())

    schema2 = catalog.visible_schema()
    # web_fetch still hidden until first call / activate
    assert "web_fetch" not in _fn_names(schema2)
    turn2, _, _ = parse_native_tool_turn(
        "",
        [_tc("web_fetch", {"url": "https://example.com"}, tc_id="tc_fetch")],
        "",
        schema2,
        session=session,
    )
    assert turn2.actions[0].kind == "web_fetch"
    assert not is_invalid_action(turn2.actions[0])

    schema3 = catalog.visible_schema(browser_enabled=True)
    assert "browser_navigate" not in _fn_names(schema3)
    turn3, _, _ = parse_native_tool_turn(
        "",
        [_tc("browser_navigate", {"url": "https://example.com"}, tc_id="tc_b")],
        "",
        schema3,
        session=session,
    )
    assert turn3.actions[0].kind == "browser_navigate"
    assert not is_invalid_action(turn3.actions[0])


def test_unknown_hidden_name_stays_invalid_tool():
    catalog = ToolCatalog()
    catalog.refresh()
    schema = catalog.visible_schema()
    session = _CatalogSession(catalog)
    turn, _, _ = parse_native_tool_turn(
        "",
        [_tc("not_a_real_tool", {"q": 1}, tc_id="tc_bad")],
        "",
        schema,
        session=session,
    )
    assert is_invalid_action(turn.actions[0])
    assert "INVALID TOOL CALL" in (turn.actions[0].content or "")
