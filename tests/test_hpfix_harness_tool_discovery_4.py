"""Regression tests for the legacy 'dependencies' map in tool_discovery."""

from harness.tool_discovery import _property_names_portable, mcp_tools_from_list_result


# Bug 12421047456603805856: a 'dependencies' entry named 'properties' was read as a name map.
def test_dependency_named_properties_is_a_schema_not_a_name_map():
    assert _property_names_portable({"dependencies": {"properties": {"$ref": "#/x"}}}) is True


def test_tool_with_dependency_named_properties_is_listed():
    schema = {
        "type": "object",
        "properties": {"properties": {"type": "string"}, "b": {"type": "string"}},
        "dependencies": {"properties": {"$ref": "#/$defs/x", "$comment": "c"}},
    }
    tools = mcp_tools_from_list_result("srv", {"tools": [{"name": "t", "inputSchema": schema}]})
    assert [t.name for t in tools] == ["t"]


def test_list_valued_dependencies_are_still_accepted():
    schema = {"type": "object", "properties": {"a": {}, "b": {}}, "dependencies": {"a": ["b"]}}
    assert _property_names_portable(schema) is True


def test_bad_name_inside_a_dependency_schema_is_still_rejected():
    schema = {"dependencies": {"a": {"properties": {"bad name!": {}}}}}
    assert _property_names_portable(schema) is False
    schema = {"dependencies": {"properties": {"properties": {"$ref": {}}}}}
    assert _property_names_portable(schema) is False
