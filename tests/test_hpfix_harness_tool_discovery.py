"""Regression tests for Windows path normalization in the tool catalog."""

from harness.mcp_client import McpTool
from harness.tool_discovery import ToolCatalog, _normalize_path_text


def _mcp_tool(server, name, description):
    return McpTool(
        server=server,
        name=name,
        description=description,
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
    )


def _mcp_entry(catalog):
    return next(e for e in catalog._entries.values() if e.source == "mcp")


def test_non_path_backslashes_are_kept():
    raw = "Match with regex \\d+ on C:\\Users\\x"
    assert _normalize_path_text(raw) == "Match with regex \\d+ on C:/Users/x"


def test_refresh_keeps_regex_backslash_in_description_and_search_text():
    catalog = ToolCatalog()
    catalog.refresh(mcp_tools=[_mcp_tool("grep", "search", "Search with regex \\d+ or \\w")])
    entry = _mcp_entry(catalog)
    assert "\\d+" in entry.description
    assert "/d+" not in entry.description
    assert "\\d+" in entry.search_text
    assert entry.schema_entry["function"]["description"] == entry.description


def test_drive_like_text_inside_word_is_not_a_path():
    assert _normalize_path_text("pattern regex:\\d+") == "pattern regex:\\d+"


def test_windows_path_is_still_fully_normalized():
    raw = "Read under C:\\Users\\dev\\repo and D:\\data"
    assert _normalize_path_text(raw) == "Read under C:/Users/dev/repo and D:/data"


def test_refresh_still_normalizes_windows_path():
    catalog = ToolCatalog()
    catalog.refresh(mcp_tools=[_mcp_tool("fs", "read", "Read from C:\\Users\\dev\\repo")])
    entry = _mcp_entry(catalog)
    assert "C:/Users/dev/repo" in entry.description
    assert "\\" not in entry.search_text
