from __future__ import annotations

import pytest

from harness.mcp_client import McpError, StdioMcpClient
from harness.tool_discovery import mcp_list_all_tools


def _tool(name):
    return {"name": name, "inputSchema": {"type": "object"}}


class _Pages:
    """Fake tools/list: one result per call, recording params."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    def __call__(self, params, timeout):
        self.calls.append(dict(params))
        return self.pages[len(self.calls) - 1]



def test_repeated_cursor_is_an_error():
    req = _Pages([
        {"tools": [_tool("a")], "nextCursor": "c1"},
        {"tools": [_tool("b")], "nextCursor": "c2"},
        {"tools": [_tool("c")], "nextCursor": "c1"},
    ])
    with pytest.raises(McpError, match="repeated_cursor"):
        mcp_list_all_tools("s", req)



def test_stdio_client_list_tools_paginates():
    client = StdioMcpClient("s", "true")
    sent = []
    pages = {None: {"tools": [_tool("a")], "nextCursor": "n"}, "n": {"tools": [_tool("b")]}}

    def fake_request(method, params, timeout=60.0):
        sent.append((method, dict(params)))
        return pages[params.get("cursor")]

    client._request = fake_request
    assert [t.name for t in client.list_tools()] == ["a", "b"]
    assert sent == [("tools/list", {}), ("tools/list", {"cursor": "n"})]
