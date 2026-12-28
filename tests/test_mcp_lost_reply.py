"""A sent MCP call with no usable answer, and a reply over the size limit."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.mcp_client import McpError
from harness.mcp_manager import McpManager
from harness.pilot import PilotAction
from harness.send_loop_phases import dispatch_local_action

NOTE = "Check the current state before you call it again."

SERVER = '''
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    name = (msg.get("params") or {}).get("name")
    out = {"content": [{"type": "text", "text": "pid %d" % os.getpid()}]}
    if msg["method"] == "initialize":
        out = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {}}
    elif msg["method"] == "tools/list":
        out = {"tools": [
            {"name": n, "inputSchema": {}, "annotations": {"readOnlyHint": n == "peek"}}
            for n in ("small", "big", "tail", "odd", "die", "peek")]}
    elif name in ("die", "peek"):
        os._exit(0)
    elif name in ("big", "tail", "odd"):
        # The payload holds an id of its own, at both ends.
        out = {"id": 999, "text": "y" * 9000, "end": {"x": 1, "id": 999}}
    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": out}
    if name == "tail":
        reply = {"result": out, "jsonrpc": "2.0", "id": msg["id"]}
    if name == "odd":
        reply = {"extra": 1, "result": out, "id": msg["id"]}
    print(json.dumps(reply), flush=True)
'''


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("harness.mcp_client.MCP_MAX_RESPONSE_BYTES", 4096)
    script = tmp_path / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps(
        {"mcpServers": {"srv": {"command": sys.executable, "args": [str(script)]}}}), encoding="utf-8")
    mgr = McpManager(config_path=str(config))
    mgr.start_server("srv")
    yield mgr
    mgr.stop_all()


def _text(out):
    return out["content"][0]["text"]


@pytest.mark.parametrize("tool", ["big", "tail"])
def test_an_oversized_reply_fails_only_its_own_call(manager, tool):
    before = _text(manager.call("srv.small", {}))
    with pytest.raises(McpError, match="response exceeded 4096 bytes. Ask for less output."):
        manager.call(f"srv.{tool}", {})
    assert _text(manager.call("srv.small", {})) == before


def test_a_client_with_no_reader_is_started_again(manager):
    before = _text(manager.call("srv.small", {}))
    with pytest.raises(McpError, match="response exceeded"):
        manager.call("srv.odd", {})
    assert _text(manager.call("srv.small", {})) != before



def _pilot_text(mcp, tool):
    session = SimpleNamespace(
        _mcp=mcp, _append_action_result=MagicMock(),
        _tool_catalog=SimpleNamespace(activate=MagicMock()), _history=[],
    )
    act = PilotAction(kind="call_mcp", tool=tool, arguments={})
    list(dispatch_local_action(session, act, "a1", True, []))
    return session._append_action_result.call_args.args[2]


def test_the_pilot_hears_that_a_lost_call_can_have_done_its_work(manager):
    assert NOTE in _pilot_text(manager, "srv.die")
