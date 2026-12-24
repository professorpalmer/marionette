from __future__ import annotations

"""HTTP MCP client -- streamable-http JSON-RPC transport, stdlib only (urllib).

The official mcp SDK needs py3.10+; we already speak JSON-RPC for stdio, so HTTP
is the same protocol over POST instead of a pipe. This covers HOSTED MCP servers
(a URL endpoint) -- github-hosted, vercel, internal company MCP gateways, etc. --
which the stdio client cannot reach.

Config shape (standard, alongside stdio's command/args):
    {"mcpServers": {"acme": {"url": "https://mcp.acme.com/rpc",
                             "headers": {"Authorization": "Bearer ..."}}}}
"""

import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from typing import Dict, List, Optional

from .mcp_client import (
    McpTool,
    McpError,
    McpRemoteError,
    PROTOCOL_VERSION,
    CLIENT_INFO,
    MCP_MAX_RESPONSE_BYTES,
    ToolsRevision,
    list_server_tools,
    remote_error,
)
from .text_clean import replace_lone_surrogates_in_json
from .url_safety import normalize_url_for_request, redact_userinfo
# Reuse web_tools' mutable pin holder so 3xx hops update the shared IP the
# transport handlers read (same DNS-rebinding / cross-host redirect fix).
from .web_tools import _PinnedIP, connect_pinned


class _ThreadPin(threading.local):
    """A ``_PinnedIP`` with a value for each thread. Calls can run at the same
    time, and a redirect in one must not move the connection of another."""

    def __init__(self, ip: Optional[str] = None):
        self.ip = ip


# The TypeScript MCP SDK answers a request with an unknown session id with
# HTTP 400 and JSON-RPC code -32000, not 404. Only these texts mean a lost
# session. A plain 400 stays a request error.
_SESSION_GATE_CODE = -32000
_SESSION_GATE_TEXTS = frozenset({
    "bad request: no valid session id provided",
    "bad request: server not initialized",
})
_ERROR_BODY_CAP = 64 * 1024

# Methods that change nothing on the server. A transient fault (no connection,
# HTTP 408, 429, or 5xx except 501) sends them again after each delay, within
# the time limit of the call. tools/call is never sent twice. Idea from
# opencode (MIT); code ours.
_RESENDABLE = frozenset({"initialize", "tools/list"})
_RESEND_DELAYS = (0.25, 1.0)


def _header_wait(e: urllib.error.HTTPError) -> Optional[float]:
    from pmharness.drivers.error_classifier import retry_after_header_seconds

    try:
        return retry_after_header_seconds(e.headers)
    except Exception:
        return None


def _transient(exc: McpError) -> McpError:
    exc.transient = True
    return exc


# A server can answer a method it does not have with an HTTP 4xx and a JSON-RPC
# -32601 body. That is not a lost session (idea from opencode, MIT).
_METHOD_NOT_FOUND = -32601


def _body_error(body: bytes) -> Optional[dict]:
    """The JSON-RPC ``error`` object of an HTTP error body, else None."""
    try:
        error = json.loads(body.decode("utf-8", "replace")).get("error")
    except (ValueError, AttributeError, RecursionError):
        return None
    return error if isinstance(error, dict) else None


def _session_gate_400(body: bytes) -> bool:
    error = _body_error(body)
    if error is None or error.get("code") != _SESSION_GATE_CODE:
        return False
    message = error.get("message")
    return isinstance(message, str) and message.strip().lower() in _SESSION_GATE_TEXTS


class _SessionExpired(McpRemoteError):
    """HTTP 404 (or the SDK session-gate 400) to a request that carried an
    ``Mcp-Session-Id``.

    The MCP spec says the server ended that session, and the client must
    start a new one with a fresh ``initialize``.
    """

    def __init__(self, message: str, session_id: str):
        super().__init__(message)
        self.session_id = session_id


def _sse_json_objects(raw: str) -> List[dict]:
    """Parse SSE ``data:`` frames. Consecutive data lines are one event."""
    objects: List[dict] = []
    data_parts: List[str] = []

    def flush() -> None:
        if not data_parts:
            return
        blob = "\n".join(data_parts)
        del data_parts[:]
        try:
            parsed = json.loads(blob)
        except (ValueError, RecursionError):  # RecursionError: a deeply nested frame.
            return
        if isinstance(parsed, dict):
            objects.append(parsed)

    if raw.startswith("\ufeff"):  # The SSE spec drops one leading byte order mark.
        raw = raw[1:]
    # SSE ends a line only at CR, LF or CRLF. str.splitlines also cuts at
    # U+2028, FF and others that JSON strings can hold raw.
    for line in re.split(r"\r\n|\r|\n", raw):
        if line == "":
            flush()
        elif line.startswith("data:"):
            data_parts.append(line[5:].lstrip())
    flush()
    return objects


def _sse_rpc_message(raw: str) -> Optional[dict]:
    """Last JSON-RPC result/error in an SSE body; skip progress notifications."""
    objects = _sse_json_objects(raw)
    for obj in reversed(objects):
        if "result" in obj or "error" in obj:
            return obj
        if "id" in obj and "method" not in obj:
            return obj
    return None


def mcp_allow_private_urls() -> bool:
    """Whether HTTP MCP may target loopback/LAN (Docker, local gateways).

    MCP URLs are user-configured (State → MCP / mcp.json), so loopback and
    private ranges are allowed by default. Cloud metadata stays blocked in
    url_safety regardless. Opt out with ``PMHARNESS_MCP_ALLOW_PRIVATE=0``.
    The rig-wide ``HARNESS_ALLOW_PRIVATE_URLS`` hatch still opens this path
    when set.
    """
    from .url_safety import _is_truthy_value, allow_private_urls

    if allow_private_urls():
        return True
    raw = os.environ.get("PMHARNESS_MCP_ALLOW_PRIVATE")
    if raw is None or str(raw).strip() == "":
        return True
    return _is_truthy_value(raw)


class _PinnedIPHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection pinned to a specific IP (TOCTOU DNS-rebinding fix)."""

    def __init__(self, *args, pinned_ip=None, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def connect(self):
        if self._pinned_ip:
            self.sock = connect_pinned(self)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        else:
            super().connect()


class _PinnedIPHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to a specific IP (TOCTOU DNS-rebinding fix)."""

    def __init__(self, *args, pinned_ip=None, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def connect(self):
        # With a proxy, ``host`` is the proxy and the pin is the target.
        if self._pinned_ip and not self._tunnel_host:
            self.sock = connect_pinned(self)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Use the *original* hostname for TLS SNI / cert verification
            self.sock = self._context.wrap_socket(
                self.sock, server_hostname=self.host,
            )
        else:
            super().connect()


class _PinnedIPHTTPHandler(urllib.request.HTTPHandler):
    """HTTPHandler that injects a pinned-IP transport via shared ``_PinnedIP``."""

    def __init__(self, pin: Optional[_PinnedIP] = None, *args, **kwargs):
        self._pin = pin if pin is not None else _PinnedIP()
        super().__init__(*args, **kwargs)

    def http_open(self, req):
        # With a proxy, the connection goes to the proxy and not to the pin.
        pinned_ip = None if req.has_proxy() else self._pin.ip
        return self.do_open(
            lambda *a, **kw: _PinnedIPHTTPConnection(
                *a, pinned_ip=pinned_ip, **kw
            ),
            req,
        )


class _PinnedIPHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler that injects a pinned-IP transport via shared ``_PinnedIP``."""

    def __init__(self, pin: Optional[_PinnedIP] = None, *args, **kwargs):
        self._pin = pin if pin is not None else _PinnedIP()
        super().__init__(*args, **kwargs)

    def https_open(self, req):
        # Plain HTTP through an HTTPS proxy comes here with no tunnel.
        pinned_ip = None if req.has_proxy() else self._pin.ip
        return self.do_open(
            lambda *a, **kw: _PinnedIPHTTPSConnection(
                *a, pinned_ip=pinned_ip, **kw
            ),
            req,
        )


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every 3xx Location through the SSRF gate before following.

    urllib follows redirects by default without re-checking the target, so a
    malicious MCP server can 302 to metadata or an internal host after the
    initial URL passed validation. When a shared ``_PinnedIP`` is present the
    pin is updated so the next hop connects to the newly validated address
    (same pattern as ``web_tools._SafeRedirectHandler``).
    """

    def __init__(self, pin: Optional[_PinnedIP] = None, *args, **kwargs):
        self._pin = pin if pin is not None else _PinnedIP()
        super().__init__(*args, **kwargs)

    def http_error_302(self, req, fp, code, msg, headers):
        # This runs the redirected request too. The next call goes to the
        # first address again, so the pin of this one must not stay.
        first_ip = self._pin.ip
        try:
            return super().http_error_302(req, fp, code, msg, headers)
        finally:
            self._pin.ip = first_ip

    # Python 3.9 has no 308 dispatch; use the same validated redirect path.
    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    @staticmethod
    def _origin(url):
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
        port = parsed.port
        if port is None:
            port = {"http": 80, "https": 443}.get(scheme)
        return scheme, host, port

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from .url_safety import is_safe_url_pinned

        ok, reason, pinned_ip = is_safe_url_pinned(
            newurl, allow_private=mcp_allow_private_urls(),
        )
        if not ok:
            raise urllib.error.HTTPError(
                newurl, code, f"redirect blocked: {reason}", headers, fp,
            )
        same_origin = self._origin(req.full_url) == self._origin(newurl)
        newurl = normalize_url_for_request(newurl)
        compatible_code = 307 if code == 308 and req.get_method() in {"GET", "HEAD"} else code
        # This can refuse the redirect, so the pin moves only after it.
        redirected = super().redirect_request(req, fp, compatible_code, msg, headers, newurl)
        if pinned_ip:
            self._pin.ip = pinned_ip.split("%")[0]
        # Configured credential names are arbitrary: only transport metadata
        # may cross origins. Host must be regenerated for the destination.
        safe_headers = {"accept", "accept-encoding", "user-agent", "mcp-protocol-version"}
        for name in list(redirected.headers):
            if name.lower() == "host" or (not same_origin and name.lower() not in safe_headers):
                redirected.remove_header(name)
        # urllib drops this separate store wholesale. Preserve same-origin
        # credentials (and safe cross-origin metadata), keeping wire precedence.
        for name, value in req.unredirected_hdrs.items():
            if name.lower() in {"host", "content-length", "content-type"}:
                continue
            if same_origin or name.lower() in safe_headers:
                redirected.remove_header(name)
                redirected.add_unredirected_header(name, value)
        return redirected


class HttpMcpClient:
    """One hosted MCP server, spoken to over HTTP JSON-RPC POST."""

    def __init__(self, name: str, url: str, headers: Optional[Dict[str, str]] = None,
                 timeout: float = 30.0):
        self.name = name
        self.url = url
        self._pinned_ip = self.validate_url(url)
        self.headers = dict(headers or {})
        self.timeout = timeout
        self._id = 0
        self._session_id: Optional[str] = None
        self._initialized = False
        self._recovery_lock = threading.Lock()
        self._server_info: dict = {}
        self.capabilities: object = None
        self.tools_revision = ToolsRevision()
        # Shared mutable pin so SafeRedirectHandler can update the IP on 3xx.
        self._pin = _ThreadPin(self._pinned_ip)
        # Always install SafeRedirectHandler so 3xx targets are re-validated,
        # including the unresolvable-hostname path that has no pinned IP.
        self._opener = (
            self._make_pinned_opener(self._pin)
            if self._pinned_ip
            else urllib.request.build_opener(SafeRedirectHandler(pin=self._pin))
        )

    def validate_url(self, url: str) -> Optional[str]:
        """Validate the URL for SSRF safety and return a pinned IP address.

        Delegates to harness.url_safety so this client and the web tools share
        ONE blocklist -- a bespoke copy here had drifted (it missed the
        metadata hostnames and the AWS IPv6 metadata address, and read a
        different escape-hatch env var). Metadata endpoints stay blocked even
        with a hatch set. Returns the first validated resolved IP. Unresolvable
        hostnames fail closed unless private/loopback MCP URLs are allowed
        (see mcp_allow_private_urls()), in which case None is returned and the
        request proceeds without a pinned IP. Raises McpError if the URL is
        unsafe.
        """
        from .url_safety import is_safe_url_pinned

        # User-configured MCP endpoints (Docker localhost, LAN) are allowed by
        # default; metadata stays blocked. See mcp_allow_private_urls().
        allow_private = mcp_allow_private_urls()
        ok, reason, pinned_ip = is_safe_url_pinned(
            url, allow_private=allow_private,
        )
        if ok:
            ip = pinned_ip or ""
            return ip.split("%")[0] if "%" in ip else (pinned_ip or None)
        # Fail closed on DNS failure unless private URLs are allowed (local /
        # Docker MCP hosts may not resolve in the parent namespace).
        if "could not be resolved" in reason:
            if allow_private:
                return None
            raise McpError(
                f"Unsafe MCP URL: hostname could not be resolved: {reason}"
            )
        raise McpError(f"Unsafe MCP URL: {reason}")

    @staticmethod
    def _make_pinned_opener(pin: _PinnedIP):
        """Build an opener that connects to *pin.ip* while preserving the
        original hostname in HTTP Host headers and HTTPS SNI / certificate
        verification. Redirect hops re-validate and update the shared pin so
        validation and connection always match (same as web_tools)."""
        return urllib.request.build_opener(
            _PinnedIPHTTPHandler(pin=pin),
            _PinnedIPHTTPSHandler(pin=pin),
            SafeRedirectHandler(pin=pin),
        )

    # ---- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        resp = self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "clientInfo": CLIENT_INFO,
        }, timeout=self.timeout)
        self._server_info = resp.get("serverInfo", {})
        self.capabilities = resp.get("capabilities")
        self._initialized = True
        # best-effort initialized notification
        try:
            self._notify("notifications/initialized", {})
        except McpError:
            pass

    def stop(self) -> None:
        # HTTP is stateless from our side; nothing to tear down.
        self._initialized = False

    @property
    def alive(self) -> bool:
        """True only while the last transport attempt succeeded.

        Cleared on stop() and on URL/HTTP transport failures so status /
        discovered_tools() do not treat a sticky initialize flag as liveness.
        """
        return self._initialized

    # ---- JSON-RPC over HTTP -------------------------------------------------
    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _post(self, payload: dict, timeout: float) -> Optional[dict]:
        body = json.dumps(payload).encode()
        headers = {
            "Content-Type": "application/json",
            # streamable-http servers may reply as JSON or an SSE stream
            "Accept": "application/json, text/event-stream",
        }
        headers.update(self.headers)
        # initialize starts a session, so it never names one.
        sent_session = None if payload.get("method") == "initialize" else self._session_id
        if sent_session:
            headers["Mcp-Session-Id"] = sent_session
        req = urllib.request.Request(
            normalize_url_for_request(self.url), data=body, headers=headers, method="POST")
        try:
            r = self._opener.open(req, timeout=timeout)
            with r:
                # capture a session id if the server issued one
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self._session_id = sid
                # Cap body size so a malicious MCP server cannot OOM the harness.
                raw_bytes = r.read(MCP_MAX_RESPONSE_BYTES + 1)
                if len(raw_bytes) > MCP_MAX_RESPONSE_BYTES:
                    raise McpError(
                        f"MCP server '{self.name}': response exceeded "
                        f"{MCP_MAX_RESPONSE_BYTES} bytes"
                    )
                try:
                    raw = raw_bytes.decode()
                except UnicodeDecodeError:
                    raise McpError(f"MCP server '{self.name}': non-UTF-8 response")
                ctype = r.headers.get("Content-Type", "")
        except McpError:
            raise
        except urllib.error.HTTPError as e:
            # Application HTTP errors (4xx/5xx) do not clear liveness; the
            # server answered. Redirect/SSRF blocks also arrive as HTTPError.
            try:
                err_body = e.read(_ERROR_BODY_CAP)
            except Exception:
                err_body = b""
            error = _body_error(err_body)
            if 400 <= e.code < 500 and error is not None and error.get("code") == _METHOD_NOT_FOUND:
                raise remote_error(str(payload.get("method") or ""), error)
            if sent_session and (e.code == 404 or (e.code == 400 and _session_gate_400(err_body))):
                raise _SessionExpired(
                    f"MCP server '{self.name}' HTTP {e.code} (session expired)", sent_session)
            wait = _header_wait(e)
            stated = f" (server asked to wait {wait:.0f} s)" if wait is not None else ""
            if 400 <= e.code < 500:
                err: McpError = McpRemoteError(f"MCP server '{self.name}' HTTP {e.code}{stated}")
                err.retry_after = wait
                raise _transient(err) if e.code in (408, 429) else err
            err = McpError(f"MCP server '{self.name}' HTTP {e.code}{stated}")
            err.retry_after = wait
            # A 3xx here is a refused or unfollowed redirect: it fails the same way again.
            raise _transient(err) if e.code >= 500 and e.code != 501 else err
        except urllib.error.URLError as e:
            # Transport failure → not alive (do not keep sticky init).
            self._initialized = False
            raise _transient(McpError(f"MCP server '{self.name}' unreachable: {e}"))
        except (TimeoutError, OSError, socket.timeout) as e:
            self._initialized = False
            raise _transient(McpError(f"MCP server '{self.name}' unreachable: {e}"))
        except http.client.HTTPException as e:
            # A body cut short (IncompleteRead) is a transport failure too.
            self._initialized = False
            raise _transient(McpError(f"MCP server '{self.name}' unreachable: {e!r}"))
        except ValueError as e:
            # A damaged proxy address, or a header that Python cannot send. Both
            # texts can hold a secret, so the first error is not chained.
            from .model_fetch import without_key

            self._initialized = False
            raise McpError(
                f"MCP server '{self.name}' unreachable: {redact_userinfo(without_key(e))}"
            ) from None
        if not raw.strip():
            return None  # notification -> empty 202
        # Media types are case-insensitive.
        if "text/event-stream" in ctype.lower():
            # Streamable HTTP sends server notifications as SSE frames before
            # the response frame. This is the only place we see them.
            for obj in _sse_json_objects(raw):
                self.tools_revision.note(obj)
            return _sse_rpc_message(raw)
        try:
            msg = json.loads(raw)
        except (ValueError, RecursionError):  # RecursionError: a deeply nested body.
            raise McpError(f"MCP server '{self.name}': non-JSON response")
        # Callers read the reply as one JSON-RPC object; a batch array is not one.
        if not isinstance(msg, dict):
            raise McpError(f"MCP server '{self.name}': JSON response is not an object")
        return msg

    def _call(self, method: str, params: dict) -> dict:
        return {"jsonrpc": "2.0", "id": self._next_id(), "method": method, "params": params}

    def _renew_session(self, expired: str) -> None:
        """Start a new session in place of *expired*, once for all callers.

        Other calls keep the old id until the new one arrives. A call that
        then gets a 404 waits here and retries on the new session.
        """
        with self._recovery_lock:
            if self._session_id == expired:
                self.start()
                if self._session_id == expired:
                    # The server gave no new id: it keeps no session now.
                    self._session_id = None

    def _notify(self, method: str, params: dict) -> None:
        self._post({"jsonrpc": "2.0", "method": method, "params": params}, self.timeout)

    def _request(self, method: str, params: dict, timeout: float = 60.0) -> dict:
        deadline = time.monotonic() + timeout
        delays = list(_RESEND_DELAYS) if method in _RESENDABLE else []
        while True:
            try:
                return self._request_once(method, params, deadline - time.monotonic())
            except McpError as exc:
                if not (getattr(exc, "transient", False) and delays):
                    raise
                # The server's Retry-After is the shortest wait. When it does
                # not fit in the time limit, the call fails now.
                delay = max(delays.pop(0), getattr(exc, "retry_after", None) or 0.0)
                if time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)

    def _request_once(self, method: str, params: dict, timeout: float) -> dict:
        try:
            msg = self._post(self._call(method, params), timeout)
        except _SessionExpired as exc:
            if method == "initialize":
                raise
            self._renew_session(exc.session_id)
            msg = self._post(self._call(method, params), timeout)
        if msg is None:
            raise McpError(f"MCP server '{self.name}': empty response to {method}")
        if msg.get("error") is not None:
            raise remote_error(method, msg["error"])
        result = msg.get("result")
        return replace_lone_surrogates_in_json(result) if isinstance(result, dict) else {}

    # ---- MCP methods --------------------------------------------------------
    def list_tools(self) -> List[McpTool]:
        return list_server_tools(
            self.name, self.capabilities,
            lambda params, timeout: self._request("tools/list", params, timeout=timeout),
        )

    def call_tool(self, tool_name: str, arguments: dict, timeout: float = 120.0) -> dict:
        return self._request("tools/call", {"name": tool_name, "arguments": arguments or {}},
                             timeout=timeout)
