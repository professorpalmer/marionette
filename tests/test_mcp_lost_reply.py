"""A sent MCP call with no usable answer, and a reply over the size limit."""
from __future__ import annotations

import http.server
import json
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.mcp_client import McpError, McpTimeoutError, StdioMcpClient
from harness.mcp_http_client import HttpMcpClient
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


@pytest.mark.parametrize("line, rid", [
    ('{"jsonrpc":"2.0","id":7,"result":{"id":9}}', 7),
    ('{"id": 7, "jsonrpc": "2.0", "error": {"id": 9}}', 7),
    ('{"result":{"a":{"id":9}},"jsonrpc":"2.0","id":7}', 7),
    ('{"jsonrpc":"2.0","result":{"a":1},"id":7}', 7),
    ('{"jsonrpc":"2.0","result":{"a":1,"id":9}}', None),
    ('{"jsonrpc":"2.0","result":"x, \\"id\\":9}"}', None),
    ('{"jsonrpc":"2.0","id":7,"method":"sampling/createMessage","params":{}}', None),
    ('{"method":"notifications/message","params":{"a":1},"id":7}', None),
    ("a log line", None),
])
def test_the_id_of_a_cut_reply_comes_from_the_outer_object(line, rid):
    from harness.mcp_client import _oversized_reply_id

    assert _oversized_reply_id(line, line) == rid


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


def test_a_read_only_tool_gets_no_note(manager):
    text = _pilot_text(manager, "srv.peek")
    assert "closed the connection" in text
    assert NOTE not in text


def test_a_tool_deadline_gets_the_note():
    def call(tool, args):
        raise TimeoutError("tool deadline")

    assert NOTE in _pilot_text(SimpleNamespace(call=call, _tools={}), "srv.t")


def test_a_stdio_timeout_is_marked(tmp_path):
    script = tmp_path / "mute.py"
    script.write_text(SERVER.replace('elif name in ("die", "peek"):\n        os._exit(0)',
                                     'elif name == "die":\n        continue'), encoding="utf-8")
    client = StdioMcpClient(name="mute", command=sys.executable, args=[str(script)])
    client.start()
    try:
        with pytest.raises(McpTimeoutError) as exc:
            client.call_tool("die", {}, timeout=0.5)
        assert exc.value.outcome_unknown is True
        with pytest.raises(McpError) as gone:
            client.stop()
            client.call_tool("small", {}, timeout=0.5)
        assert gone.value.outcome_unknown is False
    finally:
        client.stop()


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        mode = self.server.mode
        if mode == "drop":
            # The tool ran, then the connection went away.
            self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
            return
        status, body = mode
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.parametrize("mode, unknown", [
    ("drop", True),
    ((502, b"bad gateway"), True),
    ((200, b"not json"), True),
    ((200, b""), True),
    ((501, b""), False),
    ((400, b""), False),
    ((429, b""), False),
    ((200, b'{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"bad"}}'), False),
])
def test_http_marks_only_a_call_that_can_have_run(mode, unknown, monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    server.mode = mode
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = HttpMcpClient("h", f"http://127.0.0.1:{server.server_address[1]}/rpc")
        with pytest.raises(McpError) as exc:
            client.call_tool("t", {}, timeout=5.0)
        assert exc.value.outcome_unknown is unknown
    finally:
        server.shutdown()
        server.server_close()


def test_a_refused_connection_never_sent_the_call(monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(McpError) as exc:
        HttpMcpClient("h", f"http://127.0.0.1:{port}/rpc").call_tool("t", {}, timeout=5.0)
    assert exc.value.outcome_unknown is False
