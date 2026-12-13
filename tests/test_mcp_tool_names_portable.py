"""A provider refuses the whole request when one function name or one schema
property key is outside its limits. One such MCP tool made every turn fail.
The list parse and the schema build now leave that tool out.
"""
from __future__ import annotations

import pytest

from harness.mcp_client import McpTool
from harness.pilot import build_tools_schema
from harness.tool_discovery import mcp_tools_from_list_result

GOOD = {"type": "object", "properties": {"q": {"type": "string"}}}


def _names(server, entries):
    return [t.name for t in mcp_tools_from_list_result(server, {"tools": entries})]


@pytest.mark.parametrize("name", [
    "x" * 60,          # wire name mcp_gh__ + 60 is over 64
    "read file",       # space
    "query.run",       # dot is not legal in a function name
    "tool/v2",
])
def test_tool_with_a_bad_wire_name_stays_with_a_short_wire_name(name):
    tools = mcp_tools_from_list_result("gh", {"tools": [{"name": name, "inputSchema": GOOD},
                                                        {"name": "ok", "inputSchema": GOOD}]})
    assert [t.name for t in tools] == [name, "ok"]
    assert tools[0].wire_name != name and tools[1].wire_name == "ok"


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {"file path": {"type": "string"}}},
    {"type": "object", "properties": {"q": {"type": "object", "properties": {"a/b": {"type": "string"}}}}},
    {"type": "object", "properties": {"q": {"type": "array", "items": {"type": "object", "properties": {"k" * 65: {}}}}}},
    {"type": "object", "$defs": {"T": {"type": "object", "properties": {"$ref": {}}}}},
])
def test_tool_with_a_bad_property_key_is_left_out(schema):
    assert _names("gh", [{"name": "bad", "inputSchema": schema}, {"name": "ok", "inputSchema": GOOD}]) == ["ok"]


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {"file.path": {"type": "string"}, "a-b_c": {"type": "number"}}},
    # Data values are not schema: a default or an example may hold any keys.
    {"type": "object", "properties": {"q": {"type": "object", "default": {"properties": {"a b": 1}}}}},
    {"type": "object", "properties": {"q": {"type": "object", "examples": [{"properties": {"x y": 1}}]}}},
])
def test_portable_tool_stays(schema):
    assert _names("gh", [{"name": "ok", "inputSchema": schema}]) == ["ok"]


def test_build_tools_schema_leaves_out_a_bad_schema_and_shortens_a_long_name():
    good = McpTool(server="gh", name="ok", description="", input_schema=GOOD)
    long_name = McpTool(server="gh", name="y" * 60, description="", input_schema=GOOD)
    bad_key = McpTool(server="gh", name="bad", description="",
                      input_schema={"type": "object", "properties": {"a b": {}}})
    names = {t["function"]["name"] for t in build_tools_schema([good, long_name, bad_key])}
    assert "mcp_gh__ok" in names
    assert "mcp_gh__bad" not in names
    long_wire = [n for n in names if n.startswith("mcp_gh__y")]
    assert len(long_wire) == 1 and len(long_wire[0]) <= 64
