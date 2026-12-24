"""Stop closes the connection to the provider, so the reply does not run on."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from harness import send_loop_phases as phases
from pmharness.drivers import http_pool
from pmharness.drivers.abort import (
    RequestAbort, RequestAborted, abort_request, attach, request_scope,
)
from pmharness.drivers.anthropic import AnthropicDriver
from pmharness.drivers.openai_compat import OpenAICompatDriver

# A guard for a hang, not a limit that a good run comes near.
_HANG = 30.0


class _Endless(BaseHTTPRequestHandler):
    """A reply that goes on until the client closes the connection."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        self.rfile.read(int(self.headers["Content-Length"]))
        srv.requests += 1
        if srv.silent:
            srv.started.set()
            srv.release.wait(_HANG)
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        anthropic = self.path.endswith("/messages")
        try:
            while not srv.release.is_set():
                event = (
                    {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "text_delta", "text": "word %d " % srv.sent}}
                    if anthropic else
                    {"choices": [{"index": 0, "delta": {"content": "word %d " % srv.sent}}]}
                )
                data = b"data: " + json.dumps(event).encode() + b"\n\n"
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.flush()
                srv.sent += 1
                srv.started.set()
                if srv.pauses:
                    srv.release.wait(_HANG)
                time.sleep(0.01)
        except OSError:
            srv.closed.set()


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("STOP_TEST_KEY", "k")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Endless)
    srv.daemon_threads = True
    srv.requests = srv.sent = 0
    srv.silent = srv.pauses = False
    srv.started, srv.closed, srv.release = (threading.Event() for _ in range(3))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    http_pool.reset()
    yield srv
    srv.release.set()
    srv.shutdown()
    srv.server_close()
    http_pool.reset()


def _drivers(srv):
    base = "http://127.0.0.1:%d/v1" % srv.server_address[1]
    return {
        "openai": lambda: OpenAICompatDriver("t", "m", base, "STOP_TEST_KEY"),
        "anthropic": lambda: AnthropicDriver(
            "t", "m", base_url=base, api_key_env="STOP_TEST_KEY"),
    }


def _run(driver, scope, deltas):
    out = queue.Queue()

    def work():
        with request_scope(scope):
            out.put(driver.chat_stream(
                [{"role": "user", "content": "hi"}], on_delta=lambda d: deltas.append(str(d)),
            ))

    threading.Thread(target=work, daemon=True).start()
    return out


@pytest.mark.parametrize("kind", ["openai", "anthropic"])
def test_stop_closes_a_running_stream(server, kind):
    scope, deltas = RequestAbort(), []
    out = _run(_drivers(server)[kind](), scope, deltas)
    assert server.started.wait(_HANG)
    while not deltas:
        time.sleep(0.005)
    scope.abort()
    resp = out.get(timeout=_HANG)
    assert server.closed.wait(_HANG), "the provider can still write"
    assert server.requests == 1, "Stop started a second request"
    assert resp.error or (resp.meta or {}).get("stream_terminal") != "stop"


def test_stop_ends_the_wait_for_the_first_byte(server):
    server.silent = True
    scope = RequestAbort()
    out = _run(_drivers(server)["openai"](), scope, [])
    assert server.started.wait(_HANG)
    scope.abort()
    assert out.get(timeout=_HANG / 2).error
    assert server.requests == 1


def test_stop_ends_the_wait_in_a_pause_of_the_stream(server):
    server.pauses = True
    scope, deltas = RequestAbort(), []
    out = _run(_drivers(server)["openai"](), scope, deltas)
    end = time.monotonic() + _HANG
    while not deltas and time.monotonic() < end:
        time.sleep(0.005)
    assert deltas
    scope.abort()
    resp = out.get(timeout=_HANG / 2)
    assert resp.error or (resp.meta or {}).get("stream_terminal") != "stop"
    assert server.requests == 1


def test_no_request_goes_out_after_stop(server):
    scope = RequestAbort()
    scope.abort()
    assert _run(_drivers(server)["openai"](), scope, []).get(timeout=_HANG).error
    assert server.requests == 0


def test_a_finished_response_leaves_the_scope(server):
    """Stop must not shut a connection that the pool gave to another request."""
    scope = RequestAbort()
    with request_scope(scope):
        detach = attach(lambda: pytest.fail("closed after detach"))
        detach()
    scope.abort()
    with pytest.raises(RequestAborted):
        scope.attach(lambda: None)


def test_the_stop_flag_is_read_when_the_request_starts():
    cancel = threading.Event()
    cancel.set()
    with phases.stoppable_request(SimpleNamespace(_cancel=cancel)) as abort:
        assert abort.aborted


def test_cancel_of_the_session_aborts_its_request():
    from harness.conversation import ConversationalSession

    session = SimpleNamespace(_cancel=threading.Event(), _stop_scopes={RequestAbort(), RequestAbort()})
    try:
        ConversationalSession.cancel(session)
    except AttributeError:
        pass  # the rest of cancel() needs a real session
    assert all(scope.aborted for scope in session._stop_scopes)


def test_a_looped_reply_closes_its_request():
    closed = threading.Event()
    with request_scope(RequestAbort()):
        attach(closed.set)
        abort_request()
    assert closed.is_set()


def test_stop_ends_a_claude_process(monkeypatch):
    from pmharness.drivers.claude_cli import ClaudeCliDriver

    driver = ClaudeCliDriver(name="t", model="m")
    monkeypatch.setattr(
        driver, "_build_cmd",
        lambda **kw: [sys.executable, "-c", "import time; time.sleep(%d)" % (_HANG * 2)],
    )
    scope, out = RequestAbort(), queue.Queue()
    started = threading.Event()
    real = subprocess.Popen

    def popen(*args, **kwargs):
        proc = real(*args, **kwargs)
        started.set()
        return proc

    monkeypatch.setattr(subprocess, "Popen", popen)

    def work():
        with request_scope(scope):
            out.put(driver.complete("hi"))

    threading.Thread(target=work, daemon=True).start()
    assert started.wait(_HANG)
    scope.abort()
    assert out.get(timeout=_HANG).error


def test_a_stop_during_a_proxied_open_closes_the_response(monkeypatch):
    scope = RequestAbort()

    class Response:
        closed = False

        def close(self):
            self.closed = True

    response = Response()

    class Opener:
        def open(self, req, timeout=None):
            scope.abort()
            return response

    monkeypatch.setattr(http_pool, "_redirect_safe_opener", Opener())
    with request_scope(scope), pytest.raises(RequestAborted):
        http_pool._open_via_urllib(urllib.request.Request("http://proxied.invalid/"), 1.0)
    assert response.closed
