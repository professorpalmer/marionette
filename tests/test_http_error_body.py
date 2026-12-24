"""A cut or stalled error body keeps the status and the response headers."""
from __future__ import annotations

import socket
import threading
import urllib.error
import urllib.request

import pytest

from pmharness.drivers import http_pool
from pmharness.drivers.base import http_error_excerpt

HEAD = b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 7\r\n"


@pytest.fixture
def serve():
    listener = socket.create_server(("127.0.0.1", 0))
    release = threading.Event()
    threads = []

    def start(reply, *, stall):
        def run():
            conn, _ = listener.accept()
            with conn:
                # Headers and body can come in two parts. On Windows a close with
                # unread bytes resets the connection and the reply is lost.
                got = b""
                while not got.endswith(b"\r\n\r\n{}"):
                    got += conn.recv(65536) or b"\r\n\r\n{}"
                conn.sendall(reply)
                if stall:
                    release.wait(30)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        threads.append(thread)
        return "http://127.0.0.1:%d/v1" % listener.getsockname()[1]

    http_pool.reset()
    yield start
    release.set()
    for thread in threads:
        thread.join(10)
    listener.close()
    http_pool.reset()


@pytest.mark.parametrize("proxied", [False, True])
@pytest.mark.parametrize("stall", [False, True])
@pytest.mark.parametrize("framing", [
    b"Content-Length: 400\r\n\r\nslow down",
    b"Transfer-Encoding: chunked\r\n\r\n40\r\nslow down",
    b"Connection: close\r\nContent-Length: 400\r\n\r\nslow down",
])
def test_error_body_that_does_not_end(serve, monkeypatch, framing, stall, proxied):
    monkeypatch.setattr(http_pool, "_ERROR_BODY_SECONDS", 0.3, raising=False)
    # The proxy path opens through urllib. The server is the direct target here.
    monkeypatch.setattr(http_pool, "_proxied", lambda *_: proxied)
    monkeypatch.setenv("NO_PROXY", "*")
    req = urllib.request.Request(serve(HEAD + framing, stall=stall), data=b"{}")
    with pytest.raises(urllib.error.HTTPError) as caught:
        http_pool.urlopen(req, timeout=3)
    assert caught.value.code == 429
    text = http_error_excerpt(caught.value)
    assert "retry-after header: 7.000 s" in text
    if not (stall and b"chunked" in framing):
        assert text.startswith("slow down")
    assert http_pool.stats()["idle"] == 0
