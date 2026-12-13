"""A server with no tools capability may refuse tools/list with -32601.

A prompts-only or resources-only MCP server is valid. It does not declare
the tools capability, and some refuse tools/list with "Method not found".
Marionette then failed the whole server. It now has no tools. A server that
declares tools and refuses tools/list still fails.
"""
from __future__ import annotations

import http.server
import json
import sys
import textwrap
import threading

import pytest

from harness.mcp_client import McpRemoteError, StdioMcpClient
from harness.mcp_http_client import HttpMcpClient

STDIO_SERVER = textwrap.dedent('''
    import json, sys
    caps = json.loads(sys.argv[1])
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "initialize":
            out = {"result": {"protocolVersion": "2024-11-05", "capabilities": caps,
                              "serverInfo": {"name": "p"}}}
        else:
            out = {"error": {"code": -32601, "message": "Method not found"}}
        out.update(jsonrpc="2.0", id=msg["id"])
        sys.stdout.write(json.dumps(out) + "\\n")
        sys.stdout.flush()
''')


@pytest.fixture
def stdio_client(tmp_path):
    script = tmp_path / "prompts_only.py"
    script.write_text(STDIO_SERVER, encoding="utf-8")
    made = []

    def make(caps):
        client = StdioMcpClient("p", sys.executable, [str(script), json.dumps(caps)])
        client.start()
        made.append(client)
        return client
    yield make
    for client in made:
        client.stop()


def test_a_prompts_only_stdio_server_has_no_tools(stdio_client):
    assert stdio_client({"prompts": {}}).list_tools() == []


def test_a_server_that_declares_tools_still_fails(stdio_client):
    with pytest.raises(McpRemoteError) as err:
        stdio_client({"tools": {}, "prompts": {}}).list_tools()
    assert err.value.code == -32601


class _Http(http.server.BaseHTTPRequestHandler):
    caps: dict = {}

    def log_message(self, *_a):
        pass

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if "id" not in msg:
            self.send_response(202)
            self.end_headers()
            return
        if msg["method"] == "initialize":
            out = {"result": {"capabilities": type(self).caps, "serverInfo": {}}}
        else:
            out = {"error": {"code": -32601, "message": "Method not found"}}
        out.update(jsonrpc="2.0", id=msg["id"])
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.parametrize("caps,fails", [({"resources": {}}, False), ({"tools": {}}, True)])
def test_the_http_client_reads_the_capability(caps, fails):
    _Http.caps = caps
    server = http.server.HTTPServer(("127.0.0.1", 0), _Http)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = HttpMcpClient("p", "http://127.0.0.1:%d/mcp" % server.server_address[1])
        client.start()
        if fails:
            with pytest.raises(McpRemoteError):
                client.list_tools()
        else:
            assert client.list_tools() == []
    finally:
        server.shutdown()
        server.server_close()
