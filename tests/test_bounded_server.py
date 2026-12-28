"""Many clients at one time."""
from __future__ import annotations

import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from harness.bounded_server import BoundedServer


def test_clients_that_come_at_one_time_all_get_an_answer():
    """The accept loop starts late here, so each connection must wait in the queue."""
    seen = threading.Semaphore(0)
    go = threading.Event()

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.release()
            go.wait(20)  # As an open event stream: all of them are open together.
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_a):
            pass

    server = BoundedServer(("127.0.0.1", 0), Slow)
    clients = []
    loop = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        for _ in range(100):
            clients.append(socket.create_connection(server.server_address, timeout=20))
            clients[-1].sendall(b"GET / HTTP/1.0\r\n\r\n")
        loop.start()
        assert all(seen.acquire(timeout=20) for _ in clients)
        go.set()
        for client in clients:
            answer = b""
            while part := client.recv(4096):
                answer += part
            assert answer.endswith(b"ok")
    finally:
        go.set()
        for client in clients:
            client.close()
        if loop.is_alive():
            server.shutdown()
        server.server_close()


def test_a_thread_that_cannot_start_gives_its_place_back(monkeypatch):
    server = BoundedServer(("127.0.0.1", 0), BaseHTTPRequestHandler, 1)
    try:
        def refuse(_thread):
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(threading.Thread, "start", refuse)
        for _ in range(2):  # With the place lost, the second one waits forever.
            assert server._places._value == 1
            with pytest.raises(RuntimeError):
                server.process_request(None, None)
    finally:
        server.server_close()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such limit")
def test_a_low_limit_of_open_files_goes_up_and_a_high_one_stays():
    code = (
        "import resource as r, sys\n"
        "from harness.bounded_server import raise_open_file_limit\n"
        "r.setrlimit(r.RLIMIT_NOFILE, (int(sys.argv[1]), r.getrlimit(r.RLIMIT_NOFILE)[1]))\n"
        "raise_open_file_limit(); print(r.getrlimit(r.RLIMIT_NOFILE)[0])"
    )
    for start, end in ((256, 1024), (2048, 2048)):
        done = subprocess.run([sys.executable, "-c", code, str(start)], capture_output=True, text=True, timeout=60)
        assert done.stdout.strip() == str(end), done.stderr
