"""Regression tests for schema-map walks and server names in tool_discovery."""

from harness.mcp_client import McpTool
from harness.pilot import _parse_mcp_wire_name, build_tools_schema
from harness.tool_discovery import (
    _property_names_portable,
    mcp_tool_is_usable,
    mcp_tools_from_list_result,
)


# Bug 12544205297152361191: a $defs entry named 'properties' had its keywords checked as names.
def test_def_named_properties_is_a_schema_not_a_name_map():
    for key in ("$defs", "definitions"):
        schema = {
            "type": "object",
            "properties": {"a": {"$ref": f"#/{key}/properties"}},
            key: {"properties": {"type": "string", "$comment": "c"}},
        }
        assert _property_names_portable(schema) is True


def test_tool_with_def_named_properties_is_listed():
    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/properties"}},
        "$defs": {"properties": {"type": "string", "$comment": "c"}},
    }
    tools = mcp_tools_from_list_result("srv", {"tools": [{"name": "t", "inputSchema": schema}]})
    assert [t.name for t in tools] == ["t"]


def test_def_with_other_name_and_bad_key_still_rejected():
    schema = {"type": "object", "$defs": {"T": {"type": "object", "properties": {"$ref": {}}}}}
    assert _property_names_portable(schema) is False


# Bug 15049909078205489284: a bad name inside a $defs entry named 'properties' was missed.
def test_def_named_properties_checks_its_nested_property_names():
    for key in ("$defs", "definitions"):
        schema = {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            key: {"properties": {"type": "object", "properties": {"bad name!": {}}}},
        }
        assert _property_names_portable(schema) is False


def test_def_named_properties_with_good_nested_names_is_accepted():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "$defs": {"properties": {"type": "object", "properties": {"good_name": {}}}},
    }
    assert _property_names_portable(schema) is True


# Bug 16567585909587767450: a server name with '__' or a trailing '_' made the wire name ambiguous.
def test_server_name_that_breaks_the_wire_split_is_not_usable():
    for server in ("a_", "a__b", "__a"):
        assert mcp_tool_is_usable(server, "b", {}) is False
        assert mcp_tools_from_list_result(server, {"tools": [{"name": "b", "inputSchema": {}}]}) == []
        names = {t["function"]["name"] for t in build_tools_schema(
            [McpTool(server=server, name="b", description="", input_schema={})]
        )}
        assert not any(n.startswith("mcp_") for n in names)


def test_server_with_single_inner_underscore_still_round_trips():
    for server, tool in (("my_server", "add_item"), ("_a", "b"), ("a", "_b"), ("a", "b__c")):
        tools = mcp_tools_from_list_result(server, {"tools": [{"name": tool, "inputSchema": {}}]})
        assert [t.name for t in tools] == [tool]
        assert _parse_mcp_wire_name(f"mcp_{server}__{tool}") == f"{server}.{tool}"
