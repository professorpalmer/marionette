"""HTTP connections that Stop can end in each phase.

A connection that opens inside a ``request_scope`` (:mod:`.abort`) registers a
close function before the TCP connection exists. So Stop ends the wait for the
connection, for TLS, for a proxy, and for the reply. With no open scope these
classes do what ``http.client`` does.

The lookup of a host name is a call of the system, and nothing can cut it.
"""

from __future__ import annotations

import _socket
import errno
import http.client
import os
import selectors
import socket
import sys
import time
import urllib.request
from typing import Any, Optional

from .abort import RequestAborted, attach, check_aborted, scope_open

# How long a wait for a TCP connection goes on after a Stop.
_LOOK = 0.05
_CONNECTING = {
    getattr(errno, name) for name in ("EINPROGRESS", "EWOULDBLOCK", "EAGAIN", "EALREADY", "WSAEWOULDBLOCK")
    if hasattr(errno, name)
}


def shut(sock: Any) -> None:
    """End a blocked read of another thread. ``close`` alone does not wake it.

    ``SSLSocket.shutdown`` also drops the TLS object that the reader uses, so
    the plain socket call is the one to make.
    """
    if sock is None:
        return
    # On Windows, select() does not report a shut-down socket, so a read that
    # waits with a timeout goes on. The close of the raw handle ends it. The
    # socket object then has no handle, so the reader cannot use a new one.
    # The normal close would wait for the open reply, so call the one below it.
    for end in (
        lambda: socket.socket.shutdown(sock, socket.SHUT_RDWR),
        lambda: _socket.socket.close(sock) if sys.platform == "win32" else None,
    ):
        try:
            end()
        except OSError:
            pass


def _connect(sock: socket.socket, target: Any, timeout: Optional[float]) -> None:
    sock.setblocking(False)
    code = sock.connect_ex(target)
    if code in _CONNECTING:
        deadline = None if timeout is None else time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(sock, selectors.EVENT_WRITE)
            while not selector.select(_LOOK):
                check_aborted()
                if deadline is not None and time.monotonic() >= deadline:
                    raise socket.timeout("timed out")
        code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if code:
        raise OSError(code, os.strerror(code))
    sock.settimeout(timeout)


def open_connection(address: Any, timeout: Any = None, source_address: Any = None) -> socket.socket:
    """``socket.create_connection`` that a Stop ends."""
    if not scope_open():
        return socket.create_connection(address, timeout, source_address)
    check_aborted()
    if not isinstance(timeout, (int, float, type(None))):  # http.client's "no value" object
        timeout = socket.getdefaulttimeout()
    error: Optional[OSError] = None
    for family, kind, proto, _name, target in socket.getaddrinfo(address[0], address[1], 0, socket.SOCK_STREAM):
        sock = None
        try:
            sock = socket.socket(family, kind, proto)
            if source_address:
                sock.bind(source_address)
            _connect(sock, target, timeout)
            return sock
        except BaseException as exc:
            if sock is not None:
                sock.close()
            if not isinstance(exc, OSError):
                raise
            error = exc
    raise error or OSError("getaddrinfo returns an empty list")


class _Stoppable:
    """Mixin for the two connection classes of ``http.client``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._detach: list = []
        self._create_connection = self._open_socket

    def dial(self, address: Any, timeout: Any, source_address: Any) -> socket.socket:
        return open_connection(address, timeout, source_address)

    def connect(self) -> None:
        try:
            self._connect_now()
        except RequestAborted as exc:
            exc.before_send = True
            raise

    def _connect_now(self) -> None:
        super().connect()

    def _open_socket(self, address: Any, timeout: Any, source_address: Any) -> socket.socket:
        sock = self.dial(address, timeout, source_address)
        self._watch(sock)
        return sock

    def _watch(self, sock: Any) -> None:
        try:
            self._detach.append(attach(lambda: shut(sock)))
        except RequestAborted:
            sock.close()
            raise

    def release_stop(self) -> None:
        """This connection goes to another owner: a Stop of this scope must not end it."""
        while self._detach:
            self._detach.pop()()

    # An error below names the Stop, not the closed connection.

    def send(self, data: Any) -> None:
        try:
            super().send(data)
        except (OSError, http.client.HTTPException):
            check_aborted()
            raise

    def getresponse(self) -> Any:
        try:
            response = super().getresponse()
        except (OSError, http.client.HTTPException):
            check_aborted()
            raise
        try:
            check_aborted()  # A header that the Stop cut reads as a complete one.
        except RequestAborted:
            response.close()
            raise
        return response


class StoppableHTTPConnection(_Stoppable, http.client.HTTPConnection):
    pass


class StoppableHTTPSConnection(_Stoppable, http.client.HTTPSConnection):
    def _connect_now(self) -> None:
        if not scope_open():
            super()._connect_now()
            return
        http.client.HTTPConnection.connect(self)
        # The TLS object takes the handle of the plain socket, so register it
        # before the handshake waits for the server.
        self.sock = self._context.wrap_socket(
            self.sock, server_hostname=self._tunnel_host or self.host, do_handshake_on_connect=False)
        self._watch(self.sock)
        try:
            self.sock.do_handshake()
        except OSError:
            check_aborted()
            raise


class StoppableHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: Any) -> Any:
        return self.do_open(StoppableHTTPConnection, req)


class StoppableHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: Any) -> Any:
        return self.do_open(StoppableHTTPSConnection, req, context=self._context)
