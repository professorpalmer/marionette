from __future__ import annotations

"""MCP server manager: loads the user's mcp.json, starts servers lazily, and
aggregates their tools so the pilot can call any of them. Config lives at
~/.pmharness/mcp.json in the standard Claude/Cursor shape.

This is the "access other MCPs people wanna add" layer: github, aws, vercel,
browser-control (puppeteer), filesystem -- anything with an MCP server -- plus
arbitrary user-added entries.
"""

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import seal
from .mcp_client import StdioMcpClient, McpTool, McpError, McpRemoteError, McpTimeoutError, mcp_wire_tool_name, reply_lost
from .mcp_http_client import HttpMcpClient
from .secure_files import keep_unreadable, restrict_to_owner
from .diag import note as _diag
from pmharness.drivers.abort import is_aborted


def stdio_add_confirmation_error(*, name: str, command: str, confirm: bool):
    """The single rule for gating stdio MCP adds, shared by BOTH entry points.

    Adding a stdio server persists a command that Marionette then spawns as a
    local process. That must be a deliberate act, not a side effect of an
    otherwise-innocuous "add". Returns the refusal payload when confirmation is
    missing, else None.

    Both callers matter: the pilot tool path (via ``manage``) and the HTTP route
    (``/api/mcp/add``, used by the MCP pane). Enforcing this in only one of them
    would leave the other as a free bypass.
    """
    if not command or confirm:
        return None
    return {
        "ok": False,
        "name": name,
        "requires_confirmation": True,
        "error": (
            "adding a stdio MCP server ('command') executes a local process and "
            "therefore requires confirm=true. Re-issue with confirm=true to "
            "accept the configured stdio command, or use url=... for an "
            "HTTP/Docker server (no confirmation needed)."
        ),
    }
from .api.redaction import build_auth_failure_attribution

CONFIG_DIR = Path(os.path.expanduser("~/.pmharness"))
CONFIG_PATH = CONFIG_DIR / "mcp.json"

# Last tool-call receipts (not lifecycle health) live outside the repo under
# harness state. Never store arguments/results/secrets — only tool, ok, error, at.
_DEFAULT_INVOCATIONS_PATH = CONFIG_DIR / "state" / "mcp_invocations.json"
_MAX_INVOCATION_ERROR_CHARS = 200
_HIDDEN_ERROR = "The call failed. The error text is not kept, because encrypted sessions are set up."

BREAKER_THRESHOLD = 3
BREAKER_WINDOW_S = 60.0
BREAKER_OPEN_S = 60.0
# A stdio server that misses this many answers in a row is stuck: the breaker
# alone sent each half-open probe to the same stuck process.
RESTART_AFTER_TIMEOUTS = 2


def _prepend_note(out: dict, note: str) -> dict:
    """Copy of a tools/call result with *note* as its first text block."""
    content = out.get("content")
    blocks = list(content) if isinstance(content, list) else []
    return {**out, "content": [{"type": "text", "text": note}, *blocks]}


def lost_reply_text(manager: object, qualified: str, exc: BaseException) -> str:
    """What the pilot must know when a sent call got no usable answer, or "".

    A tool that the server names read-only is safe to call again. Idea from
    Hermes Agent (MIT, Nous Research).
    """
    if not (isinstance(exc, TimeoutError) or getattr(exc, "outcome_unknown", False) is True):
        return ""
    tool = (getattr(manager, "_tools", None) or {}).get(qualified)
    if getattr(tool, "read_only", False) is True:
        return ""
    return (
        "\nThe call was sent, but no usable answer came back. The tool may have "
        "done its work. Check the current state before you call it again."
    )


def _invocations_path() -> Path:
    state_dir = (os.environ.get("HARNESS_STATE_DIR") or "").strip()
    if state_dir:
        return Path(state_dir) / "mcp_invocations.json"
    return _DEFAULT_INVOCATIONS_PATH


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_lifecycle_error(error: str) -> str:
    """Secret-redact lifecycle health errors before ``_errors`` / status / manage."""
    from .api.redaction import redact_secret_text

    return redact_secret_text((error or "").strip().replace("\n", " "))


def _sanitize_invocation_error(error: str) -> str:
    """Bound + secret-redact receipt errors before memory/disk/API/UI.

    Uses the same token/key conventions as ``harness.api.redaction`` so
    Bearer/basic auth, sk-/ghp_/github_pat shapes, and generic key/token
    assignments never persist in invocation receipts.

    All sessions share the manager and the file, and a call does not say which
    session made it. An error often repeats the arguments, so a profile with
    encrypted sessions keeps no error text.
    """
    text = _sanitize_lifecycle_error(error)
    if text and seal.status()["configured"]:
        return _HIDDEN_ERROR
    if len(text) > _MAX_INVOCATION_ERROR_CHARS:
        return text[: _MAX_INVOCATION_ERROR_CHARS - 3].rstrip() + "..."
    return text

# A small seed catalog of common servers so the UI can offer one-click adds.
# command/args only; the user supplies env (tokens) when enabling.
CATALOG = {
    "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
               "env_hint": ["GITHUB_PERSONAL_ACCESS_TOKEN"],
               "desc": "GitHub repos, issues, PRs, code search"},
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "~"],
                   "env_hint": [], "desc": "Local filesystem read/write (scoped path)"},
    "puppeteer": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-puppeteer"],
                  "env_hint": [], "desc": "Browser control (navigate, click, screenshot)"},
    "aws": {"command": "uvx", "args": ["awslabs.core-mcp-server@latest"],
            "env_hint": ["AWS_PROFILE", "AWS_REGION"],
            "desc": "AWS (via awslabs MCP servers)"},
    "vercel": {"command": "npx", "args": ["-y", "@vercel/mcp-adapter"],
               "env_hint": ["VERCEL_TOKEN"], "desc": "Vercel deployments + projects"},
    "firecrawl": {"command": "npx", "args": ["-y", "firecrawl-mcp"],
                  "env_hint": ["FIRECRAWL_API_KEY"],
                  "desc": "Firecrawl web search/scrape (set FIRECRAWL_API_KEY)"},
}


def _revision_of(client) -> Optional[int]:
    """Tools revision of a client, or None when it does not count them."""
    rev = getattr(client, "tools_revision", None)
    value = getattr(rev, "value", None)
    return value if isinstance(value, int) else None


def _expand(server: dict) -> dict:
    out = dict(server)
    args = out.get("args") or []
    out["args"] = [os.path.expanduser(a) if isinstance(a, str) else a for a in args]
    return out


def _allowed_tool_names(server_cfg: dict) -> Optional[set]:
    """Return the per-server tool allowlist, or None when unrestricted.

    ``allowed_tools`` in mcp.json is an optional list of bare tool names
    (e.g. ``["search", "read_file"]``). Absent / null → all tools allowed.
    A non-list value fails closed (empty set).
    """
    if not isinstance(server_cfg, dict) or "allowed_tools" not in server_cfg:
        return None
    raw = server_cfg.get("allowed_tools")
    if raw is None:
        return None
    if not isinstance(raw, list):
        return set()
    return {str(x).strip() for x in raw if str(x).strip()}


def _filter_tools_by_allowlist(tools: List[McpTool], allowed: Optional[set]) -> List[McpTool]:
    if allowed is None:
        return list(tools)
    return [t for t in tools if t.name in allowed]


_REDACTED = "REDACTED"


def redact_mcp_secrets(value):
    """Return a deep copy of *value* with env/headers secret values redacted.

    Used for manage_mcp transcripts and any config dump that must not echo
    tokens from mcp.json into the chat history.
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in ("env", "headers") and isinstance(item, dict):
                out[key] = {k: _REDACTED for k in item}
            elif key in ("env", "headers") and item:
                out[key] = _REDACTED
            else:
                out[key] = redact_mcp_secrets(item)
        return out
    if isinstance(value, list):
        return [redact_mcp_secrets(item) for item in value]
    return value


class McpManager:
    def __init__(self, config_path: Optional[str] = None,
                 clock: Optional[Callable[[], float]] = None):
        self.config_path = Path(config_path) if config_path else CONFIG_PATH
        self._clock = clock or time.time
        # Per-server consecutive transport failures: count, failed_at, open_until.
        self._breakers: Dict[str, dict] = {}
        self._timeouts: Dict[str, int] = {}
        self._clients: Dict[str, StdioMcpClient] = {}
        self._tools: Dict[str, McpTool] = {}   # qualified name -> tool
        self._lock = threading.Lock()
        self._errors: Dict[str, str] = {}
        # Names the operator explicitly stopped (lazy-boot idle until cleared).
        self._operator_stopped = set()
        # Generation token per server: stop/refresh bumps it so an in-flight
        # refresh that finishes after a concurrent stop does not resurrect
        # a client the operator just halted.
        self._lifecycle_gen: Dict[str, int] = {}
        # Per-server tools revision seen before the last tools/list.
        self._listed_revision: Dict[str, int] = {}
        # Per-server last actual tool invocation (separate from lifecycle health).
        self._last_invocations: Dict[str, dict] = {}
        self._load_invocations()

    # ---- config -------------------------------------------------------------
    def load_config(self) -> Dict[str, dict]:
        """Native ``mcp.json`` servers only (never includes portable plugins)."""
        servers = self._read_config().get("mcpServers")
        return servers if isinstance(servers, dict) else {}

    def _read_config(self) -> dict:
        """The whole ``mcp.json`` document; {} when absent or not readable."""
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        except Exception as exc:
            _diag("mcp.config_unreadable", exc, msg=str(self.config_path))
            return {}
        return data if isinstance(data, dict) else {}

    def _portable_plugin_servers(self) -> Dict[str, dict]:
        """Enabled Agent Plugins v1 stdio servers (best-effort; never raises)."""
        try:
            from .plugin_registry import list_enabled_mcp_servers

            return dict(list_enabled_mcp_servers() or {})
        except Exception as exc:
            _diag("mcp.portable_plugins", exc)
            return {}

    def effective_config(self) -> Dict[str, dict]:
        """Native mcp.json plus enabled portable plugin servers.

        Portable ids that collide with a native server name are skipped so
        user-authored ``mcp.json`` always wins.
        """
        native = self.load_config()
        merged: Dict[str, dict] = dict(native)
        for name, server in self._portable_plugin_servers().items():
            if name in merged:
                continue
            merged[name] = server
        return merged

    def _write_config(self, data: dict) -> None:
        path = str(self.config_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        import tempfile
        keep_unreadable(path)
        tmp_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix="mcp_")
        try:
            with os.fdopen(tmp_fd, 'w', encoding='utf-8', newline='\n') as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, path)
            if not restrict_to_owner(path):
                _diag("secure_files.restrict_failed", msg=path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    def save_server(self, name: str, server: dict) -> None:
        """Raises ``ValueError`` for headers that no request can carry."""
        headers = server.get("headers")
        if headers is not None and not (isinstance(headers, dict) and all(
                re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key)
                and isinstance(value, str) and not re.search(r"[\0\r\n]|[^\0-\xff]", value)
                for key, value in headers.items())):
            raise ValueError("each header needs a name with no space and a value on one line, with no letters outside Latin-1")
        data = {**self._read_config(), "mcpServers": self.load_config()}
        data["mcpServers"][name] = server
        self._write_config(data)

    def remove_server(self, name: str) -> None:
        data = {**self._read_config(), "mcpServers": self.load_config()}
        if name in data["mcpServers"]:
            del data["mcpServers"][name]
            self._write_config(data)
        self.stop_server(name)
        with self._lock:
            # A server added later with this name is a new one, not a stopped one.
            self._operator_stopped.discard(name)
            if name in self._last_invocations:
                del self._last_invocations[name]
                self._persist_invocations_unlocked()

    # ---- invocation receipts ------------------------------------------------
    def _load_invocations(self) -> None:
        path = _invocations_path()
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        servers = data.get("servers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            return
        loaded: Dict[str, dict] = {}
        old_text = False
        for name, row in servers.items():
            if not isinstance(name, str) or not name.strip():
                continue
            if not isinstance(row, dict):
                continue
            tool = row.get("tool")
            if not isinstance(tool, str) or not tool.strip():
                continue
            ok = bool(row.get("ok"))
            error = _sanitize_invocation_error(str(row.get("error") or ""))
            old_text = old_text or (error == _HIDDEN_ERROR and row["error"] != error)
            at = row.get("at")
            if not isinstance(at, str) or not at.strip():
                continue
            # Ignore accidental secret/payload keys. Rebuild attribution from
            # the sanitized receipt error; persisted auth is untrusted.
            receipt = {
                "tool": tool.strip(),
                "ok": ok,
                "error": error if not ok else "",
                "at": at.strip(),
            }
            if not ok and isinstance(row.get("auth"), dict):
                status = row["auth"].get("http_status")
                if not isinstance(status, bool) and status in (401, 403):
                    auth = build_auth_failure_attribution(
                        "mcp_server", name.strip(), status, error,
                    )
                    if auth is not None:
                        receipt["auth"] = auth
            loaded[name.strip()] = receipt
        with self._lock:
            self._last_invocations = loaded
            if old_text:
                # The file is from before encryption was set up.
                self._persist_invocations_unlocked()

    def _persist_invocations_unlocked(self) -> None:
        """Best-effort write; never raise into the call path."""
        path = _invocations_path()
        payload = {"servers": dict(self._last_invocations)}
        try:
            os.makedirs(str(path.parent), exist_ok=True)
            import tempfile
            tmp_fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent), prefix="mcp_inv_",
            )
            try:
                with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(payload, f, indent=2)
                os.replace(tmp_path, str(path))
                if not restrict_to_owner(str(path)):
                    _diag("secure_files.restrict_failed", msg=str(path))
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
        except Exception as e:
            _diag("mcp.invocations_persist", e)

    def _record_invocation(self, server: str, tool: str, *, ok: bool, error: str = "") -> None:
        """Record a bounded receipt and classify clear auth failures safely."""
        server = (server or "").strip()
        tool = (tool or "").strip()
        if not server or not tool:
            return
        original_error = error
        sanitized_error = "" if ok else _sanitize_invocation_error(original_error)
        row = {
            "tool": tool,
            "ok": bool(ok),
            "error": sanitized_error,
            "at": _utc_now_iso(),
        }
        if not ok:
            auth = build_auth_failure_attribution(
                "mcp_server", server, None, original_error,
            )
            if auth is not None:
                if sanitized_error == _HIDDEN_ERROR:
                    auth["summary"] = _HIDDEN_ERROR
                row["auth"] = auth
        with self._lock:
            self._last_invocations[server] = row
            self._persist_invocations_unlocked()

    # ---- lifecycle ----------------------------------------------------------
    def start_server(
        self,
        name: str,
        server: Optional[dict] = None,
        *,
        expect_gen: Optional[int] = None,
    ) -> List[McpTool]:
        """Start one MCP server.

        The manager lock only covers map mutations (clients/tools/errors).
        ``client.start()`` / ``list_tools()`` run outside the lock so stop /
        call / status are not head-of-line blocked on a slow handshake.

        ``expect_gen`` (used by ``refresh_server``) rejects the install when a
        concurrent ``stop_server`` bumped the lifecycle generation mid-handshake.
        """
        with self._lock:
            gen_now = self._lifecycle_gen.get(name, 0)
            if expect_gen is not None and gen_now != expect_gen:
                raise McpError(f"MCP server '{name}' start superseded by stop/refresh")
            existing = self._clients.get(name)
            if existing is not None and existing.alive:
                return [t for t in self._tools.values() if t.server == name]
            # Drop a dead client so a later start (or Refresh) can reconnect
            # after Docker/HTTP came back online.
            if existing is not None:
                try:
                    existing.stop()
                except Exception:
                    pass
                self._clients.pop(name, None)
                for q in [q for q, t in self._tools.items() if t.server == name]:
                    del self._tools[q]
            cfg = _expand(server or self.effective_config().get(name, {}))
            gen_at_start = self._lifecycle_gen.get(name, 0)

        if cfg.get("url"):
            client = HttpMcpClient(name=name, url=cfg["url"], headers=cfg.get("headers"))
        elif cfg.get("command"):
            client = StdioMcpClient(
                name=name, command=cfg["command"], args=cfg.get("args"),
                env=cfg.get("env"), cwd=cfg.get("cwd"))
        else:
            raise McpError(f"MCP server '{name}' needs a 'command' (stdio) or 'url' (http)")
        try:
            client.start()
            # Read before the list so a change during it causes one more refresh.
            listed_rev = _revision_of(client)
            tools = _filter_tools_by_allowlist(
                client.list_tools(), _allowed_tool_names(cfg)
            )
        except McpError as e:
            with self._lock:
                # Redact before store so status()/GET /api/mcp never echo secrets.
                self._errors[name] = _sanitize_lifecycle_error(str(e))
            try:
                client.stop()
            except Exception:
                pass
            raise

        with self._lock:
            required = expect_gen if expect_gen is not None else gen_at_start
            # Concurrent stop/refresh bumped the generation — do not resurrect.
            if self._lifecycle_gen.get(name, 0) != required:
                try:
                    client.stop()
                except Exception:
                    pass
                raise McpError(f"MCP server '{name}' start superseded by stop/refresh")
            self._clients[name] = client
            if listed_rev is not None:
                self._listed_revision[name] = listed_rev
            self._errors.pop(name, None)
            self._operator_stopped.discard(name)
            for t in tools:
                self._tools[t.qualified] = t
            return list(tools)

    def stop_server(self, name: str) -> None:
        with self._lock:
            self._lifecycle_gen[name] = self._lifecycle_gen.get(name, 0) + 1
            self._operator_stopped.add(name)
            c = self._clients.pop(name, None)
            for q in [q for q, t in self._tools.items() if t.server == name]:
                del self._tools[q]
            self._errors.pop(name, None)
        if c:
            c.stop()

    def refresh_server(self, name: str) -> List[McpTool]:
        """Force reconnect: stop (clear client/tools/error) then start again.

        Used by the State MCP Refresh button so Docker/HTTP servers that were
        unreachable at first start can be re-probed without app restart.

        Bumps a per-server generation under the lock so a concurrent
        ``stop_server`` cannot leave a late ``start_server`` resurrecting the
        client after the operator halted it.
        """
        name = (name or "").strip()
        if not name:
            raise McpError("refresh requires a server name")
        if name not in self.effective_config():
            raise McpError(f"unknown MCP server '{name}'")
        with self._lock:
            self._lifecycle_gen[name] = self._lifecycle_gen.get(name, 0) + 1
            refresh_gen = self._lifecycle_gen[name]
            self._breakers.pop(name, None)
            c = self._clients.pop(name, None)
            for q in [q for q, t in self._tools.items() if t.server == name]:
                del self._tools[q]
            self._errors.pop(name, None)
        if c:
            try:
                c.stop()
            except Exception:
                pass
        return self.start_server(name, expect_gen=refresh_gen)

    def start_all(self) -> Dict[str, object]:
        """Start every configured server; return {name: tool_count | error_str}.

        Explicit operator path (manage_mcp / Settings). Boot uses lazy connect
        instead — see ``ensure_server`` and ``boot_mcp_servers``.
        """
        report: Dict[str, object] = {}
        for name in self.effective_config():
            try:
                tools = self.start_server(name)
                report[name] = len(tools)
            except McpError as e:
                report[name] = f"error: {_sanitize_lifecycle_error(str(e))}"
        return report

    def ensure_server(self, name: str) -> List[McpTool]:
        """Start ``name`` only if it is not already alive; return its tools."""
        name = (name or "").strip()
        if not name:
            raise McpError("ensure_server requires a server name")
        with self._lock:
            existing = self._clients.get(name)
            if existing is not None and existing.alive:
                return [t for t in self._tools.values() if t.server == name]
        return self.start_server(name)

    def manage(
        self,
        action: str,
        *,
        name: str = "",
        url: str = "",
        command: str = "",
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        confirm: bool = False,
    ) -> dict:
        """Pilot-facing add/start/stop/remove/list for MCP servers.

        For Docker / streamable-HTTP servers prefer ``url`` only (secrets stay
        in the container env, not mcp.json).

        ``confirm`` must be True to add a stdio server (``command``): that add
        spawns a local process, so it is gated rather than performed as a silent
        side effect. HTTP/Docker adds (``url``) need no confirmation.
        """
        action = (action or "").strip().lower()
        name = (name or "").strip()
        if action == "list":
            return {"ok": True, "servers": self.status()}
        if action == "add":
            if not name:
                return {"ok": False, "error": "manage_mcp add requires name"}
            url = (url or "").strip()
            command = (command or "").strip()
            if not url and not command:
                return {
                    "ok": False,
                    "error": "manage_mcp add requires url (HTTP/Docker) or command (stdio)",
                }
            refusal = stdio_add_confirmation_error(
                name=name, command=command, confirm=confirm,
            )
            if refusal is not None:
                return refusal
            server: dict = {}
            if url:
                server["url"] = url
            else:
                server["command"] = command
                if args:
                    server["args"] = list(args)
                if env:
                    server["env"] = dict(env)
            if command:
                from .diag import note as _diag_note
                _diag_note(
                    "mcp.stdio_add",
                    msg=f"{name}: {command} {' '.join(args or [])}".strip(),
                )
            self.save_server(name, server)
            try:
                tools = self.start_server(name)
                return {
                    "ok": True,
                    "name": name,
                    "transport": "http" if url else "stdio",
                    "tools": len(tools),
                    "hint": "Visible under State → MCP. Call tools via call_mcp.",
                }
            except Exception as e:
                return {
                    "ok": False,
                    "name": name,
                    "error": _sanitize_lifecycle_error(str(e)),
                    "saved": True,
                    "hint": "Saved to mcp.json but start failed; fix the URL/command and manage_mcp start.",
                }
        if action == "start":
            if not name:
                return {"ok": False, "error": "manage_mcp start requires name"}
            try:
                tools = self.start_server(name)
                return {"ok": True, "name": name, "tools": len(tools)}
            except Exception as e:
                return {
                    "ok": False,
                    "name": name,
                    "error": _sanitize_lifecycle_error(str(e)),
                }
        if action == "stop":
            if not name:
                return {"ok": False, "error": "manage_mcp stop requires name"}
            self.stop_server(name)
            return {"ok": True, "name": name, "stopped": True}
        if action == "refresh":
            if not name:
                return {"ok": False, "error": "manage_mcp refresh requires name"}
            try:
                tools = self.refresh_server(name)
                return {"ok": True, "name": name, "tools": len(tools), "refreshed": True}
            except Exception as e:
                return {
                    "ok": False,
                    "name": name,
                    "error": _sanitize_lifecycle_error(str(e)),
                }
        if action == "remove":
            if not name:
                return {"ok": False, "error": "manage_mcp remove requires name"}
            self.remove_server(name)
            return {"ok": True, "name": name, "removed": True}
        return {
            "ok": False,
            "error": f"unknown manage_mcp action {action!r} (list|add|start|stop|refresh|remove)",
        }

    def stop_all(self) -> None:
        for name in list(self._clients):
            self.stop_server(name)

    # ---- tools --------------------------------------------------------------
    def tools(self) -> List[McpTool]:
        return list(self._tools.values())

    def status(self) -> List[dict]:
        """Per-server running flag + tool count for Settings / manage_mcp list.

        Tool count matches ``discovered_tools()``: only alive clients. A
        dead-but-not-stopped client can still hold cached tool rows in
        ``_tools``; reporting those as ``tools: N`` with ``running: false``
        mismatched the alive-only tools list on GET /api/mcp.
        """
        cfg = self.effective_config()
        with self._lock:
            clients = dict(self._clients)
            tools = list(self._tools.values())
            errors = dict(self._errors)
            operator_stopped = set(self._operator_stopped)
            invocations = {k: dict(v) for k, v in self._last_invocations.items()}
        out = []
        for name, server in cfg.items():
            client = clients.get(name)
            alive = client is not None and client.alive
            err = errors.get(name, "")
            if alive:
                lifecycle = "running"
            elif err:
                lifecycle = "error"
            elif name in operator_stopped:
                lifecycle = "stopped"
            else:
                lifecycle = "idle"
            ntools = (
                sum(1 for t in tools if t.server == name)
                if alive
                else 0
            )
            allowed = _allowed_tool_names(server)
            row = {
                "name": name, "command": server.get("command", "") or server.get("url", ""),
                "transport": "http" if server.get("url") else "stdio",
                "running": alive, "lifecycle": lifecycle, "tools": ntools,
                "error": err,
            }
            last = invocations.get(name)
            if last:
                # Lifecycle health (running/error/tools) stays separate from the
                # last actual tool call receipt.
                row["last_invocation"] = last
            if allowed is not None:
                row["allowed_tools"] = sorted(allowed)
            out.append(row)
        return out

    def _reject_if_disallowed(self, server: str, tool_name: str) -> None:
        cfg = self.load_config().get(server) or {}
        allowed = _allowed_tool_names(cfg)
        if allowed is None:
            return
        if tool_name not in allowed and tool_name not in {mcp_wire_tool_name(server, n) for n in allowed}:
            raise McpError(
                f"MCP tool '{server}.{tool_name}' is not on the server allowlist"
            )

    # ---- circuit breaker ----------------------------------------------------
    def _breaker_check(self, server: str) -> None:
        with self._lock:
            b = self._breakers.get(server)
            if not b or b.get("open_until") is None:
                return
            if self._clock() < b["open_until"]:
                until = datetime.fromtimestamp(b["open_until"], timezone.utc)
                raise McpError(
                    f"MCP server '{server}' failed {b['count']} times in a row; "
                    f"calls to it pause until {until.strftime('%H:%M:%S')} UTC. "
                    "Do not retry this server now."
                )
            # Half-open: let calls probe; the next failure reopens at once.
            b["open_until"] = None
            b["half_open"] = True

    def _breaker_failure(self, server: str) -> None:
        if is_aborted():
            return  # The user stopped the call. The server did not fail.
        now = self._clock()
        with self._lock:
            b = self._breakers.setdefault(server, {"count": 0, "failed_at": []})
            if b.get("half_open"):
                b["count"] += 1
                b["half_open"] = False
                b["open_until"] = now + BREAKER_OPEN_S
                return
            b["failed_at"] = [t for t in b["failed_at"] if now - t <= BREAKER_WINDOW_S] + [now]
            b["count"] = len(b["failed_at"])
            if b["count"] >= BREAKER_THRESHOLD:
                b["open_until"] = now + BREAKER_OPEN_S

    def _breaker_success(self, server: str) -> None:
        with self._lock:
            self._breakers.pop(server, None)
            self._timeouts.pop(server, None)

    def _retire_if_stuck(self, server: str, client: object) -> bool:
        """Stop a stdio server after repeated timeouts. True when it was stopped.

        The tools stay cached, so the next call starts the server again through
        the lazy ``ensure_server`` path.
        """
        if not isinstance(client, StdioMcpClient):
            return False
        with self._lock:
            count = self._timeouts.get(server, 0) + 1
            if count < RESTART_AFTER_TIMEOUTS:
                self._timeouts[server] = count
                return False
            self._timeouts.pop(server, None)
            if self._clients.get(server) is not client:
                return False
            self._clients.pop(server, None)
        try:
            client.stop()
        except Exception:
            pass
        return True

    def call(self, qualified: str, arguments: dict) -> dict:
        """Invoke a qualified MCP tool and record a per-server last_invocation.

        Receipts capture only ``{tool, ok, error, at}`` — never arguments or
        results. Lifecycle health (running/error/tool count) is unchanged.
        """
        server = ""
        tool_name = ""
        cached = self._tools.get(qualified)
        if cached:
            server, tool_name = cached.server, cached.name
        elif isinstance(qualified, str) and "." in qualified:
            server, tool_name = qualified.split(".", 1)

        try:
            if not (server and tool_name):
                raise McpError(f"unknown MCP tool '{qualified}'")
            self._reject_if_disallowed(server, tool_name)
            self._breaker_check(server)
            client = self._clients.get(server)
            # Reconnect a dead client, or lazily start a configured server
            # whose tools are not yet cached.
            if (not client or not client.alive) and (
                cached is not None or server in self.effective_config()
            ):
                try:
                    self.ensure_server(server)
                except McpError:
                    self._breaker_failure(server)
                    raise
                client = self._clients.get(server)
                if cached is None and qualified in self._tools:
                    # The name in the call can be the wire form of the real name.
                    cached = self._tools[qualified]
                    tool_name = cached.name
                    self._reject_if_disallowed(server, tool_name)
            if not client or not client.alive:
                raise McpError(f"unknown MCP tool '{qualified}'")
            from .tool_discovery import coerce_mcp_arguments
            tool = cached or self._tools.get(f"{server}.{tool_name}")
            send_args, coerced = coerce_mcp_arguments(
                tool.input_schema if tool else None, arguments,
            )
            try:
                out = client.call_tool(tool_name, send_args)
            except McpRemoteError as exc:
                # A 408 or 429 answer is not a working server: it counts
                # toward the breaker, so a rate-limited server opens it.
                if getattr(exc, "transient", False):
                    self._breaker_failure(server)
                else:
                    self._breaker_success(server)
                raise
            except McpTimeoutError as exc:
                self._breaker_failure(server)
                if self._retire_if_stuck(server, client):
                    raise reply_lost("tools/call", McpTimeoutError(
                        f"{exc}. The server missed {RESTART_AFTER_TIMEOUTS} answers in a row, "
                        "so it was stopped. The next call starts it again."
                    )) from exc
                raise
            except McpError:
                self._breaker_failure(server)
                raise
            self._breaker_success(server)
            if isinstance(out, dict) and out.get("isError") is True:
                out = _prepend_note(out, (
                    f"MCP server '{server}' answered and rejected this call "
                    "(isError). The server is up: check your arguments against "
                    "the tool schema before you call it again."
                ))
            if coerced and isinstance(out, dict):
                out = _prepend_note(out, (
                    "Note: Marionette converted arguments to match the tool "
                    f"schema: {', '.join(coerced)}. Send that shape next time."
                ))
            self._record_invocation(server, tool_name, ok=True)
            return out
        except Exception as e:
            if server and tool_name:
                self._record_invocation(server, tool_name, ok=False, error=str(e))
            raise

    def refresh_changed_tools(self) -> bool:
        """Re-list each server that sent tools/list_changed since its last list.

        Call only at a step boundary, never during a provider call. Many
        notifications give one tools/list. A failed list keeps the old tools.
        Returns True when the cached tool set changed.
        """
        with self._lock:
            due = []
            for name, client in self._clients.items():
                rev = _revision_of(client)
                if rev is None or rev == self._listed_revision.get(name, rev):
                    continue
                if client.alive:
                    due.append((name, client, rev, self._lifecycle_gen.get(name, 0)))
        changed = False
        for name, client, rev, gen in due:
            try:
                self._breaker_check(name)
            except McpError:
                continue  # Breaker is open. Try again at a later step.
            try:
                tools = _filter_tools_by_allowlist(
                    client.list_tools(),
                    _allowed_tool_names(self.effective_config().get(name, {})),
                )
            except McpRemoteError as e:
                # The server answered with an error. Wait for its next notification.
                _diag("mcp.list_changed_refresh", e)
                with self._lock:
                    if self._lifecycle_gen.get(name, 0) == gen:
                        self._listed_revision[name] = rev
                continue
            except McpError as e:
                # Transport failure counts toward the breaker. Retry next step.
                _diag("mcp.list_changed_refresh", e)
                self._breaker_failure(name)
                continue
            self._breaker_success(name)
            with self._lock:
                # A stop or refresh during the list owns this server now.
                if (
                    self._lifecycle_gen.get(name, 0) != gen
                    or self._clients.get(name) is not client
                ):
                    continue
                self._listed_revision[name] = rev
                old = [q for q, t in self._tools.items() if t.server == name]
                before = [self._tools[q] for q in old]
                for q in old:
                    del self._tools[q]
                for t in tools:
                    self._tools[t.qualified] = t
                if before != list(tools):
                    changed = True
        return changed

    def discovered_tools(self) -> List[McpTool]:
        """Return tools for currently connected (alive) servers."""
        with self._lock:
            alive_servers = {name for name, client in self._clients.items() if client.alive}
            return [t for t in self._tools.values() if t.server in alive_servers]

