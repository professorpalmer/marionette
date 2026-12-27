"""An MCP tool whose name a provider refuses gets a short wire name.

Provider function names allow only [A-Za-z0-9_-] and 64 characters. MCP
allows dots and up to 128 characters, so such a tool was left out of the
tool list and the model could not call it. It now gets a stable short wire
name, and a call sends the name the server listed. Idea from the Pi MCP
client (MIT).
"""
from __future__ import annotations

import json
import re

import pytest

from harness.mcp_client import McpError, McpTool, mcp_wire_tool_name
from harness.mcp_manager import McpManager
from harness.pilot import _parse_mcp_wire_name, build_tools_schema

GOOD = {"type": "object", "properties": {"q": {"type": "string"}}}
PROVIDER_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


@pytest.mark.parametrize("name", [
    "files.read", "read file", "a/b", "x" * 128, "ünïcode.tool", "list_" + "z" * 70,
])
def test_wire_names_are_provider_safe_and_stable(name):
    wire = mcp_wire_tool_name("github", name)
    assert wire is not None
    assert PROVIDER_NAME.fullmatch("mcp_github__" + wire)
    assert wire == mcp_wire_tool_name("github", name)


def test_portable_names_do_not_change():
    assert mcp_wire_tool_name("github", "create_issue") == "create_issue"


def test_two_long_names_with_one_prefix_differ():
    a = mcp_wire_tool_name("srv", "p" * 80 + "a")
    b = mcp_wire_tool_name("srv", "p" * 80 + "b")
    assert a != b


def test_a_server_name_that_cannot_route_has_no_wire_name():
    assert mcp_wire_tool_name("a__b", "t") is None
    assert mcp_wire_tool_name("srv_", "t") is None
    assert mcp_wire_tool_name("s.v", "t") is None
    assert mcp_wire_tool_name("s" * 60, "t" * 10) is None


class _Client:
    alive = True

    def __init__(self):
        self.names = []

    def call_tool(self, name, arguments, timeout=120.0):
        self.names.append(name)
        return {"content": [{"type": "text", "text": "done"}]}


def test_a_call_on_the_wire_name_sends_the_listed_name(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    mgr = McpManager(config_path=str(tmp_path / "mcp.json"))
    client = _Client()
    mgr._clients["fs"] = client
    tool = McpTool(server="fs", name="files.read", description="", input_schema=GOOD)
    mgr._tools[tool.qualified] = tool
    (wire,) = [t["function"]["name"] for t in build_tools_schema([tool])
               if t["function"]["name"].startswith("mcp_")]
    mgr.call(_parse_mcp_wire_name(wire), {"q": "x"})
    assert client.names == ["files.read"]


@pytest.mark.parametrize("allowed", [None, ["files.read"], ["other"]])
def test_the_first_call_of_a_server_that_is_not_started_sends_the_listed_name(tmp_path, monkeypatch, allowed):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    cfg = {"command": "x", **({"allowed_tools": allowed} if allowed else {})}
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"fs": cfg}}), encoding="utf-8")
    mgr = McpManager(config_path=str(path))
    client = _Client()
    tool = McpTool(server="fs", name="files.read", description="", input_schema=GOOD)

    def start(name):
        mgr._clients[name] = client
        mgr._tools[tool.qualified] = tool

    monkeypatch.setattr(mgr, "ensure_server", start)
    if allowed == ["other"]:
        with pytest.raises(McpError, match="allowlist"):
            mgr.call(tool.qualified, {"q": "x"})
        assert client.names == []
    else:
        mgr.call(tool.qualified, {"q": "x"})
        assert client.names == ["files.read"]
