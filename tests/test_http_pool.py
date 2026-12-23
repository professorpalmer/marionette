"""Provider keep-alive pool: reuse only provably healthy, fully read connections."""
import http.client
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from pmharness.drivers import http_pool


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections = set()

    def log_message(self, *a):
        pass

    def _remember(self):
        _Handler.connections.add(self.client_address)

    def do_POST(self):
        self._remember()
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        if self.path == "/error":
            out = b'{"error": "nope"}'
            self.send_response(429)
        elif self.path == "/close":
            out = b"bye"
            self.send_response(200)
            self.send_header("Connection", "close")
        else:
            out = json.dumps({"echo": body.decode(), "ua": self.headers.get("User-Agent")}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self._remember()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        lines = 40 if self.path == "/long" else 3
        for i in range(lines):
            line = f"data: {i}\n\n".encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.flush()
        if self.path == "/stall":
            time.sleep(1.0)
        self.wfile.write(b"0\r\n\r\n")


@pytest.fixture
def server():
    http_pool.reset()
    _Handler.connections = set()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()
    http_pool.reset()


def _post(url, data=b"{}"):
    return urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")


def test_sequential_requests_reuse_one_connection(server):
    before = http_pool.stats()["reused"]
    for i in range(5):
        with http_pool.urlopen(_post(server + "/x", json.dumps({"i": i}).encode()), timeout=5) as resp:
            assert json.loads(resp.read())["echo"] == json.dumps({"i": i})
            assert resp.status == 200
    assert len(_Handler.connections) == 1
    assert http_pool.stats()["reused"] - before == 4


def test_streamed_chunked_body_read_to_the_end_is_reused(server):
    for _ in range(2):
        with http_pool.urlopen(urllib.request.Request(server + "/stream"), timeout=5) as resp:
            lines = [line for line in resp if line.strip()]
        assert lines == [b"data: 0\n", b"data: 1\n", b"data: 2\n"]
    assert len(_Handler.connections) == 1


def test_abandoned_long_stream_is_never_reused(server):
    with http_pool.urlopen(urllib.request.Request(server + "/long"), timeout=5) as resp:
        resp.readline()
    with http_pool.urlopen(urllib.request.Request(server + "/stream"), timeout=5) as resp:
        resp.read()
    assert len(_Handler.connections) == 2


def test_stream_left_before_its_short_tail_is_reused(server):
    # A driver stops at [DONE]; the blank line and terminal chunk remain.
    before = http_pool.stats()["reused"]
    for _ in range(3):
        with http_pool.urlopen(urllib.request.Request(server + "/stream"), timeout=5) as resp:
            for line in resp:
                if line == b"data: 2\n":
                    break
    assert len(_Handler.connections) == 1
    assert http_pool.stats()["reused"] - before == 2


def test_stalled_tail_is_discarded_without_a_long_wait(server):
    with http_pool.urlopen(urllib.request.Request(server + "/stall"), timeout=5) as resp:
        for line in resp:
            if line == b"data: 2\n":
                break
        started = time.monotonic()
    assert time.monotonic() - started < 0.5
    assert http_pool.stats()["idle"] == 0


def test_server_close_and_shut_down_sockets_are_discarded(server):
    with http_pool.urlopen(_post(server + "/close"), timeout=5) as resp:
        assert resp.read() == b"bye"
    assert http_pool.stats()["idle"] == 0
    with http_pool.urlopen(_post(server + "/x"), timeout=5) as resp:
        sock = resp.fp.raw._sock
        resp.read()
    sock.shutdown(socket.SHUT_RD)  # what the drivers' cancel helpers do, late
    with http_pool.urlopen(_post(server + "/x"), timeout=5) as resp:
        resp.read()
    assert len(_Handler.connections) == 3


def test_http_errors_match_urllib_and_keep_the_connection(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        http_pool.urlopen(_post(server + "/error"), timeout=5)
    assert exc.value.code == 429
    assert json.loads(exc.value.read()) == {"error": "nope"}
    with http_pool.urlopen(_post(server + "/x"), timeout=5) as resp:
        assert json.loads(resp.read())["ua"].startswith("Python-urllib/")
    assert len(_Handler.connections) == 1


def test_a_replaced_urlopen_still_intercepts(server):
    with patch("urllib.request.urlopen", side_effect=RuntimeError("patched")):
        with pytest.raises(RuntimeError, match="patched"):
            http_pool.urlopen(_post(server + "/x"), timeout=5)


@pytest.fixture
def cut_server():
    """Raw server: headers promise more body than it sends, then it closes."""
    http_pool.reset()
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(4)
    mode = {"value": "chunked"}

    def serve():
        while True:
            try:
                conn, _ = lsock.accept()
            except OSError:
                return
            conn.recv(65536)
            if mode["value"].startswith("malformed"):
                first = b"" if mode["value"] == "malformed first" else b"9\r\ndata: 0\n\n\r\n"
                conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + first + b"ZZ\r\n")
                time.sleep(0.5)
            elif mode["value"] == "chunked":
                conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                             b"9\r\ndata: 0\n\n\r\n4\r\nda")
            else:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\ndata: 0\n\nda")
            time.sleep(0.02)
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{lsock.getsockname()[1]}", mode
    lsock.close()
    http_pool.reset()


@pytest.mark.parametrize("framing", ["chunked", "length"])
def test_a_body_cut_during_the_tail_read_is_not_pooled(cut_server, framing):
    url, mode = cut_server
    mode["value"] = framing
    with http_pool.urlopen(urllib.request.Request(url + "/s"), timeout=5) as resp:
        assert resp.readline() == b"data: 0\n"
    assert http_pool.stats()["idle"] == 0


@pytest.mark.parametrize("framing", ["malformed", "malformed first"])
@pytest.mark.parametrize("read", ["read", "readline"])
def test_a_connection_with_a_malformed_chunk_is_not_pooled(cut_server, framing, read):
    url, mode = cut_server
    mode["value"] = framing
    with http_pool.urlopen(urllib.request.Request(url + "/s"), timeout=5) as resp:
        try:
            while getattr(resp, read)():
                pass
        except http.client.IncompleteRead:
            pass
    assert http_pool.stats()["idle"] == 0


def test_a_body_cut_during_the_callers_own_read_is_not_pooled(cut_server):
    url, mode = cut_server
    mode["value"] = "length"
    with http_pool.urlopen(urllib.request.Request(url + "/s"), timeout=5) as resp:
        try:
            resp.read()
        except http.client.IncompleteRead:
            pass
    assert http_pool.stats()["idle"] == 0
