from __future__ import annotations

import os
import re
import shlex
import uuid
import logging
import threading
import subprocess
import contextlib
from dataclasses import dataclass, field
from typing import Any, Optional, Iterator, TYPE_CHECKING

logger = logging.getLogger("pmharness.worker")

from harness.autobudget import AutoBudget

# Ambient shared budget for the current spawn tree. A supervising Conversation
# running in fully-auto mode installs its governing AutoBudget here (per-thread)
# before dispatching a worker, so a ProviderWorker built deep in the
# pilot->swarm->worker tree binds to the SAME decrementing ceiling instead of
# minting a fresh default that resets the budget for its level. Supervised runs
# leave this unset, so a worker keeps its own independent default (no regression).
_ambient_budget = threading.local()


def set_ambient_budget(budget: Optional[AutoBudget]):
    """Install (or clear) the governing budget for workers spawned on THIS
    thread. Returns the previous value so callers can restore it. Passing None
    clears the ambient budget (restores supervised behavior)."""
    prev = getattr(_ambient_budget, "value", None)
    _ambient_budget.value = budget
    return prev


def get_ambient_budget() -> Optional[AutoBudget]:
    """The governing budget installed for workers on this thread, or None."""
    return getattr(_ambient_budget, "value", None)


@contextlib.contextmanager
def ambient_budget(budget: Optional[AutoBudget]):
    """Scope an ambient governing budget for the duration of a ``with`` block."""
    prev = set_ambient_budget(budget)
    try:
        yield budget
    finally:
        set_ambient_budget(prev)
from harness.config import HarnessConfig
from harness.worktrees import (
    _is_repo,
    add_worktree,
    remove_worktree,
    _safe_branch_name,
    _git,
    delete_branch,
    hold_branch,
    release_branch,
)

if TYPE_CHECKING:
    # ConvEvent is used only in annotations (strings under `from __future__ import
    # annotations`), so it never needs to exist at import time. ConversationalSession
    # is imported lazily at its single call site instead of here: conversation.py
    # transitively imports this module, so a top-level import back into conversation
    # created a cycle. See import_selftest.py for the concurrent-import failure this
    # removes ("cannot import name 'WorkerResult' from 'harness.worker'").
    from harness.conversation import ConvEvent

@dataclass
class WorkerResult:
    ok: bool
    patch: str = ""
    files_changed: list[str] = field(default_factory=list)
    summary: str = ""
    worktree: str = ""
    test_output: str = ""
    error: str = ""
    events: list[ConvEvent] = field(default_factory=list)
    test_passed: bool = True
    # Both token directions are normalized so every edit engine reports full
    # spend. tokens_in was previously dropped (hardcoded 0 downstream), which
    # undercounted every implement worker's prompt cost (audit finding #5).
    tokens_out: int = 0
    tokens_in: int = 0
    # Prompt tokens that were served from the provider's prompt cache during
    # this worker's inner session. Propagated to the parent session's
    # _tokens_cached so cache savings (server.py._cache_savings) reflect
    # swarm/worker caching, not just the parent's own turns. Optional with a
    # default to keep positional construction back-compatible.
    tokens_cached: int = 0
    # Absolute paths the worker wrote to via run_command that fall OUTSIDE its
    # worktree. Populated best-effort by _detect_escaped_writes so callers can
    # tell "no diff" apart from "the agent shelled out to another repo".
    # Optional with a default: adding it here is not a breaking change for
    # callers that construct WorkerResult positionally.
    escaped_paths: list[str] = field(default_factory=list)
    # Declarative pre/post check results (harness/declarative_checks.py).
    declarative_checks: list[dict] = field(default_factory=list)
    # Edit-engine label (agentic|native) and the model that actually ran.
    # Optional empty defaults keep positional/legacy construction back-compatible;
    # conversation._register_local_job / _finish_local_job use these so the swarm
    # panel never stamps the pilot slug as the worker when the engine is agentic.
    engine: str = ""
    model: str = ""
    # Explicit agentic routing truth. ``model`` is the actually routed/served
    # model; these fields preserve the immutable request for tracker receipts.
    requested_model: str = ""
    provider: str = ""
    routing_policy: str = ""
    # Measured worker provenance. These are populated from git/worktree state,
    # never from provider prose, and remain optional for legacy callers.
    managed_worktree_path: str = ""
    managed_worktree_mode: str = ""
    worktree_diff_empty: Optional[bool] = None
    live_dirty_paths_before: list[str] = field(default_factory=list)
    live_dirty_paths_after: list[str] = field(default_factory=list)
    # Typed analysis signal rows (finding/risk/decision). Optional empty default
    # keeps positional/legacy construction back-compatible; conversation_jobs
    # prefers these over re-parsing the summary when present.
    findings: list = field(default_factory=list)
    # True when the inner turn stopped because the tool-call / AutoBudget ceiling
    # tripped (empty-diff recovery must not burn a second full attempt).
    stopped_by_guard_or_budget: bool = False
    # Stage-specific agentic provenance. Empty/None defaults keep positional
    # construction back-compatible; WorkerResult.error remains the stage code.
    requested_mode: str = ""
    adapter: str = ""
    pm_job_id: str = ""
    task_ids: list[str] = field(default_factory=list)
    patch_capture_status: str = ""
    failure_command: str = ""
    failure_exit_code: Optional[int] = None
    failure_stderr: str = ""
    cleanup_status: str = ""
    cleanup_stage: str = ""
    cleanup_error: str = ""
    usage_known: Optional[bool] = None
    cost_known: Optional[bool] = None
    http_status: Optional[int] = None
    retry_after: str = ""
    provider_request_id: str = ""
    finish_reason: str = ""
    terminal_diagnostics: dict = field(default_factory=dict)


def scope_goal_paths_to_worktree(
    goal: str, live_repo: str, wt_path: str = "",
) -> str:
    """Rewrite live-checkout absolute paths in ``goal`` to worktree-relative paths.

    Nested workers are confined to ``wt_path``; prompting them with the live
    repo absolute path causes path-traversal rejections. Relative tokens and
    paths outside ``live_repo`` are left unchanged. Never weakens containment.
    """
    text = goal or ""
    if not text or not live_repo:
        return text
    try:
        from harness.implement_guards import extract_goal_paths
    except Exception:
        return text
    live_abs = os.path.abspath(live_repo)
    live_norm = os.path.normcase(live_abs)
    rewritten = text
    for token in extract_goal_paths(text):
        raw = (token or "").strip().strip("'\"`")
        if not raw or not os.path.isabs(raw):
            continue
        try:
            abs_tok = os.path.abspath(raw)
            common = os.path.commonpath([live_abs, abs_tok])
        except (ValueError, OSError, TypeError):
            continue
        if os.path.normcase(common) != live_norm:
            continue
        try:
            rel = os.path.relpath(abs_tok, live_abs).replace("\\", "/")
        except ValueError:
            continue
        if not rel or rel.startswith(".."):
            continue
        rewritten = rewritten.replace(token, rel)
    del wt_path  # documented for callers; confinement is enforced at tool layer
    return rewritten


def _worker_stopped_by_guard_or_budget(
    session: Any,
    budget: Optional[AutoBudget],
    events: list,
) -> bool:
    """Detect tool-cap / AutoBudget exhaustion that must not trigger recovery."""
    try:
        guard = getattr(session, "_turn_guard_state", None)
        ib = getattr(guard, "iteration_budget", None) if guard is not None else None
        if ib is not None and bool(getattr(ib, "exhausted", False)):
            return True
    except Exception:
        pass
    try:
        if budget is not None and getattr(budget, "_halted_reason", None):
            return True
    except Exception:
        pass
    markers = (
        "tool-call budget exhausted",
        "per-turn tool-call budget exhausted",
        "post-implement validation allowance exhausted",
        "token ceiling reached",
        "time ceiling reached",
        "edit-first nested implement",
    )
    for ev in events or []:
        try:
            data = getattr(ev, "data", None) or {}
            blob = (
                f"{data.get('error') or ''} {data.get('content') or ''} "
                f"{data.get('message') or ''} {data.get('reason') or ''}"
            ).lower()
        except Exception:
            continue
        if any(m in blob for m in markers):
            return True
        try:
            if getattr(ev, "kind", "") == "auto_halt":
                reason = str((data or {}).get("reason") or "").lower()
                if any(
                    m in reason
                    for m in (
                        "token ceiling",
                        "time ceiling",
                        "stall:",
                        "swarm ceiling",
                    )
                ):
                    return True
        except Exception:
            pass
    return False


# --- Escaped-write detection ------------------------------------------------
# The worker runs inside a git worktree and captures its patch via `git diff`
# on that worktree. A run_command action that shells out with an absolute-path
# redirection (`cat > /some/other/repo/file`) writes real bytes to disk that
# the worktree diff CANNOT see, so the worker would silently report "no
# changes" while having edited another repo. These regexes flag the obvious
# forms so the finalizer can surface them loudly. Best-effort only: shell is
# not fully parseable, and false negatives are acceptable -- what matters is
# that the common escape patterns do not slip through unnoticed.
# POSIX absolute (/...) or Windows drive-letter (C:\..., D:/...). Capturing
# group is required: redirect/tee/mkdir handlers read m.group(1).
_ABS_PATH = (
    r"(?:"
    r"(/[^\s'\";|&<>()`$]+)"
    r"|"
    r"([A-Za-z]:[\\/][^\s'\";|&<>()`$]*)"
    r")"
)

# Redirection to an absolute path: `> /abs`, `>> /abs`, `2> /abs`, `&> /abs`,
# and idioms like `cat > /abs` all match on the operator itself so we do not
# need to enumerate every left-hand command.
_RE_REDIRECT = re.compile(r"(?:^|[\s;|&`])\d?>{1,2}\s*" + _ABS_PATH)

# `tee /abs` and `tee -a /abs` (any flag cluster between).
_RE_TEE = re.compile(r"\btee\b(?:\s+-[A-Za-z]+)*\s+" + _ABS_PATH)

# `mkdir -p /abs` or `mkdir /abs`.
_RE_MKDIR = re.compile(r"\bmkdir\b(?:\s+-[A-Za-z]+)*\s+" + _ABS_PATH)

# `python -c "... open('/abs','w') ..."` (also 'a', 'wb', 'w+', etc.). The
# character class requires at least one write-mode letter.
_PY_OPEN_PATH = r"(?:/[^'\"]+|[A-Za-z]:[\\/][^'\"]*)"
_RE_PY_OPEN = re.compile(
    rf"open\(\s*['\"]({_PY_OPEN_PATH})['\"]\s*,\s*['\"][rwab+xt]*[wa][rwab+xt]*['\"]"
)

# `cp SRC /abs`, `mv SRC /abs`, `install SRC /abs`, `rsync SRC /abs`. We match
# the command through the end of its shell segment and then take the last
# operand (or `-t DIR`) as the destination (POSIX convention for these tools).
# A word next to '/' is a path component (`ls /opt/install/bin`), not a command.
_RE_CP_MV = re.compile(r"(?<!/)\b(cp|mv|install|rsync)\b(?!/)([^;|&`\n]*)")
_RE_ABS_START = re.compile(r"/|[A-Za-z]:[\\/]")

# `pip install /x.whl` and similar only read the package path.
_PACKAGE_MANAGERS = frozenset({
    "pip", "pip3", "pipx", "uv", "poetry", "conda", "mamba", "npm", "pnpm",
    "yarn", "bun", "apt", "apt-get", "brew", "gem", "cargo", "go", "dnf",
    "yum", "apk", "pacman", "zypper", "port", "choco", "winget", "scoop",
})


def _is_package_install(cmd: str, start: int) -> bool:
    """True when `install` at ``start`` is an argument of a package manager."""
    seg_start = max(cmd.rfind(c, 0, start) for c in ";|&`\n") + 1
    for tok in reversed(cmd[seg_start:start].split()):
        if tok.startswith("-"):
            continue
        return os.path.basename(tok.strip("'\"")) in _PACKAGE_MANAGERS
    return False


def _cp_mv_destination(args: str) -> str | None:
    """Return the absolute destination of a cp/mv/install/rsync argument list.

    The destination is the `-t DIR` value or else the last operand. A relative
    destination resolves under the worktree, so it returns None.
    """
    tokens: list[str] = []
    if "\\" not in args:
        # shlex keeps a quoted path with spaces whole. It would eat the
        # backslashes of a Windows path, so those use a plain split.
        try:
            tokens = shlex.split(args)
        except ValueError:
            tokens = []
    if not tokens:
        tokens = [t.strip("'\"") for t in args.split()]
    operands: list[str] = []
    target: str | None = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if "<" in tok or ">" in tok:
            break
        if tok in ("-t", "--target-directory") and i + 1 < len(tokens):
            target = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--target-directory="):
            target = tok.split("=", 1)[1]
        elif tok and not tok.startswith("-"):
            operands.append(tok)
        i += 1
    dest = target if target is not None else (operands[-1] if operands else None)
    if dest and _RE_ABS_START.match(dest):
        return dest
    return None

# POSIX / Windows null and stdio sinks. On Windows, os.path.abspath("/dev/null")
# becomes C:\dev\null and would otherwise false-positive as an escaped write.
_NULL_DEVICE_LITERALS = frozenset({
    "/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty",
    "nul", "NUL",
})


def _is_null_device_sink(path: str) -> bool:
    """True for null/stdio pseudo-device sinks that are not real filesystem writes.

    Never raises. Matches literal POSIX/Windows names, ``os.devnull``, and any
    normalized absolute path whose tail is ``dev\\null`` or ``dev/null``.
    """
    try:
        raw = (path or "").strip()
        if not raw:
            return False
        if raw in _NULL_DEVICE_LITERALS:
            return True
        try:
            if raw == os.devnull or os.path.normcase(raw) == os.path.normcase(os.devnull):
                return True
        except Exception:
            pass
        # Tail check on both the raw token and an abspath form so Windows
        # C:\dev\null (from abspath('/dev/null')) is skipped too.
        for candidate in (raw,):
            try:
                norm = os.path.normpath(candidate)
            except Exception:
                norm = candidate
            tail = norm.replace("/", "\\").lower()
            if tail.endswith("dev\\null") or tail.endswith("dev/null"):
                return True
            # Also accept forward-slash form after normpath on POSIX.
            if norm.replace("\\", "/").lower().endswith("dev/null"):
                return True
        try:
            abs_norm = os.path.abspath(raw.rstrip("/\\") or raw)
        except Exception:
            return False
        abs_tail = abs_norm.replace("\\", "/").lower()
        if abs_tail.endswith("dev/null"):
            return True
        try:
            if os.path.normcase(abs_norm) == os.path.normcase(os.devnull):
                return True
        except Exception:
            pass
        return False
    except Exception:
        return False


def _detect_escaped_writes(events, wt_path: str) -> list[str]:
    """Scan run_command events for shell writes to absolute paths that fall
    OUTSIDE ``wt_path``. Returns a de-duplicated, sorted list of the escaped
    destinations.

    Never raises: malformed events, missing attributes, and non-string payloads
    are all tolerated and skipped. The goal is to flag the obvious "I shelled
    out and wrote to another repo" pattern that the worktree `git diff` cannot
    see, not to be a full shell parser.
    """
    if not events or not wt_path:
        return []
    try:
        wt_norm = os.path.abspath(wt_path)
    except Exception:
        return []
    # Directory-boundary-aware prefix so "/tmp/wt" is not treated as containing
    # "/tmp/wtx/y".
    wt_prefix = wt_norm.rstrip(os.sep) + os.sep

    found: set[str] = set()

    for ev in events:
        # Support both ConvEvent objects and plain dicts so this helper is
        # trivially unit-testable without importing the conversation module.
        kind = getattr(ev, "kind", None)
        data = getattr(ev, "data", None)
        if kind is None and isinstance(ev, dict):
            kind = ev.get("kind")
            data = ev.get("data")
        if kind != "action_start" or not isinstance(data, dict):
            continue
        if data.get("kind") != "run_command":
            continue
        cmd = data.get("goal") or data.get("command") or ""
        if not isinstance(cmd, str) or not cmd:
            continue

        candidates: list[str] = []
        try:
            for m in _RE_REDIRECT.finditer(cmd):
                candidates.append(m.group(1) or m.group(2))
            for m in _RE_TEE.finditer(cmd):
                candidates.append(m.group(1) or m.group(2))
            for m in _RE_MKDIR.finditer(cmd):
                candidates.append(m.group(1) or m.group(2))
            for m in _RE_PY_OPEN.finditer(cmd):
                candidates.append(m.group(1))
            # cp/mv/install/rsync: the destination operand of the segment.
            # Segment-scoped so we do not wander across ; | & or a backtick
            # into an unrelated command.
            for m in _RE_CP_MV.finditer(cmd):
                if m.group(1) == "install" and _is_package_install(cmd, m.start()):
                    continue
                dest = _cp_mv_destination(m.group(2))
                if dest:
                    candidates.append(dest)
        except Exception:
            # Regex on adversarial input should not throw, but if it does we
            # would rather skip this event than crash the finalizer.
            continue

        for path in candidates:
            try:
                if _is_null_device_sink(path):
                    continue
                stripped = path.rstrip("/\\")
                if not stripped:
                    if len(path) >= 2 and path[1] == ":":
                        stripped = path[:2] + "\\"
                    else:
                        stripped = "/"
                if _is_null_device_sink(stripped):
                    continue
                norm = os.path.abspath(stripped)
                if _is_null_device_sink(norm):
                    continue
            except Exception:
                continue
            if norm == wt_norm or norm.startswith(wt_prefix):
                continue
            found.add(norm)

    return sorted(found)


def is_obviously_destructive(cmd: str) -> bool:
    """
    Halt or block obviously destructive commands in the headless worker.
    Flags patterns like 'rm -rf /', 'rm -rf ~', ':(){:|:&};:', 'mkfs', 'dd if=', 
    '> /dev/sd', 'git push --force' to a denylist.
    """
    if not cmd:
        return False
    
    cmd_lower = cmd.lower().strip()

    # Recursive-force delete flag cluster (-rf, -fr, -rfv, ...): both r and f
    # present in any order. Case is handled by also matching cmd_lower below.
    rm_rf = r"\brm\s+-(?=[a-z]*r)(?=[a-z]*f)[a-z]+\s+"
    # Target boundary: end-of-string, whitespace, or a glob. This is what keeps
    # a catastrophic root from matching a deeper, legitimate project path --
    # `rm -rf /home` is blocked, `rm -rf /home/user/project/build` is not.
    end = r"(\s|$|\*)"
    # Only truly catastrophic targets: the filesystem root, a root glob, or a
    # bare top-level system directory. Arbitrary absolute paths are allowed on
    # purpose so the worker can clean up its own build/output dirs.
    system_roots = (
        "bin|boot|dev|etc|home|lib|lib64|opt|proc|root|run|sbin|srv|sys|"
        "usr|users|var|applications|library|system|volumes|private"
    )
    denylist = [
        rm_rf + r"/" + end,                              # rm -rf /   or   rm -rf /*
        rm_rf + r"/(" + system_roots + r")(/)?" + end,   # rm -rf /etc , /home , ...
        rm_rf + r"~(/)?" + end,                          # rm -rf ~   or   ~/   or   ~/*
        rm_rf + r"\$home(/)?" + end,                     # rm -rf $HOME
        # Fork bomb `:(){:|:&};:` -- the recursive body is `:|:&` (call, pipe to
        # call, background). Tolerate the usual whitespace variants.
        r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
        r"\bmkfs\b",
        r"\bdd\s+if=",
        r">\s*/dev/sd",
        # Force-push, but NOT the safe `--force-with-lease` variant.
        r"git\s+push\s+.*--force(?!-with-lease)",
    ]

    # Patterns are lowercase and cmd_lower is a case-folded superset, so matching
    # cmd_lower alone catches everything the original-case pass would.
    for pattern in denylist:
        if re.search(pattern, cmd_lower):
            return True

    return False


# subprocess.run is a process-global, so the destructive-command guard is
# installed once and reference-counted: concurrent workers (run_parallel) share
# a single armed guard and it is only restored when the LAST worker exits. A
# naive save/restore-per-worker races -- whoever finishes first would disarm the
# guard for every worker still running.
_guard_lock = threading.Lock()
_guard_depth = 0
_original_run = None


def _guarded_run(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args")

    if isinstance(cmd, (list, tuple)):
        cmd_str = " ".join(str(part) for part in cmd)
    else:
        cmd_str = str(cmd or "")

    if is_obviously_destructive(cmd_str):
        return subprocess.CompletedProcess(
            args=cmd or [],
            returncode=1,
            stdout="Command rejected by safety guardrails: obviously destructive.",
            stderr="Command rejected by safety guardrails: obviously destructive.",
        )

    return _original_run(*args, **kwargs)


@contextlib.contextmanager
def patch_subprocess_run(repo_path: str):
    """
    Guard subprocess.run against obviously destructive commands for the duration
    of the context. Safe to nest and to run concurrently across worker threads --
    the guard is reference-counted and stays armed until the last holder exits.
    """
    global _guard_depth, _original_run

    with _guard_lock:
        if _guard_depth == 0:
            _original_run = subprocess.run
            subprocess.run = _guarded_run
        _guard_depth += 1

    try:
        yield
    finally:
        with _guard_lock:
            _guard_depth -= 1
            if _guard_depth == 0:
                subprocess.run = _original_run
                _original_run = None


# Case-insensitive FINDING:/RISK:/DECISION: line labels (native analysis brief).
# Gate requires a true line-start label; extract also accepts the common
# "Last assistant message: FINDING: ..." wrapper used in WorkerResult.summary.
_ANALYSIS_SIGNAL_LINE_RE = re.compile(
    r"^(FINDING|RISK|DECISION)\s*:",
    re.IGNORECASE | re.MULTILINE,
)
# Label-start matcher (no content capture). Used so continuation lines after a
# labelled first line stay attached until the next FINDING/RISK/DECISION label.
_ANALYSIS_SIGNAL_EXTRACT_RE = re.compile(
    r"^(?:Last assistant message:\s*)?(FINDING|RISK|DECISION)\s*:\s*",
    re.IGNORECASE | re.MULTILINE,
)
_ANALYSIS_SIGNAL_HEADLINE_CAP = 240


def parse_analysis_signal_rows(text: str) -> list:
    """Extract typed FINDING/RISK/DECISION rows from free-text analysis output.

    Returns a list of
    ``{"type": "finding"|"risk"|"decision", "headline": "...", "body": "..."}``
    dicts. Headline is the first line of the labelled content, trimmed and
    length-capped. Body is the full multi-line signal content (first-line
    remainder plus continuation lines until the next typed label or EOF), so a
    coerced multi-paragraph ``FINDING:`` keeps paragraphs 2+.
    Accepts both bare ``FINDING:`` lines and the worker summary wrapper
    ``Last assistant message: FINDING: ...``.
    """
    rows: list = []
    try:
        body = text or ""
    except Exception:
        return rows
    matches = list(_ANALYSIS_SIGNAL_EXTRACT_RE.finditer(body))
    for index, match in enumerate(matches):
        kind = (match.group(1) or "").strip().lower()
        if kind not in ("finding", "risk", "decision"):
            continue
        content_start = match.end()
        content_end = (
            matches[index + 1].start() if index + 1 < len(matches) else len(body)
        )
        content = body[content_start:content_end].strip()
        if not content:
            continue
        first_line = content.split("\n", 1)[0].strip()
        headline = first_line
        if len(headline) > _ANALYSIS_SIGNAL_HEADLINE_CAP:
            headline = headline[: _ANALYSIS_SIGNAL_HEADLINE_CAP - 1] + "…"
        rows.append({"type": kind, "headline": headline, "body": content})
    return rows


def _analysis_output_is_structured(
    last_message: str, *, halt_reason: str = "",
) -> tuple[bool, str]:
    """Whether an analysis-mode worker's free-text output counts as findings.

    Returns ``(ok, degrade_reason)``. Reasoning-only / empty / no_tool_calls
    outputs must fail so they never surface as a clean completed artifact.
    Unlabelled prose (no FINDING/RISK/DECISION lines) also fails — same bar as
    bridge swarms requiring typed structured findings.
    Outer failures fail closed (never treat opaque exceptions as structured).
    """
    try:
        text = (last_message or "").strip()
        halt = (halt_reason or "").strip().lower()
        # no_tool_calls only fails closed when there is no body to evaluate; a
        # later FINDING summary must not be discarded by a stale halt tag.
        if "no_tool_calls" in halt and not text:
            return False, "no structured findings (no_tool_calls)"
        if not text:
            return False, "no structured findings"
        from pmharness.bridge import looks_like_reasoning_fragment
        if looks_like_reasoning_fragment(text):
            return False, "no structured findings (reasoning only)"
        if not _ANALYSIS_SIGNAL_LINE_RE.search(text):
            return (
                False,
                "no structured findings (missing FINDING/RISK/DECISION labels)",
            )
        return True, ""
    except Exception:
        return False, "no structured findings"


def coerce_unlabeled_analysis_prose(text: str) -> str:
    """Soft-rescue substantive unlabeled analysis prose into one FINDING row.

    Workers often emit a real audit paragraph without FINDING:/RISK:/DECISION:
    labels. Before fail-closed, wrap the whole trimmed body as a single
    ``FINDING:`` line so the structured gate and ``parse_analysis_signal_rows``
    can accept it. Does not invent multiple findings. Reasoning fragments and
    empty/thin text are left unchanged.
    """
    try:
        raw = (text or "").strip()
        if not raw:
            return text if isinstance(text, str) else ""
        ok, _ = _analysis_output_is_structured(raw, halt_reason="")
        if ok:
            return text
        from pmharness.bridge import looks_like_reasoning_fragment
        if looks_like_reasoning_fragment(raw):
            return text
        substantive = False
        try:
            from harness.pilot_guards import analysis_summary_is_substantive
            substantive = bool(analysis_summary_is_substantive(raw))
        except Exception:
            substantive = False
        if not substantive:
            if len(raw) >= 200:
                substantive = True
            elif len(raw) >= 40 and re.search(
                r"[\w./\\-]+\.(py|ts|tsx|js|jsx|md|json|toml|yml|yaml)\b|line\s+\d+|:\d+\b",
                raw,
                re.IGNORECASE,
            ):
                substantive = True
        if not substantive:
            return text
        if _ANALYSIS_SIGNAL_LINE_RE.search(raw):
            return text
        return f"FINDING: {raw}"
    except Exception:
        return text if isinstance(text, str) else ""


def _pick_analysis_message(events: list) -> tuple[str, str]:
    """Select the best analysis summary text and last halt reason from events.

    Prefers the last message that passes the structured-findings gate; otherwise
    the longest non-empty assistant message (for diagnostics on degrade).
    Soft-coerces substantive unlabeled prose once before falling back.
    """
    messages: list[str] = []
    halt_reason = ""
    for ev in events or []:
        kind = getattr(ev, "kind", None)
        data = getattr(ev, "data", None) or {}
        if kind == "message":
            text = (data.get("text") or "").strip()
            if text:
                messages.append(text)
        elif kind == "auto_halt":
            halt_reason = data.get("reason") or ""
    if not messages:
        return "", halt_reason
    # Prefer last structured message (ignore halt_reason for the pick so a
    # no_tool_calls halt does not discard an earlier FINDING: body).
    for text in reversed(messages):
        ok, _ = _analysis_output_is_structured(text, halt_reason="")
        if ok:
            return text, halt_reason
        coerced = coerce_unlabeled_analysis_prose(text)
        if coerced != text:
            ok2, _ = _analysis_output_is_structured(coerced, halt_reason="")
            if ok2:
                return coerced, halt_reason
    # Fallback: longest non-empty for diagnostic summary; try coerce once.
    fallback = max(messages, key=len)
    coerced = coerce_unlabeled_analysis_prose(fallback)
    if coerced != fallback:
        ok, _ = _analysis_output_is_structured(coerced, halt_reason="")
        if ok:
            return coerced, halt_reason
    return fallback, halt_reason


def _analysis_degrade_label(degrade_reason: str, halt_reason: str) -> str:
    """Prefer budget/stall halt text over a bare structured-findings label.

    Live UI used to show only ``no structured findings`` when the real stop
    was ``token ceiling reached (257173/250000)`` — bury the actionable cause.
    """
    halt = (halt_reason or "").strip()
    low = halt.lower()
    if halt and any(
        marker in low
        for marker in (
            "token ceiling",
            "swarm ceiling",
            "time ceiling",
            "stall:",
        )
    ):
        gate = (degrade_reason or "no structured findings").strip()
        if gate and gate.lower() not in low:
            return f"{halt}; {gate}"
        return halt
    return (degrade_reason or "no structured findings").strip()


class ProviderWorker:
    def __init__(
        self,
        repo: str,
        goal: str,
        *,
        driver: str = "",
        reach: str = "",
        base: str = "HEAD",
        budget: Optional[AutoBudget] = None,
        run_tests: str = "",
        keep_worktree_on_failure: bool = False,
        require_codegraph: bool = False,
        job_id: str = "",
        expects_diff: bool = True,
        on_event=None,
    ):
        self.repo = os.path.abspath(repo) if repo else ""
        self.goal = goal
        self.driver = driver
        self.reach = reach
        self.base = base
        self.job_id = job_id or ""
        # Analysis/review workers report findings without editing; empty worktree
        # diffs are success for them. Implement mode still requires a patch.
        self.expects_diff = bool(expects_diff)
        # Optional progressive sink for action_start/action_result (parent local
        # job actions[]). Best-effort; never raises into the worker loop.
        self.on_event = on_event
        # Shared-budget threading: if a supervising fully-auto run installed a
        # governing budget for this thread, adopt a child() of it so this
        # worker's spend rolls up into the ONE tree-wide ceiling that never
        # resets per spawn level. This takes precedence over any per-level
        # default budget passed in (the whole point is that the tree ceiling
        # wins over local defaults). When no ambient budget is present
        # (supervised mode), fall back to the caller's budget or a fresh
        # per-worker default -- preserving existing behavior exactly.
        _governing = get_ambient_budget()
        if _governing is not None:
            self.budget = _governing.child()
        else:
            from pmharness.bridge import worker_token_budget

            _default_tokens = worker_token_budget()
            # Analysis needs more idle headroom: leaf workers do not emit
            # swarm findings, so each investigate-only cycle increments idle.
            _idle = 5 if not self.expects_diff else 2
            self.budget = budget or AutoBudget(
                max_tokens=_default_tokens,
                max_seconds=900,
                max_swarms=2,
                max_idle_steps=_idle,
            )
        self.run_tests = run_tests
        self.keep_worktree_on_failure = keep_worktree_on_failure
        self.require_codegraph = require_codegraph
        # Inner-session token split, captured during _run_impl and read by run().
        # Defaulted here so run() is safe even if _run_impl is stubbed (tests) or
        # exits before a session exists.
        self._session_tokens_in = 0
        self._session_tokens_total = 0
        # Prompt tokens served from cache during the inner session. Mirrored to
        # WorkerResult.tokens_cached in run() so the parent session's cache
        # savings include worker/swarm cache reads.
        self._session_tokens_cached = 0
        self._worktree_diff_empty: Optional[bool] = None
        self._stopped_by_guard_or_budget = False

    def run(self) -> WorkerResult:
        """Drive the worker and return a normalized result whose token counts
        always reflect the metered spend. Metering happens on ``self.budget`` (the
        cumulative total, in+out) and on the inner session's ``_tokens_in`` during
        the run; we stamp both onto the result here -- once, for EVERY return path
        -- so cost accounting and autobudget attribution work no matter which
        caller invoked the worker (not only run_native_edit). Splitting out the
        prompt tokens keeps implement-worker cost from being undercounted."""
        budget_before = int(getattr(self.budget, "tokens_used", 0) or 0)
        result = self._run_impl()
        budget_after = int(getattr(self.budget, "tokens_used", 0) or 0)
        budget_delta = budget_after - budget_before
        # Shared lifecycle budgets inherit cumulative spend from prior attempts;
        # stamp only this attempt's metered delta onto the result. When the inner
        # run did not touch the budget (stubbed tests, session-only metering),
        # fall back carefully: root/supervised budgets may be preloaded before
        # run() and should still report that total, but a child budget with a
        # zero delta must use this attempt's session total (or zero) so a no-op
        # recovery does not inherit an earlier attempt's spend.
        if budget_delta:
            total = budget_delta
        elif getattr(self.budget, "parent", None) is not None:
            total = int(self._session_tokens_total or 0)
        else:
            total = self._session_tokens_total or self.budget.tokens_used
        if not result.tokens_in:
            result.tokens_in = self._session_tokens_in
        if not result.tokens_out:
            # total is this attempt's in+out metered spend; the completion share
            # is the remainder after prompt tokens.
            result.tokens_out = max(0, total - result.tokens_in)
        # Backfill cached prompt tokens from the inner session onto EVERY return
        # path so the parent session's cache_savings_usd accounts for
        # worker/swarm cache reads. tokens_cached is a subset of tokens_in
        # (never added on top), so we only need to mirror it here.
        if not result.tokens_cached:
            result.tokens_cached = self._session_tokens_cached
        if result.worktree:
            result.managed_worktree_path = result.worktree
            result.managed_worktree_mode = "managed"
        if result.worktree_diff_empty is None:
            result.worktree_diff_empty = self._worktree_diff_empty
        if self._stopped_by_guard_or_budget and not result.stopped_by_guard_or_budget:
            result.stopped_by_guard_or_budget = True
        return result

    def _run_impl(self) -> WorkerResult:
        # Defaults so run() can stamp token counts on EVERY return path, including
        # the early exits below that never construct an inner session.
        self._session_tokens_in = 0
        self._session_tokens_total = 0
        self._session_tokens_cached = 0
        self._worktree_diff_empty = None
        self._stopped_by_guard_or_budget = False
        if not self.repo or not _is_repo(self.repo):
            return WorkerResult(ok=False, error="not a git repo")

        short_uuid = uuid.uuid4().hex[:8]
        branch_name = _safe_branch_name(f"pmworker-{short_uuid}")
        
        wt_path = ""
        success = False
        events: list[ConvEvent] = []
        hold_branch(branch_name)
        try:
            # 1. Create worktree
            wt_info = add_worktree(self.repo, branch=branch_name, base=self.base)
            wt_path = wt_info["path"]
            
            # Verify worktree confinement
            from harness.worktrees import _get_managed_dir, _is_confined
            managed_dir = _get_managed_dir(self.repo)
            if not _is_confined(wt_path, managed_dir):
                raise ValueError("Confinement violation: worktree path lies outside the managed directory")

            # Seed live goal paths (untracked / dirty) so the worker sees them,
            # then commit that baseline so finalize does not mis-report the
            # copies as worker edits (false "applied N files" on analysis).
            from harness.worktree_seed import (
                commit_seed_baseline,
                seed_worktree_from_goal,
            )
            from harness.edit_engines import worktree_patch_base

            seed_result = seed_worktree_from_goal(self.repo, wt_path, self.goal)
            commit_seed_baseline(wt_path, seed_result.paths)
            patch_base = worktree_patch_base(wt_path)

            check_results: list = []
            from harness.declarative_checks import declarative_checks_enabled

            base_cfg = HarnessConfig.from_env()

            if declarative_checks_enabled(self.repo, base_cfg.state_dir):
                from harness.declarative_checks import (
                    discover_check_parse_warnings,
                    find_check_specs,
                    format_check_failure,
                    run_checks,
                    results_to_dicts,
                )

                specs = find_check_specs(self.repo, base_cfg.state_dir)
                check_results.extend(discover_check_parse_warnings(self.repo))
                pre_results = run_checks(specs, repo=wt_path, phase="pre")
                check_results.extend(pre_results)
                blocked = [
                    r for r in pre_results
                    if not r.passed and r.on_fail == "blocked"
                ]
                if blocked:
                    return WorkerResult(
                        ok=False,
                        error="declarative pre-check blocked worker: "
                        + format_check_failure(blocked),
                        declarative_checks=results_to_dicts(check_results),
                        worktree=wt_path,
                    )

            # 2. Build worker HarnessConfig
            worker_cfg = HarnessConfig(
                driver=self.driver or base_cfg.driver,
                reach=self.reach or base_cfg.reach,
                budget=base_cfg.budget,
                state_dir=base_cfg.state_dir,
                worker_mode=base_cfg.worker_mode,
                repo=wt_path,
                swarm_adapter=base_cfg.swarm_adapter,
                wiki_url=base_cfg.wiki_url,
                wiki_auto=base_cfg.wiki_auto,
                max_context_tokens=base_cfg.max_context_tokens,
                no_delegation=True,
            )
            
            # Set the objective framing. Analysis/review workers must follow the
            # same submit contract as swarm briefs (structured findings before
            # the turn budget ends) -- not the implement "edit then stop" brief.
            if self.expects_diff:
                scoped_goal = scope_goal_paths_to_worktree(
                    self.goal, self.repo, wt_path,
                )
                worker_objective = (
                    f"IMPLEMENT TASK: {scoped_goal}\n\n"
                    f"Your tools are confined to the managed worktree cwd "
                    f"{wt_path}. Address files with worktree-relative paths "
                    f"(e.g. app.js), never the live checkout absolute path.\n"
                    "Edit the file(s) directly to complete this task. Read each "
                    "target file at most once, then write the change. "
                    "Do not investigate beyond the files you must edit. Finish "
                    "as soon as the change is complete."
                )
            else:
                try:
                    from pmharness.bridge import _analysis_instruction
                    worker_objective = _analysis_instruction(
                        self.goal, wt_path, "explore", via_tool=False, own_tree=True,
                    )
                except Exception:
                    worker_objective = (
                        f"ANALYSIS TASK: {self.goal}\n\n"
                        f"Analyze the REAL codebase at {wt_path}. This is "
                        "READ-ONLY: do not edit, create, or delete any files. "
                        "ALWAYS end with a structured FINDING/RISK/DECISION "
                        "summary (cite file:line evidence) BEFORE you run out "
                        "of turns. Do not end on planning or mid-thought "
                        "reasoning alone."
                    )
            
            # Start the budget
            self.budget.start()
            
            # 3. Construct ConversationalSession and drive run_auto. Imported here
            # (not at module top) to keep worker <-> conversation acyclic.
            from harness.conversation import ConversationalSession
            session = ConversationalSession(worker_cfg)
            if self.job_id:
                session.savings_job_id = self.job_id
            # Nested implement workers skip the foreground tiny-workspace thrash
            # cap and use edit-first pilot guards instead.
            if self.expects_diff:
                session._nested_implement_worker = True
            else:
                session._nested_implement_worker = False

            with patch_subprocess_run(wt_path):
                for ev in session.run_auto(
                    worker_objective,
                    budget=self.budget,
                    require_codegraph=self.require_codegraph,
                    analysis_mode=not self.expects_diff,
                ):
                    events.append(ev)
                    cb = self.on_event
                    if cb is not None:
                        try:
                            cb(ev)
                        except Exception:
                            pass

            stopped_by_guard = _worker_stopped_by_guard_or_budget(
                session, self.budget, events,
            )
            self._stopped_by_guard_or_budget = bool(stopped_by_guard)

            post_failed = False
            if declarative_checks_enabled(self.repo, base_cfg.state_dir):
                from harness.declarative_checks import find_check_specs, run_checks

                post_results = run_checks(
                    find_check_specs(self.repo, base_cfg.state_dir),
                    repo=wt_path,
                    phase="post",
                    state_dir=base_cfg.state_dir,
                    job_id=self.job_id,
                )
                check_results.extend(post_results)
                post_failed = any(
                    not r.passed and r.on_fail == "failed" for r in post_results
                )

            from harness.declarative_checks import results_to_dicts as _checks_to_dicts

            check_payload = _checks_to_dicts(check_results) if check_results else []

            # Persistent eval history (round 6): make check outcomes durable
            # so pass rates are visible across runs. Best-effort only.
            if check_payload:
                try:
                    from harness.eval_history import record_eval_results

                    record_eval_results(
                        base_cfg.state_dir,
                        self.job_id or "default",
                        "declarative_check",
                        check_payload,
                    )
                except Exception:
                    pass

            # Capture the inner session's real token split (in vs. total) so run()
            # can report accurate prompt/completion spend instead of dropping
            # prompt tokens.
            self._session_tokens_in = int(getattr(session, "_tokens_in", 0) or 0)
            self._session_tokens_total = int(getattr(session, "_tokens_used", 0) or 0)
            # Cached prompt tokens flow up too: the parent session's
            # _tokens_cached feeds server.py's cache_savings_usd, and without
            # this capture, worker/swarm cache reads never reach the parent.
            self._session_tokens_cached = int(getattr(session, "_tokens_cached", 0) or 0)

            # 4. Finalize -> PATCH. Stage everything, drop build/agent artifacts
            # the worker may have created (git add -A otherwise sweeps untracked
            # __pycache__/*.pyc, .pytest_cache, etc.), and capture the diff. Shared
            # with the agentic engine so both capture edits identically.
            try:
                from harness.edit_engines import finalize_worktree_patch
                patch, files_changed = finalize_worktree_patch(wt_path, patch_base)
                # Record this before analysis intentionally discards its patch.
                self._worktree_diff_empty = not bool(patch.strip())
            except RuntimeError as e:
                return WorkerResult(
                    ok=False,
                    error=str(e),
                    events=events,
                    worktree=wt_path,
                    declarative_checks=check_payload,
                )

            # Analysis/review is findings-only: never surface a patch (seed
            # leftovers or accidental writes) as applied source edits.
            if not self.expects_diff:
                patch = ""
                files_changed = []

            # Detect run_command writes that escaped the worktree BEFORE
            # deciding how to report an empty diff. The worktree `git diff`
            # cannot see writes to absolute paths outside wt_path, so without
            # this check the worker would report "no changes produced" while
            # having actually edited another repo on disk.
            escaped = _detect_escaped_writes(events, wt_path)

            if not patch.strip():
                # Empty diff is a benign no-op for the run itself (`success` True
                # so the finally block cleans the worktree). Whether `ok` is True
                # depends on expects_diff: implement workers need a patch;
                # analysis/review workers report findings without editing.
                # Escaped writes always fail regardless of expects_diff.
                success = True
                if escaped:
                    # Loud, worktree-scoped summary: the user needs to know the
                    # worker DID write files, just not where the patch could
                    # capture them. Suggesting re-dispatch with the right `repo`
                    # parameter is the actionable fix.
                    joined = ", ".join(escaped)
                    summary = (
                        f"no changes captured in the worktree diff, but this "
                        f"worker wrote to {len(escaped)} path(s) OUTSIDE its "
                        f"worktree (NOT captured in the patch): {joined}. "
                        f"If you meant to edit another repo, re-dispatch "
                        f"run_implement with the repo parameter set to that repo."
                    )
                    return WorkerResult(
                        ok=False,
                        summary=summary,
                        events=events,
                        worktree=wt_path,
                        escaped_paths=escaped,
                        declarative_checks=check_payload,
                    )
                if self.expects_diff:
                    return WorkerResult(
                        ok=False,
                        summary=f"no changes captured in the worktree diff (worktree={wt_path})",
                        events=events,
                        worktree=wt_path,
                        declarative_checks=check_payload,
                    )
                # Analysis/review: empty diff is only success when the worker
                # produced structured findings. Free-text reasoning alone
                # (e.g. "Now let me look at...") must fail degraded so the
                # pilot re-dispatches -- same submit contract as swarm workers.
                # Soft-coerce substantive unlabeled prose once before fail-closed.
                last_message, halt_reason = _pick_analysis_message(events)
                structured_ok, degrade_reason = _analysis_output_is_structured(
                    last_message, halt_reason=halt_reason,
                )
                if not structured_ok:
                    coerced = coerce_unlabeled_analysis_prose(last_message)
                    if coerced != last_message:
                        structured_ok, degrade_reason = _analysis_output_is_structured(
                            coerced, halt_reason=halt_reason,
                        )
                        if structured_ok:
                            last_message = coerced
                if not structured_ok:
                    success = True  # clean worktree; the failure is contractual
                    label = _analysis_degrade_label(degrade_reason, halt_reason)
                    # Keep diagnostic prose for the pilot; error carries the gate.
                    summary_parts = [label]
                    if halt_reason and halt_reason not in label:
                        summary_parts.append(f"Halt reason: {halt_reason}")
                    if last_message:
                        summary_parts.append(
                            f"Last assistant message: {last_message}"
                        )
                    return WorkerResult(
                        ok=False,
                        error=label,
                        summary="\n".join(summary_parts),
                        events=events,
                        worktree=wt_path,
                        declarative_checks=check_payload,
                    )
                summary_parts = []
                if halt_reason:
                    summary_parts.append(f"Halt reason: {halt_reason}")
                if last_message:
                    summary_parts.append(f"Last assistant message: {last_message}")
                summary = "\n".join(summary_parts) if summary_parts else "No summary available."
                return WorkerResult(
                    ok=True,
                    summary=summary,
                    events=events,
                    worktree=wt_path,
                    declarative_checks=check_payload,
                    findings=parse_analysis_signal_rows(last_message),
                )
                
            # 5. Optional self-test execution
            test_output = ""
            test_passed = True
            if self.run_tests:
                test_timeout = max(10, int(self.budget.max_seconds - self.budget.elapsed))
                # Sanitize PATH so any child (pytest, npm test, ...) does not
                # prefer binaries inside another app's .app/Contents/ bundle
                # (Cursor.app, VS Code.app, ...). Spawning a sibling app's
                # bundled binary is the cross-app launch that triggers macOS
                # TCC prompts and pulls in foreign runtimes. Best-effort: on
                # any failure, fall back to the current environment untouched.
                try:
                    from harness._exec import sanitized_env as _sanitized_env
                    _test_env = _sanitized_env()
                except Exception:
                    _test_env = None
                try:
                    p_test = subprocess.run(
                        self.run_tests,
                        shell=True,
                        cwd=wt_path,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True, encoding="utf-8", errors="replace",
                        timeout=test_timeout,
                        env=_test_env,
                    )
                    test_output = p_test.stdout or ""
                    test_passed = (p_test.returncode == 0)
                except subprocess.TimeoutExpired as te:
                    out_str = te.stdout.decode('utf-8', errors='replace') if isinstance(te.stdout, bytes) else (te.stdout or "")
                    test_output = out_str + f"\n\n[Test execution timed out after {test_timeout} seconds]"
                    test_passed = False
                except Exception as e:
                    test_output = f"Failed to run tests: {e}"
                    test_passed = False
                    
            # Determine summary from final events
            last_message = ""
            halt_reason = ""
            for ev in events:
                if ev.kind == "message":
                    last_message = ev.data.get("text") or ""
                elif ev.kind == "auto_halt":
                    halt_reason = ev.data.get("reason") or ""
                    
            summary_parts = []
            if halt_reason:
                summary_parts.append(f"Halt reason: {halt_reason}")
            if last_message:
                summary_parts.append(f"Last assistant message: {last_message}")
            summary = "\n".join(summary_parts) if summary_parts else "No summary available."
            
            success = True
            error_msg = ""
            if self.run_tests and not test_passed:
                first_500 = test_output[:500]
                error_msg = f"worker tests failed: {first_500}"
            if post_failed:
                from harness.declarative_checks import format_check_failure

                failed_post = [
                    r for r in check_results
                    if getattr(r, "phase", "") == "post"
                    and not getattr(r, "passed", True)
                    and getattr(r, "on_fail", "") == "failed"
                ]
                post_err = "declarative post-check failed: " + format_check_failure(failed_post)
                error_msg = f"{error_msg}\n{post_err}".strip() if error_msg else post_err

            # Non-empty patch path: still warn if the agent ALSO wrote to paths
            # outside the worktree. Those writes are real but absent from the
            # captured patch, so downstream apply steps would silently drop
            # them. We do not fail the case (a useful patch was produced) --
            # just fold a warning line into the summary and expose the paths.
            if escaped:
                joined = ", ".join(escaped)
                warn = (
                    f"WARNING: worker also wrote to {len(escaped)} path(s) "
                    f"OUTSIDE its worktree, which are NOT included in the patch: "
                    f"{joined}"
                )
                summary = f"{summary}\n{warn}" if summary else warn

            return WorkerResult(
                ok=(bool(patch) if not self.run_tests else (bool(patch) and test_passed)) and not post_failed,
                patch=patch,
                files_changed=files_changed,
                summary=summary,
                worktree=wt_path,
                test_output=test_output,
                error=error_msg,
                events=events,
                test_passed=test_passed,
                escaped_paths=escaped,
                declarative_checks=check_payload,
            )
            
        except Exception as e:
            return WorkerResult(
                ok=False,
                error=f"Worker run failed: {e}",
                events=events,
                worktree=wt_path
            )
            
        finally:
            try:
                if wt_path:
                    if not success and self.keep_worktree_on_failure:
                        pass
                    else:
                        remove_worktree(self.repo, wt_path, force=True)
            except Exception as exc:
                logger.warning("failed to remove worktree %s: %s", wt_path, exc)

            try:
                delete_branch(self.repo, branch_name)
            except Exception as exc:
                logger.warning("failed to delete branch %s: %s", branch_name, exc)
            release_branch(branch_name)
