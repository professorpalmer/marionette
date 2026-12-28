"""The HTTP server of the backend: one thread for each request, with a ceiling."""
from __future__ import annotations

import os
import socketserver
import sys
import threading
import traceback
from http.server import ThreadingHTTPServer

# Each open event stream keeps its place, so many chats at one time need many.
MAX_REQUESTS = 512

OPEN_FILES = 1024  # select(), which reads the terminals, takes no file number above it.


def raise_open_file_limit() -> None:
    """An app that starts from the Finder can open 256 files, and each running
    chat needs some. A higher limit stays as it is."""
    try:
        import resource
    except ImportError:
        return  # Windows has no such limit.
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        want = OPEN_FILES if hard == resource.RLIM_INFINITY else min(OPEN_FILES, hard)
        if soft != resource.RLIM_INFINITY and soft < want:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
    except (OSError, ValueError):
        pass


class BoundedServer(ThreadingHTTPServer):
    """ThreadingHTTPServer has no ceiling, so a burst of slow requests could
    exhaust the process. Here a request over the ceiling waits for a place."""

    # A quick restart does not wait for old connections. Not on Windows: there it
    # means that two backends can bind one port, and no error says so.
    allow_reuse_address = os.name == "posix"
    daemon_threads = True  # Handler threads never block process shutdown.
    # Connections that can wait for the accept. With the default of 5, the
    # system refused about 20 of 100 chats that started in the same moment.
    request_queue_size = 256

    def __init__(self, address, handler, max_requests: int = MAX_REQUESTS):
        self._places = threading.BoundedSemaphore(max_requests)
        super().__init__(address, handler)

    def server_bind(self):
        # HTTPServer also looks up the name of the address, and nothing reads it.
        # On a computer with a bad name service, the start waited 35 seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        # In the accept loop: at the ceiling, new connections stay in the queue.
        self._places.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._places.release()  # No thread started, so none gives the place back.
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._places.release()

    def handle_error(self, request, client_address):
        # The app closes a socket in the middle of a request when it moves on or
        # stops a stream. That is no error, and its traceback hides real ones.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        traceback.print_exc()
