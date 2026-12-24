from __future__ import annotations

"""Cursor Agent CLI pilot driver (plan-credit burn via `agent login`).

Spawns the local Cursor Agent CLI (`agent` / `cursor-agent`) in non-interactive
`--print` mode and parses NDJSON `stream-json` events into DriverResponse +
streaming callbacks. Auth is the CLI session store and/or ``CURSOR_API_KEY``
(the Agent CLI reads that env itself). Not CredentialPool bearer rotate.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

from .abort import RequestAborted
from .base import SYSTEM_PROMPT, DriverResponse
from .cli_process import current_turn_text, end_tree, group_kwargs, owned
from .cursor_identity import (
    IDENTITY_MISMATCH,
    cursor_identity_mismatch_message,
    cursor_identity_status,
)
from .metering import metered

# CreateProcess cmdline budget is ~32k. We spawn node+index.js directly
# (no agent.cmd→PowerShell), so short prompts stay on argv. Only spill to a
# temp file when the packed transcript exceeds this budget — never blanket
# on win32 (that made every turn a "read this huge file" tool chase).
_SAFE_ARGV_PROMPT_MAX = 18_000
# Room for the note about the spill file beside the message.
_INLINE_MESSAGE_MAX = 16_000
_VERSION_DIR_RE = re.compile(
    r"^\d{4}\.\d{1,2}\.\d{1,2}(-\d{2}-\d{2}-\d{2})?-[a-f0-9]+$"
)

# Default curated ids when `agent models` is unavailable. Prefer current plan
# slugs (Composer 2.5 / Grok 4.6 / …); keep a few legacy aliases for tests.
# Omit Cursor's ``auto`` router — Marionette already picks the pilot; nesting
# another router fights that and hides which model actually ran.
DEFAULT_CURSOR_CLI_MODELS = (
    "composer-2.5",
    "composer-2.5-fast",
    "cursor-grok-4.6-high",
    "cursor-grok-4.6-high-fast",
    "cursor-grok-4.6-medium",
    "cursor-grok-4.6-low",
    "cursor-grok-4.5-high",
    "cursor-grok-4.5-high-fast",
    "cursor-grok-4.5-medium",
    "cursor-grok-4.5-low",
    # Everyday frontier (near-Fable); Agent CLI ids match `agent models`.
    "claude-opus-5-high",
    "claude-opus-5-high-fast",
    "claude-opus-5-thinking-high",
    "claude-opus-5-thinking-high-fast",
    "claude-opus-4-8-thinking-high",
    "claude-opus-4-8-high",
    "gpt-5.5-high",
    "gpt-5.6-sol-medium",
    "gpt-5.4-high",
    "claude-4.5-sonnet-thinking",
    "claude-4.5-sonnet",
    "sonnet-4",
    "sonnet-4-thinking",
    "gpt-5",
    "composer-1",
)

INSTALL_HINT = (
    "Install the Cursor Agent CLI (`agent`), then Sign in with your Cursor account. "
    "See https://cursor.com/docs/cli/overview"
)

# Cursor Agent already loads workspace skills/rules from cwd. Never re-ship
# Marionette's frozen system (skills + MCP schemas + pilot tool docs) — that
# alone forced a temp-file spill on turn 1 and made the agent grep its own
# prompt. Keep a short kernel contract instead.
_CURSOR_CLI_KERNEL_SYSTEM = """You are Marionette's pilot via the Cursor Agent CLI (plan credits).

Identity / small talk: answer in one or two sentences. Do not open tools.

HOST MODE CONTRACT (Marionette UI — not Cursor IDE chrome):
- Marionette owns Autopilot and Plan controls in this product. Never tell the
  user to "switch to Agent mode", click Plan/Agent, or change Cursor IDE modes.
- Never ask the user to click disabled Marionette Plan/Autopilot chrome.
- When execution is authorized and tools/MCP are available, use them directly.
- For validation-only questions, answer or validate directly — do not offer a
  fake mode transition or pretend a different host mode is required.

Code / context (in this order — do not Grep/Glob-crawl the tree first):
1. If this system prompt already contains "CODEGRAPH HAS ALREADY BEEN QUERIED"
   or "WIKI HAS ALREADY BEEN QUERIED", USE those blocks as primary evidence.
2. Prefer MCP for CodeGraph/wiki only (auto-approved in this session):
   - puppetmaster_codegraph_search / puppetmaster_codegraph_context
   - wiki: query_wiki / search_wiki (portable-llm-wiki MCP)
3. NEVER call puppetmaster_start_* / start_implement / start_cursor_swarm via
   MCP. Those jobs bypass Marionette's Swarm Tracker (no swarm_pending /
   local register) and look like "All swarm jobs cleared".
4. Prefer answering a focused audit from CodeGraph/wiki + reads. Only fan out
   a multi-role swarm when the ask is broad ("audit the whole platform") AND
   the user will watch Swarm Tracker. Then Shell (Marionette puts its venv
   python first on PATH — do not hunt for another interpreter):
   python -m puppetmaster swarm "<goal>" --cwd "<workspace>"
   If that returns "invalid choice: swarm", use:
   python -m puppetmaster run "<goal>" --workers explore audit review
   (detaches / prints job_id; CLI durable store merges into the tracker).
5. CodeGraph shell fallback if MCP is missing:
   python -m puppetmaster codegraph search '<query>'
   python -m puppetmaster codegraph context '<task>' --max-nodes 15 --format markdown
Use Grep only for plain-text/config/log strings CodeGraph cannot see.

Do not spend the turn debating swarm verbs / tracker rules. Do not claim a
swarm/audit succeeded when you only have routing/verification plumbing and
no FINDING/RISK/DECISION content.

Your user message is already in this prompt. Never treat OS temp files
(pmh-cursor-cli-*.txt or similar) as codebase tasks — do not read/grep them,
except the one file this prompt names for the rest of a long message.
"""


def _agent_child_env() -> dict:
    """Env for the Agent CLI child — put Marionette's python ahead of PATH.

    Cursor Agent Shell tools inherit this env. Without the harness venv first,
    ``python -m puppetmaster swarm`` resolves to a stale system install that
    predates the ``swarm`` verb (invalid choice) and the pilot thrash-loops.

    The Agent CLI gets its own key and no other credential of Marionette.
    ``HARNESS_CHILD_ENV_PASS`` keeps more names.
    """
    from harness.child_env import model_child_env

    env = model_child_env()
    # Settings may store a pasted Cursor key on CURSOR_CLI_LOGIN (dummy name).
    # The Agent CLI only reads CURSOR_API_KEY / `agent login` — forward it.
    login = (os.environ.get("CURSOR_CLI_LOGIN") or "").strip()
    key = (os.environ.get("CURSOR_API_KEY") or "").strip() or (
        "" if _cursor_cli_login_is_sentinel(login) else login)
    if key:
        env["CURSOR_API_KEY"] = key
    # The folder of the venv python, not of the interpreter that its symlink
    # points to: only the venv folder has the harness packages and scripts.
    scripts = os.path.dirname(os.path.abspath(sys.executable))
    if not scripts:
        return env
    path = env.get("PATH") or env.get("Path") or ""
    parts = [p for p in path.split(os.pathsep) if p]
    if scripts in parts:
        parts = [scripts] + [p for p in parts if p != scripts]
    else:
        parts = [scripts] + parts
    env["PATH"] = os.pathsep.join(parts)
    # Pin the interpreter Agent shells should prefer when they expand `python`.
    env.setdefault("HARNESS_PYTHON", sys.executable)
    # Hard-refuse Puppetmaster MCP start_*/implement verbs in Agent grandchildren
    # (prompt-only bans are not enough — Agent calls MCP directly). Shell swarm
    # + cli_job_merge remain the trackable path. Puppetmaster reads this flag.
    env["MARIONETTE_TRACKABLE_SWARMS"] = "1"
    return env


def resolve_cursor_execution_mode(*, plan: bool = False, explicit: str | None = None) -> str:
    """Map Marionette host authority onto Cursor CLI/ACP ``--mode`` / set_mode.

    Priority (highest first):
    1. ``HARNESS_CURSOR_CLI_MODE`` env override
    2. Constructor ``explicit`` mode (sticky raw override)
    3. Per-turn Marionette mapping — Plan → ``ask``, Autopilot → ``agent``

    ``agent`` is Marionette's Autopilot name. Current Agent CLI (2026.08+)
    only accepts ``--mode plan|ask``; Autopilot is the default when the flag
    is omitted. Use :func:`cursor_cli_mode_flags` for print-CLI argv.
    """
    env = (os.environ.get("HARNESS_CURSOR_CLI_MODE") or "").strip()
    if env:
        return env
    if explicit is not None:
        override = str(explicit).strip()
        if override:
            return override
    return "ask" if plan else "agent"


def cursor_cli_mode_flags(mode: str | None) -> list[str]:
    """``--mode`` argv for the print CLI. Omit Autopilot/agent (the default).

    Passing ``--mode agent`` exits immediately:
    ``argument 'agent' is invalid. Allowed choices are plan, ask.``
    """
    raw = (mode or "").strip().lower()
    if not raw or raw in ("agent", "default"):
        return []
    return ["--mode", raw]


def _cursor_cli_login_is_sentinel(value: str) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes")


def resolve_agent_binary() -> Optional[str]:
    """Locate the Cursor Agent CLI binary (`agent` preferred over `cursor-agent`)."""
    for name in ("agent", "cursor-agent"):
        found = shutil.which(name)
        if found:
            return found
    home = Path.home()
    # Official Windows install lands shims under %LOCALAPPDATA%\cursor-agent
    # (agent.cmd / agent.ps1), not necessarily on PATH for already-running
    # Electron/harness processes.
    win_dir = home / "AppData" / "Local" / "cursor-agent"
    candidates = [
        home / ".local" / "bin" / "agent",
        home / ".local" / "bin" / "cursor-agent",
        win_dir / "agent.exe",
        win_dir / "agent.cmd",
        win_dir / "agent.CMD",
        win_dir / "cursor-agent.exe",
        win_dir / "cursor-agent.cmd",
        win_dir / "cursor-agent.CMD",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _latest_cursor_agent_version_dir(root: Path) -> Optional[Path]:
    versions = root / "versions"
    if not versions.is_dir():
        return None
    best: Optional[Tuple[int, Path]] = None
    for child in versions.iterdir():
        if not child.is_dir() or not _VERSION_DIR_RE.match(child.name):
            continue
        date_part = child.name.split("-")[0]
        bits = date_part.split(".")
        if len(bits) != 3:
            continue
        try:
            key = int(bits[0]) * 10000 + int(bits[1]) * 100 + int(bits[2])
        except ValueError:
            continue
        if best is None or key > best[0]:
            best = (key, child)
    return best[1] if best else None


def keychain_missing_reason(env: Optional[dict] = None) -> Optional[str]:
    """Why the Agent CLI must not start under this HOME, or None when it may.

    On macOS the CLI stores its login ("cursor-user") in the login keychain
    under HOME. A HOME with no Library/Keychains (a test or probe home) makes
    macOS show a modal "Keychain Not Found" dialog on the user's screen.
    """
    if sys.platform != "darwin":
        return None
    home = (env if env is not None else os.environ).get("HOME") or os.path.expanduser("~")
    if os.path.isdir(os.path.join(home, "Library", "Keychains")):
        return None
    return (
        f"Cursor Agent CLI not started: HOME {home!r} has no Library/Keychains, "
        "so macOS cannot keep the Cursor login there."
    )


def resolve_agent_exec(binary: Optional[str] = None) -> List[str]:
    """Argv prefix to launch the Agent CLI without cmd.exe/PowerShell shims.

    On Windows, ``agent.cmd`` re-invokes PowerShell and inherits an ~8191-char
    limit (WinError 206 on long chat prompts). Prefer ``node.exe index.js``
    from the versioned install when present.
    """
    bin_path = binary or resolve_agent_binary()
    if not bin_path:
        return []
    p = Path(bin_path)
    # Already a direct executable / script entry.
    if p.suffix.lower() in (".exe", ".js") and p.is_file():
        return [str(p)]

    # agent.cmd / agent.ps1 live next to versions/<ver>/{node.exe,index.js}
    root = p.parent
    ver = _latest_cursor_agent_version_dir(root)
    if ver is not None:
        node = ver / "node.exe"
        index = ver / "index.js"
        if node.is_file() and index.is_file():
            return [str(node), str(index)]

    return [str(p)]


def _prompt_via_temp_file(prompt: str, message: str) -> Tuple[str, Optional[str]]:
    """Spill oversized transcript to a UTF-8 temp file; keep the ask on argv.

    Argv carries the whole user *message* plus a hard rule: do not tool-read
    the spill file. Asking the model to "read the UTF-8 file" made Cursor Agent
    grep/chunk its own prompt for 40s on trivial questions. Only a message that
    does not fit on argv is read from the file: its end would be lost.
    """
    fd, path = tempfile.mkstemp(prefix="pmh-cursor-cli-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(prompt)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    # Forward slashes avoid quoting pain on Windows argv.
    path_arg = path.replace("\\", "/")
    if len(message) > _INLINE_MESSAGE_MAX:
        return (
            f"{message[:4_000]}\n…[continued in the file]\n\n"
            f"[Marionette] The user message above is only the start: the whole "
            f"message does not fit on a command line. It is the last part of "
            f"{path_arg} (UTF-8). Read that file to its end first, then answer "
            f"the whole message. Do not modify or delete the file."
        ), path
    pointer = (
        f"{message}\n\n"
        f"[Marionette] Prior system+transcript for this turn is already written "
        f"to {path_arg} (UTF-8). Answer the user message above immediately. "
        f"Do NOT use read/grep/search/shell tools on that path — it is not a "
        f"codebase file. Only mentally use that background if the question "
        f"needs earlier turns. Do not modify or delete the file."
    )
    return pointer, path


def _assistant_text(event: dict) -> str:
    message = event.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
        elif isinstance(block, str):
            parts.append(block)
    return "".join(parts)


def _is_partial_assistant_delta(event: dict) -> bool:
    """With --stream-partial-output, only timestamped deltas (no model_call_id)
    carry new text. Buffered flushes and final full-message events are skipped
    to avoid duplicating tokens into on_delta / accumulated text."""
    if event.get("type") != "assistant":
        return False
    if "timestamp_ms" not in event:
        return False
    if "model_call_id" in event:
        return False
    return True


# Wrapper keys that are not the real tool name (nested name lives in payload).
_GENERIC_TOOL_KEYS = frozenset({"tool", "function", "toolcall", "tool_call", "call"})


def humanize_cursor_tool_name(raw: str) -> str:
    """Turn Cursor stream/ACP names into UI-friendly kinds.

    ``readToolCall`` / ``ShellToolCall`` → ``read`` / ``shell``;
    bare ``tool`` / empty → ``\"\"`` so callers can fall back.
    """
    s = (raw or "").strip()
    if not s:
        return ""
    low = s.lower().replace("-", "_")
    if low in ("tool", "function", "unknown", "other", "tool_call", "toolcall"):
        return ""
    if s.endswith("ToolCall"):
        s = s[: -len("ToolCall")]
    elif s.endswith("_tool_call"):
        s = s[: -len("_tool_call")]
    # camelCase → snake_case for row-label maps (readFile → read_file).
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    out = spaced.replace("-", "_").replace(" ", "_").strip("_").lower()
    return out


def goal_from_tool_args(args: dict) -> str:
    """Pick a scannable path/command/query from Cursor tool args."""
    if not isinstance(args, dict):
        return ""
    for key in (
        "path",
        "targetDirectory",
        "target_directory",
        "command",
        "pattern",
        "query",
        "url",
        "glob",
        "globPattern",
        "glob_pattern",
        "file_path",
        "filePath",
    ):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list) and val:
            first = val[0]
            if isinstance(first, str) and first.strip():
                return first.strip()
    return ""


def _tool_call_name_and_args(tool_call: dict) -> tuple[str, dict]:
    if not isinstance(tool_call, dict):
        return ("unknown", {})
    for key, payload in tool_call.items():
        if isinstance(payload, dict):
            args = payload.get("args")
            if not isinstance(args, dict):
                args = {k: v for k, v in payload.items() if k != "result"}
            name = str(key)
            if name.lower().replace("-", "_") in _GENERIC_TOOL_KEYS:
                nested = (
                    payload.get("name")
                    or payload.get("toolName")
                    or payload.get("tool_name")
                    or (args.get("name") if isinstance(args, dict) else None)
                )
                if nested:
                    name = str(nested)
            return (name, args if isinstance(args, dict) else {})
    return ("unknown", {})


def _canonicalize_tool_kind(kind: str) -> str:
    """Map Cursor ACP/stream kinds onto Marionette row families."""
    k = (kind or "").strip().lower().replace("-", "_")
    if k in ("execute", "shell", "bash"):
        return "run_command"
    if k == "read":
        return "read_file"
    if k == "write":
        return "write_file"
    if k == "edit":
        return "edit_file"
    if k == "fetch":
        return "web_fetch"
    if k in ("mcp", "mcp_tool", "call_mcp"):
        return "call_mcp"
    if k in ("get_mcp_tools", "list_mcp_resources", "read_mcp_resource", "mcp_auth"):
        return k
    return kind


def _mcp_goal_from_args(args: dict) -> str:
    """Build ``server/tool`` (or just tool) for Cursor ``mcpToolCall`` args."""
    if not isinstance(args, dict):
        return ""
    tool = (
        args.get("toolName")
        or args.get("tool_name")
        or args.get("name")
        or args.get("tool")
    )
    server = (
        args.get("serverIdentifier")
        or args.get("providerIdentifier")
        or args.get("serverName")
        or args.get("server_name")
        or args.get("server")
        or args.get("provider")
    )
    tool_s = str(tool).strip() if tool is not None else ""
    server_s = str(server).strip() if server is not None else ""
    # Cursor sometimes leaves a placeholder tool name of literally "tool".
    if tool_s.lower() in ("", "tool", "function", "unknown"):
        tool_s = ""
    # Drop bare "MCP"/"tool" server labels — they paint as "Tool Call MCP: tool".
    if server_s.lower() in ("mcp", "tool"):
        server_s = ""
    if tool_s and server_s:
        return f"{server_s}/{tool_s}"
    return tool_s or server_s


def _tool_hint_payload(
    name: str,
    args: dict,
    *,
    call_id: str = "",
    status: str = "",
) -> dict:
    """Structured tool_prep payload for conversation / UI."""
    kind = humanize_cursor_tool_name(name) or humanize_cursor_tool_name(
        str((args or {}).get("name") or "")
    )
    if not kind:
        # A raw generic word such as "tool" paints the "tool tool" placeholder row.
        kind = "tool_call"
    kind = _canonicalize_tool_kind(kind)
    args = args if isinstance(args, dict) else {}
    if kind == "call_mcp" or "mcp" in humanize_cursor_tool_name(name):
        goal = _mcp_goal_from_args(args) or goal_from_tool_args(args)
    else:
        goal = goal_from_tool_args(args)
    out: dict = {"name": kind}
    if goal:
        out["goal"] = goal
    if call_id:
        out["id"] = call_id
    if status:
        out["status"] = status
    return out


def _openai_tool_call(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id or f"call_{name}",
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(args if isinstance(args, dict) else {}),
        },
    }


def consume_stream_json(
    lines,
    *,
    on_delta: Callable[[str], None] | None = None,
    on_reasoning_delta: Callable[[str], None] | None = None,
    on_tool_hint: Callable[[str], None] | None = None,
    expect_partial: bool = True,
) -> dict:
    """Parse agent NDJSON stream-json lines into a terminal result dict.

    Returns keys: text, tool_calls, usage, error, session_id, model, raw_result.
    """
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[dict] = []
    seen_call_ids: set[str] = set()
    session_id = ""
    model = ""
    error: Optional[str] = None
    final_result_text = ""
    usage: dict = {}
    saw_partial = False
    last_event_type = ""
    stream_started = False

    for raw in lines:
        if isinstance(raw, bytes):
            line = raw.decode("utf-8", "replace").strip()
        else:
            line = str(raw).strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        # Usage can land on assistant/result/system — capture before any
        # branch ``continue`` so StatusBar meters are not stuck at 0.
        usage_blob = (
            event.get("usage") or event.get("tokenUsage") or event.get("token_usage")
        )
        if isinstance(usage_blob, dict) and usage_blob:
            usage = usage_blob

        etype = event.get("type")
        if etype:
            last_event_type = str(etype)
            stream_started = True
        if etype == "system" and event.get("subtype") == "init":
            session_id = str(event.get("session_id") or session_id)
            model = str(event.get("model") or model)
            continue

        if etype == "assistant":
            chunk = _assistant_text(event)
            if expect_partial:
                if _is_partial_assistant_delta(event):
                    saw_partial = True
                    if chunk:
                        text_parts.append(chunk)
                        if on_delta is not None:
                            on_delta(chunk)
                # Non-partial assistant (full flush): keep as fallback text only
                # when we never saw character deltas.
                elif chunk and not saw_partial and not text_parts:
                    text_parts.append(chunk)
            else:
                if chunk:
                    text_parts.append(chunk)
                    if on_delta is not None:
                        on_delta(chunk)
            continue

        if etype == "thinking":
            # Docs say thinking is suppressed in print mode; still forward if present.
            think = event.get("text") or _assistant_text(event)
            if think:
                reasoning_parts.append(str(think))
                if on_reasoning_delta is not None:
                    on_reasoning_delta(str(think))
            continue

        if etype == "tool_call":
            subtype = event.get("subtype") or ""
            call_id = str(event.get("call_id") or "")
            name, args = _tool_call_name_and_args(event.get("tool_call") or {})
            if subtype == "started":
                if on_tool_hint is not None and name:
                    on_tool_hint(
                        _tool_hint_payload(
                            name, args, call_id=call_id, status="in_progress",
                        )
                    )
                if call_id and call_id not in seen_call_ids:
                    seen_call_ids.add(call_id)
                    tool_calls.append(_openai_tool_call(call_id, name, args))
                elif not call_id:
                    tool_calls.append(_openai_tool_call("", name, args))
            elif subtype in ("completed", "failed", "error") and on_tool_hint is not None and (
                name or call_id
            ):
                # Mark the provisional card done so the investigation fold
                # keeps each Cursor-native tool row instead of one sticky
                # "tool tool" placeholder. Carry completed/failed status with
                # the stable call_id for late prep → durable-card patches.
                hint_status = (
                    "failed" if subtype in ("failed", "error") else "completed"
                )
                on_tool_hint(
                    _tool_hint_payload(
                        name or "tool_call",
                        args,
                        call_id=call_id,
                        status=hint_status,
                    )
                )
            continue

        if etype == "result":
            session_id = str(event.get("session_id") or session_id)
            if event.get("is_error"):
                error = str(event.get("result") or event.get("error") or "cursor-cli error")
            else:
                final_result_text = str(event.get("result") or "")
            continue

    accumulated = "".join(text_parts)
    # Prefer streamed deltas when present; otherwise the terminal result string.
    text = accumulated if accumulated else final_result_text
    if not text and final_result_text:
        text = final_result_text

    return {
        "text": text,
        "reasoning": "".join(reasoning_parts),
        "tool_calls": tool_calls,
        "usage": usage,
        "error": error,
        "session_id": session_id,
        "model": model,
        "raw_result": final_result_text,
        "last_event_type": last_event_type,
        "stream_started": stream_started,
    }


# Keep a recent window of prose turns; latest user utterance always full.
_ASK_HISTORY_CHAR_BUDGET = 12_000


def _message_text(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                texts.append(block)
        return "".join(texts)
    if content is None:
        return ""
    return str(content)


def _is_cache_matrix_system_block(block: str) -> bool:
    """True for dedicated cache-matrix fair-protocol system blocks."""
    if "marionette_cache_matrix_stable_v1" in block:
        return True
    head = block.lstrip()
    return head.startswith("# Tool manifest (schema only; native loop differs)")


def _cursor_usage_reports_cache_read(usage: Any) -> bool:
    """True when Cursor usage explicitly carries a cache-read field."""
    if not isinstance(usage, dict):
        return False
    keys = (
        "cache_read_tokens",
        "cache_read_input_tokens",
        "cached_input_tokens",
        "cacheReadTokens",
        "cachedInputTokens",
        "cacheReadInputTokens",
        "cacheReadInputTokenCount",
        "cached_tokens",
        "cachedTokens",
        "tokens_cached",
    )
    if any(k in usage for k in keys):
        return True
    for nest_key in (
        "prompt_tokens_details",
        "input_tokens_details",
        "promptTokensDetails",
        "inputTokensDetails",
    ):
        nest = usage.get(nest_key)
        if isinstance(nest, dict) and _cursor_usage_reports_cache_read(nest):
            return True
    return False


def _cursor_usage_reports_cache_write(usage: Any) -> bool:
    """True when Cursor usage explicitly carries a cache-write field."""
    if not isinstance(usage, dict):
        return False
    keys = (
        "cache_write_tokens",
        "cache_creation_input_tokens",
        "cacheWriteTokens",
        "cacheWriteInputTokens",
        "cacheWriteInputTokenCount",
        "cache_write_input_tokens",
        "tokens_cache_write",
        "cache_creation_tokens",
        "cacheCreationTokens",
    )
    if any(k in usage for k in keys):
        return True
    for nest_key in (
        "prompt_tokens_details",
        "input_tokens_details",
        "promptTokensDetails",
        "inputTokensDetails",
    ):
        nest = usage.get(nest_key)
        if isinstance(nest, dict) and _cursor_usage_reports_cache_write(nest):
            return True
    return False


# First line of the CodeGraph and Wiki text that the send loop puts in the system prompt.
_INJECTED_BODY = ("Shared CodeGraph context for this task:", "### Wiki grounding (auto-injected)")
# What the send loop can put after it. "PRODUCT WORKERS:" is always there.
_AFTER_INJECTED_BODY = (
    "WIKI HAS ALREADY BEEN QUERIED",
    "COMPACTION VAULT HAS ALREADY BEEN QUERIED",
    "## Connected MCP tools",
    "output budget for this turn:",
    "[system-reminder]",
    "PILOT IDENTITY",
    "PRODUCT WORKERS:",
)


def _system_for_cursor_agent(system: Optional[str]) -> str:
    """Kernel system + CodeGraph/Wiki / cache-matrix fair-protocol blocks.

    Strips arbitrary pilot skills/noise while preserving kernel behavior and
    the dedicated cache-matrix stable prefix + tool-manifest blocks.
    """
    kernel = _CURSOR_CLI_KERNEL_SYSTEM.strip()
    if not system:
        return kernel
    parts: list[str] = []
    in_body = False
    for block in str(system).split("\n\n"):
        b = block.strip()
        if not b:
            continue
        if in_body and not b.startswith(_AFTER_INJECTED_BODY):
            # A blank line in source or in a note does not end the body.
            parts[-1] += "\n\n" + block.rstrip()
            continue
        in_body = b.startswith(_INJECTED_BODY)
        head = b[:120].upper()
        if (
            in_body
            or head.startswith("CODEGRAPH HAS ALREADY")
            or head.startswith("WIKI HAS ALREADY")
            or "CODEGRAPH CONTEXT" in head
            or b.lstrip().startswith("## CodeGraph")
            or b.lstrip().startswith("## Wiki")
            or _is_cache_matrix_system_block(b)
        ):
            parts.append(b)
    return "\n\n".join([kernel] + [
        part if len(part) <= 8_000 else part[:8_000] + "\n…[truncated]" for part in parts
    ])


def _is_poison_history_message(role: str, text: str) -> bool:
    """Drop tool-result / invalid-tool spam so it does not re-enter the prompt."""
    if role in ("tool", "function"):
        return True
    # The result of a text-protocol call is a user row. An ordinary message of
    # any role can hold the same words.
    return (text.startswith("INVALID TOOL CALL")
            and "Host guidance: This tool call failed." in text)


def _messages_to_prompt(
    messages: list,
    system: Optional[str],
    *,
    lean: bool = False,
) -> str:
    parts: list[str] = []
    # Always use the kernel system — never the full Marionette skills/MCP dump.
    sys_text = _system_for_cursor_agent(system)
    if sys_text:
        parts.append(f"System:\n{sys_text}")

    normalized: list[tuple[str, str]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        text = _message_text(msg)
        if not text.strip():
            continue
        if _is_poison_history_message(role, text):
            continue
        # Skip assistant rows that are only tool-call scaffolding.
        if role == "assistant" and msg.get("tool_calls") and not text.strip():
            continue
        normalized.append((role, text))

    if lean and normalized:
        # The current turn stays whole: it can be more than one user message.
        start = len(normalized) - 1
        while start and normalized[start][0] == normalized[start - 1][0] == "user":
            start -= 1
        kept: list[tuple[str, str]] = normalized[start:][::-1]
        budget = _ASK_HISTORY_CHAR_BUDGET
        for role, text in reversed(normalized[:start]):
            if budget <= 0:
                break
            if len(text) > budget:
                text = text[:budget] + "\n…[truncated]"
            kept.append((role, text))
            budget -= len(text)
        kept.reverse()
        normalized = kept

    for role, text in normalized:
        parts.append(f"{role.capitalize()}:\n{text}")
    return "\n\n".join(parts).strip() or "hello"


def _current_turn_prompt(messages: list) -> str:
    """Prompt for ``--resume``: only the newest user turn.

    Native Cursor chat already holds the system prefix and prior turns.
    Re-packing Marionette history on resume duplicates context and corrupts
    cache/usage comparisons. Empty or unexpected message shapes return a
    safe placeholder — never raise.
    """
    def text_of(msg: dict) -> str:
        text = _message_text(msg)
        return "" if _is_poison_history_message("user", text) else text

    try:
        return current_turn_text(messages, text_of) or "hello"
    except Exception:
        return "hello"


# Markers Cursor Agent / our wrappers emit when --resume cannot bind a chat.
_RESUME_FAILURE_MARKERS = (
    "failed to resume",
    "unable to resume",
    "cannot resume",
    "could not resume",
    "resume failed",
    "session not found",
    "chat not found",
    "no such session",
    "no such chat",
    "unknown session",
    "unknown chat",
    "invalid session",
    "invalid chat",
    "chat id not found",
    "session id not found",
)


def _normalize_harness_session_id(session_id: Optional[str]) -> Optional[str]:
    sid = (session_id or "").strip()
    return sid or None


def _looks_like_resume_failure(text: str) -> bool:
    lower = (text or "").lower()
    return any(marker in lower for marker in _RESUME_FAILURE_MARKERS)


def _cursor_cli_success_terminal_meta(parsed: dict) -> dict:
    """Authoritative terminal stamps for a successful Cursor Agent process close.

    chat / chat_stream share ``_run_stream``. Do not invent a natural close
    on cancelled, nonzero, error, or partial process failure — callers must
    only merge this after a clean wait + exit 0 and no ``err``.
    """
    last = ""
    try:
        last = str(parsed.get("last_event_type") or "").strip()
    except Exception:
        last = ""
    started = False
    try:
        started = bool(
            parsed.get("stream_started")
            or parsed.get("text")
            or last
        )
    except Exception:
        started = bool(last)
    out = {
        "finish_reason": "completed",
        "stream_terminal": "stop",
        "stream_started": started,
        "api_mode": "cursor_cli",
        "wire_mode": "cursor_cli_stream",
    }
    if last:
        out["last_provider_event"] = last
    return out


def _read_stderr(stream: Any, head: List[str]) -> None:
    """Read *stream* to its end and keep the first 500 characters in *head*."""
    try:
        head.append(stream.read(500))
        while stream.read(65536):
            pass
    except (OSError, ValueError):
        pass


@metered
class CursorCliDriver:
    """Pilot driver backed by the Cursor Agent CLI subprocess."""

    supports_streaming = True
    # The CLI writes its own plain-text session history (refused for sealed sessions).
    keeps_own_history = True
    # Local subprocess, but still a production chat path: never accept an
    # implicit JSON-envelope natural. Stamp finish/stream_terminal on success.
    requires_explicit_terminal = True

    def __init__(
        self,
        name: str,
        model: str,
        *,
        max_tokens: int = 8000,
        timeout: int = 600,
        mode: str | None = None,
        agent_binary: str | None = None,
        cwd: str | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout
        # Raw constructor override (sticky). Env still wins at resolve time.
        # Default Autopilot → agent so Cursor-native tools run under Marionette
        # authority. Marionette Plan and HARNESS_CURSOR_CLI_MODE can override.
        self._mode_override = mode
        self.mode = resolve_cursor_execution_mode(explicit=mode)
        self.agent_binary = agent_binary
        self.cwd = cwd
        # Marionette harness session id (never passed to --resume).
        self._harness_session_id: Optional[str] = None
        # Cursor Agent chat/session id from stream-json (native resume target).
        self._native_chat_id: Optional[str] = None
        # Workspace/model snapshot that the native chat id is valid for.
        self._bound_workspace: Optional[str] = None
        self._bound_model: Optional[str] = None

    def apply_host_mode(self, *, plan: bool = False) -> str:
        """Align CLI ``--mode`` with the current Marionette Plan/Autopilot turn."""
        self.mode = resolve_cursor_execution_mode(
            plan=plan, explicit=self._mode_override,
        )
        return self.mode

    def _binary(self) -> str:
        binary = self.agent_binary or resolve_agent_binary()
        if not binary:
            raise RuntimeError(
                f"Cursor Agent CLI not found. {INSTALL_HINT}"
            )
        return binary

    def _workspace(self) -> Optional[str]:
        """Directory Cursor Agent should treat as the trusted workspace."""
        raw = (self.cwd or os.environ.get("HARNESS_REPO") or "").strip()
        if not raw:
            return None
        try:
            return str(Path(raw).resolve())
        except OSError:
            return raw

    def _clear_native_chat(self) -> None:
        self._native_chat_id = None

    def _prepare_session_resume(self, session_id: Optional[str]) -> Optional[str]:
        """Bind Marionette session state; return native chat id for ``--resume``.

        One-shot calls (no harness session_id) never resume and leave prior
        bindings untouched. Marionette ids are never returned for argv.
        """
        harness_sid = _normalize_harness_session_id(session_id)
        if harness_sid is None:
            return None

        workspace = self._workspace()
        model = self.model
        if (
            harness_sid != self._harness_session_id
            or workspace != self._bound_workspace
            or model != self._bound_model
        ):
            self._clear_native_chat()

        self._harness_session_id = harness_sid
        self._bound_workspace = workspace
        self._bound_model = model
        return self._native_chat_id

    def _remember_native_chat(
        self,
        *,
        harness_session_id: Optional[str],
        native_chat_id: Optional[str],
    ) -> None:
        harness_sid = _normalize_harness_session_id(harness_session_id)
        native = (native_chat_id or "").strip()
        if not harness_sid or not native:
            return
        if harness_sid != self._harness_session_id:
            return
        self._native_chat_id = native

    def _build_cmd(
        self,
        prompt: str,
        *,
        resume_chat_id: Optional[str] = None,
    ) -> list[str]:
        no_keychain = keychain_missing_reason()
        if no_keychain:
            raise RuntimeError(no_keychain)
        exec_prefix = resolve_agent_exec(self._binary())
        if not exec_prefix:
            raise RuntimeError(f"Cursor Agent CLI not found. {INSTALL_HINT}")
        # --trust: Marionette already opened this project; headless --print
        # otherwise blocks on "Workspace Trust Required" (no TTY to confirm).
        cmd = [
            *exec_prefix,
            "--print",
            "--trust",
            # Headless --print otherwise prompts per MCP server; without this,
            # CodeGraph/wiki/Puppetmaster MCP tools never run for auth pilots.
            "--approve-mcps",
            "--output-format", "stream-json",
            "--stream-partial-output",
            "--model", self.model,
        ]
        workspace = self._workspace()
        if workspace:
            cmd.extend(["--workspace", workspace])
        cmd.extend(cursor_cli_mode_flags(self.mode))
        # Only the Cursor-native chat id — never Marionette harness session_id.
        # Do not use --continue (speculative / wrong chat).
        if resume_chat_id:
            cmd.extend(["--resume", resume_chat_id])
        cmd.append(prompt)
        return cmd

    def _run_stream(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        session_id: str | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_reasoning_delta: Callable[[str], None] | None = None,
        on_tool_hint: Callable[[str], None] | None = None,
    ) -> DriverResponse:
        # Host tools are Marionette schemas. Cursor Agent runs its OWN loop
        # (readToolCall/grepToolCall/…). Never re-dispatch those names through
        # parse_tool_calls — that produced INVALID TOOL CALL spam in the UI.
        _ = tools
        t0 = time.time()
        harness_sid = _normalize_harness_session_id(session_id)
        resume_chat_id = self._prepare_session_resume(session_id)
        # --resume restores native chat memory; send only the new turn.
        # First/one-shot calls (no resume id) still pack full lean history.
        if resume_chat_id:
            prompt = _current_turn_prompt(messages)
        else:
            prompt = _messages_to_prompt(messages, system, lean=True)
        prompt_file: Optional[str] = None
        # Agent CLI does not read prompts from stdin. With node+index.js spawn,
        # moderate prompts fit on argv; only oversized packs spill to a file.
        use_file = len(prompt) > _SAFE_ARGV_PROMPT_MAX
        try:
            argv_prompt = prompt
            if use_file:
                argv_prompt, prompt_file = _prompt_via_temp_file(
                    prompt, _current_turn_prompt(messages))
            cmd = self._build_cmd(argv_prompt, resume_chat_id=resume_chat_id)
        except RuntimeError as e:
            if prompt_file:
                os.unlink(prompt_file)
            return DriverResponse(
                text="", model=self.name, error=str(e),
                latency_ms=(time.time() - t0) * 1000.0,
            )
        except OSError as e:
            return DriverResponse(
                text="", model=self.name, error=f"failed to prepare prompt: {e}",
                latency_ms=(time.time() - t0) * 1000.0,
            )

        workspace = self._workspace()
        popen_kwargs: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "stdin": subprocess.DEVNULL,
            "cwd": workspace or self.cwd or None,
            "env": _agent_child_env(),
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        # On Windows this hides the top-level `agent` console. CREATE_NO_WINDOW
        # does NOT propagate to Cursor Agent's Node grandchildren (MCP servers
        # the agent spawns). Those flashes require upstream Cursor to pass
        # windowsHide / CREATE_NO_WINDOW when launching MCP children —
        # Marionette cannot fix that from Python alone.
        popen_kwargs.update(group_kwargs())

        # Leave the composer on the thinking spinner until real model/tool
        # events arrive — no synthetic "cold start" status chrome.

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as e:
            if prompt_file:
                try:
                    os.unlink(prompt_file)
                except OSError:
                    pass
            return DriverResponse(
                text="", model=self.name, error=f"failed to spawn agent: {e}",
                latency_ms=(time.time() - t0) * 1000.0,
            )

        timed_out = threading.Event()

        def time_out() -> None:
            timed_out.set()
            end_tree(proc)

        timer = threading.Timer(self.timeout, time_out)
        timer.daemon = True
        # Read beside stdout: a full pipe would stop the program for ever.
        stderr_head: List[str] = []
        stderr_reader = threading.Thread(
            target=_read_stderr, args=(proc.stderr, stderr_head), daemon=True)
        try:
            timer.start()
            stderr_reader.start()
            with owned(proc):
                parsed = consume_stream_json(
                    proc.stdout,
                    on_delta=on_delta,
                    on_reasoning_delta=on_reasoning_delta,
                    on_tool_hint=on_tool_hint,
                    expect_partial=True,
                )
                try:
                    proc.wait(timeout=self.timeout)
                except subprocess.TimeoutExpired:
                    time_out()
            if timed_out.is_set():
                return DriverResponse(
                    text=parsed.get("text") or "",
                    model=self.name,
                    error=f"cursor-cli timed out after {self.timeout}s",
                    latency_ms=(time.time() - t0) * 1000.0,
                    # Empty tool_calls: never re-dispatch Cursor-native names.
                    meta={
                        "tool_calls": [],
                        "cursor_cli": True,
                        "cursor_cli_internal_tools": [
                            (tc.get("function") or {}).get("name")
                            for tc in (parsed.get("tool_calls") or [])
                            if isinstance(tc, dict)
                        ],
                        "cursor_cli_resume": resume_chat_id or "",
                    },
                )

            # A child that outlives the program can hold the pipe open.
            stderr_reader.join(timeout=2)
            stderr = "".join(stderr_head)

            latency = (time.time() - t0) * 1000.0
            from .token_usage import attach_modality_fields, coerce_token_usage_record
            usage_blob = parsed.get("usage")
            usage_detail = coerce_token_usage_record(usage_blob, parsed)
            tokens_in, tokens_out, provider_cost, cache_read, cache_write = (
                usage_detail.as_tuple()
            )

            err = parsed.get("error")
            if proc.returncode not in (0, None) and not err:
                err = stderr.strip() or f"agent exited with code {proc.returncode}"

            # Resume/session failures must not silently become a fresh chat
            # (or get retried without --resume, which would duplicate a turn).
            # Marker text in stderr alone is not enough — only fail closed when
            # the parsed payload or exit status already shows --resume failed.
            # A successful exit with usable text/session must survive noisy
            # warnings that merely mention phrases like "session not found".
            concrete_resume_failure = bool(err) or proc.returncode not in (0, None)
            if (
                resume_chat_id
                and concrete_resume_failure
                and _looks_like_resume_failure(f"{err or ''}\n{stderr}")
            ):
                self._clear_native_chat()
                detail = (err or stderr or "session/resume error").strip()
                err = (
                    f"Cursor Agent failed to resume chat {resume_chat_id}: "
                    f"{detail}"
                )

            requested = (self.model or "").strip()
            served = ""
            raw_served = parsed.get("model")
            if isinstance(raw_served, str) and raw_served.strip():
                served = raw_served.strip()
            identity_status = cursor_identity_status(requested, served)
            mismatch = cursor_identity_mismatch_message(requested, served)
            if mismatch and not err:
                err = mismatch
                self._clear_native_chat()

            native_from_stream = str(parsed.get("session_id") or "").strip()
            if not err and native_from_stream:
                self._remember_native_chat(
                    harness_session_id=harness_sid,
                    native_chat_id=native_from_stream,
                )

            internal_names = [
                (tc.get("function") or {}).get("name")
                for tc in (parsed.get("tool_calls") or [])
                if isinstance(tc, dict)
            ]

            meta = {
                # Critical: Cursor Agent already executed these internally.
                # Returning them as OpenAI tool_calls makes Marionette try
                # readToolCall/grepToolCall as native verbs → INVALID TOOL CALL spam.
                "tool_calls": [],
                "session_id": native_from_stream or parsed.get("session_id") or "",
                "cursor_cli": True,
                "cursor_cli_internal_tools": [n for n in internal_names if n],
                "cursor_cli_resume": resume_chat_id or "",
                "cursor_native_chat_id": self._native_chat_id or "",
                "pool_rotate": False,
                "prompt_via_file": bool(prompt_file),
                "host_tools_ignored": True,
                "billing": "plan",
                "reasoning": str(parsed.get("reasoning") or ""),
                "requested_model": requested,
                "identity_status": identity_status,
                "token_basis": (
                    "provider" if isinstance(usage_blob, dict) and usage_blob
                    else "unknown"
                ),
            }
            if provider_cost is not None:
                meta["provider_cost_usd"] = provider_cost
            if served:
                meta["served_model"] = served
            if isinstance(usage_blob, dict) and usage_blob:
                meta["raw_usage"] = usage_blob
            # Preserve explicit zeros only when usage actually reports the field.
            if _cursor_usage_reports_cache_read(usage_blob):
                meta["cache_read_tokens"] = int(cache_read)
            if _cursor_usage_reports_cache_write(usage_blob):
                meta["cache_write_tokens"] = int(cache_write)
            attach_modality_fields(meta, usage_detail)

            # Successful process close only. Timeout / nonzero / identity /
            # resume / parsed-error paths keep fail-closed (no natural stamp).
            if not err and proc.returncode in (0, None):
                meta.update(_cursor_cli_success_terminal_meta(parsed))

            # Verified exact requested model keeps the picker label. A true
            # mismatch must not stamp that label as the served fact.
            response_model = self.name
            if identity_status == IDENTITY_MISMATCH:
                response_model = served

            return DriverResponse(
                text=parsed.get("text") or "",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency,
                model=response_model,
                error=err,
                meta=meta,
            )
        except RequestAborted as e:
            return DriverResponse(
                text="", model=self.name, error=str(e),
                latency_ms=(time.time() - t0) * 1000.0,
            )
        finally:
            timer.cancel()
            if proc.returncode is None:
                end_tree(proc)
            if prompt_file:
                try:
                    os.unlink(prompt_file)
                except OSError:
                    pass

    def complete(
        self,
        task_prompt: str,
        *,
        system: str = SYSTEM_PROMPT,
        session_id: str | None = None,
    ) -> DriverResponse:
        return self._run_stream(
            [{"role": "user", "content": task_prompt}],
            system=system,
            session_id=session_id,
        )

    def chat(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        session_id: str | None = None,
    ) -> DriverResponse:
        return self._run_stream(
            messages, tools=tools, system=system, session_id=session_id,
        )

    def chat_stream(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        on_delta: Callable[[str], None],
        session_id: str | None = None,
        on_reasoning_delta: Callable[[str], None] | None = None,
        on_tool_hint: Callable[[str], None] | None = None,
    ) -> DriverResponse:
        return self._run_stream(
            messages,
            tools=tools,
            system=system,
            session_id=session_id,
            on_delta=on_delta,
            on_reasoning_delta=on_reasoning_delta,
            on_tool_hint=on_tool_hint,
        )
