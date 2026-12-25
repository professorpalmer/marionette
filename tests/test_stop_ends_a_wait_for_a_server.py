"""Stop ends the wait of a tool for a server that says nothing."""

from __future__ import annotations

import base64
import json
import socket
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest

from harness import send_loop_phases as phases
from harness import web_tools
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.mcp_client import McpError, StdioMcpClient
from harness.mcp_http_client import HttpMcpClient
from harness.mcp_manager import BREAKER_THRESHOLD, McpManager
from harness.session_runners import SessionRunnerRegistry
from harness.vision import VisionResult
from harness.wiki import WikiClient
from pmharness.drivers import http_pool, stoppable_net
from pmharness.drivers.abort import RequestAbort, RequestAborted, request_scope
from pmharness.drivers.base import DriverResponse

# Each wait below has this limit of its own. A Stop must be much faster.
_LIMIT = 30.0
_FAST = 5.0


class _Silent:
    """A server that takes a connection, reads, and says nothing."""

    def __init__(self):
        self.seen = threading.Event()
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/x"
        self.taken = []
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            while True:
                conn, _ = self.socket.accept()
                self.taken.append(conn)
                if conn.recv(65536):
                    self.seen.set()
        except OSError:
            pass

    def close(self):
        self.socket.close()
        for conn in self.taken:
            conn.close()


@pytest.fixture
def silent(monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    server = _Silent()
    yield server
    server.close()


def _session():
    return SimpleNamespace(_cancel=threading.Event())


def _stop(session):
    session._cancel.set()
    for scope in list(session._stop_scopes):
        scope.abort()


def _seconds_to_stop(work, ready):
    """Run *work* in a stoppable scope, stop it, and give (seconds, result)."""
    session, out = _session(), []

    def run():
        try:
            with phases.stoppable_request(session):
                out.append(work())
        except Exception as exc:
            out.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready(), "the request did not start"
    start = time.monotonic()
    _stop(session)
    thread.join(_LIMIT)
    assert not thread.is_alive()
    return time.monotonic() - start, out[0]


def _open_web(url):
    return web_tools._safe_urlopen(urllib.request.Request(url), _LIMIT, pinned_ip="127.0.0.1")


def _open_web_unpinned(url):
    return web_tools._safe_urlopen(urllib.request.Request(url), _LIMIT)


def _open_provider(url):
    return http_pool.urlopen(urllib.request.Request(url, data=b"{}"), _LIMIT)


def _open_provider_by_urllib(url):
    return http_pool._open_via_urllib(urllib.request.Request(url, data=b"{}"), _LIMIT)


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("work", [_open_web, _open_web_unpinned, _open_provider, _open_provider_by_urllib])
def test_stop_ends_the_wait_for_a_reply_and_for_tls(silent, work, scheme):
    url = silent.url.replace("http", scheme, 1)
    seconds, result = _seconds_to_stop(lambda: work(url), lambda: silent.seen.wait(_LIMIT))
    assert seconds < _FAST
    assert isinstance(result, RequestAborted), repr(result)


def test_stop_ends_a_connection_that_nobody_takes(monkeypatch):
    """The wait for TCP. A selector with no event stands in for a host that drops the packets."""
    waits = threading.Event()

    class Never:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def register(self, *args):
            pass

        def select(self, timeout):
            waits.set()
            time.sleep(timeout)
            return []

    monkeypatch.setattr(stoppable_net.selectors, "DefaultSelector", Never)
    monkeypatch.setattr(stoppable_net, "_CONNECTING", stoppable_net._CONNECTING | {0})
    server = socket.create_server(("127.0.0.1", 0))
    try:
        seconds, result = _seconds_to_stop(
            lambda: stoppable_net.open_connection(server.getsockname(), _LIMIT), lambda: waits.wait(_LIMIT))
    finally:
        server.close()
    assert seconds < _FAST
    assert isinstance(result, RequestAborted)


def test_a_connection_in_a_scope_keeps_its_errors_and_its_limit(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with request_scope(RequestAbort()), stoppable_net.open_connection(("127.0.0.1", port), 7) as sock:
            assert sock.gettimeout() == 7
    if sys.platform != "win32":  # Windows tries a refused port again for seconds.
        with request_scope(RequestAbort()), pytest.raises(ConnectionRefusedError):
            stoppable_net.open_connection(("127.0.0.1", port), 7)
    with request_scope(RequestAbort()), pytest.raises(OSError, match="empty list"):
        monkeypatch.setattr(stoppable_net.socket, "getaddrinfo", lambda *args: [])
        stoppable_net.open_connection(("nobody.invalid", 1), 1)


def test_a_pooled_connection_is_not_ended_by_the_stop_of_an_older_turn():
    """The pool gives the connection of one turn to the next one."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    connections = []

    class Reply(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            connections.append(self.client_address)
            super().setup()

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Reply)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    http_pool.reset()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        old = RequestAbort()
        with request_scope(old), http_pool.urlopen(urllib.request.Request(url), 10) as resp:
            assert resp.read() == b"ok"
        with http_pool.urlopen(urllib.request.Request(url), 10) as resp:
            old.abort()
            assert resp.read() == b"ok"
        # Not http_pool.stats(): a leftover thread of another test can use the pool too.
        assert len(connections) == 1
    finally:
        http_pool.reset()
        server.shutdown()
        server.server_close()


def test_stop_ends_a_question_to_the_wiki(silent):
    wiki = WikiClient(silent.url, token="t", timeout=_LIMIT)
    seconds, _ = _seconds_to_stop(lambda: wiki.query("what"), lambda: silent.seen.wait(_LIMIT))
    assert seconds < _FAST


def test_stop_ends_a_call_over_http_and_the_server_stays_connected(silent):
    client = HttpMcpClient("s", silent.url)
    client._initialized = True
    seconds, result = _seconds_to_stop(
        lambda: client.call_tool("t", {}, timeout=_LIMIT), lambda: silent.seen.wait(_LIMIT))
    assert seconds < _FAST
    assert isinstance(result, McpError) and "stopped by the user" in str(result)
    assert client.alive


def test_stop_ends_a_call_to_a_program_and_tells_it(monkeypatch):
    client = StdioMcpClient("s", "unused")
    sent = []
    monkeypatch.setattr(client, "_send", sent.append)
    seconds, result = _seconds_to_stop(
        lambda: client.call_tool("t", {}, timeout=_LIMIT),
        lambda: _until(lambda: client._pending))
    assert seconds < _FAST
    assert isinstance(result, McpError) and "stopped by the user" in str(result)
    assert [row["method"] for row in sent] == ["tools/call", "notifications/cancelled"]
    assert not client._pending


def test_a_call_after_a_stop_does_not_wait(monkeypatch):
    client = StdioMcpClient("s", "unused")
    monkeypatch.setattr(client, "_send", lambda payload: None)
    scope = RequestAbort()
    scope.abort()
    with request_scope(scope), pytest.raises(McpError, match="stopped by the user"):
        client.call_tool("t", {}, timeout=_LIMIT)


def test_a_stop_is_no_fault_of_the_mcp_server(tmp_path):
    manager = McpManager(config_path=str(tmp_path / "mcp.json"))
    scope = RequestAbort()
    scope.abort()
    with request_scope(scope):
        for _ in range(BREAKER_THRESHOLD):
            manager._breaker_failure("s")
    manager._breaker_check("s")
    for _ in range(BREAKER_THRESHOLD):
        manager._breaker_failure("s")
    with pytest.raises(McpError):
        manager._breaker_check("s")


def test_the_scope_is_open_only_while_the_tool_works():
    from pmharness.drivers.abort import scope_open

    session, seen, closed = _session(), [], []

    def steps():
        try:
            seen.append(scope_open())
            yield "a"
            seen.append(scope_open())
            yield "b"
            return "end"
        finally:
            closed.append(True)

    def outer():
        return (yield from phases.stoppable_steps(session, steps()))

    run = outer()
    assert next(run) == "a" and not scope_open() and not session._stop_scopes
    assert next(run) == "b"
    with pytest.raises(StopIteration) as end:
        next(run)
    assert end.value.value == "end"
    assert seen == [True, True] and closed == [True]

    run = outer()
    next(run)
    run.close()
    assert closed == [True, True]


def test_a_stopped_turn_that_still_runs_keeps_its_runner():
    lock = threading.Lock()
    lock.acquire()
    runner = SimpleNamespace(_busy=lock, is_turn_busy=lambda: False, _state="idle")
    registry = SessionRunnerRegistry.__new__(SessionRunnerRegistry)
    registry._runners, registry._order, registry._max = {"a": runner}, ["a"], 1
    dropped = []
    registry.drop = dropped.append
    registry._evict_idle_oldest_first()
    assert dropped == []
    lock.release()
    registry._evict_idle_oldest_first()
    assert dropped == ["a"]


def _until(check):
    end = time.monotonic() + _LIMIT  # Only a guard: a busy machine starts late.
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class _ToolPilot:
    """Asks for one page of the silent server, and must not get a second turn."""

    supports_streaming = True
    name = "tool-pilot"

    def __init__(self, calls):
        self.calls = calls
        self.steps = 0

    def chat(self, messages, **_k):
        raise AssertionError("chat() must not run when streaming is available")

    def chat_stream(self, messages, *, on_delta, on_reasoning_delta=None, **_k):
        self.steps += 1
        return DriverResponse(text="", tokens_out=2, meta={
            "tool_calls": self.calls, "finish_reason": "tool_calls",
            "stream_terminal": "tool_calls", "stream_started": True,
        })


def _real_session(tmp_path, pilot):
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", repo=str(tmp_path), state_dir=str(tmp_path / "state")))
    session.pilot = pilot
    return session


@pytest.mark.parametrize("count", [1, 2])
def test_stop_ends_a_turn_that_waits_for_a_page(silent, tmp_path, count):
    """Two pages at the same time are read by a pool of threads."""
    calls = [{"id": f"c{n}", "type": "function", "function": {
        "name": "web_fetch", "arguments": json.dumps({"url": f"{silent.url}{n}"})}} for n in range(count)]
    session = _real_session(tmp_path, _ToolPilot(calls))
    events = []
    thread = threading.Thread(target=lambda: events.extend(session.send("Read the page.")), daemon=True)
    thread.start()
    assert silent.seen.wait(_LIMIT)
    assert _until(lambda: len(silent.taken) >= count)
    start = time.monotonic()
    session.interrupt()
    thread.join(_LIMIT)
    assert not thread.is_alive()
    assert time.monotonic() - start < _FAST
    assert session.pilot.steps == 1
    assert [event.kind for event in events][-1] == "assistant_done"
    assert events[-1].data["stop_cause"] == "cancelled"
    assert not session._stop_scopes


@pytest.mark.parametrize("moment", ["lookup", "judgment", "picture"])
def test_a_stop_before_the_model_ends_the_turn_with_no_error(tmp_path, monkeypatch, moment):
    session = _real_session(tmp_path, _ToolPilot([]))
    images = None
    if moment == "lookup":
        real = session._append_turn_context_trailer
        monkeypatch.setattr(session, "_append_turn_context_trailer",
                            lambda *args: (session.interrupt(), real(*args))[1])
        monkeypatch.setattr(session, "_resolve_append_only", lambda: True)
    elif moment == "judgment":
        monkeypatch.setattr("harness.jev.judge.prefetch_turn_judgment", lambda *args: session.interrupt())
    else:
        picture = tmp_path / "a.png"
        picture.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="))
        images = [str(picture)]
        session._input_upload_root = str(tmp_path)
        monkeypatch.setattr("harness.vision.pilot_supports_native_images", lambda *a, **k: False)
        monkeypatch.setattr("harness.vision.transcribe_images", lambda paths: (
            session.interrupt(), [VisionResult("", error="stopped", model="m") for _ in paths])[1])
    events = list(session.send("What is in the notes about the port?", images=images))
    kinds = [event.kind for event in events]
    assert "error" not in kinds, [event.data for event in events if event.kind == "error"]
    assert events[-1].kind == "assistant_done" and events[-1].data["stop_cause"] == "cancelled"
    assert session.pilot.steps == 0
    said = [row for row in session._display_transcript if row.get("role") == "user"]
    assert len(said) == 1 and "port" in said[0]["text"]


def test_a_stop_during_the_send_names_the_stop():
    """The Stop can come between the header and the body of a request."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        scope = RequestAbort()
        with request_scope(scope):
            conn = stoppable_net.StoppableHTTPConnection("127.0.0.1", server.getsockname()[1], timeout=5)
            conn.connect()
            scope.abort()
            with pytest.raises(RequestAborted):
                conn.request("POST", "/", body=b"{}")
            conn.close()


def test_a_stop_between_the_connection_and_its_registration_closes_the_socket(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as server:
        scope, made = RequestAbort(), []
        real = stoppable_net.open_connection
        monkeypatch.setattr(stoppable_net, "open_connection",
                            lambda *args: (made.append(real(*args)), scope.abort())[0] or made[0])
        with request_scope(scope), pytest.raises(RequestAborted):
            stoppable_net.StoppableHTTPConnection("127.0.0.1", server.getsockname()[1], timeout=5).connect()
        assert made[0].fileno() == -1


def test_a_header_that_the_stop_cut_is_no_reply():
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"http://127.0.0.1:{server.getsockname()[1]}/"
        sent = threading.Event()

        def half_a_header():
            conn, _ = server.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n")
            sent.set()
            time.sleep(_FAST)
            conn.close()

        threading.Thread(target=half_a_header, daemon=True).start()

        def ready():
            sent.wait(_FAST)
            time.sleep(0.2)  # The reader has the first lines, and waits for the next one.
            return True

        seconds, result = _seconds_to_stop(lambda: _open_web(url), ready)
    assert seconds < _FAST - 1
    assert isinstance(result, RequestAborted), repr(result)


def test_on_windows_the_stop_closes_the_handle_of_an_open_reply(monkeypatch):
    """A reply holds a file on the socket, and ``socket.close`` waits for it."""
    monkeypatch.setattr(stoppable_net.sys, "platform", "win32")
    left, right = socket.socketpair()
    with right, left.makefile("rb"):
        stoppable_net.shut(left)
        assert left.fileno() == -1
