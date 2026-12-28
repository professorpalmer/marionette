from __future__ import annotations

from harness.mcp_result import mcp_result_parts
from harness.mcp_client import McpTool
from harness.mcp_manager import McpManager

SCHEMA = {
    "type": "object",
    "properties": {
        "filter": {"type": "object"},
        "ids": {"type": "array"},
        "query": {"type": "string"},
        "limit": {"type": "integer"},
    },
}



class _Client:
    alive = True

    def __init__(self):
        self.sent = []

    def call_tool(self, name, arguments, timeout=120.0):
        self.sent.append(arguments)
        return {"content": [{"type": "text", "text": "done"}]}


def _mgr(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    mgr = McpManager(config_path=str(tmp_path / "mcp.json"))
    client = _Client()
    mgr._clients["srv"] = client
    mgr._tools["srv.t"] = McpTool(server="srv", name="t", description="", input_schema=SCHEMA)
    return mgr, client


def test_manager_sends_coerced_args_and_notes_the_model(tmp_path, monkeypatch):
    mgr, client = _mgr(tmp_path, monkeypatch)
    out = mgr.call("srv.t", {"filter": '{"a": 1}'})
    assert client.sent == [{"filter": {"a": 1}}]
    text = mcp_result_parts(out)[0]
    assert text.startswith("Note: Marionette converted arguments")
    assert "filter (JSON string -> object)" in text
    assert text.endswith("done")
