"""Many clients at one time."""
from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler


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


def test_the_start_does_not_wait_for_a_name_lookup(monkeypatch):
    lookups = []
    monkeypatch.setattr("socket.getfqdn", lambda name="": lookups.append(name) or name)
    server = BoundedServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    server.server_close()
    assert server.server_port and lookups == []
