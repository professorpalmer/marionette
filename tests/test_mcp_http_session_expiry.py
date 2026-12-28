"""A streamable-HTTP MCP server can end a session. It then answers 404 to
each request that carries the old ``Mcp-Session-Id``. The MCP spec says the
client must start a new session with ``initialize``. Before, the client kept
the dead id, and each later tool call failed with HTTP 404.
"""
from __future__ import annotations

import http.server
import json
import threading

import pytest


from harness.mcp_http_client import HttpMcpClient


class _Server(http.server.BaseHTTPRequestHandler):
    live: set = set()
    issued = 0
    seen: list = []
    always_expire = False
    stateless = False
    raw_reply = None
    expired_reply = None  # (status, payload) in place of the 404

    def log_message(self, *_a):
        return

    def _reply(self, status, payload=None, sid=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if sid:
            self.send_header("Mcp-Session-Id", sid)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        sid = self.headers.get("Mcp-Session-Id")
        cls = type(self)
        cls.seen.append((msg.get("method"), sid))
        if cls.raw_reply is not None and msg.get("method") != "initialize":
            ctype, text = cls.raw_reply
            body = text.replace("ID", str(msg["id"])).encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if msg.get("method") == "initialize" and cls.stateless:
            cls.live = {None}
            self._reply(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {"serverInfo": {}}})
            return
        if msg.get("method") == "initialize":
            cls.issued += 1
            new = "s%d" % cls.issued
            cls.live = {new}
            self._reply(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {"serverInfo": {}}}, new)
            return
        if sid not in cls.live or cls.always_expire:
            if cls.expired_reply is not None:
                self._reply(*cls.expired_reply)
            else:
                self._reply(404)
            return
        if "id" not in msg:
            self._reply(202)
            return
        self._reply(200, {"jsonrpc": "2.0", "id": msg["id"],
                          "result": {"content": [{"type": "text", "text": "ok %s" % sid}]}})


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    _Server.live, _Server.issued, _Server.seen, _Server.always_expire = set(), 0, [], False
    _Server.stateless, _Server.raw_reply, _Server.expired_reply = False, None, None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d/mcp" % srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_expired_session_starts_a_new_one_and_retries_the_call(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    assert client.call_tool("echo", {})["content"][0]["text"] == "ok s1"
    _Server.live = set()  # the server ends session s1
    result = client.call_tool("echo", {})
    assert result["content"][0]["text"] == "ok s2"
    assert client.alive
    calls = [(m, sid) for m, sid in _Server.seen if m == "tools/call"]
    assert calls == [("tools/call", "s1"), ("tools/call", "s1"), ("tools/call", "s2")]
    # The new initialize goes out without the dead session id.
    assert ("initialize", None) in _Server.seen[2:]




_METHOD_NOT_FOUND = (404, {"jsonrpc": "2.0", "id": 1,
                           "error": {"code": -32601, "message": "Method not found"}})



class _Flaky(_Server):
    """Answers the first ``fail`` requests of each method with ``status``."""
    fail = 0
    status = 503
    failed: dict = {}
    retry_after = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        msg = json.loads(raw)
        cls = type(self)
        cls.seen.append((msg.get("method"), self.headers.get("Mcp-Session-Id")))
        method = msg.get("method")
        if "id" in msg and cls.failed.get(method, 0) < cls.fail:
            cls.failed[method] = cls.failed.get(method, 0) + 1
            self.send_response(cls.status)
            self.send_header("Content-Length", "0")
            if cls.retry_after is not None:
                self.send_header("Retry-After", cls.retry_after)
            self.end_headers()
            return
        if method == "initialize":
            self._reply(200, {"jsonrpc": "2.0", "id": msg["id"],
                              "result": {"serverInfo": {}, "capabilities": {"tools": {}}}}, "s1")
        elif "id" not in msg:
            self._reply(202)
        elif method == "tools/list":
            self._reply(200, {"jsonrpc": "2.0", "id": msg["id"],
                              "result": {"tools": [{"name": "echo", "inputSchema": {}}]}})
        else:
            self._reply(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}})


@pytest.fixture
def flaky(monkeypatch):
    import harness.mcp_http_client as mod

    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    monkeypatch.setattr(mod, "_RESEND_DELAYS", (0.0, 0.0), raising=False)
    _Flaky.seen, _Flaky.failed, _Flaky.fail, _Flaky.status = [], {}, 0, 503
    _Flaky.retry_after = None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Flaky)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d/mcp" % srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()



def test_tools_call_is_never_sent_twice(flaky):
    client = HttpMcpClient("hosted", flaky)
    client.start()
    _Flaky.fail, _Flaky.failed = 1, {}
    with pytest.raises(Exception, match="503"):
        client.call_tool("echo", {})
    assert [m for m, _ in _Flaky.seen].count("tools/call") == 1
