"""Regression tests for property-name walks and tools/list parsing in tool_discovery."""

from harness.tool_discovery import (
    _property_names_portable,
    mcp_tool_is_usable,
    mcp_tools_from_list_result,
    tool_schema_is_usable,
)


def _nested_under(prop_name: str, inner_key: str) -> dict:
    return {
        "type": "object",
        "properties": {
            prop_name: {"type": "object", "properties": {inner_key: {"type": "string"}}},
        },
    }


# Bug 17768526851122692427: property named like a data key hid its sub-schema.
def test_property_names_portable_checks_under_data_key_named_property():
    for name in ("default", "enum", "const", "example", "examples"):
        assert _property_names_portable(_nested_under(name, "bad name!")) is False


def test_property_names_portable_keeps_valid_nested_and_data_values():
    assert _property_names_portable(_nested_under("default", "good_name")) is True
    # Data values are still not walked as schemas.
    schema = {"type": "object", "properties": {"a": {"default": {"properties": {"bad name!": 1}}}}}
    assert _property_names_portable(schema) is True


# Bug 02689233609137265151: property named 'properties' made the map look like a schema.
def test_property_named_properties_is_accepted():
    schema = {
        "type": "object",
        "properties": {"properties": {"$ref": "#/$defs/x"}, "other": {"type": "string"}},
    }
    assert _property_names_portable(schema) is True


def test_property_named_properties_still_checks_its_own_properties():
    schema = {
        "type": "object",
        "properties": {"properties": {"type": "object", "properties": {"bad name!": {}}}},
    }
    assert _property_names_portable(schema) is False


# Bug 13936781353940528216: mcp_tool_is_usable missed keys under data-key-named properties.
def test_mcp_tool_is_usable_rejects_nested_bad_key_under_default():
    assert mcp_tool_is_usable("srv", "t", _nested_under("default", "bad name!")) is False


def test_mcp_tool_is_usable_keeps_valid_nested_under_default():
    assert mcp_tool_is_usable("srv", "t", _nested_under("default", "ok")) is True


# Bug 01692382131797664384: tool_schema_is_usable missed keys under data-key-named properties.
def test_tool_schema_is_usable_rejects_nested_bad_key_under_enum():
    assert tool_schema_is_usable(_nested_under("enum", "bad name!")) is False


def test_tool_schema_is_usable_keeps_valid_nested_under_enum():
    assert tool_schema_is_usable(_nested_under("enum", "fine")) is True


# Bug 04855309010896331731: non-string description was passed through.
def test_non_string_description_becomes_empty():
    result = {
        "tools": [
            {"name": "a", "description": {"text": "hi"}, "inputSchema": {"type": "object"}},
            {"name": "b", "description": 5, "inputSchema": {"type": "object"}},
            {"name": "c", "description": ["x"], "inputSchema": {"type": "object"}},
        ]
    }
    tools = mcp_tools_from_list_result("srv", result)
    assert [(t.name, t.description) for t in tools] == [("a", ""), ("b", ""), ("c", "")]


def test_string_and_missing_description_unchanged():
    result = {
        "tools": [
            {"name": "a", "description": "does a", "inputSchema": {"type": "object"}},
            {"name": "b", "description": None, "inputSchema": {"type": "object"}},
            {"name": "c", "inputSchema": {"type": "object"}},
        ]
    }
    tools = mcp_tools_from_list_result("srv", result)
    assert [(t.name, t.description) for t in tools] == [("a", "does a"), ("b", ""), ("c", "")]


# Bug 13736011663495331555: a padded name was stored stripped.
def test_padded_tool_name_is_not_stored_stripped():
    result = {"tools": [{"name": " echo ", "inputSchema": {"type": "object"}}]}
    tools = mcp_tools_from_list_result("srv", result)
    # Kept as listed; the model sees a short wire name (mcp_wire_tool_name).
    assert [t.name for t in tools] == [" echo "]
    assert tools[0].wire_name != " echo "


def test_plain_and_blank_tool_names_unchanged():
    result = {
        "tools": [
            {"name": "echo", "inputSchema": {"type": "object"}},
            {"name": "   ", "inputSchema": {"type": "object"}},
            {"inputSchema": {"type": "object"}},
        ]
    }
    assert [t.name for t in mcp_tools_from_list_result("srv", result)] == ["echo"]
