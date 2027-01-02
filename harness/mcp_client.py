from __future__ import annotations

"""Minimal MCP (Model Context Protocol) client -- stdlib only, Python 3.9+.

The official `mcp` SDK needs Python 3.10+, but MCP is just JSON-RPC 2.0 over a
transport. The harness rig is stdlib-only (see AGENTS.md), so we implement the
stdio transport directly: spawn the server process, speak newline-delimited
JSON-RPC over its stdin/stdout, do the initialize handshake, then tools/list and
tools/call. This covers the common npx/uvx-launched servers (github, filesystem,
aws, vercel, puppeteer/browser, etc.). HTTP/SSE transport is a documented
follow-up.

Config shape is the standard Claude/Cursor mcp.json form so users can paste what
they already have. Optional per-server ``allowed_tools`` (bare names) is enforced
by ``McpManager``:

    {"mcpServers": {
        "github":  {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                    "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "..."},
                    "allowed_tools": ["search_repositories", "list_issues"]},
        "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path"]}
    }}
"""

import hashlib
import itertools
import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

from . import mcp_supervisor
from .text_clean import replace_lone_surrogates_in_json, without_non_finite
from pmharness.drivers.abort import RequestAborted, attach, is_aborted

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "pm-harness", "version": "0.1"}


def _is_windows() -> bool:
    """Platform check (testable; do not monkeypatch ``os.name`` — breaks pathlib)."""
    return os.name == "nt"

# Cap MCP tool / JSON-RPC response bodies so a malicious or buggy server cannot
# exhaust harness memory. Shared by stdio and HTTP transports.
MCP_MAX_RESPONSE_BYTES = 16 * 1024 * 1024

# Safe environment baseline to prevent leaking parent API keys/tokens to MCP subprocesses
_SAFE_ENV_KEYS = {
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "LC_ALL",
    "TERM",
    "SHELL",
    "TMPDIR",
    # Windows equivalents: without USERPROFILE/APPDATA npm-based servers can't
    # find their caches, and without SystemRoot/COMSPEC many Win32 APIs and
    # cmd shims fail outright.
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "USERNAME",
    "OS",
    "NUMBER_OF_PROCESSORS",
}


@dataclass
class McpTool:
    server: str
    name: str
    description: str
    input_schema: dict = field(default_factory=dict)
    # The server says that the tool changes nothing (annotations.readOnlyHint).
    read_only: bool = False

    @property
    def wire_name(self) -> Optional[str]:
        """The tool part of the model-facing name ``mcp_{server}__{wire}``."""
        return mcp_wire_tool_name(self.server, self.name)

    @property
    def qualified(self) -> str:
        # namespaced so two servers can expose same-named tools
        return f"{self.server}.{self.wire_name or self.name}"


_WIRE_CHARS = re.compile(r"[A-Za-z0-9_-]+")
_WIRE_LIMIT = 64


def mcp_wire_tool_name(server: str, name: str) -> Optional[str]:
    """The tool part of ``mcp_{server}__{tool}`` that providers accept.

    Provider tool names allow only ``[A-Za-z0-9_-]`` and 64 characters. MCP
    allows more (dots, up to 128 characters). Such a name gets a short form:
    the name with other characters as ``_``, cut to fit, and 8 hex digits of
    its SHA-256, so each listed name keeps one stable wire name. With a long
    server name the short form is the hash only. Calls still send the listed
    name. None when the server name leaves no room for the hash (a part of it
    can name two tools), or cannot route: dispatch splits the wire name at the first ``__``. Idea from the Pi MCP
    client (MIT).
    """
    if not server or "__" in server or server.endswith("_") or not _WIRE_CHARS.fullmatch(server):
        return None
    if not name:
        return None
    prefix = "mcp_%s__" % server
    if _WIRE_CHARS.fullmatch(name) and len(prefix) + len(name) <= _WIRE_LIMIT:
        return name
    digest = hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    rest = _WIRE_LIMIT - len(prefix)
    if rest < len(digest):
        return None
    room = rest - len(digest) - 1
    if room < 1:
        # A long server name leaves room for the hash only.
        return digest
    base = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:room]
    return "%s_%s" % (base, digest)


TOOLS_LIST_CHANGED = "notifications/tools/list_changed"


class ToolsRevision:
    """Counts tools/list_changed notifications from one server.

    The reader thread bumps it. The manager compares it at a step boundary,
    so many notifications collapse into one tools/list call.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value = 0

    @property
    def value(self) -> int:
        with self._lock:
            return self._value

    def note(self, msg: object) -> None:
        """Bump on a list_changed notification. Other messages do nothing."""
        if (
            isinstance(msg, dict)
            and msg.get("id") is None
            and msg.get("method") == TOOLS_LIST_CHANGED
        ):
            with self._lock:
                self._value += 1


# The reason of a call that the user ended with Stop.
STOPPED = "stopped by the user"


def _nothing() -> None:
    pass


class McpError(RuntimeError):
    # True: the request went out and no usable answer came back, so the
    # server may have done the work.
    outcome_unknown = False


def request_text(server: str, payload: dict) -> str:
    """One message as JSON. A model can send NaN, which JSON does not have."""
    try:
        return json.dumps(payload, allow_nan=False)
    except ValueError as exc:
        raise McpError(f"MCP server '{server}': the arguments are not valid JSON ({exc})") from exc


def reply_lost(method: object, exc: McpError) -> McpError:
    """Mark *exc* for a sent request. Only a tools/call can have done work."""
    if method == "tools/call":
        exc.outcome_unknown = True
    return exc


class McpRemoteError(McpError):
    """The server answered with an error; the transport itself is healthy."""

    def __init__(self, message: str, code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code


def remote_error(method: str, error: object) -> McpRemoteError:
    code = error.get("code") if isinstance(error, dict) else None
    valid = isinstance(code, int) and not isinstance(code, bool)
    return McpRemoteError(f"{method} -> {error}", code if valid else None)


def list_server_tools(name: str, capabilities: object, request) -> List[McpTool]:
    """tools/list through every page. A server that declares no tools
    capability may refuse the method (-32601): that server has no tools."""
    from .tool_discovery import mcp_list_all_tools, mcp_tools_from_list_result

    try:
        result = mcp_list_all_tools(name, request)
    except McpRemoteError as exc:
        if exc.code == -32601 and isinstance(capabilities, dict) and "tools" not in capabilities:
            return []
        raise
    # A provider request cannot hold "maximum": Infinity, so one such tool ends each turn.
    return mcp_tools_from_list_result(name, without_non_finite(result))


class McpTimeoutError(McpError):
    """A stdio server did not answer in time. Its process is still running."""


def _scrub_stderr(text: str, env: Dict[str, str]) -> str:
    """Stderr of a dead server with its configured env values and secrets out.

    The text goes to the pilot, the provider and the transcript, and a server
    can print its own token when it fails (idea from OpenCode, MIT).
    """
    from harness.api.redaction import redact_secret_text

    for value in sorted((str(v) for v in env.values()), key=len, reverse=True):
        if len(value) >= 6:
            text = text.replace(value, "REDACTED")
    return redact_secret_text(text)


# Where the id of an oversized reply can stand. Our ids are integers. The id
# counts only beside the outer brace, so an "id" in the payload never matches.
_ID_WINDOW = 256
_VERSION = r'"jsonrpc"\s*:\s*"2\.0"\s*'
_HEAD_ID = re.compile(
    r'\s*\{\s*(?:' + _VERSION + r',\s*)?"id"\s*:\s*(\d+)\s*,\s*(?:' + _VERSION + r',\s*)?"(?:result|error)"')
_HEAD_BODY = re.compile(r'\s*\{\s*(?:' + _VERSION + r',\s*)?"(?:result|error)"')
_TAIL_ID = re.compile(r',\s*(?:' + _VERSION + r',\s*)?"id"\s*:\s*(\d+)\s*(?:,\s*' + _VERSION + r')?\}\s*$')


class _NotSentError(McpError):
    """The request did not reach the server, so the tool did no work."""


def _signal_group(pgid: int, sig: int) -> bool:
    """Send *sig* to a process group of ours. False when no member is left."""
    if type(pgid) is not int or pgid <= 1:
        return False  # 0 and 1 are not ours: a kill there hits other programs.
    try:
        os.killpg(pgid, sig)
        return True
    except OSError:  # Also EPERM: macOS gives it for a group of ended processes.
        return False


def _oversized_reply_id(head: str, tail: str) -> Optional[int]:
    """The id of the call that a cut JSON-RPC reply answers, or None."""
    match = _HEAD_ID.match(head)
    if match is None and _HEAD_BODY.match(head):
        match = _TAIL_ID.search(tail)
    return int(match.group(1)) if match else None


_MESSAGE_START = re.compile(r'\{\s*"(?:jsonrpc|id|method|result|error)"\s*:')


def _reply_after_noise(line: str) -> Optional[dict]:
    """The JSON-RPC reply that stands beside log text on the same line, or None."""
    decoder = json.JSONDecoder()
    end = 0
    for start in itertools.islice(_MESSAGE_START.finditer(line), 20):
        if start.start() < end:
            continue  # Inside a message that was read.
        try:
            msg, end = decoder.raw_decode(line, start.start())
        except ValueError:
            continue
        # The version mark tells a reply from an object inside a broken message.
        if isinstance(msg, dict) and msg.get("jsonrpc") and "id" in msg and ("result" in msg or "error" in msg):
            return msg
    return None


class StdioMcpClient:
    """One spawned MCP server, spoken to over stdio JSON-RPC."""

    def __init__(self, name: str, command: str, args: Optional[List[str]] = None,
                 env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None,
                 startup_timeout: float = 30.0):
        self.name = name
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})
        self.cwd = cwd
        self.startup_timeout = startup_timeout
        # The initialize result's capabilities; None until a handshake.
        self.capabilities: object = None
        self._proc: Optional[subprocess.Popen] = None
        self._id = 0
        # Guards the pending map only. Blocking waits for responses happen
        # outside the lock (see _request / _read_loop), and only the writer
        # thread touches stdin: a server that does not read it blocks no call,
        # no Stop and no shutdown (idea from Codex, Apache-2.0).
        self._lock = threading.Lock()
        self._outbox: "queue.Queue[Optional[Tuple[str, Optional[int]]]]" = queue.Queue()
        self._pending: Dict[int, "queue.Queue[Union[dict, BaseException]]"] = {}
        self._reader_thread: Optional[threading.Thread] = None
        self._reader_error: Optional[BaseException] = None
        self._supervised_pgid: Optional[int] = None
        self.tools_revision = ToolsRevision()

    # ---- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        # Filter parent environment to avoid leaking sensitive credentials/keys to child processes
        # Compare uppercased: Windows env keys keep their original casing
        # ("SystemRoot", "ComSpec") while the whitelist is uppercase.
        full_env = {
            k: v for k, v in os.environ.items()
            if k.upper() in _SAFE_ENV_KEYS or k.upper().startswith("XDG_")
        }
        full_env.update({k: str(v) for k, v in self.env.items()})
        command = self.command
        if _is_windows():
            # npx/uvx/node CLIs are .cmd/.exe shims on Windows; a bare name
            # fails Popen without shell=True. Resolve to the real path instead
            # of using a shell (avoids quoting bugs and CVE-2024-27980-style
            # .cmd injection concerns).
            import shutil as _shutil
            resolved = _shutil.which(command, path=full_env.get("PATH") or os.environ.get("PATH"))
            if resolved:
                command = resolved
        popen_kwargs: dict = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": full_env,
            "cwd": self.cwd,
            "text": True,
            "bufsize": 1,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if _is_windows():
            # Defense-in-depth alongside harness.win_console's process-wide
            # Popen patch. CREATE_NO_WINDOW does not reach Node→MCP grandchildren
            # spawned by Cursor Agent — that remains an upstream fix.
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            # Own process group so stop() can killpg the npx/uvx → node/python tree.
            popen_kwargs["start_new_session"] = True
        try:
            self._proc = subprocess.Popen([command, *self.args], **popen_kwargs)
        except (OSError, TypeError, ValueError) as e:
            # The manager handles McpError only: no raw Popen error leaves here.
            if self.cwd and not os.path.isdir(self.cwd):
                raise McpError(f"MCP server '{self.name}': working directory not found: {self.cwd}")
            if isinstance(e, FileNotFoundError):
                raise McpError(f"MCP server '{self.name}': command not found: {self.command} ({e})")
            raise McpError(f"MCP server '{self.name}': cannot start {self.command}: {e}")
        if not _is_windows():
            # The session leader's pid is its pgid. The supervisor kills the
            # group if the harness dies without stop().
            self._supervised_pgid = self._proc.pid
            mcp_supervisor.register(self._supervised_pgid)
        # Drain stderr on a background thread so a chatty server cannot fill the OS
        # pipe buffer and deadlock the child (stdout is read on _read_loop).
        self._stderr_tail: List[str] = []
        def _drain():
            try:
                for line in self._proc.stderr:
                    self._stderr_tail.append(line)
                    if len(self._stderr_tail) > 50:
                        self._stderr_tail.pop(0)
            except Exception:
                pass
        self._stderr_thread = threading.Thread(target=_drain, daemon=True)
        self._stderr_thread.start()
        self._reader_error = None
        self._outbox = queue.Queue()
        threading.Thread(target=self._write_loop, args=(self._proc.stdin, self._outbox), daemon=True).start()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()
        try:
            init = self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "clientInfo": CLIENT_INFO,
            }, timeout=self.startup_timeout)
            self.capabilities = init.get("capabilities") if isinstance(init, dict) else None
            self._notify("notifications/initialized", {})
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        self._outbox.put(None)  # The writer closes stdin and ends.
        if self._proc is not None:
            if not _is_windows():
                self._stop_group(self._proc)
            elif self._proc.poll() is None:
                # terminate() only hits the top-level shim; npx-spawned node
                # children detach and linger. taskkill /T fells the whole tree.
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(self._proc.pid), "/T", "/F"],
                        capture_output=True, timeout=10,
                    )
                except Exception:
                    pass
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
        self._proc = None
        pgid, self._supervised_pgid = getattr(self, "_supervised_pgid", None), None
        if pgid is not None:
            mcp_supervisor.unregister(pgid)
        self._fail_pending(McpError(f"MCP server '{self.name}' stopped"))

    def cancel(self) -> int:
        """Unblock in-flight JSON-RPC waiters without killing the server.

        Unlike ``_fail_pending`` / ``stop``, this does not mark the reader dead,
        so later calls can reuse the same process. Returns how many waiters
        were cancelled.
        """
        exc = McpError(f"MCP server '{self.name}': request cancelled")
        with self._lock:
            waiters = list(self._pending.values())
            self._pending.clear()
        for q in waiters:
            try:
                q.put_nowait(exc)
            except queue.Full:
                pass
        return len(waiters)

    @property
    def alive(self) -> bool:
        # With no reader, no call gets an answer: the manager must restart it.
        return self._running() and self._reader_error is None

    # ---- JSON-RPC -----------------------------------------------------------
    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @staticmethod
    def _stop_group(proc: subprocess.Popen) -> None:
        """End each process that the server started (start_new_session made the group)."""
        if proc.returncode is not None:
            # The main process ended and its number is free. A new process with
            # that number is not ours. With none, the group has only our children.
            try:
                os.kill(proc.pid, 0)
                return
            except ProcessLookupError:
                pass
            except OSError:
                return
        deadline = time.monotonic() + 3
        alive = _signal_group(proc.pid, signal.SIGTERM)
        while alive and time.monotonic() < deadline:
            proc.poll()
            alive = _signal_group(proc.pid, 0)
            time.sleep(0.02)
        if alive:
            _signal_group(proc.pid, signal.SIGKILL)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    def _send(self, payload: dict, rid: Optional[int] = None) -> None:
        """Give one message to the writer. A failed write fails the call ``rid``."""
        if not self._running():
            raise McpError(f"MCP server '{self.name}' is not running")
        self._outbox.put((request_text(self.name, payload) + "\n", rid))

    def _write_loop(self, stdin: Any, outbox: "queue.Queue[Optional[Tuple[str, Optional[int]]]]") -> None:
        while True:
            item = outbox.get()
            if item is None:
                break
            line, rid = item
            if rid is not None and rid not in self._pending:
                continue  # The call ended while it waited here, so it must not run later.
            try:
                stdin.write(line)
                stdin.flush()
            except (OSError, ValueError) as e:  # The server closed its stdin.
                if rid is not None:
                    self._answer(rid, _NotSentError(f"MCP server '{self.name}': cannot send the request: {e}"))
        try:
            stdin.close()
        except (OSError, ValueError):
            pass

    def _answer(self, rid: Any, answer: "Union[dict, BaseException]") -> None:
        if isinstance(rid, bool):
            return  # No JSON-RPC id, and Python reads True as 1.
        with self._lock:
            waiter = self._pending.get(rid)
        if waiter is not None:
            try:
                waiter.put_nowait(answer)
            except queue.Full:
                pass  # The call has its answer.

    def _notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _readline_bounded(self) -> Optional[str]:
        """Read one stdout line. An oversized line gives a small error reply for
        the call that it answers, so the later replies on the pipe stay usable
        (idea from Codex oversized_reply.rs, Apache-2.0).
        """
        assert self._proc is not None and self._proc.stdout is not None
        # TextIO.readline(size) returns at most `size` characters; a full line
        # longer than the cap arrives without a trailing newline.
        line = self._proc.stdout.readline(MCP_MAX_RESPONSE_BYTES + 2)
        if line == "":
            return None
        if len(line.rstrip("\n").encode("utf-8", "surrogatepass")) <= MCP_MAX_RESPONSE_BYTES:
            return line
        too_large = McpError(
            f"MCP server '{self.name}': response exceeded "
            f"{MCP_MAX_RESPONSE_BYTES} bytes. Ask for less output."
        )
        head, tail, size = line[:_ID_WINDOW], line[-_ID_WINDOW:], len(line)
        answered = False
        while not tail.endswith("\n"):
            chunk = self._proc.stdout.readline(1 << 20)
            size += len(chunk)
            tail = (tail + chunk)[-_ID_WINDOW:]
            if not answered and (not chunk or size > MCP_MAX_RESPONSE_BYTES * 8):
                # Much too long: the call ends now, and the rest of the line is dropped.
                early = _oversized_reply_id(head, "")
                if early is None:
                    raise too_large
                self._answer(early, too_large)
                answered = True
            if not chunk:
                break
        if answered:
            return "\n"
        rid = _oversized_reply_id(head, tail)
        if rid is None:
            raise too_large
        self._answer(rid, too_large)
        return "\n"

    def _fail_pending(self, exc: BaseException) -> None:
        self._reader_error = exc
        with self._lock:
            waiters = list(self._pending.values())
            self._pending.clear()
        for q in waiters:
            try:
                q.put_nowait(exc)
            except queue.Full:
                pass

    def _read_loop(self) -> None:
        """Demux stdout JSON-RPC responses to per-request queues (no lock held)."""
        try:
            while True:
                if self._proc is None:
                    break
                line = self._readline_bounded()
                if line is None:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as e:
                    # Servers sometimes log to stdout: text with no reply in it is noise.
                    msg = _reply_after_noise(line)
                    if msg is None:
                        rid = _oversized_reply_id(line[:_ID_WINDOW], line[-_ID_WINDOW:])
                        if rid is not None:
                            self._answer(rid, McpError(
                                f"MCP server '{self.name}': the reply is not valid JSON ({e})"))
                        continue
                if not isinstance(msg, dict):
                    continue
                mid = msg.get("id")
                if mid is None:
                    self.tools_revision.note(msg)
                    continue
                if "method" in msg:
                    # A server request uses its own id space, so its id can
                    # equal one of ours. It is never the reply to our request.
                    self._answer_server_request(mid, msg.get("method"))
                    continue
                if not isinstance(mid, (int, float, str)):
                    continue  # JSON-RPC ids are numbers or strings, never ours
                self._answer(mid, msg)
        except McpError as e:
            self._fail_pending(e)
            return
        except Exception as e:
            self._fail_pending(
                McpError(f"MCP server '{self.name}' read failed: {e}")
            )
            return
        err = _scrub_stderr("".join(getattr(self, "_stderr_tail", [])), self.env)
        self._fail_pending(
            McpError(
                f"MCP server '{self.name}' closed the connection. {err[-400:]}"
            )
        )

    def _answer_server_request(self, rid: Any, method: Any) -> None:
        if method == "ping":
            reply = {"jsonrpc": "2.0", "id": rid, "result": {}}
        else:
            # The client declares no sampling, roots or elicitation support.
            reply = {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        try:
            self._send(reply)
        except Exception:
            pass

    def _cancel_request(self, rid: int, method: str, reason: str) -> None:
        # MCP forbids a cancel of initialize.
        if method == "initialize":
            return
        try:
            self._notify(
                "notifications/cancelled",
                {"requestId": rid, "reason": reason},
            )
        except Exception:
            pass

    def _request(self, method: str, params: dict, timeout: float = 60.0) -> dict:
        if is_aborted():
            raise McpError(f"MCP server '{self.name}': {STOPPED}")  # Nothing went out.
        waiter: "queue.Queue[Union[dict, BaseException]]" = queue.Queue(maxsize=1)
        with self._lock:
            # Under the lock: _fail_pending sets the error before it clears the
            # waiters, so a waiter added here is either failed or never added.
            if self._reader_error is not None:
                raise McpError(str(self._reader_error))
            rid = self._next_id()
            self._pending[rid] = waiter
            try:
                self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, rid)
            except Exception:
                self._pending.pop(rid, None)
                raise
        stopped = McpError(f"MCP server '{self.name}': {STOPPED}")

        def stop() -> None:
            try:
                waiter.put_nowait(stopped)
            except queue.Full:
                pass  # The answer came first.

        try:
            detach = attach(stop)
        except RequestAborted:
            detach = _nothing  # attach() called stop() already.
        try:
            msg = waiter.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(rid, None)
            # Tell the server to stop, so a slow call does not keep working.
            self._cancel_request(rid, method, f"timeout waiting for {method}")
            raise reply_lost(method, McpTimeoutError(f"MCP server '{self.name}': timeout waiting for {method}"))
        finally:
            detach()
        with self._lock:
            self._pending.pop(rid, None)
        if msg is stopped:
            self._cancel_request(rid, method, STOPPED)
        if isinstance(msg, BaseException):
            # One reader error goes to each waiter, so each call gets its own copy.
            if isinstance(msg, _NotSentError):
                raise McpError(str(msg))
            raise reply_lost(method, type(msg)(str(msg)) if isinstance(msg, McpError) else McpError(str(msg)))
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
        result = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}},
                               timeout=timeout)
        # MCP returns {content: [{type, text|data}], isError?}
        return result
