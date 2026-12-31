"""Durable ``run_command`` jobs on the local-job seam.

Wave 2 of chat-loop resilience: an explicit ``PilotAction.background`` flag
registers a Marionette-owned local command job *before* process launch and
returns a pending receipt without holding the pilot turn open. Foreground
``run_command`` stays on the synchronous ``_do_run_command`` path but also
gets a ``local-cmd-*`` tracker row so Stop / search_state can find it.

Never infers background from duration or timeout. Dispatch promotes simple
CodeGraph initialization/indexing commands for observable indexing.
"""
from __future__ import annotations

import glob
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import threading
from typing import Any, Callable, Dict, Optional

from harness.api.redaction import redact_key_shapes, redact_secret_text, redact_stored_output
from harness.context_budget import hidden_error_lines
from harness.job_scoping import ACCOUNTING_SCOPE_MARIONETTE

COMMAND_TERMINAL_STATES = frozenset({
    "completed",
    "failed",
    "cancelled",
    "timeout",
    "truncated",
})

# Adapter/role labels that must NOT read as provider-swarm workers.
COMMAND_JOB_ROLE = "command"
COMMAND_JOB_ADAPTER = "command"

# Live launch ownership is process-local and never persisted.
_ACTIVE_COMMAND_LAUNCHES: set[str] = set()

_TMP_MARIONETTE_RE = re.compile(r"/tmp/marionette[-_./A-Za-z0-9]+")


def reap_tmp_marionette_worktrees(command: str) -> list[str]:
    """Remove /tmp/marionette-* git worktrees named in a backgrounded command.

    A script trap never runs when the job is backgrounded or killed, so
    detached worktrees leak. Only paths under /tmp/marionette are touched.
    """
    removed: list[str] = []
    candidates: set[str] = set()
    for raw in _TMP_MARIONETTE_RE.findall(command or ""):
        raw = raw.rstrip("\\'\"")
        if "XXXX" in raw:
            prefix = raw.split("XXXX")[0]
            candidates.update(glob.glob(prefix + "*"))
        else:
            if os.path.isdir(raw):
                candidates.add(raw)
            parent = os.path.dirname(raw)
            base = os.path.basename(raw)
            if parent == "/tmp" and base:
                candidates.update(glob.glob(os.path.join("/tmp", base + ".*")))
                candidates.update(glob.glob(os.path.join("/tmp", base + "*")))
    for path in sorted(candidates):
        real = os.path.realpath(path)
        if not real.startswith("/tmp/marionette"):
            continue
        if not os.path.isdir(real):
            continue
        gitdir = os.path.join(real, ".git")
        if not os.path.exists(gitdir):
            continue
        try:
            subprocess.run(
                ["git", "worktree", "remove", "--force", real],
                check=False,
                capture_output=True,
                timeout=20,
            )
        except Exception:
            pass
        if os.path.isdir(real):
            shutil.rmtree(real, ignore_errors=True)
        if not os.path.isdir(real):
            removed.append(real)
    return removed


COMMAND_JOB_KIND = "run_command"

# Inline output cap for pending/terminal receipts (matches foreground 50 KiB
# capture budget in the contract; spill when larger).
_INLINE_OUTPUT_CAP = 50 * 1024
_COMMAND_PREVIEW_CHARS = 160
NOTE_CHARS = 120


def command_fingerprint(command: str) -> str:
    """Stable secret-free identity for a command string (sha256 hex)."""
    raw = (command or "").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def standalone_command_job_id(action_id: str, command: str) -> str:
    """Durable id for one (action, command) pair.

    Providers reuse ``run_command:0`` every step. Hashing the action id
    alone made every later shell line collide with the first.
    """
    return "local-cmd-" + command_fingerprint("%s\0%s" % (action_id or "", command or ""))


def secret_free_command_preview(command: str, *, max_chars: int = _COMMAND_PREVIEW_CHARS) -> str:
    """Redacted, bounded command text safe for receipts / API projection."""
    cleaned = re.sub(r"\r\n?|\n", " ", redact_secret_text(command or "")).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3] + "..."


def command_note(value: Any) -> str:
    """The model's own words for a command: one short line, redacted as a command preview is."""
    if not isinstance(value, str):
        return ""
    return secret_free_command_preview(" ".join(value.split()), max_chars=NOTE_CHARS)


def normalize_codegraph_index_command(command: str) -> Optional[str]:
    """Recognize a simple indexing invocation without rewriting shell quoting.

    Reject shell operators/expansions and ambiguous quoting on either platform.
    Keep raw tokens so Windows paths and quoted argument values survive intact.
    """
    if not command or any(c in command for c in '\n\r;&|<>`$%!^()'):
        return None
    token_pattern = r'''(?:[^\s'"\\]+|\\[^\s'"\\]|'[^'\n]*'|"[^"\n]*")+'''
    tokens: list[str] = []
    end = 0
    for match in re.finditer(token_pattern, command):
        if command[end:match.start()].strip():
            return None
        tokens.append(match.group())
        end = match.end()
    if command[end:].strip() or not tokens:
        return None
    offset = 1
    if tokens[0] != 'codegraph':
        if (not re.fullmatch(r'python(?:3(?:\.\d+)?)?(?:\.exe)?', tokens[0])
                or tokens[1:4] != ['-m', 'puppetmaster', 'codegraph']):
            return None
        offset = 4
    if len(tokens) <= offset or tokens[offset] not in {'init', 'index'}:
        return None
    if any(token.replace("'", '').replace('"', '') in {'-h', '--help', 'help'}
           for token in tokens[offset + 1:]):
        return None
    # A terminator makes subsequent quiet-looking tokens positional arguments.
    normalized: list[str] = tokens[:offset + 1]
    positional = False
    for token in tokens[offset + 1:]:
        if token == '--':
            positional = True
        if positional or token not in {'-q', '--quiet'}:
            normalized.append(token)
    return ' '.join(normalized)


def codegraph_index_runtime_command(
    command: str,
    puppetmaster_prefix: list[str],
) -> Optional[str]:
    """Normalize indexing and route a bare binary through Puppetmaster."""
    normalized = normalize_codegraph_index_command(command)
    if normalized is None or not normalized.startswith("codegraph"):
        return normalized
    prefix = (
        subprocess.list2cmdline(puppetmaster_prefix)
        if os.name == "nt"
        else shlex.join(puppetmaster_prefix)
    )
    return prefix + normalized[len("codegraph"):]


def is_background_run_command(act: Any) -> bool:
    """True only when the pilot explicitly opted into background mode."""
    if act is None:
        return False
    kind = str(getattr(act, "kind", "") or "").strip()
    if kind != "run_command":
        return False
    return bool(getattr(act, "background", False))


def build_pending_receipt(
    job: Dict[str, Any],
    *,
    include_output: bool = True,
) -> Dict[str, Any]:
    """Durable pending/terminal receipt projected from a command job row."""
    status = str(job.get("status") or "registered")
    receipt: Dict[str, Any] = {
        "job_id": str(job.get("id") or ""),
        "session_id": str(job.get("session_id") or ""),
        "action_id": str(job.get("action_id") or ""),
        "command_fingerprint": str(job.get("command_fingerprint") or ""),
        "command_preview": str(job.get("command_preview") or ""),
        "cwd": str(job.get("cwd") or ""),
        "started_at": job.get("started_at") or job.get("created_at"),
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "status": status,
        "kind": COMMAND_JOB_KIND,
        "job_kind": COMMAND_JOB_KIND,
        "role": COMMAND_JOB_ROLE,
        "adapter": COMMAND_JOB_ADAPTER,
        "source": str(job.get("source") or "harness"),
        "accounting_owned": bool(job.get("accounting_owned", True)),
        "accounting_scope": str(
            job.get("accounting_scope") or ACCOUNTING_SCOPE_MARIONETTE
        ),
        "terminal_receipt": job.get("terminal_receipt"),
    }
    if include_output:
        # Public spill metadata is spill_uri + preview flags only. The local
        # filesystem spill_path stays internal to the job row.
        if job.get("spill_uri") or job.get("spill_path"):
            receipt["output"] = str(job.get("output_preview") or "")
            receipt["spill_uri"] = job.get("spill_uri") or ""
            receipt["output_spilled"] = True
            receipt["output_chars"] = int(job.get("output_chars") or 0)
        else:
            receipt["output"] = str(job.get("output") or job.get("output_preview") or "")
            receipt["output_spilled"] = False
            if job.get("output_chars") is not None:
                receipt["output_chars"] = int(job.get("output_chars") or 0)
    if job.get("exit_code") is not None:
        receipt["exit_code"] = job.get("exit_code")
    receipt.update(command_job_outcome(job))
    if receipt["status"] == "unknown":
        receipt.pop("exit_code", None)
    return receipt


def lookup_command_job(session: Any, job_id: str) -> Optional[Dict[str, Any]]:
    """Restart-safe lookup of a command job from the local-jobs store."""
    getter = getattr(session, "get_local_job", None)
    if callable(getter):
        job = getter(job_id)
    else:
        jobs = getattr(session, "_local_jobs", None) or {}
        lock = getattr(session, "_local_jobs_lock", None)
        if lock is not None:
            with lock:
                job = dict(jobs.get(job_id) or {}) if job_id in jobs else None
        else:
            job = dict(jobs.get(job_id) or {}) if job_id in jobs else None
    if not isinstance(job, dict) or not job:
        return None
    if str(job.get("job_kind") or "") != COMMAND_JOB_KIND:
        # Allow role/adapter stamped command jobs without job_kind (reload).
        if str(job.get("role") or "") != COMMAND_JOB_ROLE:
            return None
    return job


def command_job_recovery_state(job: Optional[Dict[str, Any]]) -> str:
    """Classify a command job for restart / SSE-reattach recovery.

    Returns one of:
    - ``terminal`` — durable receipt present; never rerun
    - ``recoverable_running`` — launch checkpointed / running in a live process
    - ``registered_unlaunched`` — registered without launch checkpoint
    - ``needs_heal`` — unfinished without enough durable facts
    - ``unknown`` — not a command-job row
    """
    if not isinstance(job, dict) or not job:
        return "unknown"
    if str(job.get("job_kind") or "") != COMMAND_JOB_KIND and str(
        job.get("role") or ""
    ) != COMMAND_JOB_ROLE:
        return "unknown"
    if command_job_outcome(job)["status"] == "unknown":
        return "unknown"
    status = str(job.get("status") or "").strip()
    receipt = job.get("terminal_receipt")
    if isinstance(receipt, dict) and str(receipt.get("status") or "") in COMMAND_TERMINAL_STATES:
        return "terminal"
    if status in COMMAND_TERMINAL_STATES:
        return "terminal"
    has_launch = isinstance(job.get("launch_checkpoint"), dict)
    if status == "running" and has_launch:
        return "recoverable_running"
    if status == "registered" and has_launch:
        # Checkpointed but process may not have flipped to running yet —
        # still recoverable in the live process; restart heals to terminal.
        return "recoverable_running"
    if status == "registered" and not has_launch:
        return "registered_unlaunched"
    return "needs_heal"


def command_job_outcome(job: Dict[str, Any]) -> Dict[str, Any]:
    """Project observed outcomes separately from restart bookkeeping receipts."""
    receipt = job.get("terminal_receipt")
    recovery = receipt.get("recovery") if isinstance(receipt, dict) else None
    uncertain = job.get("status") == "unknown" or (
        recovery == "terminal_after_restart"
        and bool(receipt.get("had_launch_checkpoint"))
    ) or (
        job.get("launch_checkpoint") is not None
        and not isinstance(receipt, dict)
        and job.get("status") not in COMMAND_TERMINAL_STATES | {"running"}
        and not _command_launch_is_active(job)
    )
    if uncertain:
        return {
            "status": "unknown", "recovery_state": "unknown",
            "terminal_receipt": None,
            "recovery_receipt": job.get("recovery_receipt") or receipt,
        }
    out = {"status": job.get("status") or "unknown", "terminal_receipt": receipt}
    if isinstance(receipt, dict) and receipt.get("status") in COMMAND_TERMINAL_STATES:
        out["status"] = receipt["status"]
    if out["status"] in {"timeout", "cancelled", "truncated"}:
        out["effect_state"] = "unknown"
        out["retry_disposition"] = "do_not_retry"
    if job.get("exit_code") is not None:
        out["exit_code"] = job["exit_code"]
    return out


def build_command_terminal_delivery(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build the one action-card update allowed after a background command ends.

    A missing live row is intentionally not an outcome.  ``unknown`` is only
    delivered when durable restart recovery recorded that uncertainty.
    """
    if not isinstance(job, dict):
        return None
    outcome = command_job_outcome(job)
    status = str(outcome.get("status") or "")
    if status not in COMMAND_TERMINAL_STATES and status != "unknown":
        return None
    action_id = str(job.get("action_id") or "").strip()
    job_id = str(job.get("id") or "").strip()
    if not action_id or not job_id:
        return None
    receipt = build_pending_receipt(job)
    receipt.update({
        "id": action_id,
        "action_id": action_id,
        "job_id": job_id,
        "kind": COMMAND_JOB_KIND,
        "status": status,
        "goal": str(job.get("command_preview") or job.get("goal") or ""),
        "message": str(
            (
                outcome.get("terminal_receipt")
                or outcome.get("recovery_receipt")
                or {}
            ).get("summary")
            or ""
        ),
    })
    if status == "unknown":
        receipt["terminal_receipt"] = None
        receipt["recovery_receipt"] = outcome.get("recovery_receipt")
    return receipt


_COMMAND_LAUNCH_LOCK = threading.Lock()


def _command_launch_id(job: Dict[str, Any]) -> str:
    checkpoint = job.get("launch_checkpoint")
    return str(job.get("launch_id") or (checkpoint.get("launch_id") if isinstance(checkpoint, dict) else "") or "")


def _command_launch_is_active(job: Dict[str, Any]) -> bool:
    return _command_launch_id(job) in _ACTIVE_COMMAND_LAUNCHES


def release_command_job_launch(session: Any, job_id: str) -> None:
    """Release only the persisted launch incarnation owned by this row."""
    with _COMMAND_LAUNCH_LOCK:
        job = lookup_command_job(session, job_id) or {}
        _ACTIVE_COMMAND_LAUNCHES.discard(_command_launch_id(job))


def claim_command_job_launch(session: Any, job_id: str) -> bool:
    """Claim once in this process, with a durable checkpoint before execution."""
    with _COMMAND_LAUNCH_LOCK:
        existing = lookup_command_job(session, job_id)
        if (
            existing is None
            or existing.get("status") != "registered"
            or existing.get("launch_checkpoint") is not None
            or existing.get("terminal_receipt") is not None
        ):
            return False
        checkpoint = getattr(session, "_checkpoint_command_job_launch", None)
        if not callable(checkpoint):
            return False
        launch_id = _command_launch_id(existing)
        if launch_id:
            _ACTIVE_COMMAND_LAUNCHES.add(launch_id)
        try:
            if not checkpoint(job_id):
                _ACTIVE_COMMAND_LAUNCHES.discard(launch_id)
                return False
            job = lookup_command_job(session, job_id) or {}
            launch_id = _command_launch_id(job)
            if not launch_id:
                return False
            _ACTIVE_COMMAND_LAUNCHES.add(launch_id)
        except BaseException:
            _ACTIVE_COMMAND_LAUNCHES.discard(launch_id)
            raise
    return True


# Kimi-style call ids (``run_command:15``, ``functions.read_file:3``) count
# calls in the visible context. The same id comes back after a compaction and
# in every other session, so it cannot key a durable command row by itself.
_POSITIONAL_CALL_ID = re.compile(r"^(?:functions\.)?[A-Za-z_][\w.-]*:\d+(?:~\d+)?$")


def durable_action_id(session: Any, action_id: str) -> str:
    """Scope a positional provider call id to this session and user turn.

    A replay of the same call (same session, same turn) keeps its id, so
    reconcile still finds the earlier row. Other ids pass through unchanged.
    """
    aid = str(action_id or "").strip()
    if not _POSITIONAL_CALL_ID.match(aid):
        return aid
    session_id = str(getattr(session, "harness_session_id", "") or "")
    ordinal_fn = getattr(session, "_current_user_ordinal", None)
    ordinal = ordinal_fn() if callable(ordinal_fn) else None
    return f"{session_id}/u{ordinal if ordinal is not None else '-'}/{aid}"


def _register_standalone_command(session: Any, act: Any, action_id: str) -> Dict[str, Any]:
    command = str(getattr(act, "command", "") or "").strip()
    repo = str(getattr(getattr(session, "config", None), "repo", "") or "")
    action_id = durable_action_id(session, action_id)
    if not command or not action_id:
        raise ValueError("run_command requires a non-empty command and action_id")
    if not repo:
        raise ValueError("No workspace directory (config.repo) is open.")
    register = getattr(session, "_register_command_job", None)
    if not callable(register):
        raise RuntimeError("session does not support durable command registration")
    # Two sessions can have the same call id. The live list has one row for
    # each job id, and a Stop finds only the command that is in the list.
    session_id = str(getattr(session, "harness_session_id", "") or "")
    return register(
        standalone_command_job_id(f"{session_id}\0{action_id}", command),
        command=command,
        action_id=action_id,
        command_fingerprint=command_fingerprint(command),
        command_preview=secret_free_command_preview(command),
        cwd=repo,
        note=str(getattr(act, "note", "") or ""),
        reconcile_action=True,
    )


def launch_registered_command_job(
    session: Any,
    job_id: str,
    command: str,
    cwd: str,
    done: Optional[threading.Event] = None,
) -> bool:
    """Start the daemon thread that executes a registered command job.

    Persists a launch checkpoint *before* the thread (and therefore before any
    child process) can start. Returns False when the job is missing, already
    terminal, or otherwise must not launch — duplicate/late launches never
    reopen settled children.

    Never submits to the provider-swarm pool — command jobs are Marionette-
    owned process work with their own cooperative cancel Event.
    """
    if not claim_command_job_launch(session, job_id):
        return False
    short = str(job_id or "").rsplit("-", 1)[-1] or "cmd"
    def run_owned_command(session: Any, job_id: str, command: str, cwd: str) -> None:
        try:
            _run_registered_command_job(session, job_id, command, cwd)
        finally:
            release_command_job_launch(session, job_id)
            if done is not None:
                done.set()

    try:
        threading.Thread(
            target=run_owned_command,
            args=(session, job_id, command, cwd),
            daemon=True,
            name=f"pmh-cmd-{short}",
        ).start()
    except Exception:
        release_command_job_launch(session, job_id)
        return False
    except BaseException:
        release_command_job_launch(session, job_id)
        raise
    return True


def start_background_run_command(
    session: Any,
    act: Any,
    action_id: str,
) -> Dict[str, Any]:
    """Register a command job before launch; return a durable pending receipt.

    Registration is persisted before the background thread is started so a
    crash/restart after register still leaves a restart-safe row.
    """
    if not is_background_run_command(act):
        raise ValueError("start_background_run_command requires act.background=True")
    command = str(getattr(act, "command", "") or "").strip()
    job = _register_standalone_command(session, act, action_id)
    job_id = job["id"]
    launch_registered_command_job(session, job_id, command, job["cwd"])
    return build_pending_receipt(lookup_command_job(session, job_id) or job)


def register_foreground_command_job(session: Any, act: Any, action_id: str) -> str:
    """Resolve the durable row; dispatch must claim it before execution."""
    return str(_register_standalone_command(session, act, action_id)["id"])


def finish_foreground_command_job(
    session: Any,
    job_id: str,
    ok: bool,
    status: str,
    val: Any,
) -> bool:
    """Map a foreground ``_do_run_command`` outcome onto one terminal receipt."""
    if not job_id:
        return False
    finish = getattr(session, "_finish_command_job", None)
    if not callable(finish):
        return False
    run_status = str(status or "")
    output = ""
    exit_code = -1
    if isinstance(val, dict):
        run_status = str(val.get("status") or status or "")
        output = str(val.get("output") or "")
        try:
            exit_code = int(val.get("exit_code"))
        except (TypeError, ValueError):
            exit_code = -1
    if ok:
        terminal = "truncated" if run_status == "truncated" else ("completed" if exit_code == 0 else "failed")
    elif status == "cancelled" or run_status == "cancelled":
        terminal = "cancelled"
    elif status == "timeout" or run_status == "timeout":
        terminal = "timeout"
    else:
        terminal = "failed"
    finished = bool(finish(
        job_id,
        status=terminal,
        summary=_terminal_summary(terminal, exit_code, output),
        exit_code=exit_code,
        output=output[:_INLINE_OUTPUT_CAP] if output else "",
        run_status=run_status or str(status or ""),
    ))
    mark = getattr(session, "mark_command_job_delivered", None)
    if finished and callable(mark):
        mark(job_id)
    return finished


def _run_registered_command_job(
    session: Any,
    job_id: str,
    command: str,
    cwd: str,
) -> None:
    """Thread body: mark running, execute, persist terminal receipt."""
    # Late/duplicate workers must not reopen a child that already settled.
    existing = lookup_command_job(session, job_id)
    if existing is not None and command_job_recovery_state(existing) == "terminal":
        return

    mark_running = getattr(session, "_mark_command_job_running", None)
    if callable(mark_running):
        mark_running(job_id)
        # mark_running is a no-op when already terminal; re-check before exec.
        existing = lookup_command_job(session, job_id)
        if existing is not None and command_job_recovery_state(existing) == "terminal":
            return

    # Full-auto danger gate: reuse the same classify path as foreground.
    # Background never bypasses the auto command guard. Null-safe like
    # tool_dispatch (act.command or "") — a None command must not
    # AttributeError on .encode and silently skip this gate (fail-open).
    command = command or ""
    if getattr(session, "_auto_mode", False) and getattr(session, "_auto_command_guard", None):
        try:
            from harness.command_policy import guard_destructive_command

            verdict = guard_destructive_command(command)
            cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()
            approved = False
            consume = getattr(session, "consume_command_approval", None)
            if verdict.danger:
                if callable(consume):
                    approved = bool(consume(cmd_hash))
                else:
                    approved_set = getattr(session, "_approved_commands", set())
                    if cmd_hash in approved_set:
                        approved_set.discard(cmd_hash)
                        approved = True
            else:
                approved = True
            if verdict.danger and not approved:
                finish = getattr(session, "_finish_command_job", None)
                if callable(finish):
                    finish(
                        job_id,
                        status="failed",
                        summary=(
                            f"BLOCKED in full-auto: command matches "
                            f"'{verdict.category}' ({verdict.reason})"
                        ),
                        exit_code=-1,
                        output="",
                    )
                return
        except Exception as exc:
            # Never fail-open: an auto-guard error means we cannot
            # determine safety, so treat the command as blocked.
            finish = getattr(session, "_finish_command_job", None)
            if callable(finish):
                finish(
                    job_id,
                    status="failed",
                    summary=f"BLOCKED: auto guard error: {exc}",
                    exit_code=-1,
                    output="",
                )
            return

    cancel_event = None
    cancels = getattr(session, "_local_job_cancels", None)
    if isinstance(cancels, dict):
        cancel_event = cancels.get(job_id)

    # A cancel request that arrives before process launch must not run the
    # command. run_cancellable treats a pre-set Event as stale (edge-triggered
    # against sibling-stream poison), so gate here instead.
    if getattr(session, "_local_job_cancelled", lambda _jid: False)(job_id):
        finish = getattr(session, "_finish_command_job", None)
        if callable(finish):
            finish(
                job_id,
                status="cancelled",
                summary="Cancelled before start",
                exit_code=-1,
                output="",
            )
        return

    from harness import command_live
    from harness.command_policy import background_command_timeout, run_cancellable

    timeout = background_command_timeout()
    live = command_live.register(_new_live_command(
        session, job_id, command, cwd,
        mode=command_live.BACKGROUND, cancel_event=cancel_event, timeout=timeout,
    ))
    output = ""
    exit_code = -1
    run_status = "error"
    try:
        try:
            output, exit_code, run_status = run_cancellable(
                command,
                cwd=cwd,
                timeout=timeout,
                cancel_event=cancel_event,
                live=live,
            )
        except Exception as exc:
            live.finish("failed", -1)
            finish = getattr(session, "_finish_command_job", None)
            if callable(finish):
                finish(
                    job_id,
                    status="failed",
                    summary=f"Command execution error: {exc}",
                    exit_code=-1,
                    output="",
                )
            return
        live.finish(_live_state(run_status, exit_code), exit_code)
        _settle_background_run(session, job_id, output, exit_code, run_status)
    finally:
        try:
            reap_tmp_marionette_worktrees(command)
        except Exception:
            pass


def _live_state(run_status: str, exit_code: Any) -> str:
    """The state word the process list shows for a finished run."""
    if run_status in ("ok", "success", None, ""):
        return "completed" if exit_code == 0 else "failed"
    if run_status in COMMAND_TERMINAL_STATES:
        return str(run_status)
    return "failed"


def _new_live_command(
    session: Any,
    job_id: str,
    command: str,
    cwd: str,
    *,
    mode: str,
    cancel_event: Any,
    timeout: Any,
    background_owner: Any = None,
    background_timeout: Any = None,
) -> Any:
    from harness.command_live import LiveCommand

    row = lookup_command_job(session, job_id) or {}
    return LiveCommand(
        job_id,
        session_id=str(row.get("session_id") or getattr(session, "harness_session_id", "") or ""),
        action_id=str(row.get("action_id") or ""),
        command_preview=str(row.get("command_preview") or secret_free_command_preview(command)),
        note=str(row.get("note") or ""),
        full_command=redact_secret_text(command or ""),
        cwd=cwd,
        mode=mode,
        cancel_event=cancel_event,
        timeout=timeout,
        background_owner=background_owner,
        background_timeout=background_timeout,
    )


def _settle_background_run(
    session: Any,
    job_id: str,
    output: Any,
    exit_code: Any,
    run_status: Any,
) -> None:
    """Persist the one terminal receipt of a run that ended in the background."""
    if run_status in ("success", None, ""):
        run_status = "ok"
    terminal = _live_state(run_status, exit_code)
    # Cooperative cancel may have already terminalized the row.
    if getattr(session, "_local_job_cancelled", lambda _jid: False)(job_id):
        terminal = "cancelled"

    bounded_output, spill_meta = _bound_or_spill_output(
        session,
        job_id,
        output if isinstance(output, str) else str(output or ""),
    )
    finish = getattr(session, "_finish_command_job", None)
    if callable(finish):
        finish(
            job_id,
            status=terminal,
            summary=_terminal_summary(terminal, exit_code, bounded_output),
            exit_code=int(exit_code) if exit_code is not None else -1,
            output=bounded_output,
            spill_uri=spill_meta.get("spill_uri") or "",
            spill_path=spill_meta.get("spill_path") or "",
            output_chars=int(spill_meta.get("output_chars") or len(bounded_output)),
            output_preview=spill_meta.get("output_preview") or "",
            run_status=run_status,
        )


def run_live_foreground(
    session: Any,
    job_id: str,
    *,
    command: str,
    cwd: str,
    timeout: Any,
    cancel_event: Any,
    reap_commands: tuple = (),
) -> tuple:
    """Run a foreground command that the user can move to the background.

    The process runs on its own thread and writes to a ``LiveCommand``. This
    thread waits. Returns ``(result, live)``: ``result`` is the
    ``run_cancellable`` tuple, or None when the command moved to the
    background. After a move the runner thread owns the rest: it persists the
    terminal receipt, releases the launch claim and reaps temp worktrees.
    """
    from harness import command_live
    from harness.command_policy import background_command_timeout, run_cancellable

    cancels = getattr(session, "_local_job_cancels", None)
    job_cancel = cancels.get(job_id) if isinstance(cancels, dict) else None
    live = command_live.register(_new_live_command(
        session, job_id, command, cwd,
        mode=command_live.FOREGROUND,
        cancel_event=cancel_event,
        timeout=timeout,
        background_owner=job_cancel,
        background_timeout=background_command_timeout(),
    ))
    box: Dict[str, Any] = {}

    def body() -> None:
        try:
            box["result"] = run_cancellable(
                command, cwd=cwd, timeout=timeout, cancel_event=cancel_event, live=live,
            )
        except Exception as exc:
            box["result"] = (f"Failed to execute command: {exc}", -1, "error")
        output, exit_code, run_status = box["result"]
        mode = live.finish(_live_state(run_status, exit_code), exit_code)
        if mode != command_live.BACKGROUND:
            return
        try:
            _settle_background_run(session, job_id, output, exit_code, run_status)
        finally:
            release_command_job_launch(session, job_id)
            for cmd in reap_commands:
                try:
                    reap_tmp_marionette_worktrees(cmd)
                except Exception:
                    pass

    short = str(job_id or "").rsplit("-", 1)[-1] or "cmd"
    threading.Thread(target=body, daemon=True, name=f"pmh-fg-{short}").start()
    while True:
        live.changed.wait()
        live.changed.clear()
        if live.mode == command_live.BACKGROUND:
            return None, live
        if live.state != command_live.RUNNING:
            return box["result"], live


def move_command_to_background(job_id: str) -> Dict[str, Any]:
    """Ask a running foreground command to continue as a background job.

    ``job_id`` can also be the action id of the command card.
    """
    from harness import command_live

    live = command_live.find(job_id)
    if live is None:
        return {"ok": False, "error": "not_found"}
    if not live.request_background():
        return {"ok": False, "error": "not_movable", **live.summary()}
    return {"ok": True, **live.summary()}


def backgrounded_receipt(session: Any, job_id: str) -> Dict[str, Any]:
    """The tool result the pilot gets when the user moved its command away."""
    receipt = build_pending_receipt(lookup_command_job(session, job_id) or {"id": job_id})
    if receipt.get("status") in COMMAND_TERMINAL_STATES:
        # The job ended before this receipt: the row has the real end.
        receipt["moved_to_background"] = True
        return receipt
    receipt["status"] = "running"
    receipt["mode"] = "background"
    receipt["moved_to_background"] = True
    receipt["message"] = (
        f"The user moved this command to the background. It still runs as "
        f"job {job_id}. Its output so far is in 'output'. You get the final "
        f"result when the job ends: call wait, or read the job with "
        f"search_state. Do not run the command again."
    )
    return receipt


def _terminal_summary(status: str, exit_code: int, output: str) -> str:
    first = ""
    for line in (output or "").splitlines():
        stripped = line.strip()
        if stripped:
            first = redact_secret_text(stripped)
            break
    if first and len(first) > 80:
        first = first[:77] + "..."
    if status == "completed":
        base = f"exit {exit_code}"
    else:
        base = f"{status} (exit {exit_code})"
    return f"{base} · {first}" if first else f"Command {base}"


def spill_oversized_command_output(
    session: Any,
    result_id: str,
    output: str,
    redact: Callable[[str], str] = redact_secret_text,
) -> Dict[str, Any]:
    """Persist command output above the inline cap; return secret-free metadata.

    Shared by background jobs and the foreground ``run_command`` path so both
    recover oversized output through the same results/spill seam. Keys are
    ``output_chars``, ``spill_uri``, ``spill_path`` and ``output_preview``;
    empty ``spill_uri``/``spill_path`` means nothing was persisted and the
    caller must keep applying its own inline cap.

    What lands on disk is redacted -- the spill file is durable and readable
    long after the turn, so it must never hold raw credentials.
    """
    text = output if isinstance(output, str) else str(output or "")
    meta: Dict[str, Any] = {
        "output_chars": len(text),
        "spill_uri": "",
        "spill_path": "",
        "output_preview": "",
    }
    if len(text) <= _INLINE_OUTPUT_CAP:
        return meta

    persisted = redact(text)
    meta["output_preview"] = _bounded_preview(persisted)

    meta["spill_uri"], meta["spill_path"] = save_result_text(session, result_id, persisted, len(text))
    return meta


def save_result_text(session: Any, result_id: str, persisted: str, chars: int) -> tuple:
    """Write *persisted* to the result store: ``(spill uri, path)``, "" for a part that failed."""
    state_dir = (
        getattr(session, "_state_dir_or_tempdir", None)
        or getattr(session, "state_dir", None)
        or ""
    )
    if not state_dir:
        return "", ""
    session_id = str(getattr(session, "harness_session_id", "") or "")
    try:
        from harness.context_budget import _index_hash, spill_to_disk
        from harness.spill_registry import register_spill, spill_uri

        path = spill_to_disk(persisted, result_id, state_dir, dedupe=False, session_id=session_id)
        uri = spill_uri(session_id, result_id) if session_id else None
        if uri and path:
            register_spill(
                state_dir=state_dir,
                session_id=session_id,
                tool_call_id=result_id,
                path=path,
                chars=chars,
                content_hash=_index_hash(hashlib.sha256(persisted.encode("utf-8")).hexdigest(), session_id),
            )
        return uri or "", path or ""
    except Exception:
        return "", ""


def _hidden_errors(text: str, kept: int) -> str:
    """Error lines between the first and the last ``kept`` characters, as a block."""
    errors = hidden_error_lines(text, kept, len(text) - kept)
    return f"{errors}\n...\n" if errors else ""


def _bounded_preview(text: str) -> str:
    if len(text) <= 4096:
        return text
    errors = _hidden_errors(text, 2048)
    return text[:2048] + "\n...\n" + errors + text[-2048:]


def _bound_or_spill_output(
    session: Any,
    job_id: str,
    output: str,
) -> tuple:
    """Return (inline_or_preview, spill_metadata) for a background job row."""
    text = output if isinstance(output, str) else str(output or "")
    meta = spill_oversized_command_output(session, f"{job_id}-stdout", text, redact_stored_output)
    if len(text) <= _INLINE_OUTPUT_CAP:
        return redact_key_shapes(text), meta
    if meta.get("spill_uri") or meta.get("spill_path"):
        return meta["output_preview"], meta
    # Nothing durable to point at: keep a hard-capped head+tail excerpt only.
    total = len(text)
    text = redact_stored_output(text)
    if len(text) <= 8192:  # A mask made it short: the head and the tail have it all.
        return text, meta
    head = text[:4096]
    tail = text[-4096:]
    return (
        f"{head}\n\n... (middle omitted; {total:,} chars, no spill) ...\n\n"
        f"{_hidden_errors(text, 4096)}{tail}",
        meta,
    )


def project_command_job_fields(job: Dict[str, Any]) -> Dict[str, Any]:
    """Extra fields for API/swarm-live projection of a command job."""
    if not isinstance(job, dict):
        return {}
    if str(job.get("job_kind") or "") != COMMAND_JOB_KIND and str(
        job.get("role") or ""
    ) != COMMAND_JOB_ROLE:
        return {}
    out: Dict[str, Any] = {
        "job_kind": COMMAND_JOB_KIND,
        "action_id": str(job.get("action_id") or ""),
        "command_fingerprint": str(job.get("command_fingerprint") or ""),
        "command_preview": str(job.get("command_preview") or ""),
        "started_at": job.get("started_at") or job.get("created_at"),
        "recovery_state": command_job_recovery_state(job),
    }
    ckpt = job.get("launch_checkpoint")
    if isinstance(ckpt, dict):
        # Secret-free launch fact for reattach / restart recovery UIs.
        out["launch_checkpoint"] = {
            "at": ckpt.get("at"),
            "phase": str(ckpt.get("phase") or ""),
            "running_at": ckpt.get("running_at"),
            "action_id": str(ckpt.get("action_id") or ""),
            "command_fingerprint": str(ckpt.get("command_fingerprint") or ""),
            "batch_id": str(ckpt.get("batch_id") or ""),
        }
    if job.get("terminal_receipt") is not None:
        out["terminal_receipt"] = job.get("terminal_receipt")
    if job.get("spill_uri"):
        out["spill_uri"] = job.get("spill_uri")
    if job.get("output_preview"):
        out["output_preview"] = job.get("output_preview")
    if job.get("exit_code") is not None:
        out["exit_code"] = job.get("exit_code")
    outcome = command_job_outcome(job)
    if outcome["status"] == "unknown":
        out.update(outcome)
        out.pop("exit_code", None)
    # Never project a raw command string — fingerprint + redacted preview only.
    return out
