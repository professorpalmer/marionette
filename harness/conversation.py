from __future__ import annotations

"""ConversationalSession: the PILOT loop (the product UX).

Difference from Session (the eval loop): Session emits one bare intent per task
and is for measuring drivers. ConversationalSession is the human-facing product:
the pilot CONVERSES (prose) and fires orchestration ACTIONS as collapsible
tool-calls, reacting to the artifacts they return, until it finishes a turn with
no actions and yields back to the user.

Transcript model:
- The pilot carries a running transcript (system + user + pilot prose + compact
  action results) ACROSS turns within a session. This is the conversation the
  user follows.
- Swarm workers receive only the distilled `goal` brief (+ CodeGraph). The
  transcript never enters a worker. Conversation and investigation are decoupled.

Events yielded (for GUI/CLI):
- ("thinking", {text, delta?, stream_id?,      -> live reasoning deltas (delta=true);
       output_index?, channel?})                 post-answer envelope thinking is not emitted
- ("message_delta", {text, stream_id?,         -> visible assistant/progress deltas;
       output_index?, channel?})                 channel=progress|answer when known
- ("stream_item_done", {stream_id})            -> seal one identity-bearing surface
- ("tool_prep", {name})                        -> tool name assembling before action_start
- ("message", {role:"assistant", text})        -> pilot prose (conversation)
- ("action_start", {id, kind, goal, cwd})      -> a collapsible card opens
- ("action_result", {id, job_id, num, types,   -> the card's body (artifacts)
       artifacts, adapter, mode})
- ("assistant_done", {turns, swarms})          -> turn complete, yield to user
- ("error", {error})
"""

import codecs
import contextlib
import copy
import json
import os
import sys
import hashlib
import threading
import time
import weakref
import subprocess
import re
import shutil
import tempfile
from dataclasses import dataclass, field, replace as _dc_replace
from typing import Iterator, Literal, Optional, Any, get_args
from uuid import uuid4

from ._exec import _puppetmaster_python, _puppetmaster_available, _puppetmaster_cmd
from .paths import git_toplevel, path_within
from .display_rows import DisplayRows
from .command_approval_identity import ApprovalExpectation, require_current_approval

MAX_PENDING_APPROVALS = 256
APPROVAL_TTL_SECONDS = 300
APPROVAL_SWEEP_SECONDS = 30

from pmharness import registry as reg
from . import providers as prov
from . import sealed_workers
from pmharness.intent import DriverIntent
from pmharness.bridge import execute_intent, BridgeResult
from .pilot import (
    PilotAction,
    PilotError,
    PilotTurn,
    pilot_system,
    WORKER_SYSTEM,
    is_invalid_action,
    parse_pilot_turn,
)
from .wiki import WikiClient
from .history_display import display_from_history
from .text_clean import clean_say, replace_lone_surrogates, replace_lone_surrogates_in_json
from .agent_work import while_agent_works
from .checkpoints import CheckpointStore
from .tool_dispatch import (
    ToolDispatchMixin,
    _ANSI_ESCAPE,
    _strip_ansi,
    is_safe_path,
)
from .prompt_queue import PromptQueueMixin
from .session_actions import SessionActionStore, SteerQueueView
from .session_loop import SessionLoop
from .steer_mixin import SteerMixin
from .adapter_resolve import AdapterResolveMixin
from .compaction_mixin import CompactionContextMixin, compaction_trigger_tokens
from .local_jobs import LocalJobsMixin
from .conversation_jobs import ConversationJobsMixin
from .wiki_distill import WikiDistillMixin
from .review_memory import ReviewMemoryMixin
from .busy_control import BusyControlMixin
from .send_loop import SendLoopMixin
from .pilot_guards import (
    guards_active,
    check_pilot_guards,
    check_cli_redirect,
    check_backend_restart,
    cli_redirect_enabled,
    new_turn_guard_state,
    record_action_execution,
    dedupe_dispatch_actions,
    normalize_objective_key,
)
from .diag import note as _diag_note


_WORKER_IMPORTS_WARMED = False
# Serializes first-touch install of approval lock/containers on legacy/minimal
# sessions constructed via ``__new__`` (see ``_command_approval_lock_guard``).
_COMMAND_APPROVAL_INSTALL_LOCK = threading.Lock()


def _prewarm_worker_imports() -> None:
    """Warm the ENTIRE worker-reachable module graph ONCE, single-threaded, before
    any run_parallel/run_implement worker thread starts.

    Why: run_parallel dispatches provider workers onto a ThreadPoolExecutor, and
    each worker lazily first-imports harness.worker / harness.edit_engines and a
    large slice of puppetmaster.*. In the PACKAGED (PyInstaller) app, several of
    those first-time imports happen concurrently across the pool, and in the field
    that produced two paired swarm failures:
      - "cannot import name 'WorkerResult' from 'harness.worker'", and
      - "Error -3 while decompressing data: incorrect header check".
    The unfrozen repo never reproduces it (real .py files, different timing), so
    rather than chase the exact frozen import-machinery interaction, we remove the
    whole class of bug: if every module a worker could touch is already in
    sys.modules, no worker thread ever performs a first-import, so there is nothing
    left to race. This warms the full harness + pmharness + puppetmaster graph on
    the main thread; the earlier version only warmed five modules, leaving the rest
    to be first-imported concurrently.

    Best-effort and idempotent: __main__/test modules are skipped, and any module
    that fails to import is ignored (the worker surfaces its own error later,
    exactly as before). Cost is a one-time few-hundred-ms walk on first parallel
    dispatch, paid once per process.
    """
    global _WORKER_IMPORTS_WARMED
    if _WORKER_IMPORTS_WARMED:
        return

    import importlib
    import pkgutil

    # Essentials first, so the worker path is guaranteed warm even if the broad
    # walk below is interrupted. Leave the warmed flag false when an essential
    # import fails so the next dispatch retries instead of skipping forever.
    essentials_ok = True
    for mod in ("harness.worker", "harness.edit_engines"):
        try:
            importlib.import_module(mod)
        except Exception as exc:
            essentials_ok = False
            _diag_note("prewarm.essential_import", exc, msg=mod)

    # Cap broad walk noise: one aggregate note with count + small sample, not
    # one note per failed module (unbounded on a broken install).
    _MODULE_FAIL_SAMPLE = 5
    module_failures: list[str] = []

    for pkg_name in ("harness", "pmharness", "puppetmaster"):
        try:
            pkg = importlib.import_module(pkg_name)
        except Exception as exc:
            _diag_note("prewarm.package_import", exc, msg=pkg_name)
            continue
        pkg_path = getattr(pkg, "__path__", None)
        if not pkg_path:
            continue
        try:
            modules = list(pkgutil.walk_packages(pkg_path, prefix=pkg_name + "."))
        except Exception as exc:
            _diag_note("prewarm.walk_packages", exc, msg=pkg_name)
            continue
        for info in modules:
            name = info.name
            if name.endswith("__main__") or ".tests" in name or ".test_" in name:
                continue
            try:
                importlib.import_module(name)
            except Exception:
                # Sanitize: module path only, no exception text (may be huge).
                safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)[:120]
                if safe:
                    module_failures.append(safe)

    if module_failures:
        sample = module_failures[:_MODULE_FAIL_SAMPLE]
        extra = len(module_failures) - len(sample)
        sample_txt = ", ".join(sample)
        if extra > 0:
            sample_txt = f"{sample_txt} (+{extra} more)"
        _diag_note(
            "prewarm.module_import",
            msg=f"{len(module_failures)} module(s) failed: {sample_txt}",
        )

    if essentials_ok:
        _WORKER_IMPORTS_WARMED = True
    else:
        _diag_note(
            "prewarm.essentials_incomplete",
            msg="essential imports failed; warmed flag left false for retry",
        )

def _is_stub_tool_result(msg: dict) -> bool:
    """True for the synthesized "(no result: ...)" placeholder that
    _sanitize_tool_pairs inserts for interrupted actions. Used to prefer a
    real, later-arriving result over the stub when both exist for one id."""
    content = msg.get("content")
    return isinstance(content, str) and content.startswith("(no result:")


def _clamp_tool_result(text: str, max_chars: Optional[int] = None) -> str:
    if max_chars is None:
        # Slightly tighter than the old 24k default so nested-repo scan dumps
        # (list_dir / shell type / large reads) hit spill sooner; env override
        # and context_budget's 8k default still win when set / used elsewhere.
        try:
            max_chars = int(os.environ.get("HARNESS_MAX_TOOL_RESULT_CHARS", "16000"))
        except ValueError:
            max_chars = 16000
    if len(text) <= max_chars:
        return text
    head_len = max_chars // 2
    tail_len = max_chars - head_len
    head = text[:head_len]
    tail = text[-tail_len:]
    m = len(text)
    n = m - max_chars
    marker = f"\n... [truncated {n} chars of {m}-char tool result -- middle elided to fit context] ...\n"
    return head + marker + tail


def _hardwrap_long_tokens(text: str, width: int = 200) -> str:
    """Soft-wrap any single unbroken run of non-whitespace longer than ``width``
    by inserting a newline every ``width`` chars. A pasted key/sha/base64 blob
    with no whitespace can overflow a single line; breaking it keeps a steer (or
    any wrapped text) contained. Idempotent for runs already <= width."""
    if not text:
        return text
    out = []
    run = []

    def _flush_run() -> None:
        if not run:
            return
        token = "".join(run)
        if len(token) > width:
            for k in range(0, len(token), width):
                out.append(token[k:k + width])
                if k + width < len(token):
                    out.append("\n")
        else:
            out.append(token)
        run.clear()

    for ch in text:
        if ch.isspace():
            _flush_run()
            out.append(ch)
        else:
            run.append(ch)
    _flush_run()
    return "".join(out)


def load_workspace_rules(repo: Optional[str]) -> str:
    if not repo or not os.path.isdir(repo):
        return ""
    try:
        repo_abs = os.path.abspath(repo)
    except Exception:
        return ""
    files_to_try = []
    files_to_try.append(("AGENTS.md", os.path.join(repo_abs, "AGENTS.md")))
    files_to_try.append(("CLAUDE.md", os.path.join(repo_abs, "CLAUDE.md")))
    files_to_try.append((".cursorrules", os.path.join(repo_abs, ".cursorrules")))
    cursor_rules_dir = os.path.join(repo_abs, ".cursor", "rules")
    if os.path.isdir(cursor_rules_dir) and is_safe_path(cursor_rules_dir, repo_abs):
        try:
            cursor_files = []
            for f in os.listdir(cursor_rules_dir):
                if f.endswith(".md"):
                    full_p = os.path.join(cursor_rules_dir, f)
                    if os.path.isfile(full_p):
                        cursor_files.append((f, full_p))
            cursor_files.sort(key=lambda x: x[0])
            for name, full_p in cursor_files:
                files_to_try.append((f".cursor/rules/{name}", full_p))
        except Exception:
            pass
    files_to_try.append((".github/copilot-instructions.md", os.path.join(repo_abs, ".github", "copilot-instructions.md")))
    blocks = []
    skipped = []
    total_bytes_read = 0
    max_file_size = 8 * 1024
    max_total_size = 16 * 1024
    for name, full_path in files_to_try:
        if not is_safe_path(full_path, repo_abs):
            continue
        if not os.path.isfile(full_path):
            continue
        try:
            with open(full_path, "rb") as f:
                raw = f.read(max_file_size + 1)
            if not raw:
                continue
            if total_bytes_read >= max_total_size:
                skipped.append(name)
                continue
            available_bytes = min(max_file_size, max_total_size - total_bytes_read)
            cut = len(raw) > available_bytes
            kept = raw[:available_bytes]
            total_bytes_read += len(kept)
            # final=False drops a character that the byte cut split in two.
            content = codecs.getincrementaldecoder("utf-8")("replace").decode(kept, final=not cut)
            # The text-mode read that this replaced gave universal newlines.
            content = content.replace("\r\n", "\n").replace("\r", "\n")
            if cut:
                # The model must know the rule text stops here, or it acts on
                # half a rule file.
                content += f"\n[cut here: {name} has more text. read_file {name} for the rest.]"
            blocks.append(f"# Workspace rules (from {name})\n{content}")
        except Exception:
            pass
    if skipped:
        blocks.append(
            "# Workspace rules not loaded (16 KB budget used)\n"
            + "\n".join(f"- {name}" for name in skipped)
            + "\nRead a file with read_file when its rules apply to the task."
        )
    if blocks:
        return "\n\n" + "\n\n".join(blocks)
    return ""


from .skill_store import SkillStore
from .skill_retrieve import (
    format_retrieved_skill_bodies,
    format_skill_catalog,
)
from .jev.retrieve import select_turn_skills
from .jev.judge import suggestion_block
from .rule_store import RuleStore
from .memory_store import MemoryStore, SessionMemory

SEALED_MEMORY_HEADER = (
    "# Encrypted durable memory (CONTEXT ONLY -- facts and preferences saved "
    "by encrypted sessions). It is never current execution evidence or a "
    "current finding. Re-verify claims with this session's tools."
)


def _format_mcp_tools_section(mcp_manager, tool_catalog=None, *, no_delegation: bool = False, browser_enabled: bool = True) -> str:
    """Format connected MCP tools for the system prompt."""
    if tool_catalog is not None:
        from .tool_discovery import discovery_enabled

        if discovery_enabled():
            if not mcp_manager:
                return ""
            try:
                mcp_tools = mcp_manager.discovered_tools()
            except Exception:
                return ""
            tool_catalog.refresh(
                mcp_tools=mcp_tools,
                no_delegation=no_delegation,
                browser_enabled=browser_enabled,
            )
            return tool_catalog.mcp_prompt_summary()

    if not mcp_manager:
        return ""
    try:
        tools = mcp_manager.discovered_tools()
    except Exception:
        return ""
    if not tools:
        return ""

    lines = []
    lines.append('## Connected MCP tools (call via {"kind":"call_mcp","tool":"<server>.<tool>","arguments":{...}}):')
    for t in tools:
        schema = t.input_schema or {}
        properties = schema.get("properties", {})
        required = schema.get("required", []) or []
        arg_parts = []
        if isinstance(properties, dict):
            for name, prop in properties.items():
                if not isinstance(prop, dict):
                    prop = {}
                arg_type = prop.get("type", "any")
                is_req = name in required
                req_marker = " (required)" if is_req else ""
                arg_parts.append(f"{name}:{arg_type}{req_marker}")
        
        args_str = ", ".join(arg_parts) if arg_parts else "none"
        desc = t.description.strip() if t.description else "No description"
        lines.append(f"- {t.qualified}: {desc} (args: {args_str})")
    
    return "\n".join(lines)

from .autobudget import AutoBudget
from .config import HarnessConfig
from .state import DurableState, open_durable_state


# 0: no limit of model rounds for each user message. A count does not tell a stuck
# turn from a long one: the loop guard and the no-progress governor end a stuck one.
_HARD_PILOT_STEPS_DEFAULT = 0


def _driver_is_plan_billing(driver_spec: str) -> bool:
    """True when the pilot burns a subscription (not a metered API key)."""
    from .usage_ledger.accounts import PLAN, billing_for_spec

    return billing_for_spec(driver_spec) == PLAN


def _friendly_pilot_model_name(model_id: str) -> str:
    """Human label for common OpenAI family ids (Luna / Sol / Terra, …)."""
    import re
    mid = (model_id or "").strip()
    if not mid:
        return ""
    m = re.match(
        r"^(?:openai/)?gpt-(\d+(?:\.\d+)?)-(sol|terra|luna)(-pro)?(?:-|$)",
        mid,
        flags=re.IGNORECASE,
    )
    if m:
        ver, family, pro = m.group(1), m.group(2).title(), (" Pro" if m.group(3) else "")
        return f"{family} {ver}{pro}"
    return ""


def _hard_pilot_steps() -> int:
    """Live-read the step cap so test isolation (conftest deleting the env var)
    actually takes effect even if the module was imported while the app had
    set HARNESS_MAX_PILOT_STEPS=0. A module-level constant captured at import
    would freeze the app's value and defeat the per-test monkeypatch."""
    try:
        return int(os.environ.get("HARNESS_MAX_PILOT_STEPS", str(_HARD_PILOT_STEPS_DEFAULT)))
    except ValueError:
        return _HARD_PILOT_STEPS_DEFAULT


def append_failed_declarative_checks_summary(summary: str, declarative_checks) -> str:
    """Append a compact failed-check line for session/transcript surfacing."""
    try:
        from harness.declarative_checks import failed_checks_summary_line_from_dicts

        check_line = failed_checks_summary_line_from_dicts(declarative_checks)
    except Exception:
        return summary
    if not check_line:
        return summary
    return f"{summary}\n{check_line}" if summary else check_line


_TURN_CONTEXT_MARKER = "[context for this turn]"
# The marker is a paragraph start and a line of its own. In a sentence it is text of the user.
_TURN_CONTEXT_START = re.compile(r"(?:\A|\n\n)" + re.escape(_TURN_CONTEXT_MARKER) + r"(?:\n|\Z)")

# Separates the static system base from session context composed onto it
# (pilot identity, MCP catalog). Recompose always cuts here first, so a
# re-freeze after compaction or a pilot replacement never stacks a second
# (possibly contradictory) identity block onto a prompt that already has one.
SESSION_CONTEXT_MARKER = "\n\n[session context]\n"
_LEGACY_IDENTITY_MARKER = "\n\nPILOT IDENTITY (authoritative"


def static_system_base(prompt: str) -> str:
    """The system prompt with any composed session context removed."""
    text = str(prompt or "")
    for marker in (SESSION_CONTEXT_MARKER, _LEGACY_IDENTITY_MARKER):
        cut = text.find(marker)
        if cut >= 0:
            text = text[:cut]
    return text
_CODEGRAPH_INJECTION_PREFIX = "CODEGRAPH HAS ALREADY BEEN QUERIED"


def strip_turn_context_trailer(text: str) -> str:
    """Remove append-only turn-context injection from user-visible text.

    Pilots keep the trailer in history (prefix-cache / append-only). Display and
    UI paths must never surface the marker or following CODEGRAPH/WIKI/budget
    blocks. Pure string helper — no session or Puppetmaster dependency.
    """
    if not text:
        return text
    trailer = _TURN_CONTEXT_START.search(text)
    if trailer is not None:
        text = text[:trailer.start()].rstrip()
    stripped = text.lstrip()
    if stripped.startswith(_CODEGRAPH_INJECTION_PREFIX):
        return ""
    return text


# Emitted conversational SSE kinds (chat/auto paths). Intentionally excludes
# SessionEvent kinds and the framing-only "done" sentinel written by sse_pump.
# Keep in sync with yield sites in send_loop / conversation mixins — typing only;
# unknown kinds are not rejected at runtime.
ConvEventKind = Literal[
    "action_result",
    "action_start",
    "assistant_done",
    "auto_halt",
    "auto_status",
    "auto_verify",
    "checkpoint",
    "codegraph_context",
    "command_blocked",
    "command_approval_pending",
    "secret_request",
    "compacting",
    "compaction",
    "distilled",
    "error",
    "interrupted",
    "memory_propose",
    "message",
    "message_delta",
    "notice",
    "pending_review",
    "pilot_resume",
    "prompt_cache_drop",
    "quality_gate",
    "queued_prompt",
    "steer",
    "stream_item_done",
    "swarm_auth_failure",
    "swarm_pending",
    "swarm_result",
    "task_profile",
    "thinking",
    "tool_prep",
    "vault_cite",
    "verification",
    "verifying",
    "vision",
    "wiki_prepared",
    "worker_delta",
]

VALID_CONV_EVENT_KINDS: frozenset[str] = frozenset(get_args(ConvEventKind))

_PORTABLE_TOOL_CALL_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_NONPORTABLE_TOOL_CALL_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
# LiteLLM puts a Gemini thought signature (base64, with "+", "/", "=") into the
# tool call id after this marker. Vertex refuses the next turn with "Invalid
# thought signature" if one byte of it changes.
_THOUGHT_SIGNATURE_ID_MARKER = "__thought__"


def canonicalize_outbound_tool_call_ids(messages: list) -> list:
    """Deep-copy *messages* and rewrite assistant tool_call ids for the wire.

    Persisted history often carries provider-local ids (``run_command:0`` reused
    on every step, colons that OpenCode Go / Muse reject). The outbound request
    needs globally unique ``[A-Za-z0-9_-]`` ids, with each immediately adjacent
    tool-role ``tool_call_id`` rewritten to the same canonical value. Missing or
    empty assistant ids get a stable synthesized id; adjacent missing/empty
    tool results are rewritten in that same order. Mapping is position-stable
    so identical prefixes keep the same ids (prompt cache).
    Never mutates the input list or its nested dicts.
    """
    out = copy.deepcopy(messages if isinstance(messages, list) else [])
    used: set[str] = set()
    i = 0
    n = len(out)
    while i < n:
        msg = out[i]
        tool_calls = msg.get("tool_calls") if isinstance(msg, dict) else None
        if not (isinstance(msg, dict) and msg.get("role") == "assistant" and tool_calls):
            i += 1
            continue
        orig_to_canonical: dict[str, list[str]] = {}
        empty_synthesized: list[str] = []
        for call_idx, tc in enumerate(tool_calls):
            if not isinstance(tc, dict):
                continue
            orig = tc.get("id")
            if orig is None or orig == "":
                canonical = _canonical_tool_call_id("", used, i, call_idx)
                used.add(canonical)
                tc["id"] = canonical
                empty_synthesized.append(canonical)
                continue
            orig_s = str(orig)
            canonical = _canonical_tool_call_id(orig_s, used, i, call_idx)
            used.add(canonical)
            tc["id"] = canonical
            orig_to_canonical.setdefault(orig_s, []).append(canonical)
        j = i + 1
        while j < n:
            nxt = out[j]
            if not (isinstance(nxt, dict) and nxt.get("role") == "tool"):
                break
            raw_id = nxt.get("tool_call_id")
            if raw_id is None or raw_id == "":
                if empty_synthesized:
                    nxt["tool_call_id"] = empty_synthesized.pop(0)
            else:
                pending = orig_to_canonical.get(str(raw_id))
                if pending:
                    nxt["tool_call_id"] = pending.pop(0)
            j += 1
        i = j
    return out


def _canonical_tool_call_id(original: str, used: set[str], msg_idx: int, call_idx: int) -> str:
    portable = _PORTABLE_TOOL_CALL_ID_RE.match(original) or _THOUGHT_SIGNATURE_ID_MARKER in original
    if portable and original not in used:
        return original
    cleaned = _NONPORTABLE_TOOL_CALL_ID_RE.sub("_", original).strip("_")
    if cleaned and cleaned not in used:
        return cleaned
    candidate = f"tc_{msg_idx}_{call_idx}"
    extra = 0
    while candidate in used:
        extra += 1
        candidate = f"tc_{msg_idx}_{call_idx}_{extra}"
    return candidate


def _is_empty_chat_completion_400_stub(raw: str) -> bool:
    """True for the empty chat.completion HTTP 400 Muse/OpenCode Go returns.

    That stub is a completion-shaped JSON body (object chat.completion /
    chatcompletion) with no error message — not a real invalid_request
    explanation. Match narrowly so actionable 400s still surface.
    """
    text = str(raw or "").strip()
    if not re.search(r"\b400\b", text):
        return False
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return False
    try:
        obj = json.loads(text[start : end + 1])
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    kind = str(obj.get("object") or "").lower()
    if kind not in ("chat.completion", "chatcompletion"):
        return False
    err = obj.get("error")
    if isinstance(err, dict) and str(err.get("message") or "").strip():
        return False
    if isinstance(err, str) and err.strip():
        return False
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    first = choices[0]
    if not isinstance(first, dict) or first.get("finish_reason") not in (None, ""):
        return False
    message = first.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return False
    if str(message.get("content") or "").strip():
        return False
    if message.get("tool_calls"):
        return False
    return True


@dataclass
class ConvEvent:
    kind: ConvEventKind
    data: dict = field(default_factory=dict)


# An edit must match the real text of a file, so these results have no mask.
_SHOWS_FILE_TEXT = frozenset({"read_file", "search_files", "edit_file", "hash_edit"})

# Stands in for a CodeGraph slice identical to one already in history.
CG_SECTION_UNCHANGED = "[CodeGraph context unchanged from the previous turn -- see above]"


def _unchanged_section(kind: str) -> str:
    return f"[{kind} context unchanged from the previous turn -- see above]"


_TURN_CONTEXT_POOL = None
_TURN_CONTEXT_POOL_LOCK = threading.Lock()
# CodeGraph and wiki lookups share this many seconds before the pilot request.
# A lookup still running then is left out of the turn: its own timeouts are
# 30 s (CodeGraph) and two HTTP calls (wiki), which users felt as a frozen turn.
TURN_CONTEXT_BUDGET_S = 2.5


def _submit_turn_context(fn, *args):
    """Run one turn-context builder on a worker, in a copy of this context."""
    global _TURN_CONTEXT_POOL
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    with _TURN_CONTEXT_POOL_LOCK:
        if _TURN_CONTEXT_POOL is None:
            _TURN_CONTEXT_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="turn-context")
    return _TURN_CONTEXT_POOL.submit(contextvars.copy_context().run, fn, *args)


def _turn_context_result(future, deadline: float) -> str:
    if future is None:
        return ""
    try:
        return future.result(timeout=max(0.0, deadline - time.monotonic())) or ""
    except Exception:
        return ""


def _timed_call(fn, *args):
    """(result, seconds) of one turn-context builder run on the pool."""
    started = time.monotonic()
    return fn(*args), time.monotonic() - started


def _join_timed_turn_context(future, started: float, deadline: float, timing: Any, phase: str) -> str:
    """Wait for a ``_timed_call`` future up to ``deadline`` and record its time.

    A lookup cut at the deadline records the time it ran until the cut.
    """
    if future is None:
        return ""
    try:
        value, seconds = future.result(timeout=max(0.0, deadline - time.monotonic()))
    except Exception:
        value, seconds = "", time.monotonic() - started
    if timing is not None:
        timing.record_phase(phase, seconds)
    return value or ""


def _fit_context_parts(total: int, fixed: list, talk: list) -> tuple:
    """The parts of the context as they add up to ``total``, the count of the provider.

    The parts are an estimate of 4 characters for one token. Code, numbers and hidden
    reasoning in the conversation take up to twice as many tokens, so a larger count belongs
    to ``talk``. A smaller count makes each part smaller."""
    guess = sum(fixed) + sum(talk)
    if total <= 0 or guess <= 0 or total == guess:
        return fixed, talk
    if total < guess:
        fixed = [n * total // guess for n in fixed]
        talk = [n * total // guess for n in talk]
    else:
        room, spoken = total - sum(fixed), sum(talk)
        talk = [n * room // spoken for n in talk] if spoken else talk
    return fixed, talk[:-1] + [total - sum(fixed) - sum(talk[:-1])]


def _session_tools_profile(session: Any, profile: Optional[str]) -> Optional[str]:
    """Highest task profile seen this session, for the tool schema only.

    STANDARD and DEEP show the same tools, but STANDARD compacts their
    descriptions, so each flip rebuilt tools[] and the cached prefix behind it
    (112 STANDARD/DEEP flips in 1,581 consecutive turns). The schema now only
    grows: MICRO < STANDARD < DEEP.
    """
    from .task_profile import DEEP, MICRO, STANDARD, normalize_profile

    rank = {MICRO: 0, STANDARD: 1, DEEP: 2}
    current = normalize_profile(profile) if profile else None
    high = getattr(session, "_tools_profile_high", None)
    if current not in rank:
        return high or profile
    if high is None or rank[current] > rank.get(high, -1):
        session._tools_profile_high = current
        return current
    return high


def _tag_pilot_for_metering(driver: Any, session: "ConversationalSession") -> None:
    """Attribute every call this pilot makes to its session (usage ledger)."""
    import weakref

    owner = weakref.ref(session)

    def tags() -> dict:
        s = owner()
        return {"session_id": getattr(s, "harness_session_id", "") or None, "purpose": "pilot"} if s else {}

    try:
        driver.metering_tags = tags
    except Exception:
        pass


# llama.cpp router and some OpenAI-compatible servers: "model 'Foo-Q4_K_M' not
# found" (idea from Hermes Agent, MIT, Nous Research). "tool 'x' not found" is
# not a missing model.
_QUOTED_MISSING_MODEL = re.compile(
    r"\bmodel\s+(['\"`])[^'\"`\s]{1,200}\1\s+(?:was\s+|is\s+)?not\s+found"
)
_BAD_KEY = re.compile(r"\b(?:invalid|incorrect)[ _](?:x-)?api[ _-]?key|\bapi key not valid")
_MISSING_TOOL = re.compile(
    r"\btool\s+(['\"`])[^'\"`\s]{1,200}\1\s+(?:was\s+|is\s+)?(?:not\s+found|does\s+not\s+exist)"
)
# The fault names a parameter of the request and not the model.
_PARAMETER_FAULT = re.compile(
    r"\b(?:unknown|unsupported|unrecognized|invalid)(?: \w+)? (?:param(?:eter)?|argument|field|option)s?\b"
    r"|\b(?:parameter|argument|field|option)s?\b[^.]{0,80}\bdoes(?: not|n't) exist"
)

# An Autopilot run stops after this many rounds in a row that end with an error.
_MAX_ERROR_ROUNDS = 3


def _each_line_must_pass(command: str) -> str:
    """A verify command of many lines, made to stop at the first line that fails.

    ``set -e`` is the rule of CI systems. cmd.exe runs only the first line of a
    text, so its lines become one. There a ``^`` at the end of a line continues it.
    """
    if os.name == "nt":
        command = re.sub(r"(?<!\^)((?:\^\^)*)\^(?:\r?\n|\Z)", r"\1", command)
    lines = [line for line in command.splitlines() if line.strip()]
    if len(lines) < 2:
        return command
    if os.name == "nt":
        return " && ".join(f"({line})" for line in lines)
    return "set -e\n" + command


class ConversationalSession(
    PromptQueueMixin,
    SteerMixin,
    AdapterResolveMixin,
    CompactionContextMixin,
    LocalJobsMixin,
    ConversationJobsMixin,
    WikiDistillMixin,
    ReviewMemoryMixin,
    SendLoopMixin,
    BusyControlMixin,
    ToolDispatchMixin,
):
    @property
    def pilot(self) -> Any:
        return self.__dict__.get("_pilot")

    @pilot.setter
    def pilot(self, driver: Any) -> None:
        self.__dict__["_pilot"] = driver
        _tag_pilot_for_metering(driver, self)

    @property
    def _display_transcript(self) -> DisplayRows:
        return self._display_rows

    @_display_transcript.setter
    def _display_transcript(self, rows) -> None:
        self._display_rows = rows if isinstance(rows, DisplayRows) else DisplayRows(rows or ())

    def __init__(self, config: HarnessConfig) -> None:
        self.config = config
        import tempfile
        from harness.context_budget import budget_for_context_window
        self.context_budget_config = budget_for_context_window(config.max_context_tokens)
        self.state_dir = config.state_dir or tempfile.mkdtemp(prefix="pilot-")
        try:
            from .privacy_paths import hand_over_rules

            hand_over_rules(self.state_dir)
        except Exception:
            pass
        try:
            from harness.spill_registry import sweep_expired_spills

            raw_retention = os.environ.get("HARNESS_SPILL_RETENTION_DAYS", "").strip().lower()
            if raw_retention and raw_retention not in ("0", "off", "none", "forever"):
                retention_days = int(raw_retention)
                if retention_days > 0:
                    sweep_expired_spills(self.state_dir, retention_days)
        except Exception:
            pass
        # Harness session id (from SessionStore) for savings-ledger dedupe scope.
        self.harness_session_id: str = ""
        # Swarm job id for per-job tool-output savings attribution (worker sessions).
        self.savings_job_id: str = ""
        # Provider-aware pilot: 'provider:model' spans any provider whose key is
        # set; a bare model resolves against available providers, else OpenRouter.
        try:
            self.pilot = prov.build_pilot(config.driver)
        except prov.ProviderError as exc:
            # fall back to the eval registry (OpenRouter field) for known names
            try:
                if not config.driver.strip():
                    raise KeyError(config.driver)
                self.pilot = prov._finalize_driver(reg.build(config.driver, reach=config.reach))
            except KeyError:
                from pmharness.drivers.unavailable import UnavailablePilotDriver
                self.pilot = UnavailablePilotDriver(config.driver, str(exc))
        # Propagate repo/adapter for the bridge. Never clobber a different
        # live workspace — deferred multi-session builds race switches.
        # Never stamp demo into the process env for a live repo (boot poison).
        if config.repo:
            from .repo_env import publish_harness_repo
            publish_harness_repo(config.repo, force=False)
        from .swarm_adapter import ensure_repo_swarm_adapter, publish_swarm_adapter
        ensure_repo_swarm_adapter(config)
        if config.swarm_adapter:
            publish_swarm_adapter(config.swarm_adapter, repo=config.repo or "")
        try:
            from .browser_auth import ensure_shared_browser_env
            ensure_shared_browser_env(snapshot=False)
        except Exception:
            pass
        # self-learning: catalog ACTIVE skills in the frozen prefix (name,
        # description, slug). Bodies are retrieved per turn, not stuffed into
        # history[0]. Pending skills are NOT cataloged. Enabled Agent Plugins
        # v1 skills are cataloged alongside (namespaced); SkillStore files are
        # never mutated by portable plugins.
        self._skills = SkillStore()
        system = WORKER_SYSTEM if getattr(config, "no_delegation", False) else pilot_system(config.repo or "")
        active = self._skills.list("active")
        plugin_skills = []
        try:
            from .plugin_registry import list_enabled_plugin_skills
            plugin_skills = list(list_enabled_plugin_skills() or [])
        except Exception:
            plugin_skills = []
        self._retrievable_skills = list(active) + list(plugin_skills)
        catalog = format_skill_catalog(self._retrievable_skills)
        if catalog:
            system = system + "\n\n" + catalog
        # standing conventions (always-on, terse) -- distinct from task skills
        self._rules = RuleStore()
        active_rules = self._rules.list("active")
        if active_rules:
            rules_block = "\n".join(f"- {r.text}" for r in active_rules)
            system = (system + "\n\n# Standing rules (ALWAYS honor)\n" + rules_block)
        # durable memory (persistent across sessions -- user facts and preferences)
        self._memory = SessionMemory(
            MemoryStore(), lambda: getattr(self, "harness_session_id", "") or ""
        )
        mem_block = self._memory.render_block(getattr(config, "repo", "") or "")
        if mem_block:
            system = (
                system
                + "\n\n# Durable memory (CONTEXT ONLY -- prior user/project "
                "facts and preferences). It is never current execution evidence "
                "or a current finding. Re-verify code, runtime, version, and "
                "environment claims with this session's tools; report anything "
                "unobserved as not verified.\n"
                + mem_block
            )
        # workspace rules (auto-loaded from repository if available)
        ws_rules = load_workspace_rules(config.repo)
        self._workspace_rules_block = ws_rules or ""
        if ws_rules:
            system = system + ws_rules
        # the running transcript with the pilot (conversation memory)
        self._history: list[dict] = [{"role": "system", "content": system}]
        # Per-turn context-token estimate cache. _estimate_context_tokens is
        # called on the compaction hot path and elsewhere; walking the whole
        # history on every call is O(n) work repeated many times per turn.
        # The cache is keyed on len(self._history) so any append/replace that
        # changes length auto-invalidates. For in-place same-length rebuilds
        # (e.g. _sanitize_tool_pairs) we call _invalidate_ctx_cache() explicitly.
        self._ctx_token_cache: Optional[int] = None
        self._ctx_token_cache_len: int = -1
        # parallel clean transcript for rendering in UI
        self._display_transcript = []
        # One-slot stash for Hermes-style message-edit Revert (set by rewind).
        self._rewind_stash = None  # type: ignore[assignment]
        # tracking background swarm job IDs for the session
        self._session_job_ids: list[str] = []
        # run_flow runs of this session: run_id -> {objective, delivered, since,
        # status}. Written only under _busy (dispatch and drain); see flows.py.
        self._flow_runs: dict = {}
        # optional durable-knowledge integration (portable-llm-wiki)
        self._wiki = WikiClient()
        from .config import parse_truthy

        self._wiki_auto = bool(getattr(config, "wiki_auto", False)) or parse_truthy(
            os.environ.get("HARNESS_WIKI_AUTO", "")
        )
        # Local-model wiki orchestration: the cheap pilot structures a raw digest
        # into entity/concept/decision pages BEFORE ingest, so the wiki never pays
        # for a frontier orchestrator. Default = prepare-and-approve (human gates
        # what lands in durable cross-LLM memory). Opt into silent auto-ingest with
        # HARNESS_WIKI_ORCHESTRATE=auto for a trusted repo.
        _wo = os.environ.get("HARNESS_WIKI_ORCHESTRATE", "").strip().lower()
        self._wiki_orchestrate = _wo in ("1", "true", "yes", "auto", "approve", "on")
        self._wiki_orchestrate_auto = _wo == "auto"
        self._wiki_prepared_hwm = 0  # findings count at last prepare, dedupe re-runs
        # optional MCP integration -- set by the server so the pilot can call MCP tools
        self._mcp = None
        # optional server hook: bust wiki graph/status cache after in-process ingest
        self._on_wiki_ingest = None
        from .tool_discovery import ToolCatalog
        self._tool_catalog = ToolCatalog()
        # Frozen tools[] for prompt-cache prefix stability. First successful
        # visible_schema build is reused until an explicit hatch (manage_mcp
        # add/remove/reload, /reload-mcp, discovery_enabled toggle) or the
        # activated set changes (search_tools / lazy activate).
        self._tools_schema_snapshot: Optional[list] = None
        self._tools_schema_discovery: Optional[bool] = None
        self._tools_schema_activated: Optional[frozenset] = None
        self._checkpoints = CheckpointStore(config.repo)
        self._session_actions = SessionActionStore()
        # tool_call_id -> started, for this turn only. Picks the stub wording.
        self._tool_call_starts: dict = {}
        self._steer_queue = SteerQueueView(self._session_actions)
        self._loop_state = SessionLoop()
        self._steer_lock = threading.Lock()
        self._steer_pending = False
        # The limit of Autopilot that ends the running step after its action.
        self._auto_limit = ""
        self._steer_now_id = ""  # "Send now": the running step ends for this steer.
        # Set by drop_queued_steers / interrupt; flushed as ConvEvent("notice")
        # by the abandoned stream or the next inject/drain boundary check.
        self._pending_steer_drop_notice = None
        # Set by interrupt when owned tool procs cannot be confirmed dead;
        # flushed as ConvEvent("notice") alongside steer-drop (Stop honesty).
        self._pending_owned_command_orphan_notice = None
        # PROMPT QUEUE: distinct from and complementary to the steer queue.
        # steer = an OUT-OF-BAND interrupt that redirects the CURRENT running turn
        # (injected into the last tool result or delivered at finalization).
        # prompt_queue = a "playlist" of FULL user prompts that each run as their
        # OWN complete turn, one after the previous fully finishes. Items are
        # editable/removable/reorderable BEFORE they run. Drained at the turn-
        # completion boundary AFTER any pending steers so steer keeps priority.
        # Shape: [{"id": str, "text": str}, ...]. Never raises.
        self._prompt_queue: list[dict] = []
        self._prompt_queue_lock = threading.RLock()
        # self-learning: accumulate this session's real findings for distillation
        self._session_findings: list = []
        self._first_objective: str = ""
        # token accounting for the autobudget governor (real metering, not a stub)
        self._tokens_used: int = 0
        self._tokens_in: int = 0   # cumulative prompt tokens (for accurate cost)
        self._tokens_out: int = 0  # cumulative completion tokens
        self._tokens_cached: int = 0  # cumulative prompt tokens served from cache
        # Cache-write tokens (Anthropic/Bedrock); billed at a premium vs input.
        self._tokens_cache_write: int = 0
        # Measured TTL buckets only — inferred Anthropic splits stay at 0 here.
        self._tokens_cache_write_5m: int = 0
        self._tokens_cache_write_1h: int = 0
        # Delegated-worker cost tracked as DOLLARS at each worker's OWN model
        # rate, plus a parallel token split, so the session cost is not computed
        # by repricing worker tokens at the (possibly much cheaper) pilot rate.
        # server.py prices (pilot tokens = _tokens_* - _worker_tokens_*) at the
        # pilot rate and ADDS _worker_cost_usd for the worker portion. Without
        # this, a worker on opus ($5/$25) whose tokens were merged into the pool
        # and repriced at a cheap pilot rate under-reported the session total.
        self._worker_cost_usd: float = 0.0
        self._worker_tokens_in: int = 0
        self._worker_tokens_out: int = 0
        # Worker prompt-cache reads folded into ``_tokens_cached``. /api/usage
        # subtracts this split (not swarm store totals) so independent swarm
        # cache never zeros legitimate pilot cache attribution.
        self._worker_tokens_cached: int = 0
        # Provider-billed pilot spend (OpenRouter ``usage.cost``). When present,
        # /api/usage prefers this over token*catalog estimates for the covered
        # token slice so session spend matches the provider receipt.
        self._provider_cost_usd: float = 0.0
        self._provider_billed_tokens_in: int = 0
        self._provider_billed_tokens_out: int = 0
        self._provider_billed_tokens_cached: int = 0
        self._provider_billed_tokens_cache_write: int = 0
        self._provider_billed_tokens_cache_write_5m: int = 0
        self._provider_billed_tokens_cache_write_1h: int = 0
        # Subscription / plan pilots (Cursor CLI, ChatGPT Codex, …) burn credits
        # rather than API dollars. Cost UI labels these ``plan_estimated`` when
        # no provider usage.cost receipt is available.
        self._plan_billing: bool = _driver_is_plan_billing(
            getattr(getattr(self, "config", None), "driver", "") or ""
        )
        self._price_source: str = ""
        # The governing AutoBudget for the CURRENT fully-auto run, if any. Set
        # by run_auto for the duration of the run and cleared afterward. When
        # present it is threaded (as a child()) into every worker/swarm spawned
        # during the run so the whole pilot->swarm->worker spawn tree shares
        # ONE decrementing ceiling that never resets per level. None in
        # supervised mode -- so supervised workers keep their own default.
        self._auto_budget: Optional["AutoBudget"] = None
        # Most recent turn's REAL prompt (input) token count, as billed by the
        # driver for the current history. 0 until a real response is metered;
        # used to make the live context estimate track reality instead of the
        # chars//4 heuristic (see _estimate_context_tokens).
        self._last_prompt_tokens: int = 0
        # Experiment-gated tool-schema token EMA (HARNESS_SCHEMA_TOKEN_CALIBRATION).
        from .schema_token_calibration import SchemaTokenCalibrator

        self._schema_token_calibrator = SchemaTokenCalibrator()
        # Wall-clock time of the last metered prompt (cache activity). Used by
        # standing-economics TTL forecasts; None until the first real turn.
        self._last_prompt_cache_activity_at: Optional[float] = None
        # Last metered turn's cache-read tokens (for cache-hot compaction defer).
        self._last_turn_cache_read_tokens: int = 0
        # concurrency: a single ConversationalSession is single-flight. Two
        # concurrent send()/run_auto() calls would interleave self._history and
        # corrupt the transcript, so we reject re-entrant streams rather than
        # silently corrupting. (The harness is a local single-user tool.)
        self._busy = threading.Lock()
        self._busy_since = 0.0  # monotonic time the lock was acquired (0 = free)
        # Monotonic time of the current owner's last real outbound event.
        self._busy_last_progress = 0.0
        # The steps (commands, tools) that run now, and the turn that the watchdog ended.
        self._open_steps: set = set()
        self._reaped_gen = 0
        # Finished workers of a run_parallel wave whose other workers still run.
        self._wave_results: list = []
        self._interrupt_requested = False  # user hit Stop; allow faster busy recovery
        # After Stop: report runners idle + suppress swarm keep-alive resume until
        # the next real user send (abandoned generator may still hold _busy).
        self._stop_holds_idle = False
        # Set by interrupt() only when _busy was held: late steers raced during
        # that abandoned generation are dropped on the next acquire. Idle-session
        # Stop must not wipe legitimate ready-session steers on the next send.
        self._steer_boundary_drop_on_acquire = False
        # Generation guard for the single-writer lock. The watchdog can force-
        # release a wedged turn's _busy so drain/new turns recover (audit finding
        # #6); the generation lets the reaped turn's own finally detect it was
        # reaped and skip its release, so it can never free a lock a LATER turn
        # now holds (which would break the single-writer invariant). _busy_meta
        # guards these two fields and the release decision.
        self._busy_gen = 0
        self._busy_meta = threading.Lock()
        # cooperative cancel: set by explicit Stop (/api/session/interrupt), not
        # by SSE view detach (Phase A: detach drains; only interrupt cancels)
        # so run_auto halts promptly instead of burning budget for a gone client.
        self._cancel = threading.Event()
        self._stop_scopes = set()  # Open requests that Stop ends (stoppable_request).
        from .cache_keep_warm import CacheKeepWarm
        self.retain_reasoning = False
        self.cache_keep_warm = CacheKeepWarm(self)
        # auto-distill: when on, run_auto proposes PENDING skill/rule candidates on
        # completion (still human-gated for approval). On by default.
        env_val = os.environ.get("HARNESS_AUTO_DISTILL", "").strip().lower()
        if env_val:
            self._auto_distill = env_val not in ("0", "false", "no", "off")
        else:
            self._auto_distill = True

        # Track tool calls and error recovery for hard task trigger
        self._total_tool_calls = 0
        self._error_then_recovery_seen = False
        self._has_tool_failure = False
        self._turn_count = 0
        self._corrections = []

        # High-water marks to avoid duplicate auto-distill on the same signal
        self._distilled_findings_hwm = 0
        self._distilled_tool_calls_hwm = 0
        self._distilled_corrections_hwm = 0
        # diff review: opt-in mode to hold agent edits for approval
        from .config import parse_truthy

        self._review_edits_before_apply = parse_truthy(
            os.environ.get("HARNESS_REVIEW_EDITS_BEFORE_APPLY", "")
        )
        self._pending_reviews = {}
        self._pending_reviews_lock = threading.Lock()
        # Command safety guard for FULL-AUTO mode: when running unattended, screen
        # each shell command for irreversible/remote/escalating patterns and pause
        # for human approval on a DANGER verdict (the safety an autonomous loop
        # lacks vs interactive co-working, where the human sees every command).
        # HARNESS_AUTO_COMMAND_GUARD=off disables it (NOT recommended with SSH
        # reachable + timeouts off). Default ON.
        self._auto_command_guard = os.environ.get("HARNESS_AUTO_COMMAND_GUARD", "").strip().lower() not in ("0", "false", "no", "off")
        self._auto_mode = False  # set True only for the duration of run_auto()
        # End-of-turn memory proposals (interactive only). Agent memory-add queues
        # here instead of writing; flushed as non-blocking Save/Skip cards after
        # assistant_done. Never used under Autopilot (_auto_mode).
        self._pending_memory_proposals: dict = {}
        self._turn_memory_queue: list = []
        # Continual harness refine queue (kinds memory|rule|skill|role).
        self._turn_refine_queue: list = []
        self._harness_refine = None
        # Sticky session GOAL (JSON under state_dir; not transcript-only).
        from .session_goal import SessionGoalStore

        self._goal_store = SessionGoalStore(self.state_dir)
        self._session_goal = self._goal_store.load()
        # Session scratch bindings (L1 durable key/value; survives compact).
        from .session_scratch import SessionScratchStore

        self._scratch_store = SessionScratchStore(
            self.state_dir, lambda: self.harness_session_id or ""
        )
        from .todo import SessionTodoStore

        self._todo_store = SessionTodoStore(self.state_dir)
        self._todo_phases = []
        # Host quality gate (optional; disabled when quality_gate_cmds empty).
        from .quality_gate import QualityGateRunner

        self._quality_gate = QualityGateRunner.from_config(config)
        self._pending_command_approvals = {}
        self._pending_secret_requests = {}
        self._command_approval_lock = threading.Lock()
        self._approved_commands = set()  # command hashes the user one-click approved
        self._edited_paths = set()
        self._mentioned_paths = set()
        self._approval_sweeper = None
        self._approval_sweep_stop = threading.Event()
        self._state = "idle"
        
        import queue
        import concurrent.futures
        self._apply_lock = threading.Lock()
        # 0: no limit. The pool starts a thread only when a worker needs one.
        _max_workers = max(0, int(getattr(config, "max_workers", 0) or 0))
        self._swarm_pool = concurrent.futures.ThreadPoolExecutor(max_workers=_max_workers or 10_000)
        self._swarm_results: queue.Queue = queue.Queue()
        self._swarm_futures: set[concurrent.futures.Future] = set()
        self._swarm_futures_lock = threading.Lock()
        # With a limit set, at most 4x that count waits or runs: the queue of the
        # pool has no end of its own. The pilot gets a notice (see _submit_swarm).
        self._swarm_capacity = _max_workers * 4
        # Resource-pressure admission: one probe per logical batch (see
        # admission_group on _submit_swarm). Existing swarm capacity and pool
        # semaphores remain the owners of concurrency slots.
        self._resource_admission_grants: set[str] = set()
        self._resource_admission_denied: set[str] = set()
        self._resource_admission_lock = threading.Lock()
        self._last_resource_pressure_decision = None
        self._last_swarm_submit_reason: str | None = None
        self._interrupted_swarms = False
        # In-process provider-native worker jobs (job_id "local-*"). These run on
        # the user's own provider key instead of a Puppetmaster adapter, so they
        # never land in the durable job store the swarm panel reads. Without a
        # live registry the panel shows "No swarm jobs yet" while a worker is
        # visibly running. Keyed by job_id; shaped like store jobs so the SwarmPane
        # renders them uniformly. Merged into /api/swarm/live.
        self._local_jobs: dict[str, dict] = {}
        self._local_jobs_lock = threading.Lock()
        # Per-job cooperative cancel flags. Python threads cannot be force-killed,
        # so cancelling a local worker is best-effort: we set this Event and the
        # worker checks it at its wall-clock boundary (see _run_edit_worker_bounded).
        # A set event flips the job to a terminal 'cancelled' state immediately for
        # the UI even though the underlying provider call may run to completion.
        self._local_job_cancels: dict[str, "threading.Event"] = {}
        # On-disk mirror of _local_jobs so provider-worker history survives a
        # backend restart (the durable store already persists adapter jobs; this
        # in-memory dict was the only piece lost across restarts).
        self._local_jobs_path = os.path.join(self.state_dir, "swarm_local_jobs.json")
        # On-disk mirror of the server-side prompt queue so queued prompts
        # survive a backend restart (transcripts and swarm_local_jobs already
        # persist; the in-memory _prompt_queue was the only piece lost).
        self._prompt_queue_path = ""  # Bound after the real session ID is known.
        # In-flight implement objectives, so the same objective cannot be
        # dispatched concurrently (audit finding #2). The "one objective -> one
        # worker / disjoint file sets" rule lived only in the system prompt; this
        # enforces it in code, which stops the PATCH-DID-NOT-APPLY re-dispatch
        # loop where a duplicate worker races the original against a moving tree.
        self._inflight_objectives: set[str] = set()
        self._inflight_lock = threading.Lock()
        # Per-originating-user-turn guard / stagnation / failed-resume state.
        # Cleared on fresh user messages; preserved across model steps and
        # keep-alive resume for the same originating turn.
        self._turn_guard_state = None
        self._repeat_tool_chain = None
        self._stagnation_key = None
        self._stagnation_results: list[int] = []
        self._stagnation_waited = False
        self._failed_objective_resume_counts: dict[str, int] = {}
        # Adaptive task depth for the current originating user turn.
        self._task_profile: str = ""
        self._task_profile_source: str = ""
        self._task_profile_escalated_from: Optional[str] = None
        self._jev_judgment = None
        # Session-level explicit swarm obligation (survives interstitial turns).
        self._pending_swarm_mandate = None
        self._pending_swarm_active = False
        self._synthetic_tool_call_seq = 0
        self._task_tx = None
        self._turn_ran_command = False
        self._edits_after_command = []
        self._verify_remind_count = 0
        self._turn_user_message = ""
        self._turn_verification = ""
        # Per-message CodeGraph slice cache. The codegraph_context() call is a
        # blocking Node subprocess (~270-500ms) -- recomputing it on every step
        # of a multi-step turn (same query) is pure dead time stacked in front of
        # the first token. Cache the slice keyed by the user message so it is
        # computed at most once per turn and reused across all steps.
        self._cg_cache_key = None
        self._cg_cache_section = ""
        self._cg_cache_symbols = 0
        # Per-message wiki grounding cache (mirrors CodeGraph cache above).
        self._wiki_cache_key = None
        self._wiki_cache_section = ""
        # Tracks prose already streamed to the client this turn via the
        # StreamingSayExtractor, so the final `message` event can mark itself as
        # already-shown (the frontend finalizes the streaming bubble in place
        # rather than re-dumping the text).
        self._streamed_prose = ""
        # Per-turn output budget from +Nk / +Nk! user directive (Round 10).
        self._turn_budget: Optional[dict] = None
        self._turn_output_tokens: int = 0
        # Append-only context mode (Round 11): frozen system prefix for KV reuse.
        self._append_only: Optional[bool] = None
        self._frozen_system_prompt: Optional[str] = None
        self._last_rendered_prompt: str = ""
        self._prefix_stable_turns: int = 0
        # Compaction summarizer: after timeout/fail, skip LLM and use extractive
        # fallback until this monotonic deadline (Hermes-style cooldown).
        self._compaction_fail_until: float = 0.0
        # Restore a still-live deadline from the journal. Expired → 0.
        try:
            self._restore_compaction_fail_until()
        except Exception:
            self._compaction_fail_until = 0.0
        # Latest compaction attempt diagnostic (reason code for manual compact API).
        self._last_compaction_attempt: dict = {"reason": "below_trigger"}
        # Reload any persisted provider-worker / command-job history from a
        # prior process so the swarm panel keeps its history across a backend
        # restart. Wave 4: unfinished command children heal from launch-
        # checkpoint facts into an honest terminal; rows with a durable
        # terminal receipt are never reopened or rerun solely because SSE
        # disappeared. Stale provider 'running' jobs are marked interrupted.
        self._load_local_jobs()
        # Prompt playlist binding happens at attach, after session identity exists.

    def state(self) -> str:
        if self._state == "thinking":
            return "thinking"
        if self.has_pending_swarms():
            return "awaiting_swarm"
        return self._state

    def reload_session_goal(self) -> None:
        """Bind persistent goal state once per session ownership change."""
        from .session_goal import SessionGoalStore

        session_id = self.harness_session_id or ""
        store = getattr(self, "_goal_store", None)
        if (store is not None and store.session_id == session_id
                and store.state_dir == self.state_dir):
            return
        self._goal_store = SessionGoalStore(self.state_dir, session_id=session_id)
        self._session_goal = self._goal_store.load()

    def session_goal_dict(self) -> dict:
        """Public goal snapshot for /api/session/state (chip-ready JSON)."""
        goal = getattr(self, "_session_goal", None)
        if goal is None:
            return {"text": "", "status": "cleared"}
        return goal.to_dict()

    def _persist_session_goal(self) -> None:
        store = getattr(self, "_goal_store", None)
        goal = getattr(self, "_session_goal", None)
        if store is not None and goal is not None:
            store.save(goal)

    def set_session_goal(
        self,
        text: str,
        token_budget: Optional[int] = None,
        output_token_cap: Optional[int] = None,
    ) -> dict:
        from .session_goal import SessionGoal

        if not hasattr(self, "_session_goal") or self._session_goal is None:
            self._session_goal = SessionGoal()
        self._session_goal.set(
            text, token_budget=token_budget, output_token_cap=output_token_cap,
        )
        self._persist_session_goal()
        return self._session_goal.to_dict()

    def pause_session_goal(self) -> dict:
        goal = getattr(self, "_session_goal", None)
        if goal is None:
            return {"text": "", "status": "cleared"}
        goal.pause()
        self._persist_session_goal()
        return goal.to_dict()

    def resume_session_goal(self) -> dict:
        goal = getattr(self, "_session_goal", None)
        if goal is None:
            return {"text": "", "status": "cleared"}
        goal.resume()
        self._persist_session_goal()
        return goal.to_dict()

    def complete_session_goal(self) -> dict:
        goal = getattr(self, "_session_goal", None)
        if goal is None:
            return {"text": "", "status": "cleared"}
        goal.complete()
        self._persist_session_goal()
        return goal.to_dict()

    def clear_session_goal(self) -> dict:
        goal = getattr(self, "_session_goal", None)
        if goal is None:
            return {"text": "", "status": "cleared"}
        goal.clear()
        self._persist_session_goal()
        return goal.to_dict()

    def enqueue_goal_continuation(self) -> Optional[dict]:
        """Enqueue a one-sentence sticky-goal reminder (host may call after a turn)."""
        goal = getattr(self, "_session_goal", None)
        if goal is None or not goal.is_active():
            return None
        reminder = goal.continuation_prompt()
        if not reminder or not hasattr(self, "enqueue_prompt"):
            return None
        # Avoid stacking duplicate goal reminders in the playlist.
        from .session_goal import CONTINUATION_HEAD

        marker = CONTINUATION_HEAD
        try:
            for item in self.list_prompts():
                if isinstance(item, dict) and marker in str(item.get("text") or ""):
                    return None
        except Exception:
            pass
        item = self.enqueue_prompt(reminder, source="goal_mode")
        goal.record_turn_usage(continuation=True)
        self._persist_session_goal()
        return item if isinstance(item, dict) else {"ok": True}

    def propose_refine(
        self,
        *,
        kind: str = "memory",
        text: str = "",
        scope: str = "global",
        category: str = "general",
        name: str = "",
        body: str = "",
    ) -> dict:
        """Slash /refine and API create a pending card on the existing controller."""
        from .harness_refine import get_refine_controller

        prop = get_refine_controller(self).propose(
            kind=kind,
            text=text,
            scope=scope,
            category=category,
            name=name,
            body=body,
        )
        if prop is None:
            return {"ok": False, "error": "refine proposal rejected"}
        out = prop.to_dict()
        out["ok"] = True
        return out

    def accept_refine_proposal(self, proposal_id: str) -> dict:
        from .harness_refine import get_refine_controller

        return get_refine_controller(self).accept(proposal_id)

    def dismiss_refine_proposal(self, proposal_id: str) -> dict:
        from .harness_refine import get_refine_controller

        return get_refine_controller(self).dismiss(proposal_id)

    def rollback_refine(self) -> dict:
        from .harness_refine import get_refine_controller

        return get_refine_controller(self).rollback()

    def handle_refine_slash(self, raw: str) -> dict:
        from .harness_refine import get_refine_controller

        return get_refine_controller(self).handle_slash(raw)

    def refine_history(self, *, limit: int = 50) -> list:
        from .harness_refine import get_refine_controller

        return get_refine_controller(self).list_history(limit=limit)

    def _command_approval_lock_guard(self) -> threading.Lock:
        """Return the approval lock, installing one on legacy/minimal sessions.

        Reload/rewind helpers and some unit fixtures construct a
        ``ConversationalSession`` via ``__new__`` without running ``__init__``.
        Pending-approval restore must still be safe there without weakening
        locking on fully constructed sessions (always a real ``threading.Lock``).

        Installation of the lock and empty containers is serialized through a
        module-level install lock so concurrent first-touch on a minimal session
        cannot publish distinct Lock/set/dict instances.
        """
        lock = getattr(self, "_command_approval_lock", None)
        pending = getattr(self, "_pending_command_approvals", None)
        approved = getattr(self, "_approved_commands", None)
        if lock is not None and pending is not None and approved is not None:
            return lock
        with _COMMAND_APPROVAL_INSTALL_LOCK:
            lock = getattr(self, "_command_approval_lock", None)
            if lock is None:
                lock = threading.Lock()
                self._command_approval_lock = lock
            if getattr(self, "_pending_command_approvals", None) is None:
                self._pending_command_approvals = {}
            if getattr(self, "_approved_commands", None) is None:
                self._approved_commands = set()
            return lock

    @staticmethod
    def _approval_workspace_key(workspace_root: str) -> str:
        return os.path.normcase(os.path.realpath(workspace_root or ""))

    _COMMAND_HASH_HEX = re.compile(r"^[0-9a-f]{64}$")

    def _display_command_approval_row(
        self,
        pending: dict,
        *,
        status: str,
    ) -> dict:
        """Serialize a durable display-transcript command-approval card."""
        row = {
            "type": "command_approval",
            "approval_protocol": 1,
            "approval_id": pending.get("approval_id") or "",
            "action_id": pending.get("action_id") or "",
            "id": pending.get("action_id") or pending.get("command_hash") or "",
            "command": pending.get("command") or "",
            "command_hash": pending.get("command_hash") or "",
            "session_id": pending.get("session_id") or "",
            "workspace_root": pending.get("workspace_root") or "",
            "category": pending.get("category") or "",
            "reason": pending.get("reason") or "",
            "matched": pending.get("matched") or "",
            "status": status,
        }
        if pending.get("always"):
            row["always"] = True
        amendment = pending.get("suggested_amendment") or ""
        if amendment:
            row["suggested_amendment"] = amendment
        smart = pending.get("smart_approve")
        if isinstance(smart, dict) and smart.get("action"):
            row["smart_approve"] = {
                "action": str(smart.get("action") or ""),
                "reason": str(smart.get("reason") or ""),
            }
        return row

    def _pending_command_approval_from_display_row(self, row: Any) -> Optional[dict]:
        """Validate a durable pending approval card for decision-state restore.

        Decided, mismatched, or malformed rows return ``None`` and stay
        display-only. Never trusts a row enough to pre-approve a command.
        """
        if not isinstance(row, dict):
            return None
        if row.get("type") != "command_approval":
            return None
        if (row.get("status") or "") != "pending":
            return None
        command_hash = str(row.get("command_hash") or "").strip().lower()
        if not self._COMMAND_HASH_HEX.fullmatch(command_hash):
            return None
        command = row.get("command") or ""
        if not isinstance(command, str) or not command.strip():
            return None
        # Cryptographic bind: refuse benign-card / evil-hash escalation.
        # Mismatched rows stay display-only and can never authorize. The guard
        # can also ask about the command with the interpreter of the workspace.
        if command_hash != hashlib.sha256(command.encode("utf-8")).hexdigest():
            from .command_preflight import resolve_command_preflight

            rewritten = resolve_command_preflight(command, self.config.repo or "")["command"]
            if command_hash != hashlib.sha256(rewritten.encode("utf-8")).hexdigest():
                return None
        session_id = str(row.get("session_id") or "").strip()
        if not session_id:
            return None
        owning = (self.harness_session_id or "").strip()
        if owning and session_id != owning:
            return None
        workspace_root = str(row.get("workspace_root") or "").strip()
        if not workspace_root:
            return None
        canonical = self._approval_workspace_key(self.config.repo or "")
        row_key = self._approval_workspace_key(workspace_root)
        if not canonical or not row_key or row_key != canonical:
            return None
        pending = {
            "session_id": session_id,
            "workspace_root": os.path.realpath(self.config.repo or ""),
            "command": command,
            "command_hash": command_hash,
            "action_id": str(row.get("action_id") or row.get("id") or uuid4().hex),
            "approval_protocol": 1,
            "approval_id": str(row.get("approval_id") or uuid4().hex),
            "category": str(row.get("category") or ""),
            "reason": str(row.get("reason") or ""),
            "matched": str(row.get("matched") or ""),
            # The time starts again: the operator could not answer while the chat was closed.
            "created_at": time.time(),
            "expires_at": time.time() + APPROVAL_TTL_SECONDS,
        }
        amendment = row.get("suggested_amendment")
        if isinstance(amendment, str) and amendment.strip():
            pending["suggested_amendment"] = amendment
        elif not pending.get("suggested_amendment"):
            from .command_policy import suggested_amendment as _suggested_amendment
            rewritten = _suggested_amendment(command)
            if rewritten:
                pending["suggested_amendment"] = rewritten
        smart = row.get("smart_approve")
        if isinstance(smart, dict) and smart.get("action"):
            pending["smart_approve"] = {
                "action": str(smart.get("action") or ""),
                "reason": str(smart.get("reason") or ""),
            }
        else:
            from .command_allowlist import allowlist_contains
            from .command_policy import smart_approve as _smart_approve

            pending["smart_approve"] = _smart_approve(
                command,
                allowlist_hit=allowlist_contains(
                    command,
                    command_hash=command_hash,
                    workspace_root=pending["workspace_root"],
                    state_dir=getattr(self, "state_dir", None),
                ),
            )
        return pending

    def _restore_pending_command_approvals_from_display(self) -> None:
        """Rebuild in-memory pending decisions from durable display cards.

        One-shot ``_approved_commands`` never survive hydrate — the operator
        must decide again via ``decide_command_approval`` after restore.
        """
        restored: dict = {}
        for row in self._display_transcript or []:
            pending = self._pending_command_approval_from_display_row(row)
            if pending is None:
                continue
            restored[pending["command_hash"]] = pending
        with self._command_approval_lock_guard():
            self._pending_command_approvals = restored
            self._approved_commands.clear()
            for pending in restored.values():
                self._upsert_display_command_approval(pending, status="pending")
        if restored:
            self._ensure_approval_sweeper()

    def _upsert_display_command_approval(
        self,
        pending: dict,
        *,
        status: str,
    ) -> None:
        """Keep the display transcript in sync with pending/decided approvals."""
        command_hash = pending.get("command_hash") or ""
        if not command_hash:
            return
        row = self._display_command_approval_row(pending, status=status)
        display = self._display_transcript
        for i, existing in enumerate(display):
            if (
                isinstance(existing, dict)
                and existing.get("type") == "command_approval"
                and existing.get("command_hash") == command_hash
                # A decided card stays: the same command later is a new question. Only a new
                # question takes the place of an open one.
                and (existing.get("approval_id") == row["approval_id"]
                     or existing.get("status") == status == "pending")
            ):
                display[i] = row
                return
        display.append(row)

    def register_pending_command_approval(
        self,
        *,
        command: str,
        command_hash: str,
        action_id: str,
        category: str = "",
        reason: str = "",
        matched: str = "",
        suggested_amendment: str = "",
    ) -> dict:
        """Retain one blocked full-auto command for an operator decision.

        Also writes a pending ``command_approval`` row into the display
        transcript so ring-miss / cursor-gap hydrate can restore the card
        without depending on retained SSE frames.
        """
        from .command_allowlist import allowlist_contains
        from .command_policy import (
            smart_approve as _smart_approve,
            suggested_amendment as _suggested_amendment,
        )

        amendment = (suggested_amendment or "").strip()
        if not amendment:
            rewritten = _suggested_amendment(command)
            amendment = rewritten or ""
        workspace_root = os.path.realpath(self.config.repo or "")
        state_dir = getattr(self, "state_dir", None)
        pending = {
            "session_id": self.harness_session_id,
            "workspace_root": workspace_root,
            "command": command,
            "command_hash": command_hash,
            "action_id": action_id or uuid4().hex,
            "approval_protocol": 1,
            "approval_id": uuid4().hex,
            "category": category or "",
            "reason": reason or "",
            "matched": matched or "",
            "smart_approve": _smart_approve(
                command,
                allowlist_hit=allowlist_contains(
                    command,
                    state_dir=state_dir,
                    workspace_root=workspace_root,
                    command_hash=command_hash,
                ),
            ),
        }
        if amendment:
            pending["suggested_amendment"] = amendment
        now = time.time()
        pending["created_at"] = now
        pending["expires_at"] = now + APPROVAL_TTL_SECONDS
        with self._command_approval_lock_guard():
            self._sweep_expired_approvals()
            if len(self._pending_command_approvals) >= MAX_PENDING_APPROVALS:
                denied = dict(pending)
                denied["denied"] = "approval registry full"
                self._upsert_display_command_approval(denied, status="rejected")
                return denied
            self._pending_command_approvals[command_hash] = pending
            self._upsert_display_command_approval(pending, status="pending")
        self._ensure_approval_sweeper()
        return dict(pending)

    def _ensure_approval_sweeper(self) -> None:
        if getattr(self, "_approval_sweeper", None) is not None:
            return
        stop = getattr(self, "_approval_sweep_stop", None)
        if stop is None:
            stop = threading.Event()
            self._approval_sweep_stop = stop

        # A weakref and an exit once nothing is pending: the thread must never
        # pin a runner that SessionRunners already dropped.
        ref = weakref.ref(self)

        def _tick() -> None:
            while not stop.wait(APPROVAL_SWEEP_SECONDS):
                session = ref()
                if session is None or getattr(session, "_closed", False):
                    return
                try:
                    with session._command_approval_lock_guard():
                        session._sweep_expired_approvals()
                        if not session._pending_command_approvals:
                            session._approval_sweeper = None
                            return
                except Exception:
                    pass
                finally:
                    del session

        thread = threading.Thread(target=_tick, name="approval-sweep", daemon=True)
        # The thread clears the field under this lock, so it cannot do that before the field is set.
        with self._command_approval_lock_guard():
            thread.start()
            self._approval_sweeper = thread

    def _sweep_expired_approvals(self) -> None:
        now = time.time()
        expired = [
            key for key, item in list(self._pending_command_approvals.items())
            if float(item.get("expires_at") or 0) and float(item["expires_at"]) <= now
        ]
        for key in expired:
            pending = self._pending_command_approvals.pop(key, None)
            if pending is not None:
                self._upsert_display_command_approval(pending, status="rejected")

    def note_working_path(self, path: str, *, edited: bool = False) -> None:
        from .working_set import remember_path

        repo = getattr(self.config, "repo", "") or ""
        remember_path(self._edited_paths if edited else self._mentioned_paths, path, repo)

    def _retrack_after_compact(self) -> None:
        from .working_set import merge_working_set_into_history, working_set_note

        note = working_set_note(self._edited_paths, self._mentioned_paths)
        merge_working_set_into_history(self._history, note)

    def strip_history_images(self) -> int:
        """Drop image attachments from provider history and display rows."""
        removed = 0
        for message in getattr(self, "_history", []) or []:
            if isinstance(message, dict) and message.pop("images", None):
                removed += 1
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                kept = [
                    part for part in content
                    if not (isinstance(part, dict) and part.get("type") in {"image", "image_url", "input_image"})
                ]
                if len(kept) != len(content):
                    message["content"] = kept
                    removed += 1
        display = getattr(self, "_display_transcript", None)
        rows = display if isinstance(display, list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.pop("images", None):
                removed += 1
            attachments = row.get("attachments")
            if isinstance(attachments, list):
                kept = [a for a in attachments if not (isinstance(a, dict) and a.get("kind") == "image")]
                if len(kept) != len(attachments):
                    removed += 1
                    if kept:
                        row["attachments"] = kept
                    else:
                        row.pop("attachments")
        return removed

    def decide_command_approval(
        self,
        *,
        command_hash: str,
        workspace_root: str,
        approve: bool,
        always: bool = False,
        expected: Optional[ApprovalExpectation] = None,
    ) -> Optional[dict]:
        """Apply an operator decision to this session's pending command.

        An approval counts for one run. With *always* the command also goes on
        the list of the workspace, and later runs do not ask.
        """
        from . import seal
        from .approval_identity import approval_turn, get_approval_turn_id
        from .command_allowlist import allowlist_add
        from .turn_identity import new_turn_id

        with approval_turn(get_approval_turn_id() or new_turn_id()):
            requested_workspace = self._approval_workspace_key(workspace_root)
            with self._command_approval_lock_guard():
                pending = self._pending_command_approvals.get(command_hash)
                if pending is None:
                    return None
                pending_workspace = self._approval_workspace_key(
                    pending.get("workspace_root") or ""
                )
                if not requested_workspace or requested_workspace != pending_workspace:
                    raise PermissionError("command approval workspace does not match")
                if pending.get("session_id") != self.harness_session_id:
                    raise PermissionError("command approval session does not match")
                require_current_approval(pending, expected)
                if approve and always:
                    # First, so that a list that cannot be saved leaves the card open.
                    allowlist_add(
                        str(pending.get("command") or ""),
                        state_dir=getattr(self, "state_dir", None),
                        workspace_root=str(pending.get("workspace_root") or ""),
                        command_hash=command_hash,
                        sealed=seal.is_sealed(self.harness_session_id or ""),
                    )
                    pending["always"] = True
                self._pending_command_approvals.pop(command_hash, None)
                if approve and not always:
                    self._approved_commands.add(command_hash)
                else:
                    self._approved_commands.discard(command_hash)
                self._upsert_display_command_approval(
                    pending,
                    status="approved" if approve else "rejected",
                )
                result = dict(pending)
            turn_id = get_approval_turn_id()
            if turn_id:
                result["turn_id"] = turn_id
            return result

    def decide_command_approval_amendment(
        self,
        *,
        command_hash: str,
        workspace_root: str,
        expected: Optional[ApprovalExpectation] = None,
    ) -> Optional[dict]:
        """Approve the suggested amendment instead of the original command.

        Consumes the original pending hash, registers a one-shot approval for
        ``sha256(amendment)``, and returns a payload whose ``command`` /
        ``command_hash`` refer to the amendment (for retry).
        """
        from .approval_identity import approval_turn, get_approval_turn_id
        from .command_policy import suggested_amendment as _suggested_amendment
        from .turn_identity import new_turn_id

        with approval_turn(get_approval_turn_id() or new_turn_id()):
            requested_workspace = self._approval_workspace_key(workspace_root)
            with self._command_approval_lock_guard():
                pending = self._pending_command_approvals.get(command_hash)
                if pending is None:
                    return None
                pending_workspace = self._approval_workspace_key(
                    pending.get("workspace_root") or ""
                )
                if not requested_workspace or requested_workspace != pending_workspace:
                    raise PermissionError("command approval workspace does not match")
                if pending.get("session_id") != self.harness_session_id:
                    raise PermissionError("command approval session does not match")
                require_current_approval(pending, expected)
                amendment = str(pending.get("suggested_amendment") or "").strip()
                if not amendment:
                    amendment = (
                        _suggested_amendment(pending.get("command") or "") or ""
                    ).strip()
                if not amendment:
                    raise ValueError("pending command has no suggested amendment")
                amendment_hash = hashlib.sha256(amendment.encode("utf-8")).hexdigest()
                self._pending_command_approvals.pop(command_hash, None)
                self._approved_commands.discard(command_hash)
                self._approved_commands.add(amendment_hash)
                self._upsert_display_command_approval(
                    pending,
                    status="approved",
                )
                result = dict(pending)
                result["command"] = amendment
                result["command_hash"] = amendment_hash
                result["original_command_hash"] = command_hash
                result["suggested_amendment"] = amendment
            turn_id = get_approval_turn_id()
            if turn_id:
                result["turn_id"] = turn_id
            return result

    def register_pending_secret_request(self, payload: dict):
        from .secret_request import register_pending_secret_request
        return register_pending_secret_request(self, payload)

    def decide_secret_request(self, *, connector: str, field: str, provided: bool):
        from .secret_request import decide_secret_request
        return decide_secret_request(
            self, connector=connector, field=field, provided=provided,
        )

    def consume_command_approval(self, command_hash: str) -> bool:
        """Consume one exact command-hash approval atomically."""
        with self._command_approval_lock_guard():
            if command_hash not in self._approved_commands:
                return False
            self._approved_commands.remove(command_hash)
            return True

    def return_command_approval(self, command_hash: str) -> None:
        """Give an approval back whose command did not run."""
        with self._command_approval_lock_guard():
            self._approved_commands.add(command_hash)

    def has_pending_swarms(self) -> bool:
        """Background work is in flight: swarm futures or running flows.

        Drives the frontend's pending state and idle poll, which delivers flow
        wakes. The pilot's ``wait`` uses :meth:`has_pending_swarm_futures`.
        """
        if self.has_pending_swarm_futures():
            return True
        try:
            from .flows import active_flow_ids

            return bool(active_flow_ids(self))
        except Exception:
            return False

    def has_pending_swarm_futures(self) -> bool:
        """Swarm futures only. A running flow wakes the pilot itself, so ``wait``
        does not hold a turn open for one (a flow can run for an hour)."""
        with self._swarm_futures_lock:
            return len(self._swarm_futures) > 0

    def _swarm_inflight(self) -> int:
        """Number of futures currently tracked in ``_swarm_futures``.

        Snapshot under ``_swarm_futures_lock`` so callers see a coherent
        value even while the done-callbacks are draining the set.
        """
        with self._swarm_futures_lock:
            return len(self._swarm_futures)

    def _swarm_at_capacity(self) -> bool:
        """True iff a limit is set and the inflight count is at or above it."""
        return 0 < self._swarm_capacity <= self._swarm_inflight()

    def _resource_pressure_capacity_message(self) -> str:
        """Pilot-visible reason for the most recent resource-pressure reject."""
        from .resource_pressure import format_resource_pressure_message

        decision = self._last_resource_pressure_decision
        if decision is None:
            return (
                "Resource capacity constrained; not dispatching more workers right now."
            )
        return format_resource_pressure_message(decision)

    def _swarm_submit_reject_message(self) -> str:
        """Pilot-visible reason for the most recent ``_submit_swarm`` reject."""
        reason = self._last_swarm_submit_reason or "capacity"
        if reason == "resource_pressure":
            return self._resource_pressure_capacity_message()
        if reason == "capacity":
            return (
                f"Swarm capacity reached ({self._swarm_inflight()} in flight); "
                "not dispatching more right now. Wait for an in-flight worker to finish."
            )
        return "Swarm dispatch failed; not dispatching more right now."

    def _resource_pressure_admit(
        self,
        *,
        admission_group: str | None,
        admission_size: int,
    ) -> bool:
        """Probe stdlib resource pressure once per logical submission batch."""
        from .resource_pressure import admit_resource_pressure, thresholds_from_config

        size = max(1, int(admission_size))
        if admission_group:
            with self._resource_admission_lock:
                if admission_group in self._resource_admission_grants:
                    return True
                if admission_group in self._resource_admission_denied:
                    return False

        thresholds = thresholds_from_config(self.config)
        decision = admit_resource_pressure(thresholds, requested_workers=size)
        if not decision.admitted:
            self._last_resource_pressure_decision = decision
            if admission_group:
                with self._resource_admission_lock:
                    self._resource_admission_denied.add(admission_group)
            return False

        if admission_group:
            with self._resource_admission_lock:
                self._resource_admission_grants.add(admission_group)
        return True

    def _submit_swarm(
        self,
        fn,
        *args,
        admission_group: str | None = None,
        admission_size: int = 1,
    ) -> bool:
        """Choke point for ``_swarm_pool.submit``.

        With ``max_workers`` set, this gate rejects new submissions once
        ``_swarm_capacity`` futures are in flight; callers surface a short
        "swarm capacity reached" notice. Optional resource-pressure admission runs once per
        ``admission_group`` (for run_parallel batches) and either waits
        within a bounded timeout or rejects the entire requested count.
        Returns True on submit, False on reject. Never blocks indefinitely
        (resource wait is bounded; swarm capacity reject is immediate) and
        never raises.

        On successful submit, the future is registered in ``_swarm_futures``
        and a done-callback is attached that removes it under the lock. The
        removal is via ``discard`` so calling any additional cleanup path
        (e.g. a bulk drain elsewhere) is idempotent.
        """
        try:
            if not self._resource_pressure_admit(
                admission_group=admission_group,
                admission_size=admission_size,
            ):
                self._last_swarm_submit_reason = "resource_pressure"
                return False
            if self._swarm_at_capacity():
                self._last_swarm_submit_reason = "capacity"
                return False
            # ContextVars do not cross ThreadPoolExecutor boundaries by
            # default. Capture the active turn context so session-scoped
            # reasoning preferences follow each swarm submission.
            from contextvars import copy_context
            import concurrent.futures
            if isinstance(self._swarm_pool, concurrent.futures.ThreadPoolExecutor):
                turn_context = copy_context()
                future = self._swarm_pool.submit(turn_context.run, fn, *args)
            else:
                future = self._swarm_pool.submit(fn, *args)
        except Exception:
            # Never raise from the gate; caller treats this as "not
            # dispatched" the same as an at-capacity reject.
            self._last_swarm_submit_reason = "error"
            return False
        self._last_swarm_submit_reason = None
        with self._swarm_futures_lock:
            self._swarm_futures.add(future)

        def _cleanup(f):
            with self._swarm_futures_lock:
                # discard, not remove: safe if another drain path already
                # took the future out of the set.
                self._swarm_futures.discard(f)

        try:
            future.add_done_callback(_cleanup)
        except Exception:
            # If registering the callback fails for any reason, the future
            # is still tracked; a bulk drain elsewhere will clean it up.
            pass
        return True

    def _submit_housekeeping(self, fn, *args) -> bool:
        """Fire-and-forget post-turn work (auto-distill / wiki prepare).

        Must NOT register in ``_swarm_futures``: that set drives
        ``has_pending_swarms`` / runners=running, and counting distill as a
        "pending swarm" re-armed Still working / Stop after the turn already
        finished (skill proposal appeared, then busy chrome came back).
        Uses a daemon thread so it never steals swarm-pool capacity either.
        """
        try:
            threading.Thread(
                target=fn, args=args, daemon=True,
                name="pmh-housekeeping",
            ).start()
            return True
        except Exception:
            return False

    @property
    def durable(self) -> DurableState:
        return open_durable_state(self.state_dir)

    def export_history(self) -> list:
        """Returns the non-system messages (self._history minus the seeded system prompt) as a serializable list."""
        if len(self._history) <= 1:
            return []
        messages = copy.deepcopy(self._history[1:])
        if not getattr(self, "retain_reasoning", False):
            for message in messages:
                message.pop("reasoning_envelope", None)
        return messages

    def _display_swarm_pending_allowed(self, row: Any) -> bool:
        """True when a persisted swarm_pending row belongs to this session."""
        if not isinstance(row, dict) or row.get("type") != "swarm_pending":
            return True
        mine = str(getattr(self, "harness_session_id", "") or "")
        theirs = str(row.get("session_id") or "")
        if theirs:
            return theirs == mine
        if not mine:
            return True
        jobs = getattr(self, "_local_jobs", None) or {}
        wave_id = str(row.get("wave_id") or "")
        if wave_id:
            parent = jobs.get(wave_id)
            if isinstance(parent, dict):
                return str(parent.get("session_id") or "") == mine
        job_ids = [str(x) for x in (row.get("job_ids") or []) if str(x)]
        if not job_ids:
            return False
        for jid in job_ids:
            job = jobs.get(jid)
            if not isinstance(job, dict):
                return False
            if str(job.get("session_id") or "") != mine:
                return False
        return True

    def export_display_transcript(self) -> list:
        """Return the display transcript, restoring any still-pending approvals.

        Pending DANGER approvals live in session state; if a prior save omitted
        the card (or a sibling poll raced ahead of the upsert), fold them back
        in so hydrate/reattach never drops a waiting operator decision.

        User-message text is scrubbed of append-only turn-context trailers on
        a row copy — history keeps the trailer for the pilot.
        """
        display: list = []
        for row in self._display_transcript:
            if not self._display_swarm_pending_allowed(row):
                continue
            if (
                isinstance(row, dict)
                and (row.get("type") or "message") == "message"
                and row.get("role") == "user"
            ):
                text = row.get("text")
                if isinstance(text, str) and text:
                    cleaned = strip_turn_context_trailer(text)
                    if cleaned != text:
                        row = {**row, "text": cleaned}
            display.append(row)
        with self._command_approval_lock_guard():
            pending_rows = [
                self._display_command_approval_row(pending, status="pending")
                for pending in self._pending_command_approvals.values()
            ]
        if not pending_rows:
            return display
        seen = {
            row.get("approval_id")
            for row in display
            if isinstance(row, dict) and row.get("type") == "command_approval"
        }
        for row in pending_rows:
            if not row.get("command_hash") or row["approval_id"] in seen:
                continue
            display.append(row)
            seen.add(row["approval_id"])
        return display

    def has_pending_user_turn(self) -> bool:
        """True when the transcript ends on a user turn with no assistant reply
        after it -- i.e. a reply is owed. Used to auto-resume across a backend
        restart (self-edit apply) so an in-flight turn is not silently dropped."""
        if getattr(self, '_cold_input_hold', False):
            return False
        return bool(len(self._history) > 1 and self._history[-1].get("role") == "user")

    def export_transcript_data(self) -> dict:
        # Heal any dangling tool_use BEFORE serializing so a corrupted (e.g.
        # mid-spree) transcript is never persisted. export_history() slices
        # self._history[1:], so sanitize self._history first.
        self._sanitize_tool_pairs()
        return {
            "history": self.export_history(),
            "display": self.export_display_transcript(),
            "job_ids": list(self._session_job_ids),
            "flow_runs": copy.deepcopy(getattr(self, "_flow_runs", None) or {}),
            "cache_preferences": {"retain_reasoning": getattr(self, "retain_reasoning", False)},
            "tool_results_aged": sorted(getattr(self, "_tool_results_aged", None) or ()),
        }

    def load_history(self, messages: Any) -> None:
        """Replaces the conversation turns (keep the freshly-built system prompt at index 0 -- which contains current skills/rules -- then append the loaded user/assistant messages). Do NOT persist the system prompt; only persist the user/assistant turns."""
        if isinstance(messages, dict):
            history_list = messages.get("history", [])
            preferences = messages.get("cache_preferences") or {}
            self.retain_reasoning = isinstance(preferences, dict) and preferences.get("retain_reasoning") is True
            self._display_transcript = messages.get("display", [])
            self._session_job_ids = messages.get("job_ids", [])
            flow_runs = messages.get("flow_runs")
            self._flow_runs = copy.deepcopy(flow_runs) if isinstance(flow_runs, dict) else {}
            aged = messages.get("tool_results_aged")
            self._tool_results_aged = {str(x) for x in aged} if isinstance(aged, list) else set()
            if isinstance(self._display_transcript, list):
                self._display_transcript = [
                    row for row in self._display_transcript
                    if self._display_swarm_pending_allowed(row)
                ]
        else:
            history_list = messages
            self.retain_reasoning = False
            self._display_transcript = []
            self._session_job_ids = []
            self._flow_runs = {}
            self._tool_results_aged = set()

        if not self._history:
            self._history = [{"role": "system", "content": ""}]
        system_prompt = self._history[0]
        cleaned = [copy.deepcopy(m) for m in history_list
                   if m.get("role") != "system" or m.get("source") == "goal_mode"]
        if not self.retain_reasoning:
            for message in cleaned:
                message.pop("reasoning_envelope", None)
        self._history = [system_prompt] + cleaned
        self._cold_input_hold = bool(cleaned and cleaned[-1].get('role') == 'user'
                                     and (cleaned[-1].get('input_id') or cleaned[-1].get('input_ids')))
        # Heal a previously-corrupted transcript (dangling or non-adjacent
        # tool_use) on load so we never send an invalid history to the model.
        self._sanitize_tool_pairs()
        # Seed history-only legacy/fork prefixes before the first display event
        # makes display authoritative on reload. Never merge a complete display.
        if not self._display_transcript:
            self._display_transcript = display_from_history(cleaned)
        # Durable pending DANGER cards must remain decidable after cold
        # attach/restart — rebuild decision state from validated display rows.
        self._restore_pending_command_approvals_from_display()

    def _count_user_turn_ordinals(self) -> int:
        """How many user message turns are present in the display transcript."""
        count = 0
        for row in self._display_transcript or []:
            if not isinstance(row, dict):
                continue
            rtype = row.get("type") or "message"
            if rtype not in ("message", ""):
                continue
            if (row.get("role") or "") == "user":
                count += 1
        return count

    def _current_user_ordinal(self) -> Optional[int]:
        """0-based ordinal of the in-progress user turn, or None if none yet."""
        count = self._count_user_turn_ordinals()
        return count - 1 if count > 0 else None

    def _checkpoint_store_for_repo(self) -> Optional[CheckpointStore]:
        """Return a CheckpointStore bound to the active workspace, or None."""
        repo = getattr(getattr(self, "config", None), "repo", None) or None
        if not repo or not os.path.exists(repo):
            return None
        store = getattr(self, "_checkpoints", None)
        try:
            bound = getattr(store, "repo", None) if store is not None else None
            enabled = bool(getattr(store, "_enabled", False)) if store is not None else False
            same = (
                bound
                and os.path.realpath(bound) == os.path.realpath(repo)
            )
        except Exception:
            enabled, same = False, False
        if not (enabled and same):
            store = CheckpointStore(
                repo,
                session_id=self.harness_session_id or None,
            )
            self._checkpoints = store
        return store if getattr(store, "_enabled", False) else None

    @while_agent_works
    def _restore_workspace_for_rewind(self, user_ordinal: int) -> dict:
        """Restore workspace files for edit-prior rewind, or report honesty.

        Returns keys: workspace_restored, checkpoint_id, auto_snapshot_id,
        restored_files, workspace_notice (optional honesty string).
        """
        empty = {
            "workspace_restored": False,
            "checkpoint_id": None,
            "auto_snapshot_id": None,
            "restored_files": [],
            "workspace_notice": (
                "Transcript rewound, but workspace files were not restored "
                "(no checkpoint for that turn)."
            ),
        }
        store = self._checkpoint_store_for_repo()
        if store is None:
            return empty
        sid = self.harness_session_id or None
        try:
            target = store.find_rewind_checkpoint(user_ordinal, session_id=sid)
        except Exception:
            target = None
        if not target or not target.get("id"):
            return empty
        checkpoint_id = str(target["id"])
        try:
            result = store.restore(
                checkpoint_id,
                session_id=sid,
                expected_repo=store.repo,
                keep=frozenset(store.user_changed_files(user_ordinal, session_id=sid)),
            )
        except Exception as exc:
            return {
                **empty,
                "workspace_notice": (
                    "Transcript rewound, but workspace restore failed "
                    f"({exc}). Disk left unchanged."
                ),
            }
        if not result.get("ok"):
            err = result.get("error") or "restore failed"
            if result.get("disk_changed"):
                return {
                    **empty,
                    "auto_snapshot_id": result.get("auto_snapshot_id"),
                    "disk_after": store.files_now(),
                    "workspace_notice": (
                        "Transcript rewound, but the workspace restore stopped in the middle "
                        f"({err}). Some files changed. Cancel brings them back."
                    ),
                }
            return {
                **empty,
                "workspace_notice": (
                    "Transcript rewound, but workspace restore failed "
                    f"({err}). Disk left unchanged."
                ),
            }
        return {
            "workspace_restored": True,
            "checkpoint_id": checkpoint_id,
            "auto_snapshot_id": result.get("auto_snapshot_id"),
            "disk_after": store.files_now(),
            "restored_files": list(result.get("restored_files") or []),
            "kept_files": list(result.get("kept_files") or []),
            "workspace_notice": None,
        }

    def _display_user_rows(self):
        """Each display user row as (index, turn ordinal, text, input_id, steer).

        The turn ordinal counts every user row, steers too: checkpoints stamp it.
        """
        rows = []
        seen = 0
        for i, row in enumerate(self._display_transcript or []):
            if not isinstance(row, dict):
                continue
            rtype = row.get("type") or "message"
            if rtype not in ("message", ""):
                continue
            if (row.get("role") or "") != "user":
                continue
            text = row.get("text") or row.get("content") or ""
            if not isinstance(text, str):
                text = str(text or "")
            input_id = str(row.get("input_id") or row.get("id") or "")
            rows.append((i, seen, text, input_id, row.get("steer") is True))
            seen += 1
        return rows

    def _history_cut_for_rewind(self, input_id: str, turn_ordinal: int) -> Optional[int]:
        """History index of the user row for the rewound turn.

        Steers, worker mail and injected context are user rows in history too,
        so match the turn's input id first. Rows without an id count user rows.
        """
        if input_id:
            for hi, m in enumerate(self._history):
                if hi == 0 or (m.get("role") or "") != "user":
                    continue
                if m.get("input_id") == input_id or input_id in (m.get("input_ids") or ()):
                    return hi
        seen = 0
        for hi, m in enumerate(self._history):
            if hi == 0 or (m.get("role") or "") != "user":
                continue
            if seen == turn_ordinal:
                return hi
            seen += 1
        return None

    def rewind_to_user_ordinal(
        self,
        user_ordinal: int,
        text_hint: Optional[str] = None,
        input_id: Optional[str] = None,
    ) -> dict:
        """Hermes-style undo for message edit: truncate at the Nth user turn (0-based).

        Soft-stashes the discarded tail on ``_rewind_stash`` so the UI can offer
        Revert. Prefill is that user message's text (composer edit/resubmit).
        Does not auto-send.

        When a checkpoint is associated with the cut ordinal (or the earliest
        later-turn pre-mutation checkpoint), also restores workspace files to
        that snapshot. If none exists, transcript rewind still succeeds with an
        honest notice that disk was not restored.

        ``input_id`` names the clicked row. Without it, ``user_ordinal`` counts
        the user rows the UI shows (steers show as their own rows, so they do
        not count). When ``text_hint`` does not match that row, or the ordinal
        is past the end, the row with the hint text nearest the ordinal wins,
        else the latest user turn.
        """
        if self.is_turn_busy():
            return {
                "ok": False,
                "error": "session busy — stop the current turn before editing a prior message",
                "code": "busy",
            }
        if user_ordinal < 0:
            return {"ok": False, "error": "user_ordinal out of range"}

        display = list(self._display_transcript or [])
        visible = [
            (i, turn, text, row_id)
            for i, turn, text, row_id, steer in self._display_user_rows()
            if not steer
        ]
        hint = strip_turn_context_trailer(text_hint or "").strip()

        def shows(k: int) -> bool:
            return not hint or strip_turn_context_trailer(visible[k][2]).strip() == hint

        candidates = [k for k, row in enumerate(visible) if input_id and row[3] == input_id]
        if not candidates and user_ordinal < len(visible) and shows(user_ordinal):
            candidates = [user_ordinal]
        if not candidates:
            candidates = sorted(
                (k for k in range(len(visible)) if hint and shows(k)),
                key=lambda k: abs(k - user_ordinal),
            )
        ordinal_clamped = False
        if not candidates and visible:
            ordinal_clamped = user_ordinal >= len(visible)
            candidates = [min(user_ordinal, len(visible) - 1)]
        if not candidates:
            return {"ok": False, "error": "user_ordinal out of range"}
        visible_ordinal = candidates[0]
        display_index, resolved_ordinal, raw_text, row_id = visible[visible_ordinal]
        prefill = strip_turn_context_trailer(raw_text)

        cut_hist = self._history_cut_for_rewind(row_id, resolved_ordinal)

        workspace = self._restore_workspace_for_rewind(resolved_ordinal)

        self._rewind_stash = {
            "history": self.export_history(),
            "display": list(display),
            "job_ids": list(self._session_job_ids or []),
            "flow_runs": copy.deepcopy(getattr(self, "_flow_runs", None) or {}),
            "cache_preferences": {"retain_reasoning": getattr(self, "retain_reasoning", False)},
            "tool_results_aged": sorted(getattr(self, "_tool_results_aged", None) or ()),
            "display_index": display_index,
            "user_ordinal": resolved_ordinal,
            "prefill": prefill,
            "workspace_auto_snapshot_id": workspace.get("auto_snapshot_id"),
            "workspace_disk_after": workspace.get("disk_after"),
        }

        self._display_transcript = display[:display_index]
        if cut_hist is not None:
            system_prompt = self._history[0] if self._history else {"role": "system", "content": ""}
            self._history = [system_prompt] + list(self._history[1:cut_hist])
        self._sanitize_tool_pairs()
        # A pilot program (claude, cursor) resumes its own copy of the talk,
        # which still has the old text. With no id it starts from our history.
        if getattr(self.pilot, "_harness_session_id", None):
            self.pilot._harness_session_id = None

        removed = len(display) - display_index
        kept = list(workspace.get("kept_files") or [])
        if workspace.get("workspace_restored"):
            more = f" and {len(kept) - 3} more" if len(kept) > 3 else ""
            notice = (
                f"Editing from that message ({removed} turn item(s) set aside; "
                "workspace restored to that turn's checkpoint). "
                + (f"Kept as they are, because they changed after that turn: {', '.join(kept[:3])}{more}. " if kept else "") +
                "Resubmit the edited text to start a new turn, or Cancel to restore."
            )
        else:
            honesty = workspace.get("workspace_notice") or (
                "Transcript rewound, but workspace files were not restored "
                "(no checkpoint for that turn)."
            )
            notice = (
                f"Editing from that message ({removed} turn item(s) set aside). "
                f"{honesty} "
                "Resubmit the edited text to start a new turn, or Cancel to restore the transcript."
            )
        if ordinal_clamped:
            notice = (
                "Editing the latest user message "
                f"(requested turn {user_ordinal} was past the transcript). "
                + notice
            )
        return {
            "ok": True,
            "prefill": prefill,
            "notice": notice,
            "removed_count": removed,
            "kept_display": len(self._display_transcript),
            "display_index": display_index,
            "user_ordinal": visible_ordinal,
            "ordinal_clamped": ordinal_clamped,
            "workspace_restored": bool(workspace.get("workspace_restored")),
            "checkpoint_id": workspace.get("checkpoint_id"),
            "restored_files": list(workspace.get("restored_files") or []),
            "kept_files": kept,
        }

    def rewind_to_display_index(self, display_index: int) -> dict:
        """Compatibility wrapper: map a display row index to user_ordinal then rewind."""
        display = list(self._display_transcript or [])
        if display_index < 0 or display_index >= len(display):
            return {"ok": False, "error": "display_index out of range"}
        ordinal = 0
        for i, row in enumerate(display):
            if i > display_index:
                break
            if not isinstance(row, dict):
                continue
            rtype = row.get("type") or "message"
            if rtype in ("message", "") and (row.get("role") or "") == "user":
                if i == display_index:
                    return self.rewind_to_user_ordinal(ordinal)
                ordinal += 1
        return {"ok": False, "error": "can only rewind from a user message"}

    @while_agent_works
    def restore_rewind_stash(self) -> dict:
        """Restore the transcript tail saved by the last successful rewind.

        When rewind restored workspace files, also restores the auto-snapshot
        taken immediately before that restore so Cancel/Revert puts disk back.
        """
        if self.is_turn_busy():
            return {
                "ok": False,
                "error": "session busy — stop the current turn before reverting",
                "code": "busy",
            }
        stash = getattr(self, "_rewind_stash", None)
        if not isinstance(stash, dict) or not stash.get("display"):
            return {"ok": False, "error": "nothing to revert"}
        self.load_history({
            "history": stash.get("history") or [],
            "display": stash.get("display") or [],
            "job_ids": stash.get("job_ids") or [],
            "flow_runs": stash.get("flow_runs") or {},
            "cache_preferences": stash.get("cache_preferences"),
            "tool_results_aged": stash.get("tool_results_aged"),
        })
        workspace_restored = False
        auto_id = stash.get("workspace_auto_snapshot_id")
        if auto_id:
            store = self._checkpoint_store_for_repo()
            if store is not None:
                try:
                    # A file that the user changed after the rewind stays.
                    after = stash.get("workspace_disk_after")
                    wr = store.restore(
                        str(auto_id),
                        session_id=self.harness_session_id or None,
                        expected_repo=store.repo,
                        keep=frozenset(store.changed_since(after)) if after else frozenset(),
                    )
                    workspace_restored = bool(wr.get("ok"))
                except Exception:
                    workspace_restored = False
        self._rewind_stash = None
        return {
            "ok": True,
            "display_count": len(self._display_transcript),
            "workspace_restored": workspace_restored,
        }

    def clear_rewind_stash(self) -> None:
        """Forget the turns that a rewind took away. The new turn is in their place.

        Their checkpoints stay in the list, but no longer belong to a turn: a
        later edit of the new message must not restore the files of the old one.
        """
        if getattr(self, "_rewind_stash", None) is None:
            return
        self._rewind_stash = None
        try:
            store = self._checkpoint_store_for_repo()
            ordinal = self._current_user_ordinal()
            if store is not None and ordinal is not None:
                store.forget_turns_from(ordinal, session_id=self.harness_session_id or None)
        except Exception:
            pass

    def _render_history(self) -> str:
        """Flatten transcript into a single prompt for completion-style drivers."""
        from .transcript_flatten import flatten_message

        lines = [flatten_message(m) for m in self._history]
        lines.append("ASSISTANT:")
        return "\n\n".join(lines)

    def _invalidate_tools_schema(self) -> None:
        """Drop the frozen tools[] snapshot so the next build refreshes."""
        self._tools_schema_snapshot = None
        self._tools_schema_discovery = None
        self._tools_schema_activated = None

    def reload_mcp_tools(self) -> dict:
        """Reconnect configured MCP servers and drop the frozen tools[] snapshot.

        User hatch for ``/reload-mcp``. Conversation-scoped: the next send
        rebuilds visible tools from live discovery. Does not freeze for the
        process lifetime.
        """
        report: dict = {}
        mcp = getattr(self, "_mcp", None)
        if mcp is not None:
            names: list = []
            try:
                cfg_fn = getattr(mcp, "effective_config", None)
                cfg = cfg_fn() if callable(cfg_fn) else {}
                if isinstance(cfg, dict):
                    names = list(cfg)
            except Exception:
                names = []
            refresh = getattr(mcp, "refresh_server", None)
            if callable(refresh):
                for name in names:
                    try:
                        tools = refresh(name)
                        report[name] = len(tools) if tools is not None else 0
                    except Exception as exc:
                        report[name] = "error: %s" % exc
        self._invalidate_tools_schema()
        return {"ok": True, "reloaded": True, "servers": report}

    def _is_spill_read(self, act: Any) -> bool:
        """True for a read_file of a spilled tool result (spill:// or the results dir)."""
        if getattr(act, "kind", "") != "read_file":
            return False
        raw = str(getattr(act, "path", "") or "")
        if raw.startswith("spill://"):
            return True
        if not raw or "://" in raw:
            return False
        root = os.path.join(os.path.realpath(self._state_dir_or_tempdir), "pmharness-results")
        try:
            return os.path.realpath(os.path.expanduser(raw)).startswith(root + os.sep)
        except ValueError:  # a zero byte in the path
            return False

    def _read_elision_key(self, act: Any) -> Optional[str]:
        """Key under which a newer identical read supersedes an older one.

        The path is resolved against the workspace (``./x.py``, ``x.py`` and the
        absolute path are one file) and a ranged read keys on its slice, so the
        ~150-line reads the read_file schema recommends are elided too; a
        different or partially overlapping range is a different key.
        """
        if getattr(act, "kind", "") != "read_file" or not getattr(act, "path", None):
            return None
        raw = str(act.path)
        label = raw
        if "://" not in raw:
            repo = str(getattr(self.config, "repo", "") or "")
            full = os.path.realpath(raw if os.path.isabs(raw) or not repo else os.path.join(repo, raw))
            if repo:
                root = os.path.realpath(repo)
                if full == root or full.startswith(root + os.sep):
                    full = os.path.relpath(full, root)
            label = full.replace(os.sep, "/")
        start = getattr(act, "start_line", None)
        limit = getattr(act, "limit", None)
        if start is None and limit is None:
            return label
        return f"{label}:{start or 1}+{limit if limit is not None else 'end'}"

    def _build_visible_tools_schema(self) -> list:
        from .tool_discovery import (
            _profile_compacts_descriptions,
            core_visible_names,
            discovery_enabled,
        )

        # This runs before each provider call, so it is the step boundary.
        # A server that announced tools/list_changed gets one new list here.
        mcp = getattr(self, "_mcp", None)
        if mcp is not None:
            try:
                if mcp.refresh_changed_tools():
                    self._invalidate_tools_schema()
            except Exception as exc:
                from .diag import note as _diag_note
                _diag_note("mcp.list_changed_refresh", exc)
        enabled = discovery_enabled()
        delegation_available = self._worker_delegation_available()
        try:
            activated = frozenset(self._tool_catalog.activated)
        except Exception:
            activated = frozenset()
        profile = _session_tools_profile(self, getattr(self, "_task_profile", None) or None)
        # The task profile decides which core tools are visible. Keyed on the
        # visible shape (not the profile name) so the snapshot, and the prompt
        # cache behind it, only changes when the toolset does: a MICRO first
        # turn used to freeze an 11-tool set without run_swarm for the rest
        # of the conversation.
        strict = sealed_workers.is_strict(getattr(self, "harness_session_id", "") or "")
        shape = (
            frozenset(core_visible_names(getattr(self.config, "no_delegation", False), profile)),
            _profile_compacts_descriptions(profile),
            strict,
        )
        snap = getattr(self, "_tools_schema_snapshot", None)
        if snap is not None:
            if (
                getattr(self, "_tools_schema_discovery", None) == enabled
                and getattr(self, "_tools_schema_activated", None) == activated
                and getattr(
                    self, "_tools_schema_delegation_available", None
                ) == delegation_available
                and getattr(self, "_tools_schema_shape", None) == shape
            ):
                return snap
            self._invalidate_tools_schema()
        mcp_tools = self._mcp.discovered_tools() if self._mcp else None
        schema = self._tool_catalog.visible_schema(
            mcp_tools=mcp_tools,
            no_delegation=getattr(self.config, "no_delegation", False),
            browser_enabled=self._browser_tools_enabled(),
            profile=profile,
        )
        hidden: frozenset = frozenset()
        if not delegation_available:
            from .pilot_guards import DELEGATION_KINDS as hidden
        if strict:
            hidden = hidden | sealed_workers.FLOW_TOOLS
        if schema and hidden:

            def _schema_name(item: Any) -> str:
                if not isinstance(item, dict):
                    return ""
                function = item.get("function")
                if isinstance(function, dict):
                    return str(function.get("name") or "")
                return str(item.get("name") or "")

            schema = [item for item in schema if _schema_name(item) not in hidden]
        if schema:
            self._tools_schema_snapshot = schema
            self._tools_schema_discovery = enabled
            self._tools_schema_activated = activated
            self._tools_schema_delegation_available = delegation_available
            self._tools_schema_shape = shape
        return schema

    def _context_usage_prefix_tokens(self) -> dict:
        """Token estimates for standing prefix categories (excludes tools)."""
        system_content = (
            self._history[0]["content"]
            if (self._history and self._history[0].get("role") == "system")
            else ""
        )

        skills_text = ""
        catalog = format_skill_catalog(getattr(self, "_retrievable_skills", None) or [])
        if catalog:
            skills_text = "\n\n" + catalog

        rules_text_list = []
        active_rules = getattr(self, "_rules", None)
        if active_rules:
            active_r = active_rules.list("active")
            if active_r:
                rules_block = "\n".join(f"- {r.text}" for r in active_r)
                rules_text_list.append("\n\n# Standing rules (ALWAYS honor)\n" + rules_block)
        ws_rules = load_workspace_rules(self.config.repo)
        if ws_rules:
            rules_text_list.append(ws_rules)
        rules_text = "".join(rules_text_list)

        skills_tokens = len(skills_text) // 4
        rules_tokens = len(rules_text) // 4

        system_base_text = system_content
        if skills_text and skills_text in system_base_text:
            system_base_text = system_base_text.replace(skills_text, "")
        if rules_text and rules_text in system_base_text:
            system_base_text = system_base_text.replace(rules_text, "")
        system_prompt_tokens = len(system_base_text) // 4

        mcp_tokens = 0
        mcp_section = _format_mcp_tools_section(
            self._mcp,
            self._tool_catalog,
            no_delegation=getattr(self.config, "no_delegation", False),
            browser_enabled=self._browser_tools_enabled(),
        )
        if mcp_section:
            mcp_tokens = len("\n\n" + mcp_section) // 4

        summarized_tokens = 0
        conversation_tokens = 0
        for m in self._history[1:]:
            msg_tokens = self._estimate_context_tokens_for_list([m])
            if m.get("_compressed_summary"):
                summarized_tokens += msg_tokens
            else:
                conversation_tokens += msg_tokens

        return {
            "system_prompt_tokens": system_prompt_tokens,
            "rules_tokens": rules_tokens,
            "skills_tokens": skills_tokens,
            "mcp_tokens": mcp_tokens,
            "summarized_tokens": summarized_tokens,
            "conversation_tokens": conversation_tokens,
        }

    def _resolve_tool_definitions_tokens(
        self, tools_schema: list
    ) -> tuple[int, int, int]:
        """Return ``(billed_tool_tokens, cold_start_total, legacy_floor)``."""
        from .schema_token_calibration import (
            estimate_tools_from_schema,
            legacy_whole_schema_tokens,
            schema_token_calibration_enabled,
        )

        legacy_floor = legacy_whole_schema_tokens(tools_schema)
        cold_total, _rows = estimate_tools_from_schema(tools_schema)
        if not schema_token_calibration_enabled():
            return legacy_floor, cold_total, legacy_floor

        cal = getattr(self, "_schema_token_calibrator", None)
        if cal is None:
            from .schema_token_calibration import SchemaTokenCalibrator

            cal = SchemaTokenCalibrator()
            self._schema_token_calibrator = cal
        billed, _cold, _rows = cal.fuse_tool_tokens(
            tools_schema,
            cold_start_total=cold_total,
        )
        return billed, cold_total, legacy_floor

    def _maybe_update_schema_token_calibration(self, provider_floor: int) -> None:
        """Learn EMA calibration from a metered provider prompt floor."""
        from .schema_token_calibration import (
            estimate_tools_from_schema,
            schema_token_calibration_enabled,
            tools_fingerprint,
        )

        if not schema_token_calibration_enabled() or provider_floor <= 0:
            return
        try:
            prefix = self._context_usage_prefix_tokens()
            non_tool = sum(prefix.values())
            tools_schema = self._build_visible_tools_schema()
            cold_total, _rows = estimate_tools_from_schema(tools_schema)
            fingerprint = tools_fingerprint(tools_schema)
            cal = getattr(self, "_schema_token_calibrator", None)
            if cal is None:
                return
            cal.maybe_update(
                provider_floor=int(provider_floor),
                non_tool_heuristic=int(non_tool),
                cold_start_tools=int(cold_total),
                fingerprint=fingerprint,
            )
        except Exception:
            pass

    def _schema_token_calibration_fields(
        self,
        *,
        cold_start_total: int,
        billed_tool_tokens: int,
        legacy_floor: int,
    ) -> dict:
        from .schema_token_calibration import schema_token_calibration_enabled

        if not schema_token_calibration_enabled():
            return {}
        try:
            cal = getattr(self, "_schema_token_calibrator", None)
            if cal is None:
                return {}
            return cal.telemetry(
                cold_start_total=cold_start_total,
                billed_tool_tokens=billed_tool_tokens,
                legacy_floor=legacy_floor,
            )
        except Exception:
            return {}

    def active_context_limit(self) -> int:
        """Live context window for the current driver.

        Explicit pins (HARNESS_MAX_CONTEXT_TOKENS / harness.json / test
        fixtures) win. Otherwise resolve from the live catalog every call so
        a stale 128k family fallback cannot stick after a model swap.
        """
        cfg = self.config
        if getattr(cfg, "max_context_tokens_pinned", False):
            return int(getattr(cfg, "max_context_tokens", 200000) or 200000)
        try:
            from harness.local_models import resolve_driver_context_window

            window = resolve_driver_context_window(
                getattr(cfg, "driver", "") or "", default=200000,
            )
            if window > 0:
                cfg.max_context_tokens = window
                try:
                    from harness.context_budget import budget_for_context_window

                    self.context_budget_config = budget_for_context_window(window)
                except Exception:
                    pass
                return window
        except Exception:
            pass
        return int(getattr(cfg, "max_context_tokens", 200000) or 200000)

    def get_context_usage(self) -> dict:
        budget = self.active_context_limit()

        prefix = self._context_usage_prefix_tokens()
        system_prompt_tokens = prefix["system_prompt_tokens"]
        rules_tokens = prefix["rules_tokens"]
        skills_tokens = prefix["skills_tokens"]
        mcp_tokens = prefix["mcp_tokens"]
        summarized_tokens = prefix["summarized_tokens"]
        conversation_tokens = prefix["conversation_tokens"]

        tools_schema = self._build_visible_tools_schema()
        tool_definitions_tokens, cold_start_total, legacy_floor = (
            self._resolve_tool_definitions_tokens(tools_schema)
        )
        estimated_tool_tokens = tool_definitions_tokens

        heuristic_total = (
            system_prompt_tokens
            + tool_definitions_tokens
            + rules_tokens
            + skills_tokens
            + mcp_tokens
            + summarized_tokens
            + conversation_tokens
        )
        # Same usage clock as compact: billed tokens plus growth since that
        # sample. Heuristic is fallback, not a peer that can win via max().
        total_tokens = self._usage_clock(heuristic_total)
        fixed = [system_prompt_tokens, tool_definitions_tokens, rules_tokens, skills_tokens, mcp_tokens]
        fixed, (summarized_tokens, conversation_tokens) = _fit_context_parts(
            total_tokens, fixed, [summarized_tokens, conversation_tokens])
        system_prompt_tokens, tool_definitions_tokens, rules_tokens, skills_tokens, mcp_tokens = fixed

        try:
            from harness.compaction_advisor import apply_manual_compaction_ack

            compaction_advice = apply_manual_compaction_ack(
                self._turn_economy.advise_compaction(budget),
                self,
            )
        except Exception:
            compaction_advice = {}

        categories = [
            {"name": "System prompt", "tokens": system_prompt_tokens},
            {"name": "Tool definitions", "tokens": tool_definitions_tokens},
            {"name": "Rules", "tokens": rules_tokens},
            {"name": "Skills", "tokens": skills_tokens},
            {"name": "MCP", "tokens": mcp_tokens},
            {"name": "Subagent", "tokens": 0},
            {"name": "Summarized conversation", "tokens": summarized_tokens},
            {"name": "Conversation", "tokens": conversation_tokens},
        ]

        return {
            "total": total_tokens,
            "limit": budget,
            "compaction_trigger_tokens": compaction_trigger_tokens(
                budget, getattr(self.pilot, "max_tokens", None)
            ),
            "categories": categories,
            **self._schema_token_calibration_fields(
                cold_start_total=cold_start_total,
                billed_tool_tokens=estimated_tool_tokens,
                legacy_floor=legacy_floor,
            ),
            **self._tool_output_savings_fields(),
            **self._wiki_grounding_fields(),
            **self._history_compaction_fields(),
            **self._spill_usage_fields(),
            **compaction_advice,
            **self._turn_budget_usage_fields(),
            **self._append_only_usage_fields(),
            **self._task_profile_usage_fields(),
        }

    def _task_profile_usage_fields(self) -> dict:
        """Compact task-depth receipt fields for usage / context APIs."""
        try:
            from harness.turn_economy import TurnEconomy

            return TurnEconomy.task_profile_fields(
                getattr(self, "_task_profile", "") or "",
                source=getattr(self, "_task_profile_source", "") or "",
                escalated_from=getattr(self, "_task_profile_escalated_from", None),
            )
        except Exception:
            return {}

    def _resolve_task_profile_for_turn(self, user_message: str) -> str:
        """Classify adaptive depth for a fresh user turn; store on session.

        An explicit swarm mandate (or a reactivated pending one) can never
        remain MICRO — escalate to STANDARD before the tool schema is built
        so run_swarm stays visible. Genuine trivial turns stay MICRO.
        """
        from harness.task_profile import MICRO, STANDARD, classify_task_profile, normalize_profile
        from harness.pilot_guards import (
            is_explicit_swarm_user_message,
            session_pending_swarm_active,
        )

        override = getattr(self.config, "task_profile", "auto") or "auto"
        judgment = getattr(self, "_jev_judgment", None)
        profile = classify_task_profile(
            user_message, override=override, judgment=judgment,
        )
        norm_override = normalize_profile(override)
        explicit = is_explicit_swarm_user_message(user_message) or session_pending_swarm_active(self)
        if profile == MICRO and explicit:
            self._task_profile = STANDARD
            self._task_profile_source = "escalate"
            self._task_profile_escalated_from = MICRO
            profile = STANDARD
        else:
            self._task_profile = profile
            if norm_override in ("MICRO", "STANDARD", "DEEP"):
                self._task_profile_source = "override"
            elif (
                judgment is not None
                and normalize_profile(getattr(judgment, "depth", None)) == profile
            ):
                self._task_profile_source = "jev"
            else:
                self._task_profile_source = "heuristic"
            self._task_profile_escalated_from = None
        try:
            self._tool_catalog.refresh(
                mcp_tools=self._mcp.discovered_tools() if self._mcp else None,
                no_delegation=getattr(self.config, "no_delegation", False),
                browser_enabled=self._browser_tools_enabled(),
                profile=profile,
            )
        except Exception:
            pass
        return profile

    def _bind_sealed_memory_block(self) -> None:
        """Add the encrypted memory section to a sealed session's system prompt."""
        from . import seal

        if not seal.is_sealed(getattr(self, "harness_session_id", "") or ""):
            return
        system = self._history[0].get("content")
        if not isinstance(system, str) or SEALED_MEMORY_HEADER in system:
            return
        block = self._memory.sealed_block(getattr(self.config, "repo", "") or "")
        if block:
            self._history[0]["content"] = system + "\n\n" + SEALED_MEMORY_HEADER + "\n" + block

    def _browser_tools_enabled(self) -> bool:
        if not getattr(self.config, "browser_enabled", True):
            return False
        from . import seal

        # Every session shares one persistent browser profile (history, cache).
        return not seal.is_strict(getattr(self, "harness_session_id", "") or "")

    def _worker_delegation_available(self) -> bool:
        """Whether this session currently has a runnable worker route.

        Pilot identity is intentionally irrelevant: local and manual-API pilots
        can delegate when an independent full-stack worker credential exists.
        ``no_delegation`` remains the leaf-worker recursion boundary.
        """
        if getattr(self.config, "no_delegation", False):
            return False
        try:
            from .edit_engines import workers_ready

            return bool(workers_ready())
        except Exception:
            return False

    def _maybe_escalate_task_profile(
        self,
        *,
        files_touched: int = 0,
        tests_failed: bool = False,
        broad_search: bool = False,
        user_wants_deep: bool = False,
    ) -> Optional[dict]:
        """Promote MICRO/STANDARD when the turn outgrows its lane. Best-effort.

        Returns event payload when escalated (caller yields ConvEvent), else None.
        Never raises.
        """
        try:
            from harness.task_profile import maybe_escalate

            current = getattr(self, "_task_profile", "") or "STANDARD"
            nxt = maybe_escalate(
                current,
                files_touched=int(files_touched or 0),
                tests_failed=bool(tests_failed),
                broad_search=bool(broad_search),
                user_wants_deep=bool(user_wants_deep),
            )
            if nxt == current:
                return None
            escalated_from = current
            self._task_profile = nxt
            self._task_profile_source = "escalate"
            self._task_profile_escalated_from = escalated_from
            gs = getattr(self, "_turn_guard_state", None)
            if gs is not None:
                try:
                    gs.task_profile = nxt
                except Exception:
                    pass
            try:
                self._tool_catalog.refresh(
                    mcp_tools=self._mcp.discovered_tools() if self._mcp else None,
                    no_delegation=getattr(self.config, "no_delegation", False),
                    browser_enabled=self._browser_tools_enabled(),
                    profile=nxt,
                )
            except Exception:
                pass
            return {
                "profile": nxt,
                "source": "escalate",
                "escalated_from": escalated_from,
            }
        except Exception:
            return None

    def _append_only_usage_fields(self) -> dict:
        try:
            if not self._resolve_append_only():
                return {}
            return {
                "append_only_context": True,
                "prefix_stable_turns": int(self._prefix_stable_turns or 0),
            }
        except Exception:
            return {}

    def _turn_budget_system_note(self) -> str:
        try:
            if not self._turn_budget:
                return ""
            total = int(self._turn_budget.get("total") or 0)
            if total <= 0:
                return ""
            return f"output budget for this turn: {total} tokens"
        except Exception:
            return ""

    def _pilot_identity_system_note(self) -> str:
        """Authoritative pilot/model id for identity questions.

        ChatGPT / Claude deployments often refuse to name themselves. Marionette
        chose the model for this request — inject that fact so "what model are
        you?" is answerable instead of a hedged "I don't know".
        """
        try:
            spec = str(getattr(self.config, "driver", "") or "").strip()
            if not spec:
                return ""
            api_model = ""
            try:
                api_model = str(getattr(self.pilot, "model", "") or "").strip()
            except Exception:
                api_model = ""
            picker_model = spec.split(":", 1)[1] if ":" in spec else spec
            model_id = api_model or picker_model
            friendly = _friendly_pilot_model_name(model_id)
            lines = [
                "PILOT IDENTITY (authoritative for this Marionette session — "
                "re-read every turn):",
                f"- Configured pilot: {spec}",
                f"- API model id sent on the wire: {model_id}",
            ]
            if friendly and friendly.lower() not in model_id.lower():
                lines.append(f"- Common name: {friendly}")
            lines.append(
                "When the user asks which model / deployment you are, answer with "
                "the API model id"
                + (f" (also known as {friendly})" if friendly else "")
                + ". Do not claim you lack access to the deployment name — "
                "Marionette selected this model for the request."
            )
            return "\n".join(lines)
        except Exception:
            return ""

    def _turn_budget_exhausted(self) -> bool:
        try:
            if not self._turn_budget or not self._turn_budget.get("hard"):
                return False
            total = int(self._turn_budget.get("total") or 0)
            if total <= 0:
                return False
            return self._turn_output_tokens > total
        except Exception:
            return False

    def _turn_budget_usage_fields(self) -> dict:
        try:
            fields: dict = {}
            if self._turn_budget:
                fields["turn_budget_total"] = int(self._turn_budget.get("total") or 0)
                fields["turn_budget_hard"] = bool(self._turn_budget.get("hard"))
            fields["turn_output_tokens"] = int(self._turn_output_tokens or 0)
            if self._turn_budget_exhausted():
                fields["turn_budget_exhausted"] = True
            return fields
        except Exception:
            return {}

    _TURN_CONTEXT_TRAILER = "\n\n[context for this turn]\n"

    def _resolve_append_only(self) -> bool:
        if self._append_only is not None:
            return self._append_only
        try:
            self._append_only = self._turn_economy.resolve_append_only()
        except Exception:
            self._append_only = False
        return self._append_only

    def _reset_append_only_freeze(self) -> None:
        self._frozen_system_prompt = None
        self._last_rendered_prompt = ""
        self._prefix_stable_turns = 0

    def _build_turn_cg_section(self, user_message: str) -> str:
        cg_section = ""
        _no_deleg = getattr(self.config, "no_delegation", False)
        if not self.config.repo or _no_deleg:
            return cg_section
        try:
            from .task_profile import profile_skips_codegraph

            if profile_skips_codegraph(
                getattr(self, "_task_profile", "") or "", user_message,
            ):
                return cg_section
        except Exception:
            pass
        try:
            from .codegraph_inject import index_in_scope, open_context, working_query, wrap_slice

            if not index_in_scope(self.config.repo):
                return cg_section
            query = working_query(self, user_message)
            if self._cg_cache_key == query:
                cached = self._cg_cache_section
                # History is append-only, so a repeat of the same ask (retry,
                # Continue) would stack another identical ~4.7K-char copy that
                # every later call re-sends. Point at the copy still in
                # history; re-send it only once compaction has dropped it.
                if cached and self._in_user_history(cached):
                    return CG_SECTION_UNCHANGED
                return cached
            cg_slice = open_context(query, self.config.repo, getattr(self, "state_dir", None))
            if cg_slice:
                cg_section, symbols = wrap_slice(cg_slice)
            else:
                symbols = 0
            self._cg_cache_key = query
            self._cg_cache_section = cg_section
            self._cg_cache_symbols = symbols
        except Exception:
            pass
        return cg_section

    def _in_user_history(self, section: str) -> bool:
        """True while an identical trailer section is still in a user row.

        History is append-only, so re-appending it would make every later
        call re-send another copy until compaction drops the first."""
        return any(
            isinstance(m.get("content"), str) and section in m["content"]
            for m in self._history if m.get("role") == "user"
        )

    def _wiki_unchanged_for(self, user_message: str) -> bool:
        """Same ask again (Retry / Continue) while its wiki slice is still in history."""
        cached_wiki = getattr(self, "_wiki_cache_section", "") or ""
        return bool(getattr(self, "_wiki_cache_key", None) == user_message
                    and cached_wiki and self._in_user_history(cached_wiki))

    def _append_turn_context_trailer(self, message: str, user_message: str, timing: Any = None) -> str:
        try:
            parts = []
            try:
                from .task_profile import profile_skips_codegraph, profile_skips_wiki

                profile = getattr(self, "_task_profile", "") or ""
                skip_cg = profile_skips_codegraph(profile, user_message)
                skip_wiki = profile_skips_wiki(profile, user_message)
            except Exception:
                skip_cg = False
                skip_wiki = False
            # CodeGraph (a subprocess) and the wiki search (HTTP) are independent
            # and sit before the pilot request: run them side by side so the
            # turn waits for the slower one, not both. Order in the prompt is
            # unchanged.
            started = time.monotonic()
            deadline = started + TURN_CONTEXT_BUDGET_S
            cg_future = (None if skip_cg
                         else _submit_turn_context(_timed_call, self._build_turn_cg_section, user_message))
            wiki_future = (None if skip_wiki or self._wiki_unchanged_for(user_message)
                           else _submit_turn_context(_timed_call, self._build_turn_wiki_section, user_message))
            wiki_unchanged = not skip_wiki and wiki_future is None
            cg_section = _join_timed_turn_context(
                cg_future, started, deadline, timing, "turn_codegraph")
            if cg_section:
                parts.append(cg_section)
            if wiki_unchanged:
                parts.append(_unchanged_section("Wiki"))
            elif not skip_wiki:
                wiki_section = _join_timed_turn_context(
                    wiki_future, started, deadline, timing, "turn_wiki")
                if wiki_section:
                    parts.append(wiki_section)
            try:
                from .stream_performance import timed_phase

                with timed_phase(timing, "turn_vault"):
                    vault_section = self._build_turn_vault_section(user_message)
                if vault_section:
                    parts.append(_unchanged_section("Vault")
                                 if self._in_user_history(vault_section) else vault_section)
            except Exception:
                pass
            try:
                retrieved, judged = select_turn_skills(
                    user_message,
                    getattr(self, "_retrievable_skills", None) or [],
                    judgment=getattr(self, "_jev_judgment", None),
                )
                self._jev_judgment = judged
                skill_section = format_retrieved_skill_bodies(retrieved)
                if skill_section:
                    parts.append(_unchanged_section("Skill")
                                 if self._in_user_history(skill_section) else skill_section)
                note = suggestion_block(judged)
                if note:
                    parts.append(note)
            except Exception:
                pass
            turn_note = self._turn_budget_system_note()
            if turn_note:
                parts.append(turn_note)
            try:
                from .operator_read_roots import (
                    collect_operator_read_roots,
                    export_extra_read_roots_env,
                    load_workspace_recents,
                )

                extra = collect_operator_read_roots(
                    user_message,
                    recents=load_workspace_recents(),
                    home=os.path.expanduser("~"),
                )
                self._extra_read_roots = extra
                export_extra_read_roots_env(extra)
            except Exception:
                pass
            try:
                from .privacy_paths import hand_over_rules

                hand_over_rules(self.state_dir)
            except Exception:
                pass
            try:
                from .pilot_guards import swarm_policy_turn_note

                policy_note = swarm_policy_turn_note(
                    user_message,
                    delegation_available=self._worker_delegation_available(),
                )
                if policy_note:
                    parts.append(policy_note)
            except Exception:
                pass
            from .output_style import output_style_turn_note

            style_note = output_style_turn_note()
            if style_note:
                parts.append(_unchanged_section("Output style")
                             if self._in_user_history(style_note) else style_note)
            # Sticky session goal is supplemental turn context — never folded
            # into the frozen system prompt prefix.
            try:
                goal = getattr(self, "_session_goal", None)
                if goal is not None and goal.is_active():
                    block = goal.context_block()
                    if block:
                        parts.append(block)
            except Exception:
                pass
            # Pilot identity stays in the frozen system prompt for append-only
            # (not the per-turn trailer) so the rendered prefix stays stable.
            if not parts:
                return message
            return message + self._TURN_CONTEXT_TRAILER + "\n\n".join(parts)
        except Exception:
            return message

    def _ensure_frozen_system_prompt(self, base_sys: str) -> str:
        """Byte-stable system prompt for the life of the conversation.

        The immutable base (identity + MCP catalog) is composed ONCE and then
        reused verbatim every step and every turn; history[0] is re-synced to
        it so no path (send's finally, compaction, resume) can swap in a
        different prefix mid-conversation. Turn-varying context rides in the
        user trailer / appended messages, never by mutating the base.
        """
        if self._frozen_system_prompt is not None:
            # Re-sync history after send()'s finally may have briefly restored
            # the pre-freeze base between turns.
            if self._history and self._history[0].get("role") == "system":
                self._history[0]["content"] = self._frozen_system_prompt
            return self._frozen_system_prompt
        try:
            sys_prompt = static_system_base(base_sys) + SESSION_CONTEXT_MARKER
            identity_note = self._pilot_identity_system_note()
            if identity_note:
                sys_prompt += identity_note
            mcp_section = _format_mcp_tools_section(
                self._mcp,
                self._tool_catalog,
                no_delegation=getattr(self.config, "no_delegation", False),
                browser_enabled=self._browser_tools_enabled(),
            )
            if mcp_section:
                sys_prompt += "\n\n" + mcp_section
            self._frozen_system_prompt = sys_prompt
            if self._history and self._history[0].get("role") == "system":
                self._history[0]["content"] = self._frozen_system_prompt
        except Exception:
            self._frozen_system_prompt = base_sys
        return self._frozen_system_prompt or base_sys

    def _record_prompt_stability(self, prompt: str) -> None:
        try:
            if self._last_rendered_prompt and prompt.startswith(self._last_rendered_prompt):
                self._prefix_stable_turns += 1
            self._last_rendered_prompt = prompt
        except Exception:
            pass

    def _spill_usage_fields(self) -> dict:
        try:
            return self._turn_economy.spill_usage_fields()
        except Exception:
            return {"spill_count": 0, "spill_chars": 0}

    def _tool_output_savings_fields(self) -> dict:
        """Compact tool-output savings for context/usage APIs."""
        try:
            from pmharness.registry import resolve_price

            price_in, _ = resolve_price(self.config.driver)
            if price_in is None:
                price_in = 0.0
            # Empty harness session id => unscoped summarize (prior behavior).
            return self._turn_economy.tool_output_savings_fields(
                price_in,
                session_id=self.harness_session_id or "",
            )
        except Exception:
            return {
                "tool_output_tokens_saved": 0,
                "tool_output_savings_usd": 0.0,
                "tool_output_compactions": 0,
            }

    @property
    def _state_dir_or_tempdir(self) -> str:
        import tempfile
        return getattr(self, "state_dir", None) or tempfile.gettempdir()

    @property
    def _turn_economy(self):
        """Session-scoped TurnEconomy bound to current state/session/job ids."""
        from harness.turn_economy import TurnEconomy

        return TurnEconomy(
            state_dir=self._state_dir_or_tempdir,
            session_id=self.harness_session_id or "default",
            job_id=self.savings_job_id or None,
            config=self.context_budget_config,
        )

    @staticmethod
    def _interruption_stub(
        tool_call_id: str, reason: str = "", started: Optional[bool] = None,
    ) -> dict:
        """Placeholder result for a tool call that got no answer.

        ``started`` tells the model if a rerun is safe. False: the call never
        ran. True: it ran and its result was lost, so side effects may exist.
        None: no start record (old session, restart), so keep the plain text.
        Every form starts with "(no result:" so a real result can replace it.
        """
        why = reason or (
            "no recorded cause; the harness restarted or the turn was lost "
            "before the action returned"
        )
        if started is False:
            content = (
                f"(no result: interrupted, not started — {why}. The tool did not run. "
                "It is safe to call it again if it is still needed.)"
            )
        elif started is True:
            content = (
                f"(no result: interrupted, outcome unknown — {why}. The tool started but "
                "its result was lost. Side effects may have happened. Check "
                "the current state before you call it again.)"
            )
        else:
            content = f"(no result: interrupted — {why})"
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": content,
        }

    def _note_tool_calls_issued(self, tool_call_ids) -> None:
        """Record this turn's tool calls as not started yet.

        Only the current turn is kept. Earlier turns are already paired, and
        providers can reuse ids across turns.
        """
        self._tool_call_starts = {
            str(t).strip(): False for t in tool_call_ids or () if str(t or "").strip()
        }

    def _note_tool_call_started(self, tool_call_id) -> None:
        tcid = str(tool_call_id or "").strip()
        if not tcid:
            return
        starts = getattr(self, "_tool_call_starts", None)
        if not isinstance(starts, dict):
            starts = self._tool_call_starts = {}
        starts[tcid] = True

    def _tool_call_start_state(self, tool_call_id) -> Optional[bool]:
        starts = getattr(self, "_tool_call_starts", None)
        if not isinstance(starts, dict):
            return None
        return starts.get(str(tool_call_id or "").strip())

    def _replace_stub_tool_result(self, tool_call_id: str, msg: dict) -> bool:
        """Replace an interruption stub for ``tool_call_id`` with ``msg``.

        Returns True when a stub was replaced (or a real result already exists
        and the append should be skipped). Returns False when the caller should
        append ``msg`` normally.
        """
        if not tool_call_id:
            return False
        for i in range(len(self._history) - 1, -1, -1):
            existing = self._history[i]
            if existing.get("role") == "assistant" and any(
                tc.get("id") == tool_call_id for tc in existing.get("tool_calls") or []
            ):
                # Results belong to this occurrence, not an earlier call that
                # reused the logical action id. Wire ids are normalized later.
                return False
            if existing.get("role") != "tool":
                continue
            if existing.get("tool_call_id") != tool_call_id:
                continue
            if _is_stub_tool_result(existing):
                self._history[i] = msg
                self._invalidate_ctx_cache()
                return True
            # A real result already answers this id — drop the duplicate.
            return True
        return False

    def _sanitize_tool_pairs(self, reason: str = "") -> None:
        """Guarantee every assistant tool_call has a matching tool result before
        the next model request. Anthropic 400s ("tool_use ids were found without
        tool_result blocks immediately after") if an assistant message carries
        tool_calls that are never answered -- which happens when the action loop
        is cut short mid-spree (cancel, steer, a worker hitting its step ceiling,
        an exception). For any dangling tool_call id, synthesize a stub tool
        result so history stays valid. Idempotent and cheap; safe to call before
        every request.

        Adjacency (not mere presence) is enforced: Anthropic requires each
        assistant tool_use to be answered by tool_result block(s) IMMEDIATELY
        after that assistant message. A steer or any other message wedged
        between the assistant tool_use and its tool result breaks the
        "immediately after" rule even if the result appears later in history.
        So for each assistant message with tool_calls we consume ONLY the
        contiguous run of tool-role messages that directly follow it; any
        tool_call id not present in that adjacent run gets a stub tool result
        inserted right after the run.

        Uniqueness is enforced too: Anthropic also 400s ("each tool_use must
        have a single result. Found multiple tool_result blocks with id: ...")
        when one tool_use id is answered more than once -- which happens when an
        interrupted turn synthesized a stub result and the real result was later
        appended anyway (crash-resume, steer races). Within each adjacent run we
        keep only the FIRST result per id and drop the rest. Results whose id
        matches no tool_call on the preceding assistant message are orphans
        (equally rejected by the API) and are dropped as well.

        ``reason`` names why the calls went unanswered (Stop, turn budget,
        lost connection) so the stub tells the model and a reviewer which."""
        history = self._history
        out = []
        i = 0
        n = len(history)
        while i < n:
            m = history[i]
            if m.get("role") == "tool":
                # A tool result with no adjacent assistant tool_use (the run
                # consumer below eats all valid ones). Anthropic rejects it in
                # any position, so recast it as plain user content instead of
                # dropping what may be real output.
                out.append({
                    "role": "user",
                    "content": "(recovered tool output)\n" + str(m.get("content") or ""),
                })
                i += 1
                continue
            out.append(m)
            if m.get("role") == "assistant" and m.get("tool_calls"):
                # Consume the contiguous run of tool-role messages right after
                # this assistant message. Keep one result per expected id (the
                # first); drop duplicates and orphans -- both are API-rejected.
                expected_ids = {tc.get("id") for tc in (m.get("tool_calls") or []) if tc.get("id")}
                j = i + 1
                kept_at: dict = {}  # tool_call_id -> index in `out` of the kept result
                while j < n and history[j].get("role") == "tool":
                    tmsg = history[j]
                    tcid = tmsg.get("tool_call_id")
                    if not tcid:
                        # No id to pair on -- leave it rather than lose content.
                        out.append(tmsg)
                    elif tcid in expected_ids:
                        if tcid not in kept_at:
                            kept_at[tcid] = len(out)
                            out.append(tmsg)
                        elif _is_stub_tool_result(out[kept_at[tcid]]) and not _is_stub_tool_result(tmsg):
                            # The kept copy is an interruption stub and a real
                            # result arrived later (crash-resume race): the real
                            # one wins.
                            out[kept_at[tcid]] = tmsg
                        # else: genuine duplicate -- drop it.
                    # else: orphan result for an id this assistant message never
                    # issued -- equally API-rejected, drop it.
                    j += 1
                run_ids = set(kept_at)
                # For any tool_call id NOT answered in that adjacent run, insert
                # a stub tool result immediately after the run.
                for tc in m.get("tool_calls") or []:
                    tcid = tc.get("id")
                    if tcid and tcid not in run_ids:
                        out.append(self._interruption_stub(
                            tcid, reason, self._tool_call_start_state(tcid),
                        ))
                        run_ids.add(tcid)
                i = j
                continue
            i += 1
        self._history = out
        # In-place rebuild MAY leave len(self._history) unchanged (dropping
        # zero orphans while inserting zero stubs) -- the len-keyed cache
        # would then stale-read. Explicitly invalidate.
        self._invalidate_ctx_cache()

    def _messages_for_provider(self) -> list:
        """Heal tool_use/tool_result pairs, then return a deep outbound copy.

        Call this immediately before every provider dispatch so interactive
        send, streaming, resume, and steer-after-interrupt share one seam.
        The copy's tool_call ids are globally unique and portable; persisted
        ``_history`` is not rewritten.
        """
        self._sanitize_tool_pairs()
        outbound = self._wire_history(self._history[1:])
        # Chat transports need a user-shaped trigger after assistant output
        # (Anthropic otherwise treats it as a prefill). Canonical history and
        # exports retain system authorship; only this outbound copy is adapted.
        outbound = [
            {"role": "user", "content": "[Host control, not user input]\n" + str(m.get("content") or "")}
            if m.get("role") == "system" and m.get("source") == "goal_mode" else m
            for m in outbound
        ]
        # The model gets the model switches that the UI shows. Only this
        # outbound copy has the note. It needs the input ids, so it goes
        # before they are removed.
        from .model_switch_note import apply_switch_notes
        outbound = apply_switch_notes(
            outbound,
            getattr(self, '_display_transcript', None) or (),
            str(getattr(getattr(self, 'config', None), 'driver', '') or ''),
        )
        from .vision import outbound_without_images
        outbound = outbound_without_images(self, outbound)
        # These fields are ours. A strict server refuses a field that it does not know.
        private = ('input_id', 'input_ids', 'source', 'secret_request_resume')
        outbound = [{key: value for key, value in message.items()
                     if key not in private and not str(key).startswith('_')}
                    for message in outbound]
        return canonicalize_outbound_tool_call_ids(replace_lone_surrogates_in_json(outbound))

    def _grounded_wiki_answer(self, question: str, raw: str) -> str:
        """Grounded synthesis over a raw wiki query result.

        Wraps harness.nl_memory.answer_from_memory: builds a small candidate
        entry list from the wiki blob (parsing the "Wiki search results:" list
        format when present, else a single-entry fallback around the whole
        blob), then asks the current pilot to produce a cited, concise answer.

        Returns the grounded answer text (including a compact citations line)
        when synthesis succeeds and is not the not-found sentinel; returns an
        empty string in ALL guard cases so the caller falls back to the raw
        result. This method never raises: any exception -> "" .
        """
        try:
            question = (question or "").strip()
            raw_text = (raw or "").strip()
            if not question or not raw_text:
                return ""
            # Skip synthesis for degenerate/error blobs the wiki returns as
            # prose -- grounding on a "not configured" message is noise.
            low = raw_text.lower()
            if low.startswith("wiki not configured") or low.startswith("wiki query failed"):
                return ""

            entries: list[dict] = []
            # Best-effort parse of the /wiki/search fallback format the client
            # renders as "Wiki search results:\n- title (slug): snippet". Each
            # bulleted line becomes a candidate entry.
            if raw_text.startswith("Wiki search results:"):
                for line in raw_text.splitlines()[1:]:
                    s = line.strip()
                    if not s.startswith("- "):
                        continue
                    s = s[2:].strip()
                    # Split "title (slug): snippet"
                    title = s
                    slug = ""
                    body = ""
                    if ":" in s:
                        head, _, rest = s.partition(":")
                        head = head.strip()
                        body = rest.strip()
                        if head.endswith(")") and "(" in head:
                            open_i = head.rfind("(")
                            title = head[:open_i].strip() or head
                            slug = head[open_i + 1:-1].strip()
                        else:
                            title = head
                    src = f"wiki/{slug}" if slug else "wiki"
                    if title or body:
                        entries.append({"title": title or "wiki", "body": body or title, "source": src})
            if not entries:
                # Fallback: wrap the whole blob as a single entry so nl_memory
                # still has something to ground on.
                entries.append({"title": question or "wiki", "body": raw_text, "source": "wiki"})

            # Build a small `complete(prompt)->str` closure over the existing
            # pilot's chat/complete surface. No streaming, no tools, single call.
            def _complete(prompt: str) -> str:
                pilot = getattr(self, "pilot", None)
                if pilot is None:
                    raise RuntimeError("no pilot available for grounded synthesis")
                sysmsg = (
                    "You are answering ONLY from the provided context entries. "
                    "Be concise. Cite entries by number as [n]."
                )
                from pmharness.drivers.metering import attribution

                with attribution(purpose="wiki_synthesis"):
                    if hasattr(pilot, "chat"):
                        resp = pilot.chat([{"role": "user", "content": prompt}], system=sysmsg)
                    else:
                        resp = pilot.complete(prompt, system=sysmsg)
                if resp is None:
                    raise RuntimeError("empty pilot response")
                if getattr(resp, "error", None):
                    raise RuntimeError(f"pilot error: {resp.error}")
                text = getattr(resp, "text", None)
                return text or ""

            from .nl_memory import answer_from_memory, NOT_FOUND
            try:
                out = answer_from_memory(question, entries, complete=_complete)
            except Exception:
                return ""
            if not isinstance(out, dict):
                return ""
            ans = (out.get("answer") or "").strip()
            if not ans or ans == NOT_FOUND:
                return ""
            citations = out.get("citations") or []
            used = out.get("used_entry_ids") or []
            if citations:
                # Compact "[1] Title, [2] Title" citation trailer -- keeps the
                # cited entry titles visible without dumping full bodies.
                pairs = []
                for i, n in enumerate(citations):
                    label = used[i] if i < len(used) else f"entry-{n}"
                    pairs.append(f"[{n}] {label}")
                return f"{ans}\nCitations: " + ", ".join(pairs)
            return ans
        except Exception:
            return ""

    def _append_action_result(
        self, act: Any, aid: str, content: str, is_native: bool, *, ok: Optional[bool] = None,
        force_inline: bool = False,
    ) -> None:
        from pmharness.drivers.base import tool_result_semantics

        content = replace_lone_surrogates(content)
        if getattr(act, "kind", "") not in _SHOWS_FILE_TEXT:
            # An MCP server or a web page can repeat a secret that the user submitted.
            from .secret_vault import mask_secrets_in

            content = mask_secrets_in(content)
        semantics = tool_result_semantics(content, ok=ok)
        tc_id = getattr(act, "tool_call_id", None) or aid
        from .pilot_guards import note_step_result

        note_step_result(self, getattr(act, "kind", "") or "", content, aid, tc_id)
        if force_inline:
            clamped_content = content
        elif self._is_spill_read(act):
            # The text is already on disk: a second spill file only costs the
            # model another ranged read. Cut it inline and point at the same file.
            from .context_budget import truncate_spill_read

            clamped_content = truncate_spill_read(
                content,
                self.context_budget_config.resolve_threshold("read_file"),
                str(getattr(act, "path", "") or ""),
            )
        else:
            clamped_content = self._turn_economy.persist_tool_result(
                content, tc_id, tool_name=getattr(act, "kind", None),
            )
        # Tag full-file reads with their path so the pre-send pass can elide an
        # EARLIER read of the same file once a newer read supersedes it (the
        # stale copy still costs tokens every turn otherwise). Only whole-file
        # reads (no start_line/limit) are safe to elide -- a ranged read is a
        # distinct slice the model may still need.
        read_path = None
        if semantics.get("is_error") is not True:
            try:
                read_path = self._read_elision_key(act)
            except Exception:
                read_path = None

        try:
            from .repeat_tool_reminder import note_repeat_and_maybe_nudge

            clamped_content = note_repeat_and_maybe_nudge(self, act, clamped_content)
        except Exception:
            pass
        try:
            from .todo_reminder import note_todo_progress_and_maybe_nudge

            clamped_content = note_todo_progress_and_maybe_nudge(self, act, clamped_content)
        except Exception:
            pass
        try:
            from .runaway_guard import note_runaway_and_maybe_steer

            clamped_content = note_runaway_and_maybe_steer(
                self, act, clamped_content, is_error=semantics.get("is_error"),
            )
        except Exception:
            pass

        if semantics.get("is_error") is True:
            clamped_content += (
                "\n\nHost guidance: This tool call failed. Describe this check as failed or "
                "unverified, preserve any later recovery separately, and infer no cause "
                "beyond the diagnostic above."
            )

        if is_native:
            msg = {"role": "tool", "tool_call_id": tc_id, "content": clamped_content}
            msg.update(semantics)
            kind = getattr(act, "kind", None)
            if kind:
                msg["_spill_tool"] = kind
            if read_path:
                msg["_read_path"] = read_path
            # Crash/resume race: an interruption stub may already answer this
            # id (export/load/sanitize after cancel). Prefer the real result
            # in place so we never emit duplicate tool_result rows for one id.
            if not self._replace_stub_tool_result(tc_id, msg):
                self._history.append(msg)
        else:
            msg = {"role": "user", "content": clamped_content, "_action_result": True}
            if read_path:
                msg["_read_path"] = read_path
            self._history.append(msg)

        # Loop-guard cache: remember successful results so identical repeats
        # within the turn can replay instead of re-executing (token bleed).
        # Skip suppress/redirect/error-shaped content even if ok was left True.
        # Failed swarm/implement results may open kernel recovery (local
        # diagnosis) when the kernel itself is the broken path.
        try:
            from .pilot_guards import (
                note_kernel_recovery_from_result,
                record_successful_result,
            )
            gs = getattr(self, "_turn_guard_state", None)
            kind = getattr(act, "kind", "") or ""
            if gs is not None and kind:
                if semantics.get("is_error") is True:
                    note_kernel_recovery_from_result(gs, kind, clamped_content or "")
                elif semantics.get("is_error") is False or (
                    ok is None and not semantics
                    and not content.lstrip().startswith("{")
                ):
                    head = (clamped_content or "")[:24]
                    if (
                        not is_invalid_action(act)
                        and not head.startswith("(SUPPRESSED")
                        and not head.startswith("(REDIRECT")
                        and " failed:" not in (clamped_content or "")[:120]
                    ):
                        record_successful_result(gs, kind, act, clamped_content)
        except Exception:
            pass

    def _read_allowed_roots(self) -> list:
        """Roots read_file may read from: the open workspace, its git toplevel
        when the workspace is nested inside a larger clone, plus the app's own
        results-spill dir. Oversized tool outputs (a big web_fetch, a long
        command) are persisted to {state_dir}/pmharness-results/<id>.txt and the
        model is explicitly told to read them back with read_file. That dir lives
        outside the workspace (a temp pilot-XXXX dir when no state_dir is set), so
        without whitelisting it every such read was rejected as path traversal --
        the pilot was told to read a file it was then refused, and stranded. Only
        reads get these extra roots; writes/edits stay workspace-confined."""
        roots = []
        if self.config.repo:
            roots.append(self.config.repo)
            try:
                toplevel = git_toplevel(self.config.repo)
            except Exception:
                toplevel = None
            if toplevel and not any(
                path_within(toplevel, root, allow_equal=True) for root in roots
            ):
                # Workspace is a subdirectory of the clone (e.g. addon under a
                # monorepo). Allow reading siblings / parent README under the
                # git root; true escapes outside toplevel + spill still fail.
                roots.append(toplevel)
            try:
                spill_root = os.path.join(
                    os.path.abspath(self._state_dir_or_tempdir), "pmharness-results"
                )
                roots.append(spill_root)
            except Exception:
                pass
        try:
            extra = getattr(self, "_extra_read_roots", None) or []
            for root in extra:
                text = os.path.abspath(str(root or "").strip())
                if not text:
                    continue
                if any(
                    path_within(text, existing, allow_equal=True) for existing in roots
                ):
                    continue
                roots.append(text)
        except Exception:
            pass
        return roots

    def release_warm_acp(
        self, *, reason: str = "close", cwd: Optional[str] = None
    ) -> None:
        """Best-effort close/reap of an owned Cursor warm ACP session.

        Ownership reasons: ``session_switch``, ``workspace``, ``interrupt``,
        ``shutdown``. ``cwd`` is the live workspace root for workspace retargets.
        No-op when the pilot is not a warm ACP driver. Never raises.
        """
        try:
            from pmharness.drivers.cursor_acp import release_owned_warm_acp

            release_owned_warm_acp(self, reason=reason, cwd=cwd)
        except Exception:
            pass

    def cancel(self) -> None:
        """Signal any in-flight run_auto/send to stop at the next checkpoint."""
        self._cancel.set()
        # The flag comes first: a request that starts now reads it.
        for scope in list(getattr(self, "_stop_scopes", ())):
            scope.abort()
        from .cache_keep_warm import stop_runner_cache
        stop_runner_cache(self, reason="Stopped with the session.", close=False)
        # interrupt()/_cancel: best-effort -- on interrupt, set a flag so completed-but-unfolded
        # swarm results are still delivered but no NEW swarm work is started.
        # There is a small gap where background swarm futures already submitted to self._swarm_pool
        # cannot be forcefully aborted immediately since Python threads cannot be killed, but they will
        # exit when they check self._cancel or finish subprocess await, and we won't start new swarm work.
        self._interrupted_swarms = True

    def _humanize_pilot_error(self, raw: str) -> str:
        """Turn a raw provider error into a clear, actionable one-liner.

        Users should NEVER see raw provider JSON. We classify the error (via the
        shared error_classifier) and map each class to plain guidance + the fix,
        keeping a short '[provider said: ...]' tail for the technically curious.
        The model-not-available case is detected specifically because it is the
        most common confusing one (a model the user's key/plan doesn't include).
        """
        s = str(raw or "").strip()
        if not s:
            return "pilot: the request failed with no detail. Try again."
        try:
            from harness.api.redaction import redact_api_secrets

            s = str(redact_api_secrets(s) or s)
        except Exception:
            pass
        low = s.lower()
        model = getattr(self, "config", None) and getattr(self.config, "driver", "") or ""
        # Bound + redacted: never echo raw provider JSON / token-ish fragments.
        tail = f" [provider said: {' '.join(s.split())[:160]}]"
        from harness.send_loop_phases import (
            STREAM_IDLE_STUCK_MESSAGE,
            STREAM_REPETITION_MESSAGE,
        )
        if STREAM_IDLE_STUCK_MESSAGE.lower() in low:
            return (
                "pilot: the provider stream went silent. Press Continue to "
                "pick up from tools already run, or Retry."
            )
        if STREAM_REPETITION_MESSAGE.lower() in low:
            return (
                "pilot: the model started to repeat itself, so the reply was "
                "cut and not kept. Press Retry, or Continue from tools "
                "already run."
            )

        # Pull an HTTP status out of the string when present ("HTTP 429: ...").
        import re as _re
        from pmharness.drivers.retry import extract_status

        status = extract_status(s)
        if status is None:
            # Only a number named as a status, not "retry in 500 seconds".
            m = _re.search(r"(?:status|code|error)\W{0,3}([45]\d\d)\b|^\W*([45]\d\d)\b", low)
            status = int(m.group(1) or m.group(2)) if m else None
        try:
            from pmharness.drivers import error_classifier as _ec
            cls = _ec.classify(status, s)
        except Exception:
            cls = None

        if _ec.is_certificate_fault(s):
            return ("pilot: the security certificate of the provider address did not pass the check, so nothing "
                    "was sent. A proxy, a VPN, a security program or a wrong computer clock can cause this." + tail)

        # A model id the provider serves only on another endpoint (OpenRouter
        # ":batch" variants serve /api/v1/batches, not chat).
        if "cannot be used with the" in low and "endpoint" in low:
            mtxt = f" '{model}'" if model else ""
            return (f"pilot: the selected model{mtxt} does not take chat requests. "
                    "Pick another model in the model picker.")

        # Responses SSE died without completed/incomplete/failed. The shared
        # driver class is CodexResponsesDriver even for OpenCode Go / Muse, so
        # never leave a raw "Codex Responses" line on a non-Codex picker.
        if (
            "stream did not emit a terminal response" in low
            or "stream ended without a terminal response" in low
            or "stream timed out" in low
        ) and (
            "responses stream" in low
            or "codex responses" in low
            or "opencode responses" in low
            or "openai responses" in low
        ):
            driver = str(model or "").lower()
            if (
                driver.startswith("opencode-go")
                or driver.startswith("opencode-zen")
                or "muse-spark" in driver
                or "opencode" in low
            ):
                host = "OpenCode Go"
            elif "codex" in driver or driver.startswith("openai-codex"):
                host = "Codex"
            else:
                host = "the Responses host"
            event_m = _re.search(r"last event:\s*([a-z0-9._-]+)", low)
            event_bit = (
                f" (last event: {event_m.group(1)})" if event_m else ""
            )
            if "timed out" in low:
                what = f"{host} timed out waiting for a stream finish{event_bit}"
            else:
                what = f"{host} closed the stream before a finish{event_bit}"
            return (
                f"pilot: {what}. Press Continue to finish from tools already "
                "run, or Retry the last step."
            )

        # Model not available / not authorized for this key or plan -- checked
        # first because the classifier lumps it under FATAL/404 but it deserves
        # its own specific, common-case fix.
        model_signals = ("does not exist", "no access", "not authorized",
                         "not permitted", "does not have access",
                         "do not have access", "don't have access",
                         "model not found", "unknown model", "invalid model")
        # "temporarily unavailable", "try again later" or a 5xx is a transient
        # fault, not a plan gap. "Try again with another model" is one.
        transient = (
            _re.search(r"temporar|retry later|try again(?! (?:with|using) )", low)
            or (isinstance(status, int) and status >= 500)
        )
        names_model = "model" in low and (
            any(sig in low for sig in model_signals)
            or "unavailable" in low
            or _re.search(r"\bmodel\b[^.]{0,80}\bnot available\b", low)
            or _QUOTED_MISSING_MODEL.search(low)
            or status == 404
        )
        # A 429 is a rate limit, used-up credit is a quota and a long history is
        # an overflow: the classifier names them below. A missing tool is not a
        # missing model, and a refused key is not one either.
        bad_key = status == 401 and _BAD_KEY.search(low)
        if (names_model and status != 429 and not transient and not bad_key
                and getattr(cls, "name", "") not in ("QUOTA", "CONTEXT_OVERFLOW")
                and not _MISSING_TOOL.search(low)
                and ("model_not_found" in low or not _PARAMETER_FAULT.search(low))):
            mtxt = f" '{model}'" if model else ""
            return (f"pilot: the selected model{mtxt} isn't available on your current "
                    f"API key or plan. Switch to a model your key includes (model "
                    f"picker in the bottom bar), or add a key that grants access." + tail)

        # OpenCode Go can 401 with AuthError "Request blocked by upstream
        # provider" while the local key remains valid. Surface that detail —
        # do not collapse it into the generic "API key was rejected" path.
        try:
            if _ec.is_upstream_provider_block(s):
                return (
                    "pilot: the upstream provider blocked this request "
                    "(the local API key may still be valid). Retry, switch "
                    "models, or try again later." + tail
                )
        except Exception:
            pass

        # OpenCode Go uses HTTP 403 for workspace policy failures as well as
        # credential failures. A region-restricted model returns a provider
        # opt-in URL, so calling this an API-key rejection sends the user to
        # Settings when the actual fix is to opt in or choose another model.
        if (
            "regionerror" in low
            or "only available hosted in china" in low
            or "requires explicit opt in" in low
        ):
            opt_in_match = _re.search(r"https://opencode\.ai/[^\s\"'}]+", s)
            opt_in_url = opt_in_match.group(0).rstrip(".,)") if opt_in_match else ""
            opt_in = f" OpenCode Go opt-in: {opt_in_url}" if opt_in_url else ""
            return (
                "pilot: OpenCode Go rejected this model for your workspace "
                "region; your API key is valid. Opt in to the model or switch "
                "to another OpenCode Go model." + opt_in
            )

        if cls is not None:
            EC = _ec.ErrorClass
            if cls == EC.AUTH:
                # No provider tail — AUTH bodies often echo key material.
                from harness.accounts import auth_failure_text, usage_limit_text, waiting_limit
                provider_name, _, model_id = str(model).partition(":")
                # The pool tries its keys in order, and the last answer comes
                # here. A good key that waits for a limit is the real cause.
                held = waiting_limit(provider_name, model_id)
                if held is None:
                    return auth_failure_text(provider_name)
                return (usage_limit_text(provider_name, *held)
                        or self._humanize_pilot_error(
                            held[0] if held[0].startswith("HTTP ") else f"HTTP 429: {held[0]}"))
            if cls == EC.QUOTA and _ec.is_spend_limit_message(s):
                return ("pilot: the gateway reports that this key reached its spend "
                        "limit or budget. Ask its administrator for more budget, or "
                        "switch to another provider/model." + tail)
            if cls == EC.QUOTA:
                from harness.accounts import usage_limit_text
                named = usage_limit_text(str(model).split(":", 1)[0], s)
                if named:
                    return named
                return ("pilot: the provider reports insufficient credit/quota on this "
                        "key. Top up or switch to a provider/model with available "
                        "budget." + _ec.retry_at_text(s) + tail)
            if cls == EC.RATE_LIMIT:
                return ("pilot: the provider is rate-limiting your key (too many "
                        "requests, or you hit a quota). Wait a moment and retry, or "
                        "switch to another provider/model in the bottom bar."
                        + _ec.retry_at_text(s) + tail)
            if cls == EC.CONTEXT_OVERFLOW:
                return ("pilot: this turn exceeded the model's context window. Try "
                        "/compact to shrink history, start a fresh session, or pick a "
                        "longer-context model." + tail)
            if cls == EC.RETRYABLE:
                return ("pilot: the provider had a transient error (server/network). "
                        "It usually clears on a retry -- send again in a moment." + tail)

        # Credit/quota exhaustion is a frequent, confusing FATAL case.
        # Whole words: a field name such as credit_card is not a billing error.
        if ("exceeded your current" in low
                or _re.search(r"\b(?:insufficient|quota|billing|credits?|payment)\b", low)):
            return ("pilot: the provider reports insufficient credit/quota on this "
                    "key. Top up or switch to a provider/model with available "
                    "budget." + tail)

        # Empty chat.completion HTTP 400 stub (Muse / OpenCode Go): a
        # completion-shaped body with no error message. Do not dump raw JSON.
        if _is_empty_chat_completion_400_stub(s):
            return (
                "pilot: the selected pilot rejected this request or history "
                "protocol. Start a fresh session, or retry after updating "
                "Marionette."
            )

        # A provider JSON body: show its message, never the body. The mask of a
        # key can take the end of the JSON away, so the mask goes over the message.
        message = _re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', str(raw))
        text = ""
        if message:
            try:
                text = str(json.loads('"' + message.group(1) + '"')).strip()
            except ValueError:
                text = message.group(1).strip()
            try:
                text = str(redact_api_secrets(text) or "")
            except Exception:
                text = ""
        if text:
            status_txt = f" HTTP {status}" if status else " an error"
            return f"pilot: the provider returned{status_txt}: {' '.join(text.split())[:300]}"
        if s.lstrip().startswith(("{", "[")) or '":' in s:
            status_txt = f" HTTP {status}" if status else " an error"
            return f"pilot: the provider returned{status_txt} with no message." + tail
        return f"pilot: {' '.join(s.split())[:300]}"

    def _accumulate_session_meters(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        nominal_cost_usd: Optional[float] = None,
        cache_savings_usd: Optional[float] = None,
        billing: str = "",
        value_complete: bool = False,
    ) -> None:
        """Persist cumulative usage on the active harness session (distinct from
        the boot-scoped pricing pill in /api/usage)."""
        sid = self.harness_session_id or ""
        store = getattr(self, "_session_store", None)
        if sid and store is not None:
            try:
                store.accumulate_meters(
                    sid,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_read_tokens=cache_read_tokens,
                    estimated_cost_usd=estimated_cost_usd,
                    nominal_cost_usd=nominal_cost_usd,
                    cache_savings_usd=cache_savings_usd,
                    billing=billing,
                    value_complete=value_complete,
                )
            except Exception:
                pass

    def _job_dispatch_label_args(self) -> list:
        from harness.job_scoping import job_label_for_session

        label = job_label_for_session(self.harness_session_id or "")
        return ["--label", label] if label else []

    def _attribute_worker_cost(self, tokens_in: int, tokens_out: int,
                               real_cost_usd: float = 0.0,
                               model_spec: str = "",
                               count_dollars: bool = True,
                               tokens_cached: int = 0) -> None:
        """Record a delegated worker's spend as DOLLARS at the worker's OWN model
        rate (plus a parallel token split), so the session cost is correct even
        when the worker ran on a pricier/cheaper model than the pilot.

        If the worker already reported a real cost (from a routing artifact /
        job est_cost_usd), use it verbatim. Otherwise derive it from the
        worker's own model rate via resolve_price(model_spec), falling back to
        the pilot's driver rate if that model is unknown. Never raises. Always
        records the token split so server.py can subtract worker tokens from the
        pilot-priced portion (no double counting).

        ``count_dollars=False`` records ONLY the token split. Use it for
        swarm-store jobs, whose dollars /api/usage already computes
        authoritatively from the job's own usage artifacts x the model
        registry -- adding dollars here too would bill the same job twice.

        ``tokens_cached`` is the worker's prompt-cache read subset (already
        counted inside ``tokens_in``); it feeds ``_worker_tokens_cached`` so
        /api/usage can peel worker cache from the pilot meter without
        subtracting independent swarm-store cache."""
        try:
            ti = int(tokens_in or 0)
            to = int(tokens_out or 0)
            tc = max(0, int(tokens_cached or 0))
            self._worker_tokens_in += ti
            self._worker_tokens_out += to
            self._worker_tokens_cached += tc
            cost = float(real_cost_usd or 0.0)
            if count_dollars:
                if cost <= 0.0:
                    spec = model_spec or getattr(self.config, "swarm_adapter", "") \
                        or getattr(self.config, "driver", "")
                    try:
                        from pmharness.registry import resolve_price
                        price_in, price_out = resolve_price(spec)
                    except Exception:
                        try:
                            from pmharness.registry import resolve_price
                            price_in, price_out = resolve_price(getattr(self.config, "driver", ""))
                        except Exception:
                            price_in, price_out = 0.0, 0.0
                    # Explicit OpenRouter unknown → (None, None): fail closed
                    # with $0 rather than TypeError or fabricated defaults.
                    if price_in is None or price_out is None:
                        cost = 0.0
                    else:
                        cost = (
                            ti * float(price_in) + to * float(price_out)
                        ) / 1_000_000.0
                self._worker_cost_usd += max(0.0, cost)
            else:
                cost = 0.0
            if ti or to:
                self._accumulate_session_meters(
                    input_tokens=ti,
                    output_tokens=to,
                    estimated_cost_usd=cost if count_dollars else 0.0,
                )
        except Exception:
            pass

    def _add_worker_tokens_from_artifacts(self, artifacts_json: Any) -> tuple[int, int, int]:
        """Extracts token counts from worker job artifacts defensively, summing
        tokens_in/out (and tokens_cached) while deduping across the same
        task_id to avoid double-counting.

        Returns (sum_in, sum_out, sum_cached). tokens_cached is a subset of
        tokens_in and is NOT added to self._tokens_used -- it only feeds
        self._tokens_cached so the parent session's cache_savings_usd
        (server.py._cache_savings) reflects worker/swarm cache reads.
        """
        if isinstance(artifacts_json, str):
            try:
                import json
                artifacts = json.loads(artifacts_json)
            except Exception:
                return (0, 0, 0)
        elif isinstance(artifacts_json, list):
            artifacts = artifacts_json
        else:
            return (0, 0, 0)

        task_map = {}
        no_task_seen = set()

        for art in artifacts:
            if not isinstance(art, dict):
                continue
            payload = art.get("payload")
            if not isinstance(payload, dict):
                payload = {}

            task_id = art.get("task_id") or payload.get("task_id")

            tokens_in = art.get("tokens_in")
            if tokens_in is None:
                tokens_in = payload.get("tokens_in")
            tokens_out = art.get("tokens_out")
            if tokens_out is None:
                tokens_out = payload.get("tokens_out")
            tokens_cached = art.get("tokens_cached")
            if tokens_cached is None:
                tokens_cached = payload.get("tokens_cached")

            t_in = 0
            if tokens_in is not None:
                try:
                    t_in = int(tokens_in)
                except (ValueError, TypeError):
                    t_in = 0
            t_out = 0
            if tokens_out is not None:
                try:
                    t_out = int(tokens_out)
                except (ValueError, TypeError):
                    t_out = 0
            t_cached = 0
            if tokens_cached is not None:
                try:
                    t_cached = int(tokens_cached)
                except (ValueError, TypeError):
                    t_cached = 0

            if t_in == 0 and t_out == 0 and t_cached == 0:
                continue

            if task_id:
                if task_id in task_map:
                    old_in, old_out, old_cached = task_map[task_id]
                    task_map[task_id] = (
                        max(old_in, t_in),
                        max(old_out, t_out),
                        max(old_cached, t_cached),
                    )
                else:
                    task_map[task_id] = (t_in, t_out, t_cached)
            else:
                no_task_seen.add((t_in, t_out, t_cached))

        sum_in = 0
        sum_out = 0
        sum_cached = 0
        for t_in, t_out, t_cached in task_map.values():
            sum_in += t_in
            sum_out += t_out
            sum_cached += t_cached
        for t_in, t_out, t_cached in no_task_seen:
            sum_in += t_in
            sum_out += t_out
            sum_cached += t_cached

        self._tokens_used += sum_in + sum_out
        # tokens_cached is a subset of tokens_in already counted above; only
        # feed the cache-savings meter, do NOT add to _tokens_used.
        self._tokens_cached += sum_cached
        # Record the worker token split so server.py excludes these tokens from
        # the pilot-priced portion -- but attribute NO dollars. These artifacts
        # come from swarm-store jobs, which /api/usage prices authoritatively
        # from their own usage artifacts x the model registry (swarm_cost).
        # Attributing dollars here too billed every awaited swarm twice, and at
        # the PILOT's model rate (resolve_price cannot price adapter names like
        # 'agentic'), so cheap-model workers were charged at e.g. opus rates.
        self._attribute_worker_cost(
            sum_in, sum_out, count_dollars=False, tokens_cached=sum_cached
        )
        if sum_cached:
            self._accumulate_session_meters(cache_read_tokens=sum_cached)
        return (sum_in, sum_out, sum_cached)

    @while_agent_works
    def _apply_worker_patch(
        self, artifacts: list, job_id: str = "", repo: str = "",
    ) -> tuple[bool, list[str], str]:
        """Finds the patch artifact (type=="patch"), extracts its unified_diff,
        and applies it cleanly/idempotently via git apply to the effective git
        checkout for the worker repo, falling back to ``self.config.repo``
        (Home parent → single git child).
        Returns (applied_bool, files_changed, message). Checkpoint id (if any) is stashed on self._last_checkpoint_id.

        Resolution is per-operation only — never mutates ``config.repo``.
        Cooperative cancel: a Stop'd local job must not land further disk
        writes. Session-level Stop quarantine is enforced by callers of the
        automatic apply path; this method only checks the per-job Event so
        intentional ``apply_review`` after Stop still works for held patches.
        Read-only local-job roles (analysis/QA) are refused before ``git apply``.
        """
        import os
        import subprocess

        from .repo_resolve import resolve_effective_repo

        if job_id:
            try:
                if self._local_job_cancelled(job_id):
                    self._last_checkpoint_id = None
                    return False, [], (
                        "cancelled: refusing patch apply after Stop "
                        "(cooperative quarantine)"
                    )
            except Exception:
                pass
            from .local_job_artifacts import is_read_only_job_role

            job = (getattr(self, "_local_jobs", None) or {}).get(job_id) or {}
            role = job.get("role") if isinstance(job, dict) else ""
            if is_read_only_job_role(role):
                self._last_checkpoint_id = None
                return False, [], "analysis/QA role cannot write"

        target_repo = repo or self.config.repo
        if not target_repo or not os.path.exists(target_repo):
            self._last_checkpoint_id = None
            return False, [], "no workspace directory (config.repo) is open"

        # Home / workspace root may not be a git checkout; workers already
        # dispatch into the resolved child — apply must use the same target.
        repo_root = resolve_effective_repo(target_repo)
        if not repo_root or not os.path.exists(repo_root):
            self._last_checkpoint_id = None
            return False, [], "no workspace directory (config.repo) is open"

        # Check if the directory is a git repo
        try:
            p_check = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=repo_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            if p_check.returncode != 0:
                self._last_checkpoint_id = None
                return False, [], (
                    f"not a git repository: {repo_root}. "
                    "Open the project checkout or ensure Home has a marionette child."
                )
        except Exception as e:
            self._last_checkpoint_id = None
            return False, [], f"failed to check git repo: {e}"

        patch_art = next((a for a in artifacts if isinstance(a, dict) and a.get("type") == "patch"), None)
        if not patch_art:
            self._last_checkpoint_id = None
            return False, [], "no patch to apply"

        payload = patch_art.get("payload") or {}
        diff_text = payload.get("unified_diff") or ""
        if not diff_text.strip():
            self._last_checkpoint_id = None
            return False, [], "no patch to apply"

        from .diffreview import changed_paths, new_empty_files, open_mode_changes, path_sources

        # The patch itself says what it changes: a worker can leave out `files`.
        files = payload.get("files") or changed_paths(diff_text)
        changed = list(dict.fromkeys([*changed_paths(diff_text), *files]))

        def _record_patch_agent_writes() -> None:
            try:
                from harness.checkpoint_hunks import record_agent_write
                for rel_path in changed:
                    record_agent_write(
                        repo_root,
                        rel_path,
                        session_id=self.harness_session_id or None,
                    )
            except Exception:
                pass

        # The diff goes to git on stdin as bytes: no temp file can outlive the
        # apply, and Windows text mode would rewrite \n as \r\n.
        diff_bytes = diff_text.encode("utf-8")
        if not diff_bytes.endswith(b"\n"):
            diff_bytes += b"\n"  # git calls a complete patch corrupt without it.

        from .git_spawn import git_extra_args, run_git

        git = ["git", *git_extra_args()]  # Without the programs that the settings of the project name.

        def _git_apply(*flags: str, index: str = "") -> subprocess.CompletedProcess:
            done = run_git(
                [*git, "apply", *flags],
                cwd=repo_root,
                env={**os.environ, "GIT_INDEX_FILE": index} if index else None,
                input=diff_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            done.stderr = done.stderr.decode("utf-8", "replace")
            return done

        try:
            # a. First check if already applied (idempotent): git apply --reverse --check on the diff
            rev_p = _git_apply("--reverse", "--check")
            text_is_there = rev_p.returncode == 0
            if text_is_there and not open_mode_changes(diff_text, repo_root):  # The check only warns of a mode.
                self._last_checkpoint_id = None
                return True, files, "already applied"

            # Take checkpoint before applying patch (bind to effective checkout
            # when the session store still points at a non-git Home parent).
            checkpoint_id = None
            try:
                label_suffix = f" {job_id}" if job_id else ""
                cp_store = self._checkpoints
                try:
                    bound = getattr(cp_store, "repo", None) or ""
                    enabled = bool(getattr(cp_store, "_enabled", False))
                    same = (
                        bound
                        and os.path.realpath(bound) == os.path.realpath(repo_root)
                    )
                except Exception:
                    enabled, same = False, False
                if not (enabled and same):
                    cp_store = CheckpointStore(
                        repo_root,
                        session_id=self.harness_session_id or None,
                    )
                checkpoint_id = cp_store.snapshot(
                    label=f"Before swarm patch{label_suffix}".strip(),
                    trigger="swarm_patch",
                    session_id=self.harness_session_id or None,
                    user_ordinal=self._current_user_ordinal(),
                )
            except Exception as cp_err:
                import sys
                print(f"Checkpoint error during swarm patch: {cp_err}", file=sys.stderr)

            # Fail-closed if Stop cancelled this job while we checkpointed.
            if job_id:
                try:
                    if self._local_job_cancelled(job_id):
                        self._last_checkpoint_id = None
                        return False, [], (
                            "cancelled: refusing patch apply after Stop "
                            "(cooperative quarantine)"
                        )
                except Exception:
                    pass

            # git makes each file again, and then everyone can read a private one.
            old_modes = {}
            sources = path_sources(diff_text)
            for rel_path in changed:
                source = os.path.join(repo_root, sources.get(rel_path, rel_path))
                if os.path.isfile(source) and not os.path.islink(source):
                    old_modes[os.path.join(repo_root, rel_path)] = os.stat(source).st_mode & 0o777

            def _keep_private() -> None:
                for path, old in old_modes.items():
                    if os.path.isfile(path) and not os.path.islink(path):
                        now = os.stat(path).st_mode & 0o777
                        # Who could read the file can run it, when the patch makes it executable.
                        wanted = now & (old | (old & 0o444) >> 2)
                        if now != wanted:
                            os.chmod(path, wanted)

            # b. Else git apply --check to verify it applies cleanly
            check_p = _git_apply("--check")
            if check_p.returncode == 0:
                # It applies cleanly, so apply it!
                apply_p = _git_apply()
                if apply_p.returncode == 0:
                    _keep_private()
                    self._last_checkpoint_id = checkpoint_id
                    _record_patch_agent_writes()
                    return True, files, "applied cleanly"
                else:
                    err_msg = apply_p.stderr.strip() or "git apply failed"
                    self._last_checkpoint_id = checkpoint_id
                    return False, files, f"git apply failed: {err_msg}"
            elif text_is_there:
                for path, mode in open_mode_changes(diff_text, repo_root).items():
                    os.chmod(path, mode)
                self._last_checkpoint_id = checkpoint_id
                _record_patch_agent_writes()
                return True, files, "applied cleanly"
            else:
                # c. --check failed (context drift / partial overlap). Try a REAL
                # 3-way merge. git apply --3way can leave conflict markers in the
                # working tree AND return non-zero on a genuine conflict, so we
                # snapshot every target file first and restore it verbatim if the
                # merge does not apply. An autonomous re-derive must read clean
                # source -- never marker-polluted files -- and we must never
                # clobber an earlier worker's already-landed (unstaged) edit.
                pre_apply_bytes, pre_apply_modes, pre_apply_links = {}, {}, {}
                for rel_path in changed:
                    abs_path = os.path.join(repo_root, rel_path)
                    try:
                        if os.path.islink(abs_path):
                            pre_apply_links[rel_path] = os.readlink(abs_path)
                            continue
                        with open(abs_path, "rb") as snap_f:
                            pre_apply_bytes[rel_path] = snap_f.read()
                            pre_apply_modes[rel_path] = os.fstat(snap_f.fileno()).st_mode & 0o777
                    except (FileNotFoundError, NotADirectoryError):
                        pre_apply_bytes[rel_path] = None  # absent pre-apply
                    except OSError as read_err:  # With no copy of the file, a merge can lose its text.
                        self._last_checkpoint_id = checkpoint_id
                        return False, files, f"patch did not apply cleanly: cannot read {rel_path}: {read_err.strerror}"

                # git reports a merge, and does nothing, for a new empty file where a file is.
                for rel_path in new_empty_files(diff_text):
                    if pre_apply_bytes.get(rel_path) or rel_path in pre_apply_links:
                        self._last_checkpoint_id = checkpoint_id
                        return False, files, f"patch did not apply cleanly: {rel_path} already exists and is not empty"

                # The merge also writes to the git index, and a conflict stays there
                # ("UU a.txt"): the next patch for the file then fails. So it runs on
                # a copy of the index. The copy gets the files as they are now: git
                # merges only into a file that is the same in the index, times included.
                with tempfile.TemporaryDirectory(prefix="pmh-index-") as scratch:
                    index = os.path.join(scratch, "index")
                    real = run_git([*git, "rev-parse", "--git-path", "index"], cwd=repo_root,
                                   capture_output=True, check=True).stdout.decode("utf-8").rstrip("\r\n")
                    if os.path.exists(os.path.join(repo_root, real)):
                        shutil.copy2(os.path.join(repo_root, real), index)
                    for rel_path in changed_paths(diff_text):
                        run_git([*git, "--literal-pathspecs", "add", "-A", "-f", "--", rel_path], cwd=repo_root,
                                env={**os.environ, "GIT_INDEX_FILE": index}, capture_output=True)
                    three_way_p = _git_apply("--3way", index=index)
                if three_way_p.returncode == 0:
                    _keep_private()
                    self._last_checkpoint_id = checkpoint_id
                    _record_patch_agent_writes()
                    return True, files, "applied with 3way merge"

                # --3way failed: a genuine content conflict. Restore every target
                # file to its exact pre-apply bytes so no conflict markers or
                # half-applied hunks survive for the re-derive.
                for rel_path in changed:
                    abs_path = os.path.join(repo_root, rel_path)
                    original = pre_apply_bytes.get(rel_path)
                    target = pre_apply_links.get(rel_path)
                    try:
                        # A write to a link goes to its target, so a link goes away first.
                        if os.path.islink(abs_path) or (original is None and os.path.exists(abs_path)):
                            os.remove(abs_path)
                        if target is not None:
                            os.symlink(target, abs_path)
                        elif original is not None:
                            with open(abs_path, "wb") as restore_f:
                                restore_f.write(original)
                            os.chmod(abs_path, pre_apply_modes[rel_path])
                    except OSError:
                        pass

                # d. --3way is the terminal apply tier -- and it is a REAL 3-way
                # merge, not context-guessing: our worker patches are produced by
                # `git diff` (finalize_worktree_patch), so each hunk carries the
                # `index <blob>..<blob>` ancestor SHAs. git reconstructs the base
                # blob and merges onto the CURRENT tree, so disjoint hunks land
                # cleanly even after HEAD moved under a parallel wave, and only a
                # genuine content conflict fails here.
                #
                # We deliberately do NOT fall back to a lenient
                # `--recount -C1` force. That tier discarded context matching and
                # could land an intact hunk in the WRONG place after the tree
                # moved, while reporting success ("reduced-context 3way merge") --
                # a silent-corruption risk (audit finding #8). A --3way failure is
                # a true conflict: the correct move is to re-derive the change
                # against the current file contents, not to force a stale diff.
                raw = three_way_p.stderr.strip() or check_p.stderr.strip() or "patch did not apply cleanly"
                # Make the failure actionable for the pilot's keep-alive resume:
                # the fix is almost never to retry the same stale diff -- it is to
                # re-derive the change against the CURRENT tree state.
                err_msg = (
                    f"{raw} -- the target files likely already moved (an overlapping "
                    "edit landed, or the base shifted). Re-generate the change against "
                    "the current file contents rather than re-applying this diff."
                )
                self._last_checkpoint_id = checkpoint_id
                return False, files, f"patch did not apply cleanly: {err_msg}"
        except Exception as e:
            self._last_checkpoint_id = None
            return False, files, f"error during patch application: {e}"

    def _answer_remaining_tool_calls(self, actions, current_idx, is_native, action_seq):
        """Answer sibling tool_calls abandoned by a pause-point dispatch.

        When run_implement/run_parallel returns early, any later tool_calls in
        the same model message would otherwise lack a tool result -- native
        providers then re-issue them, producing the twin-swarm bug. Emit a
        skipped result for each remaining action so the turn is well-formed.
        """
        for later in (actions or [])[current_idx + 1:]:
            action_seq += 1
            # Prefer the provider tool_call_id so a prior action_start (or
            # tool_prep) with that id is settled — synthetic a{n} left orphans
            # that the UI painted as "missing action_result".
            _tcid = str(getattr(later, "tool_call_id", None) or "").strip()
            skip_aid = _tcid or f"a{action_seq}"
            kind = getattr(later, "kind", "") or "action"
            skip_msg = (
                f"(skipped {kind}: prior background dispatch is a pause-point; "
                "wait for that worker instead of issuing a twin)"
            )
            yield ConvEvent("action_result", {
                "id": skip_aid,
                "status": "skipped",
                "message": skip_msg,
                "call_id": _tcid or None,
            })
            self._append_action_result(later, skip_aid, skip_msg, is_native, ok=True)

    @staticmethod
    def _normalize_objective(goal: str) -> str:
        """Canonical form for objective dedup (path-separator + punctuation aware)."""
        return normalize_objective_key(goal)

    def _claim_objective(self, goal: str) -> bool:
        """Atomically reserve an objective for dispatch. Returns False if an
        identical objective is already in flight (caller must NOT dispatch a
        duplicate), True if the claim succeeded. Empty objectives are never
        deduped (nothing meaningful to collide on)."""
        key = self._normalize_objective(goal)
        if not key:
            return True
        with self._inflight_lock:
            if key in self._inflight_objectives:
                return False
            self._inflight_objectives.add(key)
            return True

    def _release_objective(self, goal: str) -> None:
        """Release an in-flight objective once its worker settles so the same
        work can be legitimately dispatched again later."""
        key = self._normalize_objective(goal)
        if not key:
            return
        with self._inflight_lock:
            self._inflight_objectives.discard(key)

    def _run_distill_and_wiki_background(self, objective: str) -> None:
        try:
            # 1. Run auto distill
            if self._auto_distill:
                try:
                    d = self._maybe_auto_distill()
                    if d:
                        self._swarm_results.put({
                            "job_id": f"distill-{self._turn_count}",
                            "objective": objective,
                            "result": {
                                "kind": "distilled",
                                "data": d
                            }
                        })
                except Exception:
                    pass

            # 2. Run wiki orchestrate
            if self._wiki_orchestrate:
                try:
                    w = self.prepare_wiki_pages()
                    if w and w.get("status") == "prepared" and w.get("pages"):
                        self._swarm_results.put({
                            "job_id": f"wiki-{self._turn_count}",
                            "objective": objective,
                            "result": {
                                "kind": "wiki_prepared",
                                "data": w
                            }
                        })
                except Exception:
                    pass
        except Exception:
            pass

    def _run_swarm_background(
        self, job_id: str, objective: str, state_dir: Optional[str] = None,
        target_repo: str = "", claimed_objective: str = "",
    ) -> None:
        try:
            # CORRECTNESS: Do NOT touch self._history here to maintain single-writer invariant.
            # Background threads are strictly read-only or local-variable-only with respect to transcript memory,
            # ensuring that the self._history shared list is never corrupted by concurrent modifications.
            res_dict = self._await_and_apply_job(
                job_id, state_dir=state_dir, objective=objective,
                target_repo=target_repo,
            )
            
            # Put result in queue
            self._swarm_results.put({
                "job_id": job_id,
                "objective": objective,
                "result": res_dict,
                "state_dir": state_dir
            })
        except Exception as e:
            # Put error result in queue
            self._swarm_results.put({
                "job_id": job_id,
                "objective": objective,
                "result": {
                    "job_id": job_id,
                    "applied": False,
                    "files": [],
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "summary": f"Failed background await: {e}",
                    "error": str(e),
                    "artifacts": [],
                    "has_patch_art": False,
                    "apply_msg": str(e),
                    "num_artifacts": 0,
                    "artifact_types": [],
                    "ar_list": []
                },
                "state_dir": state_dir
            })
        finally:
            # Free the objective claimed at run_implement dispatch (external path).
            self._release_objective(claimed_objective or objective)
            # Ephemeral PM child state. The queued result already carries the
            # complete artifact snapshot from _await_and_apply_job, so late
            # drain / reload can reconcile without this directory.
            if state_dir:
                import shutil
                shutil.rmtree(state_dir, ignore_errors=True)

    def _worker_deadline_seconds(self) -> float:
        """Hard wall-clock ceiling for a single background edit worker. Bounds a
        wedged provider call or runaway agentic loop so it cannot occupy a
        _swarm_pool slot forever (audit finding #4). 0 disables the bound."""
        try:
            v = float(os.environ.get("HARNESS_WORKER_DEADLINE_SECONDS", "").strip() or 900)
        except ValueError:
            v = 900.0
        return v if v > 0 else 0.0

    def _run_edit_worker_bounded(self, objective: str, requested_adapter: str,
                                 job_id: str = "", target_repo: str = "",
                                 expects_diff: bool = True, on_event=None,
                                 agentic_pin=None, strict_adapter: bool = False,
                                 reasoning_effort: str = "",
                                 lifecycle_budget=None,
                                 deadline_seconds: Optional[float] = None):
        """Run the edit worker under a hard wall-clock deadline. The work runs in
        a daemon thread; if it blows the deadline we return None so the caller can
        free its _swarm_pool slot immediately. The orphaned worker thread is a
        daemon (dies with the process) and its worktree is reclaimed by the
        engine's own managed_worktree/finally, so the slot -- the scarce resource
        -- is what we protect here.

        Cancellation is best-effort and cooperative: a Python thread cannot be
        force-killed, so when a per-job cancel Event is set we simply stop WAITING
        on the worker and return None. The daemon thread keeps running to natural
        completion (the provider call cannot be interrupted mid-flight) but is
        detached and dies with the process; the caller treats the job as
        cancelled immediately for the UI.

        ``lifecycle_budget`` (optional): shared AutoBudget for primary + recovery
        attempts so a dirty-checkout retry cannot mint a second full ceiling.
        ``deadline_seconds`` (optional): override the wait ceiling (remaining
        wall-clock of a shared lifecycle).
        """
        from harness.edit_engines import run_edit_worker
        if deadline_seconds is None:
            deadline = self._worker_deadline_seconds()
        else:
            try:
                deadline = float(deadline_seconds)
            except (TypeError, ValueError):
                deadline = self._worker_deadline_seconds()
            if deadline < 0:
                deadline = 0.0
        cancel_ev = self._local_job_cancels.get(job_id) if job_id else None
        box: dict = {}
        done = threading.Event()

        # Per-dispatch target repo (optional): build a shallow-copied
        # HarnessConfig with .repo overridden so the engines and the worktree
        # finalizer transparently target the requested repo. When empty, the
        # original self.config is used unchanged (existing behavior).
        _effective_config = self.config
        effective_cwd = self.config.repo or ""
        if target_repo:
            try:
                _effective_config = _dc_replace(self.config, repo=target_repo)
                effective_cwd = target_repo
            except Exception:
                _effective_config = self.config

        # Thread the governing budget (fully-auto only, or an explicit lifecycle
        # budget for dirty-checkout recovery) into the worker so its spend rolls
        # up into ONE tree-wide ceiling. ProviderWorker binds a child() of the
        # ambient budget installed on ITS thread; supervised runs without a
        # lifecycle budget leave it None so the worker keeps its own independent
        # default budget.
        from harness.worker import ambient_budget as _ambient_budget_ctx
        _governing = lifecycle_budget if lifecycle_budget is not None else self._auto_budget

        def _run():
            try:
                with _ambient_budget_ctx(_governing):
                    box["res"] = run_edit_worker(
                        _effective_config,
                        objective,
                        requested_adapter=requested_adapter,
                        job_id=job_id,
                        session_id=self.harness_session_id or "",
                        cwd=effective_cwd,
                        expects_diff=expects_diff,
                        agentic_pin=agentic_pin,
                        strict_adapter=strict_adapter,
                        reasoning_effort=reasoning_effort,
                        on_event=on_event,
                    )
            except Exception as exc:  # surfaced to the caller after join
                box["exc"] = exc
            finally:
                done.set()

        t = threading.Thread(target=_run, name="edit-worker-bounded", daemon=True)
        t.start()
        # Poll in short slices so a cancel request is observed promptly rather than
        # only at the full deadline. Without a per-job cancel Event this collapses
        # to the original single wait.
        import time as _t
        start = _t.monotonic()
        poll = 0.25
        while True:
            if done.wait(timeout=poll):
                break
            if cancel_ev is not None and cancel_ev.is_set():
                return None  # cooperative cancel -> free the pool slot
            if deadline and (_t.monotonic() - start) >= deadline:
                return None  # timed out -> free the pool slot
        if "exc" in box:
            raise box["exc"]
        return box.get("res")

    def _run_verification(self) -> tuple[bool, str]:
        import os
        import subprocess

        verify_cmd = self.config.verify_cmd
        if not verify_cmd:
            return True, ""

        timeout_env = os.environ.get("HARNESS_VERIFY_TIMEOUT", "180")
        try:
            timeout = int(timeout_env)
        except ValueError:
            timeout = 180

        cwd = self.config.repo or None
        from .child_env import model_child_env

        # The command runs project code, so it gets no keys.
        env = model_child_env()

        # The operator wrote this command, not the model. It is shell text, so a shell runs it.
        verify_cmd = _each_line_must_pass(verify_cmd.strip())

        try:
            res = subprocess.run(
                verify_cmd,
                shell=True,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                timeout=timeout
            )
            passed = (res.returncode == 0)
            output = res.stdout or ""
        except subprocess.TimeoutExpired as te:
            passed = False
            out_str = te.stdout or ""
            if isinstance(out_str, bytes):
                out_str = out_str.decode('utf-8', errors='replace')
            output = out_str + f"\n[Verification timed out after {timeout} seconds]"
        except Exception as e:
            passed = False
            output = f"Verification failed to run: {e}"

        from .secret_vault import mask_secret_values

        output = mask_secret_values(output)
        if len(output) > 4000:
            output = output[:4000] + "\n[Output truncated...]"
        return passed, output

    def run_auto(self, objective: str, budget: "AutoBudget" = None,
                 *, require_codegraph: bool = True,
                 analysis_mode: bool = False,
                 images: Optional[list] = None, input_id=None, handoff_token=None):
        """FULL-AUTO entry point. Thin wrapper that marks unattended mode for the
        duration of the run (so run_command applies the safety guard) and always
        resets it, even on exception or early return, so the next interactive
        command is never wrongly gated.

        ``analysis_mode``: leaf read-only workers never emit swarm findings, so
        the default "no swarms => objective met" early halt must not fire; they
        continue until a structured FINDING/RISK/DECISION summary or a budget
        ceiling.

        ``images``: optional upload paths for the first user turn (same native /
        sidecar path as ``send``). Later governor cycles are text-only.
        """
        if input_id is None:
            from .input_receipts import session_input_store
            input_id = session_input_store(self).admit(objective, images=images,
                upload_root=getattr(self, '_input_upload_root', None))['id']
        from .turn_end import note_turn_end
        rows_before = len(self._display_transcript)
        self._auto_mode = True
        try:
            with contextlib.closing(self._run_auto_inner(
                objective, budget,
                require_codegraph=require_codegraph,
                analysis_mode=analysis_mode,
                images=images, input_id=input_id, handoff_token=handoff_token,
            )) as events:
                for ev in events:
                    if ev.kind == "auto_halt":
                        note_turn_end(self, ev.kind, ev.data, rows_before)
                    yield ev
        finally:
            self._auto_mode = False
            self._auto_limit = ""
            # Drop the governing budget so the next interactive/supervised
            # command is never wrongly threaded onto a stale tree ceiling.
            self._auto_budget = None

    def _auto_halt_close(self, objective: str, budget: "AutoBudget", reason: str, extra=None):
        payload = {"reason": reason, "snapshot": budget.snapshot()}
        if extra:
            payload.update(extra)
        yield ConvEvent("auto_halt", payload)
        distilled = self._maybe_auto_distill()
        if distilled:
            yield ConvEvent("distilled", distilled)
        self._maybe_ingest(objective, [], [])

    def _run_auto_inner(self, objective: str, budget: "AutoBudget" = None,
                 *, require_codegraph: bool = True,
                 analysis_mode: bool = False,
                 images: Optional[list] = None, input_id=None, handoff_token=None):
        """FULLY-AUTO (unattended) mode: pursue an objective across many pilot
        turns WITHOUT user re-prompting, bounded by an AutoBudget governor. Yields
        the same ConvEvents as send(), plus 'auto_status' (governor snapshots) and
        a terminal 'auto_halt' with the reason.

        SAFETY PRECONDITIONS (refused otherwise):
          - a governor is required (no ceilings == no unattended run)
          - if real analysis is configured, the repo MUST be CodeGraph-indexed
            (the accuracy benchmark proved unindexed -> ~30% blind guessing, which
            is exactly the confident-garbage failure mode you must not run all
            night). Override only with require_codegraph=False.
        """
        budget = (budget or AutoBudget.from_env()).start()
        # Publish the governing budget so background worker/swarm spawns thread a
        # child() of it and share this run's single tree-wide ceiling.
        self._auto_budget = budget

        # Precondition: real analysis on an unindexed repo is refused unattended.
        if (require_codegraph and self.config.swarm_adapter == "openai"
                and self.config.repo):
            import os.path as _op
            if not _op.isdir(_op.join(self.config.repo, ".codegraph")):
                yield ConvEvent("auto_halt", {"reason":
                    f"REFUSED: {self.config.repo} has no .codegraph index. Unattended "
                    f"analysis would run blind (~30% accuracy). Run: python -m "
                    f"puppetmaster codegraph init --index", "snapshot": budget.snapshot()})
                return

        # Seed the objective + an instruction to self-continue until done.
        message = (f"{objective}\n\n(AUTONOMOUS MODE: pursue this objective to "
                   f"completion across multiple investigation rounds. After each "
                   f"round, if more investigation is warranted and useful, continue "
                   f"with another swarm; finish with no actions only when the "
                   f"objective is genuinely met or no further progress is possible.)")

        loop_msg = message
        failed_verifications = 0
        error_rounds = 0
        cycle = 0
        # Image attachments apply to the first governor cycle only (the user's
        # opening objective). Later self-continue turns are text-only.
        pending_images = [p for p in (images or []) if p] or None
        self._cancel.clear()
        self._interrupted_swarms = False
        while True:
            if self._cancel.is_set():
                yield ConvEvent("auto_halt", {"reason": "cancelled",
                                              "snapshot": budget.snapshot()})
                return
            halt = budget.check()
            if halt:
                yield from self._auto_halt_close(objective, budget, halt)
                return
            cycle += 1
            findings_before = 0
            tokens_at_cycle_start = self._tokens_used
            # one pilot turn (send() drives say->act->react until it yields back)
            turn_findings_count = 0
            turn_had_retryable_error = False
            round_error = ""
            last_cycle_message = ""
            tripped = None
            # Only real delegation actions burn the swarm ceiling. Counting
            # every read_file/write_file as a "swarm" made analysis workers
            # with max_swarms=2 halt after two tool calls
            # ("swarm ceiling reached (2/2)") before any FINDING summary.
            from .pilot_guards import DELEGATION_KINDS as _swarm_budget_kinds
            turn_images = pending_images
            pending_images = None
            receipt_args = {"input_id": input_id, "handoff_token": handoff_token} if cycle == 1 and input_id else {}
            self._auto_limit = ""
            for ev in self.send(loop_msg, images=turn_images, **receipt_args):
                if self._auto_limit:
                    # The result is saved now, and the run ends with auto_halt.
                    if ev.kind in ("action_start", "action_result", "step_meter", "message"):
                        break
                    if ev.kind not in ("interrupted", "assistant_done"):
                        yield ev
                    continue
                # meter the governor off the stream
                if ev.kind == "message":
                    _msg = (ev.data.get("text") or "").strip()
                    if _msg:
                        last_cycle_message = _msg
                if ev.kind == "action_result" and not ev.data.get("error"):
                    _akind = (ev.data.get("kind") or "").strip().lower()
                    if _akind in _swarm_budget_kinds and "cached" not in (ev.data.get("types") or []):
                        budget.add_swarm()
                    # Leaf tool progress (reads/searches) counts as activity so
                    # the idle stall does not fire mid-investigation.
                    _n = int(ev.data.get("num", 0) or 0)
                    turn_findings_count += _n if _n > 0 else 1
                elif ev.kind == "action_result" and ev.data.get("error"):
                    # Errors cannot establish completion. The idle governor still
                    # bounds repeated failures when the pilot cannot recover.
                    turn_had_retryable_error = True
                elif ev.kind == "error" and ev.data.get("terminal") is not False:
                    # The provider ended the round, not the pilot.
                    turn_had_retryable_error = True
                    if ev.data.get("terminal_cause") not in ("length", "incomplete"):
                        round_error = str(ev.data.get("error") or "unknown error")
                    # The run goes on, or auto_halt ends it.
                    ev.data["terminal"] = False
                if ev.kind == "assistant_done":
                    # The end of one round. The run ends with auto_halt, so a
                    # client must keep the turn (and its Stop) open.
                    if self._cancel.is_set():
                        tripped = "cancelled"
                    else:
                        ev.data["terminal"] = False
                    yield ev
                    break
                yield ev
                # CHECK THE CEILING MID-STREAM: a never-stopping pilot fires swarms
                # inside one send() call; without this the governor only catches it
                # between cycles and burns the whole inner budget first.
                if self._cancel.is_set():
                    tripped = "cancelled"
                    if ev.kind == "action_result":
                        self._auto_limit = tripped
                        continue
                    break
                # Feed token delta to the governor mid-stream so a token ceiling
                # trips inside a single send() call (not just between cycles).
                # Without this, an unbounded pilot loop with HARNESS_MAX_PILOT_STEPS=0
                # would burn through the entire swarm ceiling before tokens are checked.
                # Best-effort: depends on the provider populating _tokens_used during
                # the stream. If usage only arrives in the stream footer, _mid_delta
                # stays 0 here and the between-cycle budget.check() remains the net.
                _mid_delta = self._tokens_used - tokens_at_cycle_start
                if _mid_delta > 0:
                    budget.add_tokens(_mid_delta)
                    tokens_at_cycle_start = self._tokens_used
                tripped = budget.check()
                if tripped and ev.kind == "action_result":
                    # The history gets the result after this event. The step
                    # ends by itself then, so the result is not lost.
                    self._auto_limit = tripped
                elif tripped:
                    break
            tripped = self._auto_limit or tripped
            self._auto_limit = ""
            if tripped:
                # A limit can also come before a call starts. Then the step ends here.
                self._sanitize_tool_pairs(
                    reason="cancelled by the user (Stop)" if tripped == "cancelled" else f"Autopilot stopped: {tripped}")
                yield from self._auto_halt_close(objective, budget, tripped)
                return

            # Autopilot keeps verify_cmd; quality gate only if opted in. It runs
            # here, because the loop above leaves send() at assistant_done.
            try:
                from .quality_gate import maybe_run_quality_gates

                gate_result = maybe_run_quality_gates(self, auto_mode=True)
            except Exception:
                gate_result = None
            if gate_result is not None:
                yield ConvEvent("quality_gate", gate_result.event_data())

            # Immediately reset loop_msg to default for subsequent cycles, unless overridden by verification failure.
            loop_msg = "(continue toward the objective, or finish if met)"

            # account for stall + emit a governor heartbeat
            budget.note_findings(turn_findings_count)
            # REAL token metering: feed the delta consumed this cycle into the
            # governor so the documented token ceiling actually trips.
            delta = self._tokens_used - tokens_at_cycle_start
            if delta > 0:
                budget.add_tokens(delta)
            yield ConvEvent("auto_status", {"cycle": cycle, "snapshot": budget.snapshot()})
            # A round can do some work and then fail, so the idle governor does
            # not see a provider that refuses each round.
            error_rounds = error_rounds + 1 if round_error else 0
            if error_rounds >= _MAX_ERROR_ROUNDS:
                yield from self._auto_halt_close(
                    objective, budget,
                    f"{error_rounds} rounds in a row ended with an error: {round_error[:200]}",
                )
                return
            # if the pilot finished a turn with no swarms at all, it considers the
            # objective met -> stop the autonomous loop.
            # Analysis leaf workers never emit swarm findings; do not treat that
            # as done until a structured FINDING/RISK/DECISION summary lands.
            if turn_findings_count == 0 and budget.idle_steps >= 1 and not turn_had_retryable_error:
                if analysis_mode:
                    try:
                        from harness.worker import _analysis_output_is_structured
                        structured_ok, _ = _analysis_output_is_structured(
                            last_cycle_message,
                        )
                    except Exception:
                        # Fail closed: a gate crash must not early-halt run_auto
                        # on non-empty mid-thought prose.
                        structured_ok = False
                    if structured_ok:
                        yield from self._auto_halt_close(
                            objective, budget, "analysis findings submitted",
                        )
                        return
                    loop_msg = (
                        "(system) Do not stop yet. End with a structured "
                        "FINDING/RISK/DECISION summary citing file:line evidence. "
                        "Example: FINDING: harness/foo.py:12 claim "
                        "Do not end on planning or mid-thought reasoning alone."
                    )
                elif self.config.verify_cmd:
                    yield ConvEvent("verifying", {"cmd": self.config.verify_cmd})
                    passed, out = self._run_verification()
                    yield ConvEvent("verification", {"passed": passed, "output": out[:1000]})
                    if passed:
                        yield from self._auto_halt_close(
                            objective, budget,
                            "objective met and verified (verify_cmd passed)",
                        )
                        return
                    else:
                        failed_verifications += 1
                        import os
                        max_retries_env = os.environ.get("HARNESS_VERIFY_MAX_RETRIES", "2")
                        try:
                            max_retries = int(max_retries_env)
                        except ValueError:
                            max_retries = 2
                        
                        if failed_verifications >= max_retries:
                            yield from self._auto_halt_close(
                                objective, budget,
                                f"objective NOT verified after {max_retries} retries (verify_cmd still failing)",
                                extra={"last_output": out},
                            )
                            return
                        else:
                            loop_msg = f"Verification command failed. Output:\n{out}\nFix the issue so the verification passes, then finish."
                else:
                    yield from self._auto_halt_close(
                        objective, budget,
                        "pilot reports objective met (no further investigation)",
                    )
                    return
            if analysis_mode and budget.max_tokens > 0:
                # Near the token ceiling: nudge a FINDING summary before the
                # hard stop surfaces as a bare "no structured findings".
                try:
                    from harness.worker import _analysis_output_is_structured
                    _have_findings, _ = _analysis_output_is_structured(
                        last_cycle_message,
                    )
                except Exception:
                    _have_findings = False
                if (
                    not _have_findings
                    and budget.tokens_used >= int(budget.max_tokens * 0.8)
                ):
                    loop_msg = (
                        "(system) Token budget is nearly exhausted. STOP "
                        "exploring and end NOW with a structured "
                        "FINDING/RISK/DECISION summary citing file:line evidence. "
                        "Example: FINDING: harness/foo.py:12 claim"
                    )
