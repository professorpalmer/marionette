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

from tests._isolation import isolate_module_attr

from harness.mcp_client import McpRemoteError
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


def test_a_second_404_on_the_new_session_is_an_error(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.always_expire = True
    with pytest.raises(McpRemoteError, match="404"):
        client.call_tool("echo", {})
    assert [m for m, _ in _Server.seen].count("initialize") == 2


def test_parallel_calls_renew_the_session_once(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.live = set()
    results = []
    threads = [threading.Thread(target=lambda: results.append(client.call_tool("echo", {})))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(results) == 4
    assert [m for m, _ in _Server.seen].count("initialize") == 2


def test_new_session_without_an_id_drops_the_expired_id(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.stateless = True
    _Server.live = set()  # the server restarts with no sessions
    assert client.call_tool("echo", {})["content"][0]["text"] == "ok None"
    assert client.call_tool("echo", {})["content"][0]["text"] == "ok None"
    calls = [sid for m, sid in _Server.seen if m == "tools/call"]
    assert calls == ["s1", None, None]


def test_sse_result_keeps_raw_line_separator_characters(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    text = "a\u2028b\x0cc\u0085d"
    frame = json.dumps({"jsonrpc": "2.0", "id": 0, "result": {"content": [{"type": "text", "text": text}]}},
                       ensure_ascii=False).replace('"id": 0', '"id": ID')
    _Server.raw_reply = ("text/event-stream", "event: message\ndata: %s\n\n" % frame)
    assert client.call_tool("echo", {})["content"][0]["text"] == text


def test_null_result_is_an_empty_result(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.raw_reply = ("application/json", '{"jsonrpc": "2.0", "id": ID, "result": null}')
    assert client.call_tool("echo", {}) == {}


def _gate(message, code=-32000):
    return (400, {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}})


@pytest.mark.parametrize("message", [
    "Bad Request: No valid session ID provided",
    "Bad Request: Server not initialized",
    "  bad request: no valid session id provided  ",
])
def test_sdk_session_gate_400_starts_a_new_session(server, message):
    # The TypeScript MCP SDK answers an unknown session id with HTTP 400 and
    # JSON-RPC -32000, not 404.
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.expired_reply = _gate(message)
    _Server.live = set()
    assert client.call_tool("echo", {})["content"][0]["text"] == "ok s2"
    assert [m for m, _ in _Server.seen].count("initialize") == 2


@pytest.mark.parametrize("reply", [
    _gate("Bad Request: No valid session ID provided", code=-32600),
    _gate("Bad Request: missing field"),
    (400, None),
    (400, ["not", "an", "object"]),
])
def test_other_400_is_a_request_error(server, reply):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.expired_reply = reply
    _Server.live = set()
    with pytest.raises(McpRemoteError, match="HTTP 400"):
        client.call_tool("echo", {})
    assert [m for m, _ in _Server.seen].count("initialize") == 1


_METHOD_NOT_FOUND = (404, {"jsonrpc": "2.0", "id": 1,
                           "error": {"code": -32601, "message": "Method not found"}})


def test_a_404_with_a_method_not_found_body_is_not_a_lost_session(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.always_expire, _Server.expired_reply = True, _METHOD_NOT_FOUND
    with pytest.raises(McpRemoteError) as caught:
        client.call_tool("echo", {})
    assert caught.value.code == -32601
    assert [m for m, _ in _Server.seen].count("initialize") == 1


def test_a_server_with_no_tools_that_answers_404_method_not_found_lists_no_tools(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    client.capabilities = {}  # the server declared no tools capability
    _Server.always_expire, _Server.expired_reply = True, _METHOD_NOT_FOUND
    assert client.list_tools() == []
    assert [m for m, _ in _Server.seen].count("initialize") == 1


def test_a_404_with_another_json_rpc_error_still_renews_the_session(server):
    client = HttpMcpClient("hosted", server)
    client.start()
    _Server.always_expire = True
    _Server.expired_reply = (404, {"jsonrpc": "2.0", "id": 1,
                                   "error": {"code": -32001, "message": "Session not found"}})
    with pytest.raises(McpRemoteError, match="session expired"):
        client.call_tool("echo", {})
    assert [m for m, _ in _Server.seen].count("initialize") == 2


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


@pytest.mark.parametrize("status", [503, 502, 429, 408])
def test_a_transient_fault_on_start_and_tools_list_is_sent_again(flaky, status):
    _Flaky.fail, _Flaky.status = 2, status
    client = HttpMcpClient("hosted", flaky)
    client.start()
    assert [t.name for t in client.list_tools()] == ["echo"]
    methods = [m for m, _ in _Flaky.seen]
    assert methods.count("initialize") == 3
    assert methods.count("tools/list") == 3


def test_tools_call_is_never_sent_twice(flaky):
    client = HttpMcpClient("hosted", flaky)
    client.start()
    _Flaky.fail, _Flaky.failed = 1, {}
    with pytest.raises(Exception, match="503"):
        client.call_tool("echo", {})
    assert [m for m, _ in _Flaky.seen].count("tools/call") == 1


def test_a_501_or_a_third_fault_is_not_sent_again(flaky):
    _Flaky.fail, _Flaky.status = 1, 501
    with pytest.raises(Exception, match="501"):
        HttpMcpClient("hosted", flaky).start()
    assert [m for m, _ in _Flaky.seen].count("initialize") == 1
    _Flaky.seen, _Flaky.failed, _Flaky.fail, _Flaky.status = [], {}, 3, 503
    with pytest.raises(Exception, match="503"):
        HttpMcpClient("hosted", flaky).start()
    assert [m for m, _ in _Flaky.seen].count("initialize") == 3


def test_no_resend_after_the_time_limit(flaky, monkeypatch):
    import harness.mcp_http_client as mod

    monkeypatch.setattr(mod, "_RESEND_DELAYS", (30.0, 30.0), raising=False)
    _Flaky.fail = 1
    client = HttpMcpClient("hosted", flaky)
    client.timeout = 5.0
    with pytest.raises(Exception, match="503"):
        client.start()
    assert [m for m, _ in _Flaky.seen].count("initialize") == 1


def test_a_redirect_that_is_not_followed_is_not_sent_again(flaky):
    _Flaky.fail, _Flaky.status = 1, 302
    with pytest.raises(Exception, match="302"):
        HttpMcpClient("hosted", flaky).start()
    assert [m for m, _ in _Flaky.seen].count("initialize") == 1


def test_a_retry_after_longer_than_the_time_limit_is_not_sent_again(flaky):
    # Idea from OpenClaw 20d5dacb397 (MIT): honor the server's wait.
    _Flaky.fail, _Flaky.status, _Flaky.retry_after = 1, 429, "30"
    client = HttpMcpClient("hosted", flaky)
    client.timeout = 5.0
    with pytest.raises(Exception, match=r"HTTP 429 \(server asked to wait 30 s\)"):
        client.start()
    assert [m for m, _ in _Flaky.seen].count("initialize") == 1


def test_a_short_retry_after_is_waited_before_the_resend(flaky, monkeypatch):
    import harness.mcp_http_client as mod

    slept = []  # Only of this module: a thread of another test sleeps too.
    isolate_module_attr(monkeypatch, mod, "time", sleep=slept.append)
    _Flaky.fail, _Flaky.status, _Flaky.retry_after = 1, 503, "2"
    client = HttpMcpClient("hosted", flaky)
    client.start()
    assert [m for m, _ in _Flaky.seen].count("initialize") == 2
    assert slept == [2.0]


def test_a_rate_limited_tools_call_names_the_wait(flaky):
    client = HttpMcpClient("hosted", flaky)
    client.start()
    _Flaky.fail, _Flaky.failed, _Flaky.status, _Flaky.retry_after = 1, {}, 429, "20"
    with pytest.raises(Exception, match="asked to wait 20 s") as caught:
        client.call_tool("echo", {})
    assert getattr(caught.value, "transient", False) is True
    assert [m for m, _ in _Flaky.seen].count("tools/call") == 1
