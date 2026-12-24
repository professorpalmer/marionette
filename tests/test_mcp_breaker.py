from __future__ import annotations

import sys
import textwrap

import pytest

from harness.mcp_result import mcp_result_parts
from harness.mcp_client import McpError, McpRemoteError, McpTimeoutError, McpTool, StdioMcpClient
from harness.mcp_manager import McpManager


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class _Client:
    alive = True

    def __init__(self):
        self.results = []
        self.calls = 0

    def call_tool(self, name, arguments, timeout=120.0):
        self.calls += 1
        r = self.results.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    clock = _Clock()
    mgr = McpManager(config_path=str(tmp_path / "mcp.json"), clock=clock)
    client = _Client()
    mgr._clients["srv"] = client
    mgr._tools["srv.t"] = McpTool(server="srv", name="t", description="", input_schema={})
    return mgr, client, clock


OK = {"content": [{"type": "text", "text": "fine"}]}


def _fail(mgr, client, n):
    for _ in range(n):
        client.results.append(McpError("MCP server 'srv': timeout waiting for tools/call"))
        with pytest.raises(McpError, match="timeout"):
            mgr.call("srv.t", {})


def test_opens_after_three_transport_failures_and_fails_fast(setup):
    mgr, client, clock = setup
    _fail(mgr, client, 3)
    with pytest.raises(McpError) as ei:
        mgr.call("srv.t", {})
    msg = str(ei.value)
    assert "failed 3 times in a row" in msg
    assert "pause until 00:17:40 UTC" in msg  # 1000 s + 60 s after the epoch
    assert "Do not retry this server now" in msg
    assert client.calls == 3
    assert mgr._last_invocations["srv"]["ok"] is False


def test_the_window_moves_with_the_failures(setup):
    """Failures at 0, 50, 100 and 105 s: the last three are in one window."""
    mgr, client, clock = setup
    for wait in (0, 50, 50, 5):
        clock.t += wait
        _fail(mgr, client, 1)
    with pytest.raises(McpError, match="failed 3 times in a row"):
        mgr.call("srv.t", {})


def test_failures_spread_beyond_window_do_not_open(setup):
    mgr, client, clock = setup
    _fail(mgr, client, 2)
    clock.t += 61
    _fail(mgr, client, 2)
    client.results.append(OK)
    assert mgr.call("srv.t", {}) == OK


def test_half_open_probe_success_resets(setup):
    mgr, client, clock = setup
    _fail(mgr, client, 3)
    clock.t += 61
    client.results.append(OK)
    assert mgr.call("srv.t", {}) == OK
    _fail(mgr, client, 2)
    client.results.append(OK)
    assert mgr.call("srv.t", {}) == OK


def test_half_open_probe_failure_reopens_at_once(setup):
    mgr, client, clock = setup
    _fail(mgr, client, 3)
    clock.t += 61
    _fail(mgr, client, 1)
    with pytest.raises(McpError, match="failed 4 times in a row"):
        mgr.call("srv.t", {})
    assert client.calls == 4


def test_success_resets_count(setup):
    mgr, client, clock = setup
    _fail(mgr, client, 2)
    client.results.append(OK)
    mgr.call("srv.t", {})
    _fail(mgr, client, 2)
    client.results.append(OK)
    assert mgr.call("srv.t", {}) == OK


def test_application_errors_do_not_count(setup):
    mgr, client, clock = setup
    rejected = {"isError": True, "content": [{"type": "text", "text": "bad path"}]}
    for _ in range(4):
        client.results.append(dict(rejected))
        out = mgr.call("srv.t", {})
        text = mcp_result_parts(out)[0]
        assert "answered and rejected this call" in text
        assert "check your arguments" in text
        assert "bad path" in text
    for _ in range(4):
        client.results.append(McpRemoteError("tools/call -> {'code': -32602}"))
        with pytest.raises(McpRemoteError):
            mgr.call("srv.t", {})
    client.results.append(OK)
    assert mgr.call("srv.t", {}) == OK
    assert client.calls == 9


_STUCK_SERVER = textwrap.dedent('''
    import json, os, sys
    def send(obj):
        sys.stdout.write(json.dumps(obj) + "\\n")
        sys.stdout.flush()
    for line in sys.stdin:
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {"tools": {}}}})
        elif method == "tools/list":
            tools = [{"name": n, "inputSchema": {"type": "object"}} for n in ("who", "hang")]
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}})
        elif method == "tools/call" and msg["params"]["name"] == "who":
            send({"jsonrpc": "2.0", "id": mid,
                  "result": {"content": [{"type": "text", "text": str(os.getpid())}]}})
''')


@pytest.fixture
def stuck_mgr(tmp_path, monkeypatch):
    """A real stdio server that answers "who" and never answers "hang"."""
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    script = tmp_path / "stuck_server.py"
    script.write_text(_STUCK_SERVER, encoding="utf-8")
    original = StdioMcpClient.call_tool
    monkeypatch.setattr(
        StdioMcpClient, "call_tool",
        lambda self, name, arguments, timeout=120.0: original(self, name, arguments, timeout=0.5),
    )
    m = McpManager(config_path=str(tmp_path / "mcp.json"))
    m.save_server("stuck", {"command": sys.executable, "args": [str(script)]})
    m.start_server("stuck")
    yield m
    m.stop_server("stuck")


def _stuck_pid(m):
    return int(m.call("stuck.who", {})["content"][0]["text"])


def test_two_timeouts_in_a_row_restart_the_server(stuck_mgr):
    mgr = stuck_mgr
    first = _stuck_pid(mgr)
    old_client = mgr._clients["stuck"]
    with pytest.raises(McpTimeoutError) as one:
        mgr.call("stuck.hang", {})
    assert "was stopped" not in str(one.value)
    assert _stuck_pid(mgr) == first  # an answer in between resets the count
    with pytest.raises(McpTimeoutError):
        mgr.call("stuck.hang", {})
    with pytest.raises(McpTimeoutError) as two:
        mgr.call("stuck.hang", {})
    assert "was stopped. The next call starts it again." in str(two.value)
    second = _stuck_pid(mgr)
    assert second != first
    assert not old_client.alive


def _rate_limited():
    exc = McpRemoteError("MCP server 'srv' HTTP 429 (server asked to wait 30 s)")
    exc.transient = True
    return exc


def test_a_rate_limited_tools_call_counts_toward_the_breaker(setup):
    # A 429 answer is not a working server (idea from OpenClaw, MIT).
    mgr, client, clock = setup
    for _ in range(3):
        client.results.append(_rate_limited())
        with pytest.raises(McpRemoteError, match="429"):
            mgr.call("srv.t", {})
    with pytest.raises(McpError, match="failed 3 times in a row"):
        mgr.call("srv.t", {})
    assert client.calls == 3


def test_a_remote_tool_error_still_clears_the_breaker(setup):
    mgr, client, clock = setup
    _fail(mgr, client, 2)
    client.results.append(McpRemoteError("bad arguments", code=-32602))
    with pytest.raises(McpRemoteError):
        mgr.call("srv.t", {})
    assert "srv" not in mgr._breakers
