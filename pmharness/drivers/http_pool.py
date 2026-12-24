"""Keep-alive HTTP(S) connections for provider calls.

``urllib.request.urlopen`` opens a new TCP + TLS connection for every request
and sends ``Connection: close``. Every chat turn and every tool step inside a
turn paid DNS, TCP and a TLS handshake (about 55 ms per request against the
major providers on a good network, more elsewhere) before the prompt was sent.

``urlopen(req, timeout)`` here is a drop-in for the drivers' call sites: same
response object (``http.client.HTTPResponse``), same ``HTTPError`` on 4xx/5xx,
same socket layering for the drivers' timeout and cancel helpers. It reuses
an idle connection to the same origin when one is provably healthy.

Safety rules:
- A connection returns to the pool only after its response body was read to
  its framed end and the server did not ask to close it.
- A pooled connection is checked before reuse: any readable byte or EOF means
  the peer closed it or a driver shut it down, so it is discarded. There is no
  automatic resend of a request, so a POST can never be billed twice.
- Proxies and redirects go through urllib. A redirect to another origin
  carries no credential header. A replaced ``urllib.request.urlopen`` (test
  seam) is called unchanged.
"""

from __future__ import annotations

import _socket
import http.client
import io
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from .abort import attach, check_aborted

_ORIGINAL_URLOPEN = urllib.request.urlopen
_IDLE_MAX_S = 45.0
_IDLE_PER_ORIGIN = 4
# Body tail read at close: about the size of "data: [DONE]" plus framing.
_TAIL_BYTES = 64
_TAIL_SECONDS = 0.1
# An error body is a short message. The status and headers are known before it.
_ERROR_BODY_BYTES = 1024 * 1024
_ERROR_BODY_SECONDS = 5.0

_lock = threading.Lock()
_idle: dict[tuple[str, str, int], list[tuple[float, http.client.HTTPConnection]]] = {}
_ssl_context: Optional[ssl.SSLContext] = None
_stats = {"opened": 0, "reused": 0}


def stats() -> dict:
    with _lock:
        return dict(_stats, idle=sum(len(v) for v in _idle.values()))


def reset() -> None:
    """Close every idle connection (tests and process teardown)."""
    with _lock:
        pools = list(_idle.values())
        _idle.clear()
    for pool in pools:
        for _at, conn in pool:
            conn.close()


def _context() -> ssl.SSLContext:
    global _ssl_context
    if _ssl_context is None:
        # urllib builds (and loads the CA store into) a new context per call.
        _ssl_context = ssl.create_default_context()
    return _ssl_context


def _healthy(conn: http.client.HTTPConnection) -> bool:
    sock = conn.sock
    if sock is None:
        return False
    # Peek one raw byte without blocking. An idle keep-alive socket has nothing
    # to read ("would block"). EOF means the peer closed it or the read side was
    # shut down (POSIX); an error means the same on Windows (WSAESHUTDOWN, where
    # select() does not report a shut-down socket readable); stray bytes mean
    # the stream is out of step. Only "would block" is reusable. The raw
    # socket.recv bypasses the TLS layer, which rejects MSG_PEEK.
    try:
        previous = sock.gettimeout()
    except OSError:
        return False
    try:
        sock.settimeout(0)
        socket.socket.recv(sock, 1, socket.MSG_PEEK)
    except BlockingIOError:
        return True
    except (OSError, ValueError):
        return False
    finally:
        try:
            sock.settimeout(previous)
        except OSError:
            pass
    return False


def _checkout(key: tuple[str, str, int]) -> Optional[http.client.HTTPConnection]:
    now = time.monotonic()
    while True:
        with _lock:
            pool = _idle.get(key)
            if not pool:
                return None
            at, conn = pool.pop()
        if now - at <= _IDLE_MAX_S and _healthy(conn):
            return conn
        conn.close()


def _checkin(key: tuple[str, str, int], conn: http.client.HTTPConnection) -> None:
    with _lock:
        pool = _idle.setdefault(key, [])
        if len(pool) < _IDLE_PER_ORIGIN:
            pool.append((time.monotonic(), conn))
            return
    conn.close()


class _PooledResponse(http.client.HTTPResponse):
    """HTTPResponse that hands its connection back when fully consumed."""

    _pool_key: Optional[tuple[str, str, int]] = None
    _pool_conn: Optional[http.client.HTTPConnection] = None
    _abort_detach: Optional[Callable[[], None]] = None
    _broken = False

    def _get_chunk_left(self) -> Any:
        # http.client releases fp on a malformed chunk too, as at the end of a body.
        try:
            return super()._get_chunk_left()
        except Exception:
            self._broken = True
            raise

    def read1(self, n: int = -1) -> bytes:
        # Python 3.9 does not release fp when read1 gets the last byte.
        part = super().read1(n)
        if self.fp is not None and self.length == 0:
            self._close_conn()
        return part

    def close(self) -> None:
        detach, self._abort_detach = self._abort_detach, None
        if detach is not None:
            detach()
        # fp is released by http.client only when the body ended at its framed
        # length or terminal chunk; before that, or with will_close, the
        # connection state is unknown and must not be reused.
        finished = (
            self._read_short_tail() and self.fp is None
            and not self.will_close and not self._broken
        )
        super().close()
        conn, self._pool_conn = self._pool_conn, None
        if conn is None:
            return
        if finished:
            _checkin(self._pool_key, conn)
        else:
            conn.close()

    def _read_short_tail(self) -> bool:
        """Read a few bytes to the framed end of a body the caller left.

        A streaming driver stops at ``[DONE]`` or ``message_stop`` before the
        terminal chunk, so the connection was never reused. A tail over
        ``_TAIL_BYTES`` or slower than ``_TAIL_SECONDS`` leaves the connection
        unfinished, and ``close`` discards it. False when a read failed or a
        cut length-framed body still owes bytes.
        """
        conn = self._pool_conn
        if conn is None or self.fp is None or self.will_close or conn.sock is None:
            return not self.length
        deadline = time.monotonic() + _TAIL_SECONDS
        taken = 0
        try:
            while self.fp is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or taken > _TAIL_BYTES:
                    return True
                conn.sock.settimeout(remaining)
                taken += len(self.read1(_TAIL_BYTES + 1 - taken))
        except Exception:
            return False
        return not self.length


def _proxied(scheme: str, host: str) -> bool:
    proxies = urllib.request.getproxies()
    return scheme in proxies and not urllib.request.proxy_bypass(host)


def _request_headers(req: urllib.request.Request) -> dict:
    headers = dict(req.header_items())
    lowered = {k.lower() for k in headers}
    # Match what urllib's opener would add, so providers see the same request.
    if req.data is not None and "content-type" not in lowered:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if "user-agent" not in lowered:
        headers["User-Agent"] = "Python-urllib/%s.%s" % sys.version_info[:2]
    if "accept-encoding" not in lowered:
        headers["Accept-Encoding"] = "identity"
    return headers


def _origin(url: str) -> tuple:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or (443 if scheme == "https" else 80)


class _CredentialSafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect, but send no credentials to another origin.

    urllib copies every request header to the redirect target. A provider,
    relay or local endpoint that answers 3xx to another host then got the
    API key. On a cross-origin hop only the headers below go along.
    """

    _CROSS_ORIGIN_HEADERS = frozenset({"accept", "user-agent"})

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _origin(new.full_url) != _origin(req.full_url):
            for name in list(new.headers):
                if name.lower() not in self._CROSS_ORIGIN_HEADERS:
                    del new.headers[name]
        return new


_redirect_safe_opener = urllib.request.build_opener(_CredentialSafeRedirect)
_redirect_handler = next(h for h in _redirect_safe_opener.handlers if isinstance(h, _CredentialSafeRedirect))


def _shut(sock: Any) -> None:
    """End a blocked read of another thread. ``close`` alone does not wake it.

    ``SSLSocket.shutdown`` also drops the TLS object that the reader uses, so
    the plain socket call is the one to make.
    """
    if sock is None:
        return
    # On Windows, select() does not report a shut-down socket, so a read that
    # waits with a timeout goes on. The close of the raw handle ends it. The
    # socket object then has no handle, so the reader cannot use a new one.
    for end in (
        lambda: socket.socket.shutdown(sock, socket.SHUT_RDWR),
        lambda: _socket.socket.close(sock) if sys.platform == "win32" else None,
    ):
        try:
            end()
        except OSError:
            pass


def _raw_socket(resp: Any) -> Any:
    return getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)


def _read_error_body(resp: Any, sock: Any, timeout: Optional[float]) -> bytes:
    """What a peer sends of an error body. A cut or stalled body does not raise.

    The status and ``Retry-After`` decide what the caller does next. A read
    error here would replace them with a plain connection fault (idea from
    Codex 7ada251c7e, Apache-2.0).
    """
    limit = _ERROR_BODY_SECONDS if timeout is None else min(timeout, _ERROR_BODY_SECONDS)
    deadline = time.monotonic() + limit
    parts = []
    size = 0
    try:
        while size < _ERROR_BODY_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if sock is not None:
                sock.settimeout(remaining)
            part = resp.read1(64 * 1024)
            if not part:
                break
            parts.append(part)
            size += len(part)
    except http.client.IncompleteRead as exc:
        parts.append(exc.partial)
    except (OSError, ValueError, http.client.HTTPException):
        pass
    check_aborted()
    return b"".join(parts)[:_ERROR_BODY_BYTES]


def _check_headers(req: urllib.request.Request) -> None:
    """Refuse a header that HTTP cannot carry, by its name only. The error of
    http.client repeats the value, and the value can be a key."""
    for name, value in req.header_items():
        text = str(value)
        if "\r" in text or "\n" in text or any(ord(char) > 255 for char in text):
            raise ValueError(f"the {name} header has a character that HTTP cannot send")


def _bad_address(url: str) -> bool:
    """True when http.client cannot send *url*: its port, a space, or a path that is not ASCII."""
    parts = urllib.parse.urlsplit(url)
    try:
        parts.port
    except ValueError:
        return True
    return re.search(r"[\0-\x20\x7f]", url) is not None or not (parts.path + parts.query).isascii()


def _open(req: urllib.request.Request, timeout: Optional[float]) -> Any:
    """urllib's error for a damaged proxy address repeats it, with its password."""
    parts = urllib.parse.urlsplit(req.full_url)
    proxied = _proxied(parts.scheme.lower(), parts.hostname or "")
    try:
        return _redirect_safe_opener.open(req, timeout=timeout)
    except (ValueError, http.client.InvalidURL) as err:
        if not proxied:
            raise
        # A proxy can need the host in ASCII. A damaged proxy port is another error.
        bad_host = isinstance(err, UnicodeError) and not parts.netloc.isascii()
    if bad_host or _bad_address(req.full_url):
        raise ValueError("the address of the request is not valid")
    raise ValueError("the proxy address in the environment is not valid")


def _open_via_urllib(req: urllib.request.Request, timeout: Optional[float]) -> Any:
    try:
        resp = _open(req, timeout)
    except urllib.error.HTTPError as err:
        with err:
            body = _read_error_body(err, _raw_socket(err.fp), timeout)
        raise urllib.error.HTTPError(err.url, err.code, err.msg, err.headers, io.BytesIO(body)) from None
    # The scope lives for one provider call, so nothing takes this one out.
    try:
        attach(lambda: _shut(_raw_socket(resp)))
    except BaseException:
        resp.close()
        raise
    return resp


def urlopen_once(req: urllib.request.Request, timeout: Optional[float] = None) -> Any:
    """``urllib.request.urlopen`` that sends no key to another host after a
    redirect. For each request with a key that does not use the pool."""
    if urllib.request.urlopen is not _ORIGINAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    _check_headers(req)
    return _open(req, timeout)


def urlopen(req: urllib.request.Request, timeout: Optional[float] = None) -> Any:
    """``urllib.request.urlopen`` over reusable connections (see module doc)."""
    check_aborted()
    if urllib.request.urlopen is not _ORIGINAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    _check_headers(req)
    parts = urllib.parse.urlsplit(req.full_url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if scheme not in ("http", "https") or not host or _proxied(scheme, host):
        return _open_via_urllib(req, timeout)
    port = parts.port or (443 if scheme == "https" else 80)
    key = (scheme, host, port)
    path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))

    conn = _checkout(key)
    if conn is not None:
        conn.sock.settimeout(timeout)
        reused = True
    else:
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_context())
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        reused = False
    conn.response_class = _PooledResponse
    detach = None
    try:
        # Connect first: a Stop needs the socket, and no request goes out after a Stop.
        if conn.sock is None:
            conn.connect()
        sock = conn.sock
        detach = attach(lambda: _shut(sock))
        conn.request(req.get_method(), path, body=req.data, headers=_request_headers(req))
        resp = conn.getresponse()
    except BaseException:
        if detach is not None:
            detach()
        conn.close()
        raise
    resp._abort_detach = detach
    with _lock:
        _stats["reused" if reused else "opened"] += 1
    resp._pool_key = key
    resp._pool_conn = conn
    resp.url = req.full_url
    resp.msg = resp.reason
    if 300 <= resp.status < 400:
        # Follow the redirect from this response. Opening the original request
        # again through urllib would send (and bill) the same POST twice.
        body = resp.read()
        resp.close()
        fp = io.BytesIO(body)
        req.timeout = timeout
        follow = None
        if resp.status in (301, 302, 303, 307, 308):
            follow = _redirect_handler.http_error_302(req, fp, resp.status, resp.reason, resp.headers)
        if follow is None:
            raise urllib.error.HTTPError(req.full_url, resp.status, resp.reason, resp.headers, fp)
        return follow
    if resp.status >= 400:
        try:
            body = _read_error_body(resp, sock, timeout)
        finally:
            resp.close()
        raise urllib.error.HTTPError(req.full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body))
    return resp
