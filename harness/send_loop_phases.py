from __future__ import annotations

"""Send-loop phase helpers peeled from SendLoopMixin._send_locked_inner.

These were nested closures / inline orchestration blocks inside the turn
kernel — hard to unit-test in isolation. They are mechanical extractions:
same queue/thread contracts, same exception surfaces, same ConvEvent shapes.
Explicit ``session`` / queue / schema args replace closure capture.

Public orchestration stays on SendLoopMixin.send / _send_locked /
_send_locked_inner; this module owns background-thread targets, prefetch
workers, stream-queue drain, per-step usage metering, idle steer/queue
finalization, read-only tool-result assembly, local tool-result assembly,
auto-verify, and small pure helpers the kernel calls. The per-step action
spree lives in ``send_loop_actions``; swarm / implement / parallel /
route_task / memory dispatch lives in ``send_loop_dispatch``.
"""

import inspect
import os
import queue as queue_mod
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from functools import partial
from typing import Any, Dict, Iterator, Optional

from pmharness.bridge import execute_intent
from pmharness.drivers.abort import RequestAbort, abort_request, request_scope
from pmharness.drivers.base import TOOL_ARGUMENT_RUNAWAY_ERROR, known_assistant_phase

from .command_jobs import command_note
from .display_rows import assistant_message_row
from .edit_diff import edit_diff, read_text_for_diff
from .goal_mode import reset_turn_goal_state
from .repeat_tool_reminder import reset_repeat_chain
from .runaway_guard import reset_runaway_state
from .terminal_empty_recovery import reset_terminal_empty_recovery
from .tool_capabilities import plan_mode_blocks
from .local_job_metadata import local_swarm_id
from .log_reconstruction import check_outbound_reconstruction
from .repetition_guard import RepetitionWatch
from .request_snapshot import FrozenRequest
from .pilot import PilotAction, StreamingSayExtractor
from .pilot_guards import (
    record_native_workspace_mutation,
    record_run_command_completion,
)
from .stream_identity import StreamDeltaBatch, normalize_delta_payload
from .stream_performance import (
    STREAM_PERFORMANCE_KEY,
    StreamTimingAccumulator,
    attach_stream_performance,
    call_timed_phase,
)
from .stream_performance_store import (
    StreamPerformanceReceiptStore,
    build_receipt,
    copy_stream_performance,
)
from .terminal_cause import (
    TERMINAL_CONTENT_FILTER,
    TERMINAL_DRIVER_SWAP,
    TERMINAL_EMPTY_LOOP,
    TERMINAL_INCOMPLETE,
    TERMINAL_LENGTH,
    TERMINAL_NATURAL,
    TERMINAL_PROVIDER_EOF,
    TERMINAL_STAGNATION,
    TERMINAL_STEP_CAP,
    TERMINAL_TRANSPORT_ERROR,
    TERMINAL_UNSPECIFIED,
    blocking_terminal_message,
    canonicalize_terminal_cause,
    classify_provider_terminal,
    finalize_stop_cause,
    loop_exit_message,
    provider_tools_are_executable,
)
from .text_clean import clean_say
from .paths import tool_target_path
from .tool_dispatch import _file_tool_write_denial
from .step_meter import begin_turn as begin_meter_turn, note_step_cost
from .cache_drop import begin_turn as begin_cache_drop_turn, drain_events as cache_drop_events
from .cache_drop import observe as observe_cache_drop, turn_drops as cache_drops_of_turn
from .tool_timeout import invoke_do, run_with_tool_deadline
from .workspace_rules_refresh import maybe_refresh_workspace_rules
from .providers import apply_session_output_cap
from .url_safety import sanitize_url_for_display

# job_XXXXXXXXXXXX — same pattern the parallel-dispatch stdout scanner used
# when nested inside _send_locked_inner.
_JOB_ID_RE = re.compile(r"\b(job_[a-fA-F0-9]{12})\b")

# ActionKind string set used by the execute-loop prefetch planner — membership
# stays typed against the pilot contract without living inside the god method.
READ_ONLY_KINDS: frozenset[str] = frozenset({
    "read_file", "list_dir", "search_codegraph", "search_files",
    "web_search", "web_fetch", "read_pdf", "view_image", "lsp",
    "peek_history", "peek_artifact", "job_findings",
})

# Honest composer wait-hint when the provider stream goes quiet mid-turn.
# Stage 1 is a one-shot at 9s; later stages escalate so a 15-minute stall
# is not a single stale "still working" line.
STREAM_IDLE_NOTICE_SEC = 9.0
STREAM_IDLE_ESCALATE_SEC = 60.0
STREAM_IDLE_STUCK_SEC = 300.0
STREAM_IDLE_POLL_SEC = 1.0
STREAM_IDLE_NOTICE_MESSAGE = "Provider still working — stream idle"
STREAM_IDLE_ESCALATE_MESSAGE = "Provider still idle after 1m — stream has not advanced"
STREAM_IDLE_STUCK_MESSAGE = (
    "Provider still idle after 5m — stream is stuck"
)


STREAM_REPETITION_MESSAGE = (
    "Provider output turned into a repetition loop — stream cut"
)


class StreamRepetitionError(RuntimeError):
    """Raised when a streamed answer or reasoning block loops on itself.

    ``run_stream`` stops the provider call and drops the looped text, so it
    does not enter history and start the loop again on the next turn.
    """


class StreamArgumentRunawayError(StreamRepetitionError):
    """The arguments of a streamed tool call turned into a run of whitespace.

    The driver stops the read. The step retries as for a repetition loop.
    """


class StreamIdleStuckError(RuntimeError):
    """Raised when the provider stream produces no frames for STREAM_IDLE_STUCK_SEC.

    Notices at 9s / 1m are informational. At 5m the drain aborts so the turn
    can settle with Continue/Retry instead of hanging on Waiting on <pilot>.
    """

class StreamRateLimitError(RuntimeError):
    """A rate limit cut a stream after it sent output.

    The driver cannot retry it without a second copy of the output, so a
    headless run retries the whole step after a wait.
    """


class StreamTransientError(RuntimeError):
    """A server or connection fault (5xx, overload, reset) cut a stream after
    it sent output. A headless run retries the step after a wait, as for a
    rate limit.
    """


STREAM_LOOP_NUDGE = (
    "Your last reply was cut because it repeated itself. Do not narrate the "
    "next step. Make the next tool call now, or give the final answer."
)

STREAM_ARGUMENT_NUDGE = (
    "Your last tool call was cut because its arguments turned into a run of "
    "blank space. Make the tool call again with complete arguments."
)


def _layout_literal(session: Any, input_id: Any) -> Dict[str, str]:
    """The ``literal`` field of a queued prompt event, for an input with a quote item."""
    try:
        from .input_receipts import input_layout_literal
        literal = input_layout_literal(session, input_id)
    except Exception:
        literal = ''
    return {'literal': literal} if literal else {}


def stream_fault_retry(exc: BaseException) -> Optional[Dict[str, Any]]:
    """How to retry a step whose stream a guard cut, or None for other errors.

    Both guards drop the cut text, so a retry starts from the same history.
    A loop also gets a short nudge, so the retry does not loop the same way.
    """
    if isinstance(exc, StreamArgumentRunawayError):
        return {
            "notice": "The model filled a tool call with blank space. The reply was cut. Retrying the step.",
            "nudge": STREAM_ARGUMENT_NUDGE,
            "reason": "tool_argument_runaway",
        }
    if isinstance(exc, StreamRepetitionError):
        return {
            "notice": "The model started to repeat itself. The reply was cut. Retrying the step.",
            "nudge": STREAM_LOOP_NUDGE,
            "reason": "stream_repetition",
        }
    if isinstance(exc, StreamIdleStuckError):
        return {
            "notice": "The provider stream went silent. Retrying the step.",
            "nudge": None,
            "reason": "stream_idle_stuck",
            "waits": True,
        }
    if isinstance(exc, StreamRateLimitError):
        return {
            "notice": "A provider rate limit cut the reply. Retrying the step.",
            "nudge": None,
            "reason": "stream_rate_limit",
            "waits": True,
        }
    if isinstance(exc, StreamTransientError):
        return {
            "notice": "A provider server or connection fault cut the reply. Retrying the step.",
            "nudge": None,
            "reason": "stream_transient",
            "waits": True,
        }
    return None


class StreamFaultWaits:
    """Wait budget for step retries after a silent or rate-limited stream.

    ``HARNESS_RATE_LIMIT_WAIT_SECONDS`` (``harness exec`` sets 1800) is the
    total wait for one step, with the backoff of ``with_retry``. A retry that
    waits keeps its attempt number. With no budget (interactive sessions),
    a cut stream keeps the fixed attempt limit.
    """

    def __init__(self, budget: Optional[float] = None) -> None:
        from pmharness.drivers.retry import rate_limit_wait_budget

        self.budget = rate_limit_wait_budget() if budget is None else max(0.0, budget)
        self.waited = 0.0
        self.waits = 0
        self._repeat = False

    def attempts(self, limit: int):
        attempt = 0
        while attempt < limit:
            yield attempt
            if self._repeat:
                self._repeat = False
                continue
            attempt += 1

    def take(self, retry_after: Optional[float] = None) -> Optional[float]:
        """Seconds to wait before the next retry, or None when the budget is spent."""
        from pmharness.drivers.retry import rate_limit_wait

        wait = rate_limit_wait(retry_after, self.waits)
        if self.budget <= 0 or self.waited + wait > self.budget:
            return None
        self.waited += wait
        self.waits += 1
        self._repeat = True
        return wait

    def fault(self, resp: Any, step: int) -> Optional[RuntimeError]:
        """The step-retry error for ``resp``, or None.

        A tool call that the driver cut for a run of whitespace always
        retries. For other faults, no budget gives None. After the first step
        of a turn the provider is known to work, so an outage before the first
        part of a reply waits under the budget too.
        """
        if getattr(resp, "error", None) == TOOL_ARGUMENT_RUNAWAY_ERROR:
            return StreamArgumentRunawayError(TOOL_ARGUMENT_RUNAWAY_ERROR)
        return mid_stream_fault(resp, outage=step > 0) if self.budget > 0 else None

    @staticmethod
    def pause(session: Any, seconds: float) -> None:
        cancel = getattr(session, "_cancel", None)
        if cancel is not None and hasattr(cancel, "wait"):
            cancel.wait(seconds)
        else:
            time.sleep(seconds)


def mid_stream_fault(resp: Any, outage: bool = False) -> Optional[RuntimeError]:
    """The step-retry error for a retryable fault that ended a started stream.

    None when the fault is not retryable. None also when the stream did not
    start: ``with_retry`` in the driver owns that case. With ``outage``, a
    server or connection fault before the first part counts too. The driver
    spent its short retries, and the caller knows the provider worked before
    (a network drop or a provider outage in the middle of a long run).
    """
    error = getattr(resp, "error", None)
    meta = getattr(resp, "meta", None) or {}
    if not isinstance(error, str) or not error:
        return None
    started = bool(meta.get("stream_started"))
    if not started and not outage:
        return None
    from pmharness.drivers import error_classifier
    from pmharness.drivers.retry import extract_status

    cls = error_classifier.classify(extract_status(error), error)
    if cls == error_classifier.ErrorClass.RATE_LIMIT and started:
        return StreamRateLimitError(error)
    if cls == error_classifier.ErrorClass.RETRYABLE:
        return StreamTransientError(error)
    return None


def iter_stream_fault_retry(
    session: Any,
    exc: BaseException,
    attempt: int,
    max_attempts: int,
    waits: Optional[StreamFaultWaits] = None,
):
    """Yield a notice and return True when the step must retry after ``exc``.

    Nobody may be there to press Retry (headless exec, schedules), so a cut
    stream retries the step. With a wait budget, a silent or rate-limited
    stream waits and retries until the budget is spent. Else
    ``max_attempts`` bounds it.
    """
    from .conversation import ConvEvent

    fault = stream_fault_retry(exc)
    if fault is None:
        return False
    notice = fault["notice"]
    if fault.get("waits") and waits is not None and waits.budget > 0:
        from pmharness.drivers import error_classifier

        wait = waits.take(error_classifier.parse_retry_after(str(exc)))
        if wait is None:
            return False
        notice = notice.replace("Retrying the step.", f"Retrying the step in {int(wait)}s.")
        yield ConvEvent("notice", {"message": notice, "reason": fault["reason"], "wait_seconds": wait})
        waits.pause(session, wait)
    else:
        if attempt + 1 >= max_attempts:
            return False
        yield ConvEvent("notice", {"message": notice, "reason": fault["reason"]})
    if fault["nudge"]:
        session._history.append({"role": "user", "content": fault["nudge"]})
    return True

LOCAL_ACTION_KINDS: frozenset[str] = frozenset({
    "open_project", "relocate_session", "session_bank", "nested_session",
    "write_file", "edit_file", "hash_edit", "run_command",
    "run_command_batch", "run_ipython", "wait", "todo",
    "search_tools", "search_state", "search_archive", "read_archived_chat",
    "store_scratch", "load_scratch", "list_scratch", "clear_scratch",
    "bind_kernel", "show_kernel", "list_kernel", "clear_kernel",
    "browser_navigate", "browser_snapshot", "browser_click",
    "browser_type", "browser_scroll", "browser_back",
    "browser_get_text", "browser_screenshot", "browser_auth_handoff",
    "browser_tabs", "browser_tab_activate",
    "computer_use",
    "browser_input",
    "query_wiki", "call_mcp", "manage_mcp",
    "request_secret",
    "cancel_job",
})

# Cap for run_command SSE ``output`` so the UI card can show an excerpt without
# dumping unbounded shell stdout into the event stream.
_RUN_COMMAND_UI_OUTPUT_CAP = 4 * 1024


def _yield_task_profile_escalation(session: Any, turn_changed_files: list) -> Iterator[Any]:
    """Best-effort MICRO/STANDARD escalate after a successful write/edit."""
    from .conversation import ConvEvent

    try:
        from .task_transaction import note_files

        session._task_tx = note_files(
            getattr(session, "_task_tx", None), turn_changed_files,
        )
    except Exception:
        pass
    after = list(getattr(session, "_edits_after_command", None) or [])
    session._edits_after_command = list(dict.fromkeys(after + list(turn_changed_files)))
    try:
        uniq = len(dict.fromkeys(turn_changed_files))
        payload = session._maybe_escalate_task_profile(files_touched=uniq)
        if payload:
            yield ConvEvent("task_profile", payload)
    except Exception:
        pass


def begin_turn_task_kernel(session: Any, user_message: str) -> None:
    """Start a compact task transaction and reset per-turn verify flags."""
    try:
        from .task_transaction import new_transaction

        session._task_tx = new_transaction(user_message)
    except Exception:
        session._task_tx = None
    session._turn_ran_command = False
    session._edits_after_command = []
    session._verify_remind_count = 0
    from .todo_reminder import reset_turn_plan_state

    reset_turn_plan_state(session)
    session._turn_user_message = user_message or ""
    session._turn_verification = ""
    try:
        from .pilot_guards import apply_session_pending_swarm_mandate

        apply_session_pending_swarm_mandate(session, user_message)
    except Exception:
        pass


def _note_turn_command(session: Any, verification: str = "") -> None:
    """Mark that this turn ran a command (or auto-verify). Never raises."""
    try:
        session._turn_ran_command = True
        session._edits_after_command = []
        text = (verification or "").strip()
        if not text:
            return
        session._turn_verification = text
        from .task_transaction import note_verification

        session._task_tx = note_verification(
            getattr(session, "_task_tx", None), text,
        )
    except Exception:
        pass


def _command_verification(command: str, run_status: str, exit_code: Any) -> str:
    """Verdict a finished command contributes to the task transaction.

    Only a check (pytest, tsc, npm test...) is verification, and it passes
    only on exit 0. Any other command records no verdict.
    """
    from .todo import is_verify_command

    if not is_verify_command(command):
        return ""
    if run_status != "ok":
        return run_status
    return "pass" if exit_code == 0 else "fail"


def persist_turn_receipt(session: Any, user_message: str = "") -> None:
    """Append a compact JSONL receipt. Best-effort; never raises."""
    try:
        from .task_receipt import (
            append_receipt,
            build_receipt,
            compute_patch_hash,
            git_branch,
            prompt_hash,
        )
        from .task_transaction import as_dict

        cfg = getattr(session, "config", None)
        state_dir = str(
            getattr(cfg, "state_dir", "")
            or getattr(session, "state_dir", "")
            or ""
        )
        if not state_dir:
            return
        txd = as_dict(getattr(session, "_task_tx", None))
        files = list(txd.get("files") or [])
        msg = user_message or getattr(session, "_turn_user_message", "") or ""
        repo = str(getattr(cfg, "repo", "") or "")
        verification = (
            getattr(session, "_turn_verification", "")
            or txd.get("verification")
            or ""
        )
        if getattr(session, "_turn_ran_command", False) and not verification:
            verification = "unknown"
        elif files and not getattr(session, "_turn_ran_command", False) and not verification:
            verification = "skipped"
        model = ""
        adapter = ""
        try:
            model = str(getattr(getattr(session, "pilot", None), "model", "") or "")
        except Exception:
            pass
        try:
            adapter = str(getattr(cfg, "driver", "") or "")
        except Exception:
            pass
        rec = build_receipt(
            task_id=str(getattr(session, "harness_session_id", "") or "") or "turn",
            profile=getattr(session, "_task_profile", "") or "",
            profile_source=getattr(session, "_task_profile_source", "") or "",
            escalated_from=getattr(session, "_task_profile_escalated_from", None),
            model=model,
            adapter=adapter,
            prompt_hash=prompt_hash(msg),
            repo=repo,
            branch=git_branch(repo) if repo else "",
            changed_files=files,
            patch_hash=compute_patch_hash(files),
            verification=verification,
            cache_drops=cache_drops_of_turn(session),
        )
        append_receipt(state_dir, rec)
    except Exception:
        return


def finalize_assistant_turn(
    session: Any,
    *,
    user_message: str,
    step: int,
    swarms: Any,
    turn_prose: list,
    turn_findings: list,
    extra: Optional[dict] = None,
    stop_cause: str = "",
    finish_reason: str = "",
    incomplete_reason: str = "",
) -> Iterator[Any]:
    """Persist a compact receipt, emit assistant_done, then housekeeping."""
    from .conversation import ConvEvent

    persist_turn_receipt(session, user_message)
    yield from cache_drop_events(session)
    cause = finalize_stop_cause(None, loop_cause=stop_cause)
    payload: Dict[str, Any] = {
        "turns": step + 1,
        "swarms": swarms,
        "stop_cause": cause,
    }
    raw_finish = str(finish_reason or "").strip()
    if raw_finish:
        payload["finish_reason"] = raw_finish
    raw_incomplete = str(incomplete_reason or "").strip()
    if raw_incomplete:
        payload["incomplete_reason"] = raw_incomplete
    if extra:
        payload.update(extra)
    mark_latest_receipt_assistant_done(
        session,
        stop_cause=cause,
        finish_reason=raw_finish,
        incomplete_reason=raw_incomplete,
    )
    yield ConvEvent("assistant_done", payload)
    session._submit_housekeeping(
        session._maybe_ingest,
        user_message, list(turn_prose), list(turn_findings),
    )


def classified_finish_kwargs(classified: Any) -> Dict[str, str]:
    """``finish_reason`` / ``incomplete_reason`` for finalize helpers."""
    if classified is None:
        return {"finish_reason": "", "incomplete_reason": ""}
    try:
        return {
            "finish_reason": classified.finish_reason or "",
            "incomplete_reason": classified.incomplete_reason or "",
        }
    except Exception:
        return {"finish_reason": "", "incomplete_reason": ""}


def is_structurally_complete_envelope(resp: Any) -> bool:
    """True when the body is a native JSON envelope (``say`` / ``actions``).

    Bounded compatibility seam for synthetic / native pilots that return a
    complete JSON envelope without provider finish metadata. Production
    network drivers set ``requires_explicit_terminal = True`` and must not
    use this implicit-natural upgrade — they stay fail-closed until the
    driver stamps an explicit finish / stream terminal. Do not infer the
    flag from class names.
    """
    try:
        text = getattr(resp, "text", None) or ""
    except Exception:
        return False
    if not isinstance(text, str) or not text.strip():
        return False
    try:
        from .pilot import _extract_json_object
        obj = _extract_json_object(text)
    except Exception:
        return False
    return isinstance(obj, dict) and (
        "say" in obj or "actions" in obj or "thinking" in obj
    )


def pilot_requires_explicit_terminal(session: Any) -> bool:
    """True when the active pilot must stamp an explicit provider terminal."""
    try:
        return getattr(
            getattr(session, "pilot", None),
            "requires_explicit_terminal",
            False,
        ) is True
    except Exception:
        return False


_NAMED_MODEL_ERROR_CAUSES = frozenset({
    TERMINAL_LENGTH,
    TERMINAL_INCOMPLETE,
    TERMINAL_CONTENT_FILTER,
    TERMINAL_PROVIDER_EOF,
})


def classified_terminal_error_payload(
    session: Any,
    resp: Any,
    classified: Any,
) -> Dict[str, Any]:
    """Structured error ConvEvent data so the frontend maps the cause exactly."""
    raw_error = _response_error_text(resp)
    cause = ""
    try:
        cause = str(getattr(classified, "cause", "") or "")
    except Exception:
        cause = ""
    try:
        if cause in _NAMED_MODEL_ERROR_CAUSES:
            msg = blocking_terminal_message(classified)
        else:
            msg = session._humanize_pilot_error(
                raw_error or blocking_terminal_message(classified)
            )
    except Exception:
        msg = (
            blocking_terminal_message(classified)
            if classified is not None
            else "Provider transport failed before a clean stop."
        )
    payload: Dict[str, Any] = {"error": msg}
    if classified is None:
        return payload
    try:
        if classified.cause:
            payload["terminal_cause"] = classified.cause
        if classified.finish_reason:
            payload["finish_reason"] = classified.finish_reason
        if classified.incomplete_reason:
            payload["incomplete_reason"] = classified.incomplete_reason
        if classified.stream_terminal:
            payload["stream_terminal"] = classified.stream_terminal
    except Exception:
        pass
    return payload


def emit_classified_provider_error(session: Any, resp: Any) -> Iterator[Any]:
    """Classify ``resp.error`` before the generic send-loop early return."""
    from .conversation import ConvEvent

    classified = classify_provider_terminal(resp)
    try:
        session._last_provider_terminal = classified
    except Exception:
        pass
    yield ConvEvent("error", classified_terminal_error_payload(
        session, resp, classified,
    ))


def finalize_blocked_provider_turn(
    session: Any,
    classified: Any,
    *,
    user_message: str,
    step: int,
    swarms: Any,
    turn_prose: list,
    turn_findings: list,
) -> Iterator[Any]:
    """Dirty assistant_done after a blocked provider close. Never pretends natural."""
    yield from finalize_assistant_turn(
        session,
        user_message=user_message,
        step=step,
        swarms=swarms,
        turn_prose=turn_prose,
        turn_findings=turn_findings,
        stop_cause=finalize_stop_cause(classified),
        **classified_finish_kwargs(classified),
    )


def keep_cut_prose(
    session: Any, step_display_start: int, resp: Any = None, *, in_history: bool = True,
) -> None:
    """Keep the reply text that the user saw before a Stop or a provider cut.

    It becomes a chat row and, with ``in_history``, a history message. Without
    them a reload loses the text, and "Continue" asks a pilot that never saw
    its own half reply.
    """
    shown = getattr(session, "_shown_prose", None) or []
    session._shown_prose = []
    text = clean_say("".join(shown)).strip()
    if not text:
        return
    place_step_prose(
        session._display_transcript, assistant_message_row(text), step_display_start, resp,
    )
    if in_history:
        session._history.append({"role": "assistant", "content": text})


def steer_cut_due(session: Any) -> bool:
    due = getattr(session, "steer_cut_due", None)
    return callable(due) and due() is True


def cut_for_steer(session: Any, step_display_start: int, resp: Any = None) -> bool:
    """The user sent a steer now: end this step. What the user saw of the reply stays."""
    if not steer_cut_due(session):
        return False
    if resp is not None:
        record_step_reasoning(session, resp, step_display_start)
    keep_cut_prose(session, step_display_start, resp)
    calls = (getattr(resp, "meta", None) or {}).get("tool_calls") or []
    names = [c.get("function", {}).get("name") for c in calls] or getattr(session, "_hinted_calls", None) or []
    session._hinted_calls = []
    names = list(dict.fromkeys(n for n in names if n))
    if names:
        # Without it the history says "I start the workers" and nothing says that none started.
        session._history.append({"role": "user", "content": (
            f"[harness] The user sent the next message now, so this step ended while you wrote a call "
            f"({', '.join(names)}). The call did not run. Make it again if it is still needed.")})
    return True


def yield_dispatch_failure(
    session: Any, exc: BaseException, step_display_start: int,
) -> Iterator[Any]:
    """End the turn on a provider call that raised and gets no retry."""
    from .conversation import ConvEvent

    # A looped block is noise: it stays out of the chat and out of the history.
    if not isinstance(exc, StreamRepetitionError):
        keep_cut_prose(session, step_display_start)
    # Humanize + redact: never stream raw exception/provider bodies (they can
    # contain URL tokens or key fragments).
    try:
        msg = session._humanize_pilot_error(str(exc))
    except Exception:
        msg = "pilot: transport failed. Try again."
    yield ConvEvent("error", {"error": msg})


def settle_provider_step_terminal(
    session: Any,
    resp: Any,
    *,
    step_display_start: int = 0,
    user_message: str,
    step: int,
    swarms: Any,
    turn_prose: list,
    turn_findings: list,
) -> Iterator[Any]:
    """Classify the provider close; dirty-finalize when the step is blocked."""
    cancel = getattr(session, "_cancel", None)
    if cancel is not None and cancel.is_set():
        cancelled_terminal = classify_provider_terminal(resp)
        executable_tools = provider_tools_are_executable(resp)
        # Preserve a completed tool-call envelope so the action layer can
        # insert interruption results for every unstarted sibling. All other
        # late provider terminals yield to the user's Stop immediately.
        if not (cancelled_terminal.is_intermediate and executable_tools):
            yield from yield_session_interrupted(session, step_display_start)
            return None, True
    if resp and getattr(resp, "error", None):
        keep_cut_prose(
            session, step_display_start, resp,
            in_history=classify_provider_terminal(resp).cause != TERMINAL_CONTENT_FILTER,
        )
        yield from emit_classified_provider_error(session, resp)
        classified = getattr(session, "_last_provider_terminal", None)
        yield from finalize_blocked_provider_turn(
            session,
            classified,
            user_message=user_message,
            step=step,
            swarms=swarms,
            turn_prose=turn_prose,
            turn_findings=turn_findings,
        )
        return classified, True
    classified, blocked = yield from apply_provider_terminal(session, resp)
    if blocked:
        # Text that a safety filter cut can make the next call fail again.
        keep_cut_prose(
            session, step_display_start, resp,
            in_history=classified.cause != TERMINAL_CONTENT_FILTER,
        )
        yield from finalize_blocked_provider_turn(
            session,
            classified,
            user_message=user_message,
            step=step,
            swarms=swarms,
            turn_prose=turn_prose,
            turn_findings=turn_findings,
        )
    return classified, blocked


def _response_error_text(resp: Any) -> str:
    try:
        error = getattr(resp, "error", None)
    except Exception:
        return ""
    if isinstance(error, bool) or error is None:
        return ""
    if isinstance(error, str):
        return error.strip()
    try:
        return str(error).strip()
    except Exception:
        return ""


def native_tools_blocked(
    classified: Any,
    resp: Any,
    tool_calls: Any,
    *,
    is_native: bool,
    has_actions: bool,
) -> bool:
    """True only for an intermediate tool close whose args cannot execute."""
    if not is_native or not has_actions:
        return False
    if classified is None or not classified.is_intermediate:
        return False
    return not provider_tools_are_executable(resp, tool_calls=tool_calls)


def apply_provider_terminal(session: Any, resp: Any) -> Iterator[Any]:
    """Classify the latest provider close and yield an error when blocked.

    Generator return is ``(classified, blocked)``. Intermediate tool-call
    closes are not blocked so parsed actions can still run.
    """
    from .conversation import ConvEvent

    classified = classify_provider_terminal(resp)
    if (
        classified.cause == TERMINAL_UNSPECIFIED
        and not classified.has_provider_signal
        and not _response_error_text(resp)
    ):
        if (
            is_structurally_complete_envelope(resp)
            and not pilot_requires_explicit_terminal(session)
        ):
            classified = classified._replace(
                cause=TERMINAL_NATURAL,
                is_affirmative_natural=True,
                blocks_clean_finalize=False,
            )
        else:
            try:
                text = getattr(resp, "text", None) or ""
            except Exception:
                text = ""
            if not str(text).strip():
                # Empty synthetic/stream body is not a provider close.
                try:
                    session._last_provider_terminal = classified
                except Exception:
                    pass
                return classified, False
    try:
        session._last_provider_terminal = classified
    except Exception:
        pass
    if not classified.blocks_clean_finalize or classified.is_intermediate:
        return classified, False
    yield ConvEvent(
        "error",
        classified_terminal_error_payload(session, resp, classified),
    )
    return classified, True


def emit_stagnation_halt(
    session: Any,
    *,
    last_classified: Any,
    user_message: str,
    step: int,
    swarms: Any,
    turn_prose: list,
    turn_findings: list,
) -> Iterator[Any]:
    """Emit the stagnation auto-halt notice and close the turn."""
    from .conversation import ConvEvent

    halt_msg = loop_exit_message(TERMINAL_STAGNATION)
    yield ConvEvent("notice", {"message": halt_msg, "kind": "stagnation"})
    yield ConvEvent("message", {"role": "assistant", "text": halt_msg})
    session._display_transcript.append({
        "type": "message", "role": "assistant", "text": halt_msg,
    })
    yield from finalize_assistant_turn(
        session, user_message=user_message, step=step,
        swarms=swarms, turn_prose=turn_prose,
        turn_findings=turn_findings,
        extra={"stagnation_halt": True},
        stop_cause=TERMINAL_STAGNATION,
        **classified_finish_kwargs(last_classified),
    )


# The last step under the step cap asks for a closing account, so the turn
# does not end on a bare limit line (idea from Hermes Agent 89e2ffee50, MIT).
# The tools stay in the request (one cache-matched call) and any tool call in
# the reply is dropped.
STEP_LIMIT_SUMMARY_NUDGE = (
    "(system) This is the last step for this message: the step limit is reached. "
    "Do not call tools. Tell the user in plain text what you found and changed, "
    "what is not done or not checked, and the next step. The user can say "
    "continue to give you more steps."
)


def begin_step_limit_close(session: Any, step: int, max_steps: int, synthesis_active: bool) -> bool:
    """True on the last step under a step cap. It then puts the nudge into history."""
    if not 0 < step == max_steps - 1 or synthesis_active:
        return False
    session._history.append({"role": "user", "content": STEP_LIMIT_SUMMARY_NUDGE})
    return True


def emit_loop_exit_close(
    session: Any,
    *,
    loop_exit_cause: Any,
    last_classified: Any,
    user_message: str,
    step: int,
    swarms: Any,
    turn_prose: list,
    turn_findings: list,
) -> Iterator[Any]:
    """Post-loop close: empty-loop, driver-swap, or true step cap."""
    from .conversation import ConvEvent

    if loop_exit_cause not in (TERMINAL_EMPTY_LOOP, TERMINAL_DRIVER_SWAP):
        loop_exit_cause = TERMINAL_STEP_CAP
    limit_msg = loop_exit_message(loop_exit_cause)
    yield ConvEvent("message", {"role": "assistant", "text": limit_msg})
    session._display_transcript.append({
        "type": "message", "role": "assistant", "text": limit_msg,
    })
    yield from finalize_assistant_turn(
        session, user_message=user_message, step=step, swarms=swarms,
        turn_prose=turn_prose, turn_findings=turn_findings,
        stop_cause=loop_exit_cause,
        **classified_finish_kwargs(last_classified),
    )


def maybe_soft_verify_nudge(session: Any) -> Iterator[Any]:
    """Remind-then-escalate unverified MICRO/STANDARD edits. True = continue."""
    from .conversation import ConvEvent

    try:
        from .task_transaction import as_dict
        from .tool_requirement import SoftToolRequirement, verifiable_files

        txd = as_dict(getattr(session, "_task_tx", None))
        files = verifiable_files(txd.get("files") or [])
        profile = getattr(session, "_task_profile", "") or ""
        # A command checks only the edits made before it ran.
        after = verifiable_files(getattr(session, "_edits_after_command", None) or [])
        ran_before = bool(getattr(session, "_turn_ran_command", False))
        ran = ran_before and not after
        count = int(getattr(session, "_verify_remind_count", 0) or 0)
        nfiles = len(files)
        if SoftToolRequirement.should_remind_verify(profile, nfiles, ran, count):
            session._history.append({
                "role": "user",
                "content": SoftToolRequirement.remind_message(after if ran_before else ()),
            })
            session._verify_remind_count = count + 1
            return True
        if SoftToolRequirement.should_escalate_unverified(
            profile, nfiles, ran, count,
        ):
            try:
                payload = session._maybe_escalate_task_profile(
                    files_touched=nfiles,
                )
            except Exception:
                payload = None
            if payload:
                yield ConvEvent("task_profile", payload)
            session._turn_verification = "unverified"
        return False
    except Exception:
        return False


def _truncate_run_command_ui_output(
    output: str, cap: int = _RUN_COMMAND_UI_OUTPUT_CAP,
) -> str:
    """Head+tail excerpt for the investigation Run card (not model history)."""
    text = output if isinstance(output, str) else str(output or "")
    if len(text) <= cap:
        return text
    head_len = cap // 2
    tail_len = cap - head_len
    omitted = len(text) - cap
    marker = (
        f"\n... [truncated {omitted} chars of {len(text)}-char output "
        f"-- middle elided for UI] ...\n"
    )
    return text[:head_len] + marker + text[-tail_len:]


def _run_command_artifact_headline(
    exit_code: int, output: str, status: str = "ok",
) -> str:
    """Compact card headline: prefer ``exit N · <first line>`` when output exists.

    Non-ok statuses (cancelled/timeout/truncated/error) lead so a cancelled or
    timed-out command cannot be mistaken for a successful validation.
    """
    first_line = ""
    for line in (output or "").splitlines():
        stripped = line.strip()
        if stripped:
            first_line = stripped
            break
    if status and status not in ("ok", "success"):
        prefix = status
    else:
        prefix = f"exit {exit_code}"
    if first_line:
        if len(first_line) > 80:
            first_line = first_line[:77] + "..."
        return f"{prefix} · {first_line}"
    if status and status not in ("ok", "success"):
        return f"Command {status} (exit {exit_code})"
    return f"Command exited with {exit_code}"


def _with_command_footer(history_text: str, payload: Dict[str, Any]) -> str:
    """Append cwd / recovery-hint / spill footer lines to model-visible history.

    Keep execution metadata after the command status and process output.
    """
    footer = []
    cwd = payload.get("cwd")
    if cwd:
        footer.append(f"[cwd: {cwd}]")
    if payload.get("spill_uri"):
        footer.append(
            f"[full output ({payload.get('output_chars')} chars) saved to "
            f"{payload['spill_uri']}; read_file works on that URI]"
        )
    if payload.get("hint"):
        footer.append(f"[hint: {payload['hint']}]")
    if not footer:
        return history_text
    return history_text + "\n" + "\n".join(footer)


def pilot_accepts_session_id(pilot_method: Any) -> bool:
    """True when the driver method declares session_id or accepts **kwargs."""
    try:
        params = inspect.signature(pilot_method).parameters
    except Exception:
        return False
    if "session_id" in params:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def maybe_attach_pilot_session_id(
    kwargs: Dict[str, Any],
    pilot_method: Any,
    harness_session_id: Optional[str],
) -> None:
    """Attach Marionette chat session id for provider prompt-cache affinity."""
    sid = (harness_session_id or "").strip()
    if not sid or not pilot_accepts_session_id(pilot_method):
        return
    kwargs["session_id"] = sid


def _finish_and_attach_timing(acc: Any, resp: Any) -> None:
    """Mark provider-call return and merge a snapshot. Never raises.

    This is request dispatch → provider return, not drain terminal.
    Malformed ``tokens_out`` must not drop the rest of the receipt or
    raise into the stream/send hot path. Billing still reads ``tokens_out``
    from the response itself.
    """
    if acc is None:
        return
    try:
        acc.finish()
    except Exception:
        pass
    try:
        tokens_out = getattr(resp, "tokens_out", 0)
    except Exception:
        tokens_out = 0
    try:
        attach_stream_performance(resp, acc.snapshot(tokens_out=tokens_out))
    except Exception:
        return


_PROVIDER_DISPATCH_INVOKED_ATTR = "_provider_dispatch_invoked"


def _clear_provider_dispatch_invoked(session: Any) -> None:
    try:
        setattr(session, _PROVIDER_DISPATCH_INVOKED_ATTR, False)
    except Exception:
        return


def _mark_provider_dispatch_invoked(session: Any) -> None:
    try:
        setattr(session, _PROVIDER_DISPATCH_INVOKED_ATTR, True)
    except Exception:
        return


def _provider_dispatch_was_invoked(session: Any) -> bool:
    try:
        return bool(getattr(session, _PROVIDER_DISPATCH_INVOKED_ATTR, False))
    except Exception:
        return False


def _freeze_chat_request(session: Any, tools: Any, system: str, *, stream: bool) -> FrozenRequest:
    session._last_log_reconstruction = {
        "ok": False, "status": "error", "reason": "capture_incomplete",
        "scope": "normalized_driver_inputs", "wire_status": "unverified",
    }
    pilot = session.pilot
    method = pilot.chat_stream if stream else pilot.chat
    kwargs = {"tools": tools, "system": system}
    maybe_attach_pilot_session_id(
        kwargs, method, getattr(session, "harness_session_id", None),
    )
    return FrozenRequest.capture(
        method, session._messages_for_provider(), kwargs, getattr(pilot, "model", None),
    )


def _attach_request_receipt(resp: Any, receipt: dict) -> None:
    try:
        if isinstance(resp.meta, dict):
            resp.meta["request_integrity"] = dict(receipt)
    except Exception:
        pass


def _recover_transport_timeout(session: Any, resp: Any, request: FrozenRequest) -> Any:
    from pmharness.drivers.base import DriverResponse
    from pmharness.drivers.retry import (
        is_transport_timeout, merge_recovery_response,
        recovery_response_is_authoritative, single_attempt,
    )

    cancel = getattr(session, "_cancel", None)
    if (cancel is not None and cancel.is_set()) or not is_transport_timeout(resp):
        return resp
    # Native agent pilots own execution inside the request and cannot replay safely.
    if callable(getattr(session.pilot, "apply_host_mode", None)):
        return resp
    chat = request.recovery_method
    if not callable(chat):
        return resp
    outbound, kwargs = request.materialize()
    # Replay the frozen inputs silently. No action has been dispatched yet.
    params = inspect.signature(chat).parameters
    if "max_attempts" in params:
        kwargs["max_attempts"] = 1
    try:
        with single_attempt():
            retry = chat(outbound, **kwargs)
    except Exception as exc:
        retry = DriverResponse(text="", error=repr(exc))
    authoritative = recovery_response_is_authoritative(retry)
    return merge_recovery_response(
        resp, retry, recovered=not retry.error, prefer_retry=authoritative,
    )


@contextmanager
def stoppable_request(session: Any) -> Iterator[Any]:
    """Scope of requests that Stop can end (``conversation.cancel``)."""
    abort = RequestAbort()
    scopes = session.__dict__.setdefault("_stop_scopes", set())
    scopes.add(abort)
    try:
        # After the add: a Stop from now on finds the scope, an older one is read here.
        cancel = getattr(session, "_cancel", None)
        if (cancel is not None and cancel.is_set()) or steer_cut_due(session):
            abort.abort()
        with request_scope(abort):
            yield abort
    finally:
        scopes.discard(abort)


# These actions wait for a server in the thread of the turn. Work that goes on
# after a Stop (background jobs, workers) must not run in the scope of a turn.
WAITS_FOR_A_SERVER = frozenset({"web_search", "web_fetch", "read_pdf", "query_wiki", "call_mcp", "manage_mcp"})


def stoppable_steps(session: Any, steps: Iterator[Any]) -> Iterator[Any]:
    """Run the generator *steps* so that Stop ends a request inside of it.

    The scope is a context variable, and a generator shares its context with
    its caller. So the scope is open only while *steps* works, not at a yield.
    """
    try:
        while True:
            with stoppable_request(session):
                try:
                    event = next(steps)
                except StopIteration as end:
                    return end.value
            yield event
    finally:
        steps.close()


def dispatch_sync_pilot_chat(
    session: Any,
    tools_schema: Any,
    sys_prompt: str,
    *,
    accumulator: Any = None,
) -> Any:
    """Freeze normalized inputs once, then dispatch an isolated materialization."""
    request = _freeze_chat_request(session, tools_schema, sys_prompt, stream=False)
    outbound, chat_kwargs = request.materialize()
    if accumulator is not None:
        try:
            accumulator.mark_request_start()
        except Exception:
            pass
    check_outbound_reconstruction(session, outbound, request=request, request_kwargs=chat_kwargs)
    receipt = dict(session._last_log_reconstruction)
    params = inspect.signature(request.method).parameters
    cancel = getattr(session, "_cancel", None)
    if "is_cancelled" in params and cancel is not None:
        chat_kwargs["is_cancelled"] = cancel.is_set
    _mark_provider_dispatch_invoked(session)
    try:
        with stoppable_request(session):
            try:
                resp = request.method(outbound, **chat_kwargs)
            except TimeoutError as exc:
                from pmharness.drivers.base import DriverResponse
                resp = DriverResponse(text="", error=repr(exc), meta={"stream_terminal": "error"})
            resp = _recover_transport_timeout(session, resp, request)
    finally:
        receipt.update(request.wire_receipt())
        session._last_log_reconstruction = dict(receipt)
    _attach_request_receipt(resp, receipt)
    _finish_and_attach_timing(accumulator, resp)
    return resp


def run_stream(
    session: Any,
    q: Any,
    tools_schema: Any,
    sys_prompt: str,
    *,
    clock: Any = None,
    accumulator: Any = None,
    request: Optional[FrozenRequest] = None,
) -> None:
    """Background target: pilot.chat_stream → queue (delta/reasoning/tool_hint/wait/done/error).

    Best-effort ``stream_performance`` timing is merged onto the terminal
    DriverResponse.meta. Queue event shapes and order are unchanged.
    ``clock`` is a monotonic callable for deterministic tests.
    ``accumulator`` is an optional send-thread pre-request clock; when omitted
    this function constructs its own so standalone tests keep working.
    The send thread normally supplies a frozen request; direct callers capture
    here. Request-start excludes capture and includes the boundary comparison.
    """
    try:
        acc = accumulator
        if acc is None:
            try:
                acc = StreamTimingAccumulator(clock=clock)
            except Exception:
                acc = None
        # Stream-thread close of send-thread thread_start (no-op if unopened).
        if acc is not None:
            try:
                acc.end_phase("thread_start")
            except Exception:
                pass

        visible_parts = []
        watches: dict = {}
        looped: list = []

        def _loops(channel: str, text: str) -> bool:
            if looped:
                return True
            watch = watches.setdefault(channel, RepetitionWatch())
            if watch.feed(text):
                looped.append(channel)
                q.put(("error", StreamRepetitionError(STREAM_REPETITION_MESSAGE)))
                # The rest of a looped reply is of no use, and it costs money.
                abort_request()
                return True
            return False

        def _on_delta(delta: Any) -> None:
            text, meta = normalize_delta_payload(delta)
            if _loops(str(meta.get("channel") or "answer"), text):
                return
            visible_parts.append(text)
            if acc is not None:
                try:
                    acc.note("delta", delta)
                except Exception:
                    pass
            q.put(("delta", delta))

        def _on_reasoning(delta: Any) -> None:
            if _loops("reasoning", normalize_delta_payload(delta)[0]):
                return
            if acc is not None:
                try:
                    acc.note("reasoning", delta)
                except Exception:
                    pass
            q.put(("reasoning", delta))

        if request is None:
            request = _freeze_chat_request(session, tools_schema, sys_prompt, stream=True)
        outbound, input_kwargs = request.materialize()
        kwargs = {
            **input_kwargs,
            "on_delta": _on_delta,
            "on_reasoning_delta": _on_reasoning,
            "on_tool_hint": lambda name: q.put(("tool_hint", name)),
        }
        try:
            params = inspect.signature(request.method).parameters
        except Exception:
            params = {}
        if "on_wait_notice" in params:
            kwargs["on_wait_notice"] = (
                lambda msg: q.put(("wait", msg))
            )
        if "on_stream_item_done" in params:
            kwargs["on_stream_item_done"] = (
                lambda payload: q.put(("item_done", payload))
            )
        if acc is not None:
            try:
                acc.mark_request_start()
            except Exception:
                pass
        check_outbound_reconstruction(session, outbound, request=request, request_kwargs=input_kwargs)
        receipt = dict(session._last_log_reconstruction)
        _mark_provider_dispatch_invoked(session)
        try:
            with stoppable_request(session) as abort:
                if "is_cancelled" in params:
                    # The next send clears the flag of the session. The state of
                    # this request stays.
                    cancel = getattr(session, "_cancel", None)
                    kwargs["is_cancelled"] = (
                        lambda: bool(looped) or abort.aborted
                        or (cancel is not None and cancel.is_set())
                    )
                try:
                    r = request.method(outbound, **kwargs)
                except TimeoutError as exc:
                    from pmharness.drivers.base import DriverResponse
                    r = DriverResponse(
                        text="".join(visible_parts), error=repr(exc),
                        meta={"stream_terminal": "error", "stream_started": bool(visible_parts)},
                    )
                r = _recover_transport_timeout(session, r, request)
        finally:
            receipt.update(request.wire_receipt())
            session._last_log_reconstruction = dict(receipt)
        if looped:
            return
        _attach_request_receipt(r, receipt)
        _finish_and_attach_timing(acc, r)
        q.put(("done", r))
    except Exception as ex:
        if not looped:
            q.put(("error", ex))


SYNC_COMPLETE_WIRE_MODE = "sync_complete"
SYNC_COMPLETE_FINISH_REASON = "completed"

_EXPLICIT_COMPLETE_FINISH_KEYS = (
    "finish_reason",
    "stop_reason",
    "finishReason",
    "stream_terminal",
    "incomplete_reason",
)


def stamp_sync_complete_terminal(resp: Any) -> Any:
    """Authoritative application terminal for a successful ``complete()`` return.

    Used only at the synchronous ``complete()`` dispatch seam. Never invents a
    natural close when ``resp.error`` is set or explicit finish metadata is
    already present. ``chat`` / ``chat_stream`` must keep fail-closed provider
    rules unchanged.
    """
    if resp is None:
        return resp
    try:
        error = getattr(resp, "error", None)
    except Exception:
        return resp
    if isinstance(error, bool):
        error = None
    if isinstance(error, str) and not error.strip():
        error = None
    if error:
        return resp
    try:
        meta = getattr(resp, "meta", None)
    except Exception:
        meta = None
    if not isinstance(meta, dict):
        meta = {}
        try:
            resp.meta = meta
        except Exception:
            return resp
    has_explicit = False
    for key in _EXPLICIT_COMPLETE_FINISH_KEYS:
        raw = meta.get(key)
        if isinstance(raw, str) and raw.strip():
            has_explicit = True
            break
        if raw is not None and not isinstance(raw, (str, bool)) and str(raw).strip():
            has_explicit = True
            break
    if not _receipt_meta_label(meta, "wire_mode"):
        meta["wire_mode"] = SYNC_COMPLETE_WIRE_MODE
    if not has_explicit:
        meta["finish_reason"] = SYNC_COMPLETE_FINISH_REASON
    return resp


def dispatch_pilot_provider_call(
    session: Any,
    *,
    plan: bool,
    sys_prompt: str,
    prompt: str,
    synthesis_nudge_active: bool,
    accumulator: Any = None,
) -> Iterator[Any]:
    """Apply host mode and dispatch chat_stream / chat / complete.

    Generator return is ``(streamed_prose, resp)``. The stream path yields the
    same ``drain_stream_queue`` ConvEvents as the former inline kernel.
    ``thread_start`` is opened on the send thread and closed on the stream
    thread; request-start is marked immediately before the provider call.
    """
    # Some providers discard system rows in messages. Deliver the active host
    # control via the existing system parameter while preserving its history role.
    history = getattr(session, "_history", ()) or ()
    if history and history[-1].get("source") == "goal_mode":
        sys_prompt += "\n\n" + history[-1]["content"]
    session._open_steps = set()  # The model works now: each step before this call is over.
    # An image over the provider limit fails every later turn (HTTP 400) and
    # survives compaction in a pinned request row. Fit it before each call.
    try:
        from .image_fit import fit_history_images
        if fit_history_images(history):
            session._invalidate_ctx_cache()
    except Exception as exc:
        from .diag import note as _diag_note
        _diag_note("send_loop.fit_history_images", exc)
    _clear_provider_dispatch_invoked(session)
    try:
        session._last_provider_request_at = time.monotonic()
    except Exception:
        pass
    try:
        apply_session_output_cap(session)
    except Exception:
        pass
    try:
        session._step_tools_schema = None
    except Exception:
        pass
    # Cursor CLI/ACP: Autopilot → agent tools; Marionette Plan → ask.
    # Env HARNESS_CURSOR_CLI_MODE still wins inside apply_host_mode.
    _apply_mode = getattr(session.pilot, "apply_host_mode", None)
    if callable(_apply_mode):
        try:
            _apply_mode(plan=plan)
        except Exception:
            pass
    if hasattr(session.pilot, "chat"):
        from .send_loop import _build_step_tools
        tools_schema = call_timed_phase(
            accumulator,
            "prompt_tools",
            _build_step_tools,
            synthesis_nudge_active,
            session._build_visible_tools_schema,
        )
        try:
            session._step_tools_schema = tools_schema
        except Exception:
            pass
        is_interactive = not getattr(session.config, "no_delegation", False)
        # Gate on an EXPLICIT capability flag (is True) + a callable chat_stream.
        # Using `is True` avoids MagicMock test pilots (which fabricate any attr as a
        # truthy Mock) wrongly entering the streaming branch.
        _can_stream = (
            getattr(session.pilot, "supports_streaming", False) is True
            and callable(getattr(session.pilot, "chat_stream", None))
        )
        if is_interactive and _can_stream:
            request = _freeze_chat_request(session, tools_schema, sys_prompt, stream=True)
            q = queue_mod.Queue()
            t = threading.Thread(
                target=copy_context().run,
                args=(run_stream, session, q, tools_schema, sys_prompt),
                kwargs={"accumulator": accumulator, "request": request},
                daemon=True,
            )
            if accumulator is not None:
                try:
                    accumulator.begin_phase("thread_start")
                except Exception:
                    pass
            try:
                t.start()
            except Exception:
                if accumulator is not None:
                    try:
                        accumulator.end_phase("thread_start")
                    except Exception:
                        pass
                raise
            session._shown_prose = []
            session._hinted_calls = []
            return (yield from drain_stream_queue(
                q, accumulator=accumulator, shown=session._shown_prose, hinted=session._hinted_calls,
            ))
        resp = dispatch_sync_pilot_chat(
            session, tools_schema, sys_prompt, accumulator=accumulator,
        )
        return "", resp

    # Same affinity helper as chat — only when complete() declares session_id.
    # Compaction summarizers call complete() directly without this attach.
    pilot = session.pilot
    complete_method = pilot.complete
    complete_kwargs: dict = {"system": sys_prompt}
    maybe_attach_pilot_session_id(
        complete_kwargs,
        complete_method,
        getattr(session, "harness_session_id", None),
    )
    session._last_log_reconstruction = {
        "ok": False, "status": "error", "reason": "capture_incomplete",
        "scope": "normalized_driver_inputs", "wire_status": "unverified",
    }
    request = FrozenRequest.capture(
        complete_method, prompt, complete_kwargs, getattr(pilot, "model", None),
    )
    prompt, complete_kwargs = request.materialize()
    if accumulator is not None:
        try:
            accumulator.mark_request_start()
        except Exception:
            pass
    _mark_provider_dispatch_invoked(session)
    check_outbound_reconstruction(session, prompt, request=request, request_kwargs=complete_kwargs)
    receipt = dict(session._last_log_reconstruction)
    resp = request.method(prompt, **complete_kwargs)
    _attach_request_receipt(resp, receipt)
    stamp_sync_complete_terminal(resp)
    _finish_and_attach_timing(accumulator, resp)
    return "", resp


def run_prefetch(
    session: Any,
    idx_and_act: tuple[int, PilotAction],
) -> tuple[int, Any]:
    """ThreadPool map worker for read-only parallel prefetch before action dispatch."""
    idx, act = idx_and_act
    kind = act.kind
    try:
        if kind == "read_file":
            return idx, session._do_read_file(act)
        elif kind == "list_dir":
            return idx, session._do_list_dir(act)
        elif kind == "search_codegraph":
            return idx, invoke_do(session, act, lambda: session._do_search_codegraph(act))
        elif kind == "search_files":
            return idx, invoke_do(session, act, lambda: session._do_search_files(act))
        elif kind == "web_search":
            with stoppable_request(session):
                return idx, invoke_do(session, act, lambda: session._do_web_search(act))
        elif kind == "web_fetch":
            with stoppable_request(session):
                return idx, invoke_do(session, act, lambda: session._do_web_fetch(act))
        elif kind == "read_pdf":
            with stoppable_request(session):
                return idx, invoke_do(session, act, lambda: session._do_read_pdf(act))
        elif kind == "view_image":
            return idx, session._do_view_image(act)
        elif kind == "lsp":
            return idx, session._do_lsp(act)
        elif kind == "peek_history":
            return idx, session._do_peek_history(act)
        elif kind == "peek_artifact":
            return idx, session._do_peek_artifact(act)
        elif kind == "job_findings":
            return idx, session._do_job_findings(act)
    except Exception as exc:
        return idx, (False, "exception", str(exc))
    return idx, (False, "exception", f"Unknown prefetch kind {kind}")


def run_parallel_prefetch(
    session: Any,
    prefetch_targets: list[tuple[int, PilotAction]],
) -> dict[int, Any]:
    """Run read-only prefetch in a thread pool when ≥2 targets are pending.

    Returns an empty dict when fewer than two targets are given (caller executes
    those serially at dispatch time) — same threshold the kernel used inline.
    """
    if len(prefetch_targets) < 2:
        return {}
    prefetch: dict[int, Any] = {}
    max_workers = min(8, len(prefetch_targets))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = executor.map(
            partial(run_prefetch, session), prefetch_targets
        )
        for idx, res in results:
            prefetch[idx] = res
    return prefetch


def stream_swarm(
    session: Any,
    intent: Any,
    delta_q: Any,
    dispatch_id: str = "",
    worker_mode: Any = None,
    state_dir: str = "",
    sealed: bool = False,
) -> None:
    """Background target: execute_intent with on_delta → delta_q (delta/done/error).

    The intent's validated subject repo wins over the session workspace so an
    explicit ``run_swarm(repo=...)`` audit reads that checkout instead of the
    open project. Passed per call, never via the process-global env pointer.

    ``worker_mode`` is the explicit tool-call override (subprocess/inline/daemon).
    Omit it so execute_intent keeps the product inline default for LLM adapters.

    ``state_dir`` is the PM store (default: the session state dir). A sealed
    swarm passes its own store and gets no tracker association: readers
    resolve an association against the session store only.
    """
    try:
        from .repo_resolve import resolve_effective_repo
        _raw_repo = (
            (getattr(intent, "repo", None) or "").strip()
            or (session.config.repo or "").strip()
        )
        _cwd = resolve_effective_repo(_raw_repo) if _raw_repo else None
        r = execute_intent(
            intent,
            state_dir=state_dir or session.state_dir,
            session_id=session.harness_session_id or "",
            dispatch_id=dispatch_id,
            cwd=_cwd,
            repo=_cwd,
            worker_mode=worker_mode,
            sealed=sealed,
            on_job_created=None if sealed else lambda association: session._associate_local_job_with_pm(
                local_swarm_id(dispatch_id), association,
            ),
            on_delta=lambda wid, kind, text: delta_q.put(
                ("delta", (wid, kind, text))
            ),
        )
        delta_q.put(("done", r))
    except Exception as ex:  # noqa: BLE001 - surfaced by caller
        delta_q.put(("error", ex))


def read_stdout_thread(p_info: dict) -> None:
    """Drain a subprocess stdout pipe; capture job_id when it appears."""
    try:
        for line in p_info["proc"].stdout:
            p_info["lines"].append(line)
            if not p_info["job_id"]:
                m = _JOB_ID_RE.search(line)
                if m:
                    p_info["job_id"] = m.group(1)
    except Exception:
        pass


def action_display_goal(act: PilotAction) -> Any:
    """Resolve the UI/transcript goal label for an action — pure, no side effects."""
    act_goal = act.goal
    if act.kind == "relocate_session":
        _rs = act.arguments or {}
        act_goal = (
            (act.path or "").strip()
            or (act.repo or "").strip()
            or (_rs.get("workspace_root") or _rs.get("path") or _rs.get("repo") or "")
            or "(workspace root)"
        )
    elif act.kind in (
        "read_file", "write_file", "edit_file", "hash_edit",
        "list_dir", "view_image", "open_project",
    ):
        act_goal = act.path or "(workspace root)"
    elif act.kind == "run_command":
        act_goal = act.command
    elif act.kind == "run_ipython":
        code = (act.content or "").strip()
        act_goal = code[:80] + ("…" if len(code) > 80 else "")
    elif act.kind == "run_command_batch":
        cmds = list(getattr(act, "commands", None) or [])
        act_goal = f"command batch ({len(cmds)} commands)"
    elif act.kind == "lsp":
        _a = act.arguments or {}
        act_goal = _a.get("mode") or "lsp"
    elif act.kind == "call_mcp":
        act_goal = act.tool
    elif act.kind == "manage_mcp":
        _m = act.arguments or {}
        act_goal = f"{_m.get('action') or 'list'} {_m.get('name') or ''}".strip()
    elif act.kind == "web_search":
        act_goal = act.query
    elif act.kind == "web_fetch":
        act_goal = sanitize_url_for_display(act.url) if act.url else act.url
    elif act.kind == "read_pdf":
        target = act.path or act.url
        if target and str(target).lower().startswith(("http://", "https://")):
            act_goal = sanitize_url_for_display(str(target))
        else:
            act_goal = target
    elif act.kind == "search_codegraph":
        act_goal = act.query
    elif act.kind == "search_files":
        act_goal = act.query
    elif act.kind == "todo":
        _t = act.arguments or {}
        act_goal = _t.get("op") or _t.get("task") or _t.get("phase") or "todo"
    elif act.kind == "search_state":
        act_goal = act.query
    elif act.kind == "search_archive":
        act_goal = act.query
    elif act.kind == "read_archived_chat":
        act_goal = act.path or (act.arguments or {}).get("chat_id") or ""
    elif act.kind == "session_bank":
        act_goal = str((act.arguments or {}).get("session_id") or act.query or "list")
    elif act.kind == "nested_session":
        _n = act.arguments or {}
        act_goal = " ".join(str(v) for v in (_n.get("action") or "list", _n.get("name") or "") if v)
    elif act.kind == "peek_artifact":
        _p = act.arguments or {}
        act_goal = (
            (act.path or "").strip()
            or (act.url or "").strip()
            or str(_p.get("uri") or _p.get("path") or _p.get("url") or "").strip()
            or (
                f"{_p.get('job_id') or ''}/{_p.get('artifact_id') or ''}".strip("/")
                if (_p.get("job_id") or _p.get("artifact_id"))
                else ""
            )
        )
        if act_goal.lower().startswith(("http://", "https://")):
            act_goal = sanitize_url_for_display(act_goal)
    elif act.kind in ("job_findings", "cancel_job"):
        _p = act.arguments or {}
        act_goal = str(_p.get("job_id") or act.path or act.goal or "").strip()
    elif act.kind == "search_tools":
        act_goal = act.query or ",".join(act.arguments.get("activate") or [])
    elif act.kind == "query_wiki":
        act_goal = str(act.arguments.get("question") or "")
    elif act.kind.startswith("browser_"):
        _b = act.arguments or {}
        act_goal = sanitize_url_for_display(_b.get("url")) or _b.get("ref") or _b.get("direction") or act.kind
    return act_goal


def record_step_reasoning(session: Any, resp: Any, step_display_start: int) -> None:
    """Keep a step's streamed reasoning as a Thought row in the display.

    The row goes where the step started, ahead of its prose and of tool rows
    that Cursor-native tools persist mid-stream. Hydrate then shows the same
    Thought rows the live stream painted.
    """
    meta = getattr(resp, "meta", None)
    if not isinstance(meta, dict):
        return
    text = str(meta.get("streamed_reasoning") or "")
    if not text.strip():
        return
    row: Dict[str, Any] = {"type": "thinking", "text": text}
    duration_ms = meta.get("reasoning_duration_ms")
    if isinstance(duration_ms, int) and duration_ms >= 0:
        row["duration_ms"] = duration_ms
    display = session._display_transcript
    display.insert(min(max(step_display_start, 0), len(display)), row)


def place_step_prose(display: list, row: dict, step_display_start: int, resp: Any) -> None:
    """Store a step's prose row where it streamed.

    A host tool hint with a call id stores its card while the step still
    streams, and that tool runs after the prose. So the row goes ahead of
    those cards: at the step start, after the step's Thought row. Cursor-native
    tools ran before the prose streamed, so there the row goes at the end.
    """
    meta = getattr(resp, "meta", None)
    if isinstance(meta, dict) and (meta.get("cursor_cli") is True or meta.get("cursor_acp") is True):
        display.append(row)
        return
    at = min(max(step_display_start, 0), len(display))
    if at < len(display) and isinstance(display[at], dict) and display[at].get("type") == "thinking":
        at += 1
    display.insert(at, row)


def promote_trailing_reasoning_to_say(
    *,
    say_text: str,
    streamed_reasoning: str = "",
    stream_ended_on_reasoning: bool = False,
    meta_reasoning: str = "",
) -> str:
    """Promote thought-channel readout into assistant prose when needed.

    Cursor CLI/ACP (notably Grok) often leaves the final summary only in
    ``agent_thought_chunk`` / thinking events after tools. Live UI paints
    that as REASONING; without a follow-up ``message`` the turn feels
    unfinished. Promote when:

    - say is empty and we have accumulated reasoning, or
    - the stream ended on reasoning and that text is substantially longer
      than a short pre-tool say (typical "Found X. Looking up…" preamble).

    Returns the text to emit as an extra/final assistant message, or "".
    Never invents content — only reuses what the driver already streamed.
    """
    reasoning = (streamed_reasoning or meta_reasoning or "").strip()
    if not reasoning:
        return ""
    say = (say_text or "").strip()
    if not say:
        return reasoning
    if not stream_ended_on_reasoning:
        return ""
    if reasoning == say:
        return ""
    # Short pre-tool narration + long post-tool thought readout.
    if len(reasoning) < max(120, len(say) * 2):
        return ""
    # Say already embeds most of the reasoning (driver duplicated channels).
    if say in reasoning and len(say) >= int(len(reasoning) * 0.6):
        return ""
    if reasoning in say:
        return ""
    return reasoning


def resolve_emit_say_texts(
    *,
    cleaned_say_text: str,
    resp: Any,
    turn_thinking: str = "",
    display: Optional[list] = None,
    step_display_start: int = 0,
) -> tuple[str, str, str]:
    """Apply commentary fail-close and optional reasoning promotion.

    Returns ``(cleaned_say_text, commentary_history_text, promoted_say)``.

    When ``assistant_phase`` is commentary, the text gets no ``message``
    event (it streamed live as a progress message) and trailing reasoning is
    never promoted into a say bubble. The text goes to history and, as a
    ``progress`` row, to ``display``, so a reload shows it where it streamed.
    Empty final_answer still wins upstream; analysis is never promoted by
    ``promote_trailing_reasoning_to_say``.
    """
    commentary_history_text = ""
    resp_phase = known_assistant_phase(
        getattr(resp, "assistant_phase", None),
    )
    if resp_phase == "commentary":
        commentary_history_text, cleaned_say_text = cleaned_say_text, ""
        if commentary_history_text and display is not None:
            row = assistant_message_row(commentary_history_text, channel="progress")
            place_step_prose(display, row, step_display_start, resp)
    resp_meta = getattr(resp, "meta", None) or {}
    if not isinstance(resp_meta, dict):
        resp_meta = {}
    # Cursor thought-channel terminals may be the only readout. OpenAI-compat
    # DeepSeek often dumps the same finale into reasoning and then dies
    # without a say bubble -- promote only substantial reasoning so short
    # private CoT stays private.
    is_cursor_transport = (
        resp_meta.get("cursor_cli") is True
        or resp_meta.get("cursor_acp") is True
    )
    promoted_say = ""
    if not resp_meta.get("tool_calls"):
        promoted_say = promote_trailing_reasoning_to_say(
            say_text=cleaned_say_text,
            streamed_reasoning=str(resp_meta.get("streamed_reasoning") or ""),
            stream_ended_on_reasoning=bool(
                resp_meta.get("stream_ended_on_reasoning")
            ),
            meta_reasoning=str(
                resp_meta.get("reasoning") or turn_thinking or ""
            ),
        )
        if (
            promoted_say
            and not is_cursor_transport
            and len(promoted_say.strip()) < 120
        ):
            promoted_say = ""
    if resp_phase == "commentary":
        promoted_say = ""
    if promoted_say:
        promoted_say = clean_say(promoted_say) or promoted_say
    return cleaned_say_text, commentary_history_text, promoted_say


def _emit_batched_delta(
    batch: StreamDeltaBatch,
    *,
    event_kind: str,
    default_channel: str,
) -> Optional[Any]:
    """Flush a pending batch into a ConvEvent, or None when empty."""
    from .conversation import ConvEvent

    payload = batch.flush()
    if not payload:
        return None
    text = payload.get("text") or ""
    if not text:
        return None
    data: Dict[str, Any] = {"text": text}
    if event_kind == "thinking":
        data["delta"] = True
    for key in ("stream_id", "output_index", "channel"):
        if key in payload and payload[key] is not None:
            data[key] = payload[key]
    if "channel" not in data and default_channel:
        data["channel"] = default_channel
    return ConvEvent(event_kind, data)  # type: ignore[arg-type]


def drain_stream_queue(
    q: Any, accumulator: Any = None, shown: Optional[list] = None, hinted: Optional[list] = None,
) -> Iterator[Any]:
    """Consume a ``run_stream`` queue and yield ConvEvents until done/error.

    On success, generator return value is ``(streamed_prose, resp)``. On
    transport failure the queued exception is re-raised (same as the former
    inline loop). Lazy-imports ConvEvent to avoid an import cycle with
    conversation → send_loop → send_loop_phases.

    Accumulated reasoning is stashed on ``resp.meta`` (when present) as
    ``streamed_reasoning`` / ``stream_ended_on_reasoning`` so the send loop
    can promote a thought-only finale into an assistant message.

    Same-(channel, stream_id) deltas are batched (~16ms / 80 chars) before
    becoming SSE frames so word-sized tokens cannot exhaust the replay ring.
    Each new contentful (channel, stream_id) answer/reasoning identity yields
    its first frame immediately so perceived TTFT is not gated on the batch
    timeout; later same-identity deltas still coalesce. Progress stays on
    the batch path. Identities without stream_id stay on the immediate
    legacy path (no batching). Barriers (item done, tool hint, channel
    change, terminal) always flush first.

    ``shown`` receives each piece of answer prose as it streams, so the caller
    still has what the user saw when the stream raises.

    When ``accumulator`` is provided, the first cleaned-answer instant is
    marked at the say-extractor boundary (backend event-ready, not paint)
    and merged key-wise onto ``resp.meta`` at terminal.
    """
    from .conversation import ConvEvent

    # The model streams a raw JSON envelope ({"say": "...", "actions": [...]}).
    # Extract just the human-facing `say` prose incrementally so it renders
    # token-by-token — instead of streaming ugly JSON then dumping the parsed
    # prose all at once. streamed_prose tracks what we showed so the final
    # `message` can skip re-emitting it. Reasoning + tool-name hints paint
    # live so a long GLM/OR "thinking" wait is not a blank spinner.
    say_extractor = StreamingSayExtractor()
    streamed_prose: list[str] = [] if shown is None else shown
    streamed_reasoning: list[str] = []
    reasoning_clock: dict[str, float] = {}
    last_content_kind = ""  # "prose" | "reasoning"
    answer_batch = StreamDeltaBatch()
    progress_batch = StreamDeltaBatch()
    reasoning_batch = StreamDeltaBatch()
    first_frames_emitted = set()
    last_queue_activity = time.monotonic()
    stream_idle_stage = 0

    def _note_queue_activity():
        nonlocal last_queue_activity, stream_idle_stage
        last_queue_activity = time.monotonic()
        stream_idle_stage = 0

    def _maybe_emit_stream_idle_notice():
        nonlocal stream_idle_stage
        idle_for = time.monotonic() - last_queue_activity
        if idle_for >= STREAM_IDLE_STUCK_SEC and stream_idle_stage < 3:
            stream_idle_stage = 3
            return ConvEvent("notice", {
                "message": STREAM_IDLE_STUCK_MESSAGE,
                "kind": "wait",
                "stream_idle_stuck": True,
            })
        if idle_for >= STREAM_IDLE_ESCALATE_SEC and stream_idle_stage < 2:
            stream_idle_stage = 2
            return ConvEvent("notice", {
                "message": STREAM_IDLE_ESCALATE_MESSAGE,
                "kind": "wait",
            })
        if idle_for >= STREAM_IDLE_NOTICE_SEC and stream_idle_stage < 1:
            stream_idle_stage = 1
            return ConvEvent("notice", {
                "message": STREAM_IDLE_NOTICE_MESSAGE,
                "kind": "wait",
            })
        return None

    def _flush_all():
        for bat, ek, ch in (
            (progress_batch, "message_delta", "progress"),
            (answer_batch, "message_delta", "answer"),
            (reasoning_batch, "thinking", "reasoning"),
        ):
            ev = _emit_batched_delta(bat, event_kind=ek, default_channel=ch)
            if ev is not None:
                yield ev

    def _flush_others(own):
        # A channel change is a barrier: text that arrived earlier on another
        # channel leaves first, so the client paints frames in arrival order.
        for bat, ek, ch in (
            (progress_batch, "message_delta", "progress"),
            (answer_batch, "message_delta", "answer"),
            (reasoning_batch, "thinking", "reasoning"),
        ):
            if bat is own:
                continue
            ev = _emit_batched_delta(bat, event_kind=ek, default_channel=ch)
            if ev is not None:
                yield ev

    def _flush_overdue():
        now = time.monotonic()
        for bat, ek, ch in (
            (progress_batch, "message_delta", "progress"),
            (answer_batch, "message_delta", "answer"),
            (reasoning_batch, "thinking", "reasoning"),
        ):
            if bat.overdue(now):
                ev = _emit_batched_delta(bat, event_kind=ek, default_channel=ch)
                if ev is not None:
                    yield ev

    def _mark_visible_answer() -> None:
        if accumulator is None:
            return
        try:
            mark = getattr(accumulator, "mark_first_visible_answer", None)
            if callable(mark):
                mark()
        except Exception:
            return

    def _emit_push_or_first_frame(
        batch,
        flushed,
        *,
        event_kind,
        default_channel,
        stream_id,
    ):
        """Yield a threshold/identity flush, then this identity's first frame.

        First-frame is per (channel, stream_id), not once per channel for
        the whole drain. A later stream_id (post-tool narration, dual
        output) gets its own immediate first frame; later same-identity
        deltas still batch.
        """
        if flushed:
            data = dict(flushed)
            data.setdefault("channel", default_channel)
            if event_kind == "thinking":
                data["delta"] = True
            yield ConvEvent(event_kind, data)
            flushed_sid = str(flushed.get("stream_id") or "").strip()
            first_frames_emitted.add((default_channel, flushed_sid))
        if not batch.pending:
            return
        identity = (default_channel, stream_id)
        if identity in first_frames_emitted:
            return
        ev = _emit_batched_delta(
            batch, event_kind=event_kind, default_channel=default_channel,
        )
        if ev is not None:
            first_frames_emitted.add(identity)
            yield ev

    def _handle_assistant_delta(val: Any):
        nonlocal last_content_kind
        text, meta = normalize_delta_payload(val)
        if not text:
            return
        channel = str(meta.get("channel") or "answer").strip().lower()
        if channel == "progress":
            # Visible progress must not enter the JSON say extractor — a leading
            # commentary stream would force BARE mode and break later envelopes.
            last_content_kind = "prose"
            sid = str(meta.get("stream_id") or "").strip()
            if not sid:
                # No identity → no batching (legacy / crumb path).
                for ev in _flush_all():
                    yield ev
                data = {"text": text, "channel": "progress"}
                yield ConvEvent("message_delta", data)
                return
            for ev in _flush_others(progress_batch):
                yield ev
            flushed = progress_batch.push(
                text, meta, default_channel="progress",
            )
            if flushed:
                data = dict(flushed)
                data.setdefault("channel", "progress")
                yield ConvEvent("message_delta", data)
            return
        # Answer / legacy plain deltas: extract say prose when JSON-shaped.
        clean = say_extractor.feed(text)
        if not clean:
            return
        _mark_visible_answer()
        streamed_prose.append(clean)
        last_content_kind = "prose"
        ans_meta = dict(meta)
        ans_meta["channel"] = "answer"
        # Identity-less deltas (most providers) batch under ("answer", "") like
        # identified ones; one frame per token filled the 512-frame replay
        # ring in seconds. The payload carries no stream_id, so the renderer
        # keeps its legacy path; the first frame still goes out at once.
        sid = str(ans_meta.get("stream_id") or "").strip()
        for ev in _flush_others(answer_batch):
            yield ev
        flushed = answer_batch.push(clean, ans_meta, default_channel="answer")
        for ev in _emit_push_or_first_frame(
            answer_batch,
            flushed,
            event_kind="message_delta",
            default_channel="answer",
            stream_id=sid,
        ):
            yield ev

    def _handle_reasoning_delta(val: Any):
        nonlocal last_content_kind
        text, meta = normalize_delta_payload(val)
        if not text:
            return
        streamed_reasoning.append(text)
        now = time.monotonic()
        reasoning_clock.setdefault("start", now)
        reasoning_clock["end"] = now
        last_content_kind = "reasoning"
        r_meta = dict(meta)
        r_meta["channel"] = "reasoning"
        sid = str(r_meta.get("stream_id") or "").strip()
        for ev in _flush_others(reasoning_batch):
            yield ev
        flushed = reasoning_batch.push(
            text, r_meta, default_channel="reasoning",
        )
        for ev in _emit_push_or_first_frame(
            reasoning_batch,
            flushed,
            event_kind="thinking",
            default_channel="reasoning",
            stream_id=sid,
        ):
            yield ev

    while True:
        # Prefer a short wait when a batch is open so time thresholds can fire
        # without needing another inbound token.
        has_pending = (
            answer_batch.pending
            or progress_batch.pending
            or reasoning_batch.pending
        )
        try:
            if has_pending:
                kind, val = q.get(timeout=0.01)
            else:
                kind, val = q.get(timeout=STREAM_IDLE_POLL_SEC)
        except queue_mod.Empty:
            for ev in _flush_overdue():
                yield ev
            # If still pending after overdue check, force-flush on idle.
            if (
                answer_batch.pending
                or progress_batch.pending
                or reasoning_batch.pending
            ):
                for ev in _flush_all():
                    yield ev
            idle_notice = _maybe_emit_stream_idle_notice()
            if idle_notice is not None:
                yield idle_notice
                if idle_notice.data.get("stream_idle_stuck"):
                    raise StreamIdleStuckError(STREAM_IDLE_STUCK_MESSAGE)
            continue

        _note_queue_activity()
        if kind == "delta":
            for ev in _handle_assistant_delta(val):
                yield ev
            for ev in _flush_overdue():
                yield ev
        elif kind == "reasoning":
            for ev in _handle_reasoning_delta(val):
                yield ev
            for ev in _flush_overdue():
                yield ev
        elif kind == "item_done":
            for ev in _flush_all():
                yield ev
            text, meta = normalize_delta_payload(val if val is not None else {})
            sid = meta.get("stream_id")
            if not sid and isinstance(val, dict):
                sid = val.get("stream_id")
            if not sid and isinstance(val, str) and val.strip():
                sid = val.strip()
            if sid:
                yield ConvEvent("stream_item_done", {"stream_id": str(sid)})
        elif kind == "tool_hint":
            # Drivers may pass a plain name or a structured
            # {name, goal, id, status} payload (Cursor ACP / stream-json).
            # Bare "tool" used to paint "Investigating · tool tool" in the fold.
            for ev in _flush_all():
                yield ev
            # A status comes from a CLI that runs its tools itself: that call did run.
            if hinted is not None and not (isinstance(val, dict) and val.get("status")):
                hinted.append(str((val.get("name") if isinstance(val, dict) else val) or "").strip())
            if isinstance(val, dict):
                name = str(val.get("name") or "").strip()
                if name or val.get("id"):
                    data = {
                        "name": name or "tool_call",
                    }
                    goal = val.get("goal")
                    if goal:
                        data["goal"] = str(goal)
                    note = command_note(val.get("note"))
                    if note:
                        data["note"] = note
                    call_id = val.get("id")
                    if call_id:
                        data["id"] = str(call_id)
                    status = val.get("status")
                    if status:
                        data["status"] = str(status)
                    yield ConvEvent("tool_prep", data)
            elif val:
                yield ConvEvent("tool_prep", {"name": str(val)})
        elif kind == "wait":
            if val:
                # Hermes-style live status for long Codex incomplete
                # continuations / reconnects.
                yield ConvEvent("notice", {
                    "message": str(val),
                    "kind": "wait",
                })
        elif kind == "done":
            for ev in _flush_all():
                yield ev
            # OpenAI-compat / llama-cpp never fire on_stream_item_done, so
            # thinking + assistant bubbles stay streaming:true until a
            # terminal. Empty stream_id seals every open surface.
            yield ConvEvent("stream_item_done", {})
            reasoning = "".join(streamed_reasoning)
            if reasoning:
                meta = getattr(val, "meta", None)
                if not isinstance(meta, dict):
                    meta = {}
                    try:
                        val.meta = meta
                    except Exception:
                        meta = None
                if isinstance(meta, dict):
                    meta["streamed_reasoning"] = reasoning
                    meta["reasoning_duration_ms"] = int(
                        (reasoning_clock["end"] - reasoning_clock["start"]) * 1000
                    )
                    meta["stream_ended_on_reasoning"] = (
                        last_content_kind == "reasoning"
                    )
                    # Fill meta.reasoning when the driver omitted it (Cursor ACP/CLI).
                    if not str(meta.get("reasoning") or "").strip():
                        meta["reasoning"] = reasoning
            if accumulator is not None:
                try:
                    mark_backend = getattr(accumulator, "mark_backend_ready", None)
                    if callable(mark_backend):
                        mark_backend()
                except Exception:
                    pass
                try:
                    tokens_out = getattr(val, "tokens_out", 0)
                except Exception:
                    tokens_out = 0
                try:
                    attach_stream_performance(
                        val, accumulator.snapshot(tokens_out=tokens_out),
                    )
                except Exception:
                    pass
            return "".join(streamed_prose), val
        elif kind == "error":
            for ev in _flush_all():
                yield ev
            raise val


# Receipts stay success only for a clean natural / executable-tool close.
# Incomplete, length, filter, EOF, unspecified, and transport closes are errors
# even when DriverResponse.error is left unset.
_RECEIPT_ERROR_CAUSES = frozenset({
    TERMINAL_INCOMPLETE,
    TERMINAL_LENGTH,
    TERMINAL_CONTENT_FILTER,
    TERMINAL_PROVIDER_EOF,
    TERMINAL_UNSPECIFIED,
    TERMINAL_TRANSPORT_ERROR,
})


def classify_provider_receipt_status(resp: Any) -> str:
    """Map a driver response to a receipt terminal status. Never raises.

    Status follows the normalized terminal cause, not only ``resp.error``.
    Old v1 receipts that omit ``terminal_cause`` still read via
    ``sanitize_receipt``.
    """
    try:
        error = getattr(resp, "error", None) if resp is not None else None
        if error:
            from pmharness.drivers import error_classifier
            err_cls = error_classifier.classify(None, error)
            if err_cls == error_classifier.ErrorClass.CONTEXT_OVERFLOW:
                return "context_overflow"
        classified = classify_provider_terminal(resp)
        if classified.cause in _RECEIPT_ERROR_CAUSES:
            return "error"
        if classified.cause == TERMINAL_INCOMPLETE:
            return "error"
        meta = getattr(resp, "meta", None) if resp is not None else None
        if isinstance(meta, dict):
            incomplete_tools = meta.get("incomplete_tool_calls")
            if isinstance(incomplete_tools, list) and incomplete_tools:
                return "error"
            raw_tools = meta.get("tool_calls")
            if isinstance(raw_tools, list) and raw_tools and not classified.allows_tool_execution:
                return "error"
        if error:
            return "error"
        if classified.blocks_clean_finalize and not classified.is_intermediate:
            return "error"
        return "success"
    except Exception:
        return "error"


def _receipt_model_label(session: Any, resp: Any, driver: str) -> str:
    meta = getattr(resp, "meta", None) if resp is not None else None
    if isinstance(meta, dict):
        raw = meta.get("model")
        if isinstance(raw, str):
            text = raw.strip()
            if text and len(text) <= 128 and "\n" not in text and "\x00" not in text:
                return text
    if "/" in driver:
        return driver.rsplit("/", 1)[-1]
    return driver


def _receipt_meta_label(meta: Any, key: str) -> str:
    if not isinstance(meta, dict):
        return ""
    raw = meta.get(key)
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or "\n" in text or "\x00" in text or len(text) > 128:
        return ""
    return text


def _receipt_requested_output_cap(session: Any, meta: Dict[str, Any]) -> Any:
    for key in (
        "requested_output_cap", "max_output_tokens", "max_tokens",
        "maxOutputTokens",
    ):
        if key in meta:
            value = meta.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
    try:
        cap = getattr(getattr(session, "pilot", None), "max_tokens", None)
        if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0:
            return cap
    except Exception:
        pass
    return None


def _receipt_terminal_kwargs(session: Any, resp: Any, status: Any = None) -> Dict[str, Any]:
    """Sanitized provider-terminal fields for a stream receipt. Never raises."""
    try:
        classified = classify_provider_terminal(resp)
        if resp is None and str(status or "").strip().lower() == "error":
            classified = classify_provider_terminal(error="transport failed")
        meta = getattr(resp, "meta", None) if resp is not None else None
        if not isinstance(meta, dict):
            meta = {}
        out: Dict[str, Any] = {}
        if classified.cause:
            out["terminal_cause"] = classified.cause
        if classified.finish_reason:
            out["finish_reason"] = classified.finish_reason
        if classified.incomplete_reason:
            out["incomplete_reason"] = classified.incomplete_reason
        api_mode = _receipt_meta_label(meta, "api_mode") or _receipt_meta_label(
            meta, "wire_mode",
        )
        if api_mode:
            out["api_mode"] = api_mode
        if classified.stream_terminal:
            out["stream_terminal"] = classified.stream_terminal
            out["last_provider_event"] = classified.stream_terminal
        last_event = _receipt_meta_label(meta, "last_provider_event")
        if last_event:
            out["last_provider_event"] = last_event
        if "stream_started" in meta and isinstance(meta.get("stream_started"), bool):
            out["stream_started"] = meta["stream_started"]
        elif classified.has_provider_signal and classified.stream_terminal:
            out["stream_started"] = True
        malformed = meta.get("malformed_sse_chunks")
        if isinstance(malformed, int) and not isinstance(malformed, bool) and malformed >= 0:
            out["malformed_chunk_count"] = malformed
        cap = _receipt_requested_output_cap(session, meta)
        if cap is not None:
            out["requested_output_cap"] = cap
        wire = _receipt_meta_label(meta, "wire_mode")
        if not wire:
            if classified.stream_terminal or meta.get("stream_started") is True:
                wire = "stream"
            elif classified.has_provider_signal:
                wire = "sync"
        if wire:
            out["wire_mode"] = wire
        out["assistant_done_emitted"] = False
        return out
    except Exception:
        return {}


def mark_latest_receipt_assistant_done(
    session: Any,
    *,
    stop_cause: str = "",
    finish_reason: str = "",
    incomplete_reason: str = "",
) -> None:
    """Patch the newest sidecar receipt after assistant_done. Never raises."""
    try:
        sid = str(getattr(session, "harness_session_id", "") or "").strip()
        state_dir = str(getattr(session, "state_dir", "") or "").strip()
        if not sid or not state_dir:
            return
        fields: Dict[str, Any] = {"assistant_done_emitted": True}
        cause = canonicalize_terminal_cause(stop_cause)
        if cause:
            fields["terminal_cause"] = cause
        if finish_reason:
            fields["finish_reason"] = finish_reason
        if incomplete_reason:
            fields["incomplete_reason"] = incomplete_reason
        StreamPerformanceReceiptStore(state_dir).patch_latest_receipt(sid, **fields)
    except Exception:
        return


def yield_session_interrupted(
    session: Any, step_display_start: Optional[int] = None,
) -> Iterator[Any]:
    """Stop unwind: keep ``interrupted`` for old tests, also emit assistant_done.

    ``step_display_start``: the Stop cut a reply, so its text stays.
    """
    from .conversation import ConvEvent

    if step_display_start is not None:
        keep_cut_prose(session, step_display_start)

    yield ConvEvent("interrupted", {"reason": "session interrupted"})
    try:
        mark_latest_receipt_assistant_done(session, stop_cause="cancelled")
    except Exception:
        pass
    yield ConvEvent("assistant_done", {"stop_cause": "cancelled"})


def _receipt_identity_kwargs(resp: Any, driver: str) -> Dict[str, Any]:
    """Pull provider identity, omitted controls, and token totals off a response."""
    meta = getattr(resp, "meta", None) if resp is not None else None
    if not isinstance(meta, dict):
        meta = {}
    requested = _receipt_meta_label(meta, "requested_model")
    if not requested and ":" in driver:
        requested = driver.split(":", 1)[-1].strip()
    served = _receipt_meta_label(meta, "served_model")
    identity = _receipt_meta_label(meta, "identity_status").lower()
    token_basis = _receipt_meta_label(meta, "token_basis").lower()
    out: Dict[str, Any] = {}
    if requested:
        out["requested_model"] = requested
    if served:
        out["served_model"] = served
    if identity:
        out["identity_status"] = identity
    if token_basis:
        out["token_basis"] = token_basis
    elif meta.get("raw_usage") or served or requested:
        out["token_basis"] = (
            "provider" if isinstance(meta.get("raw_usage"), dict) else "unknown"
        )
    if resp is not None:
        for attr, key in (("tokens_in", "tokens_in"), ("tokens_out", "tokens_out")):
            value = getattr(resp, attr, None)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                out[key] = value
    for key in ("cache_read_tokens", "cache_write_tokens"):
        if key in meta:
            value = meta.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                out[key] = value
    omitted_controls = meta.get("omitted_provider_controls")
    if isinstance(omitted_controls, list):
        out["omitted_provider_controls"] = omitted_controls
    return out


def record_provider_stream_receipt(
    session: Any,
    resp: Any = None,
    *,
    provider_step: Any = 0,
    provider_attempt: Any = 0,
    status: Any = None,
    stream_performance: Any = None,
) -> None:
    """Copy one terminal snapshot into the durable sidecar. Never raises.

    Reads ``resp.meta['stream_performance']`` unless ``stream_performance``
    is supplied. Does not mutate ``resp.meta``, does not store the
    accumulator, and does not change ConvEvents, billing, prompt, retry,
    or response flow on sink failure. Missing session id or state_dir
    skips the write. ``resp`` may be omitted when ``status`` is given
    (invoked-dispatch error path).
    """
    try:
        sid = str(getattr(session, "harness_session_id", "") or "").strip()
        state_dir = str(getattr(session, "state_dir", "") or "").strip()
        if not sid or not state_dir:
            return
        if stream_performance is None:
            if resp is None and status is None:
                return
            meta = getattr(resp, "meta", None) if resp is not None else None
            raw_perf = None
            if isinstance(meta, dict):
                raw_perf = meta.get(STREAM_PERFORMANCE_KEY)
            perf = copy_stream_performance(raw_perf)
        else:
            perf = copy_stream_performance(stream_performance)
        if status is None:
            if resp is None:
                return
            status = classify_provider_receipt_status(resp)
        user_ordinal = None
        try:
            user_ordinal = session._current_user_ordinal()
        except Exception:
            user_ordinal = None
        turn_index = 0
        if user_ordinal is not None:
            try:
                turn_index = int(user_ordinal) + 1
            except (TypeError, ValueError):
                turn_index = 0
        driver = ""
        try:
            driver = str(getattr(getattr(session, "config", None), "driver", "") or "")
        except Exception:
            driver = ""
        receipt = build_receipt(
            session_id=sid,
            stream_performance=perf,
            turn_index=turn_index,
            user_ordinal=user_ordinal,
            provider_step=provider_step,
            provider_attempt=provider_attempt,
            driver=driver,
            model=_receipt_model_label(session, resp, driver),
            status=status,
            **_receipt_identity_kwargs(resp, driver),
            **_receipt_terminal_kwargs(session, resp, status),
        )
        StreamPerformanceReceiptStore(state_dir).record(sid, receipt)
    except Exception:
        return


def _snapshot_accumulator_for_receipt(accumulator: Any) -> Any:
    """Best-effort terminal snapshot. Empty when timing evidence is unavailable."""
    if accumulator is None:
        return {}
    try:
        finish = getattr(accumulator, "finish", None)
        if callable(finish):
            finish()
    except Exception:
        pass
    try:
        snap = accumulator.snapshot()
    except Exception:
        return {}
    return snap if isinstance(snap, dict) else {}


def record_provider_dispatch_error_receipt(
    session: Any,
    accumulator: Any = None,
    *,
    provider_step: Any = 0,
    provider_attempt: Any = 0,
) -> None:
    """One terminal status=error receipt after an invoked provider raise.

    Skips when the provider method was never invoked. Empty
    ``stream_performance`` is allowed; a safe accumulator snapshot is
    copied when available. Never raises. Does not meter or mutate
    prompt / history / display.
    """
    try:
        if not _provider_dispatch_was_invoked(session):
            return
        record_provider_stream_receipt(
            session,
            None,
            provider_step=provider_step,
            provider_attempt=provider_attempt,
            status="error",
            stream_performance=_snapshot_accumulator_for_receipt(accumulator),
        )
    except Exception:
        return


def account_provider_attempt(
    session: Any,
    resp: Any,
    prompt: str,
    *,
    provider_step: Any = 0,
    provider_attempt: Any = 0,
) -> None:
    """Persist the sidecar receipt, then meter.

    Receipt is written after dispatch has attached terminal timing and
    before ``meter_pilot_step`` can raise, so a malformed ``tokens_out``
    still produces exactly one receipt. Billing semantics are unchanged.
    """
    record_provider_stream_receipt(
        session, resp, provider_step=provider_step, provider_attempt=provider_attempt,
    )
    meter_pilot_step(session, resp, prompt)


def _never_answered(resp: Any) -> bool:
    """A failed request that gave no part of a reply and no numbers."""
    if not getattr(resp, "error", None):
        return False
    meta = getattr(resp, "meta", None)
    meta = meta if isinstance(meta, dict) else {}
    timing = meta.get(STREAM_PERFORMANCE_KEY)
    return not (
        getattr(resp, "text", None) or getattr(resp, "tokens_in", 0) or getattr(resp, "tokens_out", 0)
        or (isinstance(timing, dict) and timing.get("content_delta_count"))
        or any(meta.get(key) for key in ("tool_calls", "provider_cost_usd", "cache_read_tokens", "cache_write_tokens"))
    )


def meter_pilot_step(
    session: Any,
    resp: Any,
    prompt: str,
) -> None:
    """Apply per-step token / cache / cost meters after a pilot transport call.

    Mechanical lift of the post-stream accounting block from
    ``_send_locked_inner`` — same counters, same provider-billed preference,
    same ``_session_cost`` fallback. Mutates ``session`` in place.

    Per-step ``stream_performance`` (when present) stays on ``resp.meta``;
    this function does not persist it onto the session.

    Anthropic may stamp ``meta.cache_write_ttl_basis`` as ``provider``,
    ``inferred``, or ``absent``. Aggregate ``cache_write_tokens`` are always
    measured when the provider reported them; 5m/1h TTL buckets are measured
    only for ``provider`` splits (or when a non-Anthropic driver omits TTL
    provenance and already emits provider-shaped buckets). Inferred TTL never
    enters measured session/provider TTL counters; fallback cost estimation
    then charges the aggregate write at the undifferentiated write multiplier.
    """
    if _never_answered(resp):
        return  # No provider took this request, so nothing was used. A guess is only for an answer with no numbers.
    # real token metering: prompt + completion (drivers report tokens_out;
    # estimate tokens_in from prompt length when not provided).
    # Preserve the effective total / fallback for compaction + UI meters, but
    # label whether tokens_in came from the provider or the prompt heuristic
    # so estimated input never masquerades as measured.
    try:
        _raw_out = getattr(resp, "tokens_out", 0)
        if isinstance(_raw_out, bool):
            _t_out = 0
        else:
            _t_out = int(_raw_out or 0)
    except (TypeError, ValueError, OverflowError):
        _t_out = 0
    try:
        _raw_in = getattr(resp, "tokens_in", 0)
        _reported_in = 0 if isinstance(_raw_in, bool) else int(_raw_in or 0)
    except (TypeError, ValueError, OverflowError):
        _reported_in = 0
    _tokens_in_basis = "provider" if _reported_in > 0 else "estimated"
    if _reported_in > 0:
        _t_in = _reported_in
    else:
        from .compaction_mixin import _image_count
        from .image_fit import IMAGE_TOKEN_ESTIMATE, estimate_text_tokens
        # The flat prompt has only a mark for each picture of the history.
        _t_in = estimate_text_tokens(prompt or "") + (
            _image_count(getattr(session, "_history", None) or []) * IMAGE_TOKEN_ESTIMATE
        )
    session._tokens_used += _t_out + _t_in
    session._tokens_out += _t_out
    session._turn_output_tokens += _t_out
    session._tokens_in += _t_in
    # Lazy cumulative provenance splits — lightweight test sessions omit these.
    if _tokens_in_basis == "provider":
        session._tokens_in_measured = (
            int(getattr(session, "_tokens_in_measured", 0) or 0) + _t_in
        )
    else:
        session._tokens_in_estimated = (
            int(getattr(session, "_tokens_in_estimated", 0) or 0) + _t_in
        )
    try:
        _resp_meta = getattr(resp, "meta", None)
        if not isinstance(_resp_meta, dict):
            _resp_meta = {}
            resp.meta = _resp_meta
        _resp_meta["tokens_in_basis"] = _tokens_in_basis
    except Exception:
        pass
    # Remember this turn's REAL prompt size so the live context
    # estimate (compaction trigger + composer % meter) can prefer
    # the driver's actual number over the chars//4 heuristic.
    if _t_in > 0:
        session._last_prompt_tokens = _t_in
        try:
            session._last_prompt_heuristic = session._estimate_context_tokens_for_list(
                getattr(session, "_history", []) or []
            )
        except Exception:
            session._last_prompt_heuristic = 0
        # Schema-token EMA calibration (experiment-gated; telemetry-only).
        try:
            updater = getattr(session, "_maybe_update_schema_token_calibration", None)
            if callable(updater):
                updater(_t_in)
        except Exception:
            pass
    # Cache read/write credit: drivers report prompt-prefix cache
    # hits (and Anthropic/Bedrock writes) in meta. Reads save; writes
    # cost a premium -- both feed the same _session_cost formula.
    # TTL bucket provenance: only provider-reported (or provenance-absent
    # provider-shaped) 5m/1h splits count as measured; inferred Anthropic
    # splits stay out of measured-looking counters.
    try:
        _meta = getattr(resp, "meta", None) or {}
        _cache_delta = int(_meta.get("cache_read_tokens", 0) or 0)
        _write_delta = int(_meta.get("cache_write_tokens", 0) or 0)
        _write_5m_raw = int(_meta.get("cache_write_5m_tokens", 0) or 0)
        _write_1h_raw = int(_meta.get("cache_write_1h_tokens", 0) or 0)
        _ttl_basis = str(_meta.get("cache_write_ttl_basis") or "").strip().lower()
        if _ttl_basis == "inferred":
            _write_5m = 0
            _write_1h = 0
        else:
            # "provider", "absent", or missing (Bedrock/Cursor-shaped).
            _write_5m = _write_5m_raw
            _write_1h = _write_1h_raw
        session._tokens_cached += _cache_delta
        session._tokens_cache_write += _write_delta
        session._tokens_cache_write_5m += _write_5m
        session._tokens_cache_write_1h += _write_1h
    except Exception:
        _meta = {}
        _cache_delta = 0
        _write_delta = 0
        _write_5m = 0
        _write_1h = 0
    try:
        session._last_turn_cache_read_tokens = int(_cache_delta or 0)
    except Exception:
        pass
    observe_cache_drop(session, _meta)
    if _cache_delta > 0:
        # Standing-economics warm window: refresh only on explicit cache reads.
        try:
            import time as _time_mod

            session._last_prompt_cache_activity_at = _time_mod.time()
        except Exception:
            pass
    if str(_meta.get("billing") or "").lower() == "plan":
        session._plan_billing = True
    try:
        from pmharness.registry import resolve_price_with_source
        _price_in, _price_out, _price_src = resolve_price_with_source(
            session.config.driver
        )
        session._price_source = str(_price_src or "")
    except Exception:
        try:
            from pmharness.registry import resolve_price
            _price_in, _price_out = resolve_price(session.config.driver)
        except Exception:
            _price_in, _price_out = 0.0, 0.0
        _price_src = "default"
        session._price_source = _price_src
    # Explicit OpenRouter unknown rates: keep provenance, price catalog path
    # at $0 (provider billed path below still wins when present).
    if _price_in is None or _price_out is None:
        _price_in, _price_out = 0.0, 0.0
        if not session._price_source:
            session._price_source = "unknown"
    # Prefer provider-billed USD (OpenRouter usage.cost) when the
    # driver surfaced it. Otherwise price this step with the same
    # cache-aware formula /api/usage uses -- never full-price the
    # cached slice, and bill writes at the published premium.
    _billing = str(_meta.get("billing") or "api").lower()
    _provider_step = _meta.get("provider_cost_usd") if _billing != "plan" else None
    _pilot_cost: Optional[float] = None
    if _provider_step is not None:
        try:
            _cand = float(_provider_step)
            if _cand == _cand and _cand >= 0.0:
                _pilot_cost = _cand
                session._provider_cost_usd += _cand
                # Only provider-reported input belongs in the billed-in
                # denominator. Prompt-length fallback must not inflate it when
                # usage.cost arrived without input tokens.
                if _tokens_in_basis == "provider":
                    session._provider_billed_tokens_in += _t_in
                session._provider_billed_tokens_out += _t_out
                session._provider_billed_tokens_cached += _cache_delta
                session._provider_billed_tokens_cache_write += _write_delta
                session._provider_billed_tokens_cache_write_5m += _write_5m
                session._provider_billed_tokens_cache_write_1h += _write_1h
        except (TypeError, ValueError):
            _pilot_cost = None
    _provider_billed = _pilot_cost is not None
    if _pilot_cost is None:
        try:
            from harness.server import _session_cost
            # When TTL basis is inferred, _write_5m/_write_1h are already
            # zeroed above so aggregate cache_write bills at the
            # undifferentiated write multiplier — never as provider TTL fact.
            _pilot_cost = float(
                _session_cost(
                    _t_in, _t_out, _cache_delta, _price_in, _price_out,
                    cache_write=_write_delta,
                    cache_write_5m=_write_5m,
                    cache_write_1h=_write_1h,
                )
            )
        except Exception:
            _pilot_cost = (
                (_t_in * float(_price_in) + _t_out * float(_price_out))
                / 1_000_000.0
            )
    _cost_known = (
        _billing != "plan"
        and not getattr(session, "_plan_billing", False)
        and (_provider_billed or _price_src not in ("unknown", "default"))
    )
    note_step_cost(session, _pilot_cost if _cost_known else None)
    from harness.api.cost_accounting import _cache_savings_gross
    session._accumulate_session_meters(
        input_tokens=_t_in,
        output_tokens=_t_out,
        cache_read_tokens=_cache_delta,
        estimated_cost_usd=0.0 if _billing == "plan" else _pilot_cost,
        nominal_cost_usd=_pilot_cost,
        cache_savings_usd=_cache_savings_gross(_cache_delta, float(_price_in)),
        billing=_billing,
        value_complete=_tokens_in_basis == "provider" and _price_src not in ("unknown", "default")
        and "cache_read_tokens" in _meta,
    )


def reset_fresh_turn_state(session: Any) -> None:
    """Per-user-turn guard state. A new user message (typed or queued) starts
    with its own budget, repeat/runaway chains and stagnation history."""
    session._turn_output_tokens = 0
    begin_meter_turn(session)
    begin_cache_drop_turn(session)
    session._turn_budget = None
    session._turn_guard_state = None
    reset_repeat_chain(session)
    reset_runaway_state(session)
    reset_terminal_empty_recovery(session)
    session._stagnation_key = None
    session._stagnation_results = []
    session._stagnation_waited = False
    session._invalid_only_streak = 0
    session._failed_objective_resume_counts = {}
    session._requirement_checks = 0


def drain_idle_turn(
    session: Any,
    *,
    user_message: str,
    step: int,
    swarms: Any,
    turn_prose: list,
    turn_findings: list,
    stop_cause: str = "",
    finish_reason: str = "",
    incomplete_reason: str = "",
) -> Iterator[Any]:
    """No-actions path: deliver pending steers / queued prompts, or finalize.

    Generator return value is ``(disposition, user_message)`` where disposition
    is ``"continue"`` (re-enter the step loop), ``"break"`` (stop for a
    driver swap), or ``"return"`` (turn closed with ``assistant_done``).
    Same ConvEvent shapes and history mutations as the former inline block.
    """
    from .conversation import ConvEvent

    # S2 Stop↔steer boundary: never promote queued steers into a new user
    # message after cooperative interrupt — drop + notice instead.
    blocks = getattr(session, "_steer_boundary_blocks_inject", None)
    if callable(blocks) and blocks():
        drop = getattr(session, "drop_queued_steers", None)
        dropped = drop() if callable(drop) else []
        if dropped:
            record = getattr(session, "_record_steer_drop_notice", None)
            if callable(record):
                record(dropped)
        flush = getattr(session, "_flush_stop_boundary_notices", None)
        if callable(flush):
            yield from flush()
        else:
            flush_steer = getattr(session, "_flush_steer_drop_notice", None)
            if callable(flush_steer):
                yield from flush_steer()
        return ("return", user_message)

    pending_actions = session._drain_steer_actions() if hasattr(session, "_drain_steer_actions") else None
    pending_steers = [a.text for a in pending_actions] if pending_actions is not None else session.drain_steer()
    if pending_steers:
        reset_turn_goal_state(session)
        format_steer = getattr(
            session, "_format_steer_user_content", None
        )
        contents = []
        for steer in pending_steers:
            if callable(format_steer):
                content = format_steer(steer)
            else:
                marker = getattr(session, '_steer_marker', None)
                content = marker(steer) if callable(marker) else steer
            contents.append(content)
        if pending_actions is not None:
            if not session._publish_input_actions(pending_actions, contents):
                return ('return', user_message)
        else:
            for content in contents:
                session._history.append({'role': 'user', 'content': content})
        for index, steer in enumerate(pending_steers):
            if pending_actions is not None:
                yield session._steer_event(pending_actions[index])
            else:
                yield ConvEvent('steer', {'text': steer, 'input_id': ''})
        session._steer_pending = False
        return ("continue", user_message)
    mailbox_texts = []
    mailbox_actions = None
    drain_mailbox = getattr(session, "drain_mailbox", None)
    if callable(drain_mailbox):
        try:
            if hasattr(session, '_drain_mailbox_actions'):
                mailbox_actions = session._drain_mailbox_actions()
                mailbox_texts = [a.text for a in mailbox_actions]
            else:
                mailbox_texts = [str(text).strip() for text in (drain_mailbox() or []) if str(text or '').strip()]
        except Exception:
            mailbox_texts = []
    leftover_queued = None
    if mailbox_texts:
        reset_turn_goal_state(session)
        seen = set(mailbox_texts)
        while True:
            if session._next_queued_needs_driver_swap():
                leftover_queued = None
                break
            queued = session._pop_next_prompt() or {}
            q_text = str(queued.get("text") or "").strip()
            if not q_text:
                leftover_queued = None
                break
            if not queued.get('input_id') and q_text in seen:
                continue
            leftover_queued = queued
            break
        format_steer = getattr(session, "_format_steer_user_content", None)
        contents = [format_steer(text) if callable(format_steer) else text for text in mailbox_texts]
        if mailbox_actions is not None:
            if not session._publish_input_actions(mailbox_actions, contents):
                return ('return', user_message)
        else:
            for content in contents:
                session._history.append({'role': 'user', 'content': content})
        for index, text in enumerate(mailbox_texts):
            input_id = mailbox_actions[index].id if mailbox_actions is not None else ''
            yield ConvEvent('queued_prompt', {'id': input_id, 'text': text, 'images': [], **_layout_literal(session, input_id)})
        if leftover_queued and leftover_queued.get("text"):
            queued = leftover_queued
        else:
            session._steer_pending = False
            return ("continue", mailbox_texts[-1])
    else:
        queued = None
    # Steer took priority above; only if no steer was pending do we
    # look at the PROMPT QUEUE ("playlist"). A queued prompt runs as
    # a genuine next-turn user message — same first-class user shape as
    # a steer at the idle boundary — so it flows through the pilot as
    # a normal fresh turn. The `continue` re-enters the same step
    # loop, which is bounded by the existing HARD_PILOT_STEPS /
    # max_steps cap; the queue cannot make the loop unbounded.
    # If the head item was stamped for a different pilot model
    # (Hermes-style mid-turn picker change), stop this turn instead
    # of draining it under the wrong driver -- idle drain + deferred
    # swap will pick it up next.
    if not (queued and queued.get("text")):
        from .requirement_check import maybe_inject

        if maybe_inject(session, user_message):
            yield ConvEvent("notice", {"message": "Requirement check", "kind": "requirement_check"})
            return ("continue", user_message)
        if session._next_queued_needs_driver_swap():
            return ("break", user_message)
        queued = session._pop_next_prompt()
    if not (queued and queued.get("text")):
        from .session_loop import note_session_loop_response, tick_session_loop

        try:
            if turn_prose:
                note_session_loop_response(session, turn_prose[-1])
            tick_session_loop(session, idle=True)
        except Exception:
            pass
        queued = session._pop_next_prompt()
    if queued and queued.get("text"):
        q_text = queued.get("text", "")
        q_images = [p for p in (queued.get("images") or []) if p]
        if queued.get("source") != "goal_mode":
            yield ConvEvent("queued_prompt", {"id": queued.get("id", ""), "text": q_text, "images": list(q_images), **_layout_literal(session, queued.get("input_id"))})
        # A queued prompt is a genuine fresh user turn, so it carries
        # its image attachments the same way a normal turn does
        # (_send_locked_inner). The step loop already holds a valid
        # assistant history tail, so we deliver the images as vision
        # transcription appended to the user content -- identical to
        # the normal-turn plumbing above.
        content = sent_text = q_text
        if queued.get('input_id'):
            from .input_receipts import session_input_store
            receipts = session_input_store(session)
            receipts.prepare_delivery(queued['input_id'], handoff_token=queued.get('handoff_token'))
            content, q_images = receipts.delivery_content(queued['input_id'], q_text)
            q_text = content
        if q_images:
            from .vision import (
                native_multimodal_user_content,
                pilot_supports_native_images,
                resolve_provider_for_spec,
                transcribe_images,
            )
            provider = resolve_provider_for_spec(
                getattr(getattr(session, "config", None), "driver", "") or ""
            )
            pilot = getattr(session, "pilot", None)
            pilot_model = str(getattr(pilot, "model", "") or "")
            try:
                if pilot_supports_native_images(
                    provider, model=pilot_model, pilot=pilot, allow_network=True,
                ):
                    yield ConvEvent("vision", {
                        "count": len(q_images), "status": "native",
                    })
                    content = native_multimodal_user_content(q_text, q_images)
                    for path in q_images:
                        yield ConvEvent("vision", {
                            "path": path, "status": "native",
                        })
                else:
                    yield ConvEvent("vision", {
                        "count": len(q_images), "status": "transcribing",
                    })
                    with stoppable_request(session):
                        results = transcribe_images(q_images)
                    blocks = []
                    for path, r in zip(q_images, results):
                        if getattr(r, "error", None):
                            yield ConvEvent("vision", {"path": path, "error": r.error})
                        elif getattr(r, "text", ""):
                            blocks.append(f"[Image: {path}]\n{r.text}")
                            yield ConvEvent("vision", {"path": path,
                                "chars": len(r.text), "model": r.model,
                                "preview": r.text[:200]})
                    if blocks:
                        content = (
                            "The user attached image(s). Transcription(s) below "
                            "(you cannot see the image, only this text):\n\n"
                            + "\n\n".join(blocks) + "\n\n---\n" + q_text
                        )
                    else:
                        err = (
                            f"All {len(q_images)} image transcription(s) failed; "
                            "cannot answer an image request as text-only."
                        )
                        yield ConvEvent("error", {"error": err})
                        return ("return", user_message)
            except Exception as e:
                yield ConvEvent("error", {
                    "error": f"Failed to load attached image(s): {e}",
                })
                return ("return", user_message)
        if queued.get("source") == "goal_mode":
            session._history.append({"role": "system", "content": content, "source": "goal_mode"})
        else:
            reset_turn_goal_state(session)
            reset_fresh_turn_state(session)
            begin_turn_task_kernel(session, sent_text)
            row = {"role": "user", "content": content, "_user_request": True}
            if queued.get('input_id'):
                row['input_id'] = queued['input_id']
            session._history.append(row)
            transcript = getattr(session, '_display_transcript', None)
            if transcript is not None:
                # Without a row the message is not on screen after a reload.
                from .input_receipts import user_display_row
                transcript.append(user_display_row(session, sent_text, queued.get('input_id')))
            if queued.get('input_id'):
                from .input_receipts import publish_session_injected
                publish_session_injected(session, [queued['input_id']])
                session._settle_started_input(queued['input_id'])
        # Refresh the "current user message" reference so downstream
        # per-turn hooks (compaction, ingest, budget) attribute work
        # to the newly-running queued prompt instead of the previous
        # completed one.
        return ("continue", q_text)
    # Soft verify: remind MICRO/STANDARD file edits that skipped a command.
    if (yield from maybe_soft_verify_nudge(session)):
        return ("continue", user_message)
    # assistant_done first; ingest in housekeeping so the busy lock
    # releases immediately. Sync wiki I/O here used to leave the
    # final answer painted while Stop/Still working stayed up
    # (content sat in the Investigating fold until Stop flushed it).
    yield from finalize_assistant_turn(
        session,
        user_message=user_message,
        step=step,
        swarms=swarms,
        turn_prose=turn_prose,
        turn_findings=turn_findings,
        stop_cause=finalize_stop_cause(None, loop_cause=stop_cause),
        finish_reason=finish_reason,
        incomplete_reason=incomplete_reason,
    )
    return ("return", user_message)


def _diff_field(before: Any, target_path: str, display_path: str) -> dict:
    """``{"diff": ...}`` for an action_result, or ``{}``. Never raises."""
    try:
        diff = edit_diff(before, target_path, display_path)
    except Exception:
        diff = None
    return {"diff": diff} if diff else {}


def dispatch_readonly_action(
    session: Any,
    act: PilotAction,
    idx: int,
    aid: str,
    prefetch: dict,
    is_native: bool,
) -> Iterator[Any]:
    """Assemble tool-results for a READ_ONLY_KINDS action (prefetch or live).

    Mechanical lift of the per-kind read-only branches from
    ``_send_locked_inner``. Caller must gate on ``act.kind in READ_ONLY_KINDS``.
    Yields the same ``action_result`` ConvEvents and history appends.
    """
    from .conversation import ConvEvent

    if act.kind == "read_file":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_read_file(act)

        if ok:
            content = val
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["file"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "file", "headline": f"Read {len(content)} chars from {act.path}"}],
            })
            session._append_action_result(act, aid, f"(read_file {act.path} returned)\n{content}", is_native, ok=ok)
            maybe_refresh_workspace_rules(session, act.path)
        else:
            if status == "repo_not_open":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(read_file {aid} failed: {val})", is_native, ok=ok)
            elif status == "path_traversal":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(read_file {aid} failed: {val})", is_native, ok=ok)
            else:  # status == "exception"
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(read_file {act.path} failed: {val})", is_native, ok=ok)
        return

    if act.kind == "view_image":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_view_image(act)

        if ok and status == "native_image":
            # Tool output stays a string (Codex stringifies it). Pixels ride a
            # follow-on user message so Responses/chat drivers see input_image.
            from .vision import native_multimodal_user_content
            note = (
                f"(view_image {act.path}): native pixels attached for vision pilot."
            )
            try:
                native_content = native_multimodal_user_content(
                    f"[native vision: contents of {act.path}]", [val],
                )
            except Exception as e:
                error = f"native image attach failed: {e}"
                yield ConvEvent("action_result", {
                    "id": aid, "error": error,
                })
                session._append_action_result(
                    act, aid, f"(view_image {act.path} failed: {error})",
                    is_native, ok=False,
                )
                return
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["image"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "image", "headline": f"Viewed image {act.path}"}],
            })
            session._append_action_result(act, aid, note, is_native, ok=True)
            session._history.append({"role": "user", "content": native_content})
        elif ok:
            text = val
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["image"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "image", "headline": f"Viewed image {act.path}"}],
            })
            session._append_action_result(act, aid, f"(view_image {act.path}):\n{text}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(view_image {act.path} failed: {val})", is_native, ok=ok)
        return

    if act.kind == "list_dir":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_list_dir(act)

        if ok:
            # A listing of an internal address (job://) is text only.
            from .internal_uri import EMPTY_DIRECTORY

            count, result_text = (
                (0 if val == EMPTY_DIRECTORY else len(val.splitlines()), val) if isinstance(val, str) else val)
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["dir"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "dir", "headline": f"Listed {count} items in {act.path or '/'}"}],
            })
            session._append_action_result(act, aid, f"(list_dir {act.path or '/'} returned)\n{result_text}", is_native, ok=ok)
        else:
            if status == "repo_not_open":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(list_dir {aid} failed: {val})", is_native, ok=ok)
            elif status == "path_traversal":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(list_dir {aid} failed: {val})", is_native, ok=ok)
            else:  # status == "exception"
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(list_dir {act.path or '/'} failed: {val})", is_native, ok=ok)
        return

    if act.kind == "web_search":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = invoke_do(session, act, lambda: session._do_web_search(act))

        if ok:
            result_text = val
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["web_search"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "web_search", "headline": f"Searched for '{act.query}'"}],
            })
            session._append_action_result(act, aid, f"(web_search '{act.query}' returned)\n{result_text}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(web_search '{act.query}' failed: {val})", is_native, ok=ok)
        return

    if act.kind == "web_fetch":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = invoke_do(session, act, lambda: session._do_web_fetch(act))

        if ok:
            result_text = val
            display_url = sanitize_url_for_display(act.url)
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["web_fetch"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "web_fetch", "headline": f"Fetched {display_url}"}],
            })
            session._append_action_result(act, aid, f"(web_fetch '{display_url}' returned)\n{result_text}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            display_url = sanitize_url_for_display(act.url)
            session._append_action_result(act, aid, f"(web_fetch '{display_url}' failed: {val})", is_native, ok=ok)
        return

    if act.kind == "read_pdf":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = invoke_do(session, act, lambda: session._do_read_pdf(act))

        if ok:
            result_text = val
            pdf_target = act.path or act.url
            display_pdf = (
                sanitize_url_for_display(str(pdf_target))
                if pdf_target and str(pdf_target).lower().startswith(("http://", "https://"))
                else pdf_target
            )
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["read_pdf"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "read_pdf", "headline": f"Read PDF from {display_pdf}"}],
            })
            session._append_action_result(act, aid, f"(read_pdf '{display_pdf}' returned)\n{result_text}", is_native, ok=ok)
        else:
            if status == "repo_not_open":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(read_pdf {aid} failed: {val})", is_native, ok=ok)
            elif status == "path_traversal":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(read_pdf {aid} failed: {val})", is_native, ok=ok)
            else:  # status == "exception"
                yield ConvEvent("action_result", {"id": aid, "error": val})
                pdf_target = act.path or act.url
                display_pdf = (
                    sanitize_url_for_display(str(pdf_target))
                    if pdf_target and str(pdf_target).lower().startswith(("http://", "https://"))
                    else pdf_target
                )
                session._append_action_result(act, aid, f"(read_pdf '{display_pdf}' failed: {val})", is_native, ok=ok)
        return

    if act.kind == "search_codegraph":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = invoke_do(session, act, lambda: session._do_search_codegraph(act))

        if ok:
            kind, output = val
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["search_codegraph"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "search_codegraph", "headline": f"CodeGraph {kind}: {act.query}"}],
            })
            session._append_action_result(act, aid, f"(search_codegraph '{act.query}' returned)\n{output}", is_native, ok=ok)
        else:
            if status == "repo_not_open":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(search_codegraph {aid} failed: {val})", is_native, ok=ok)
            elif status == "filenotfound":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(search_codegraph '{act.query}' failed: CodeGraph CLI not found)", is_native, ok=ok)
            else:  # status == "exception"
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(search_codegraph '{act.query}' failed: {val})", is_native, ok=ok)
        return

    if act.kind == "search_files":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = invoke_do(session, act, lambda: session._do_search_files(act))

        if ok:
            output = val
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["search_files"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "search_files", "headline": f"Search Files: {act.query}"}],
            })
            session._append_action_result(act, aid, f"(search_files '{act.query}' returned)\n{output}", is_native, ok=ok)
        else:
            if status == "repo_not_open":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(search_files {aid} failed: {val})", is_native, ok=ok)
            elif status == "path_traversal":
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(search_files {aid} failed: {val})", is_native, ok=ok)
            else:  # status == "exception" or "invalid_arguments"
                yield ConvEvent("action_result", {"id": aid, "error": val})
                session._append_action_result(act, aid, f"(search_files '{act.query}' failed: {val})", is_native, ok=ok)
        return

    if act.kind == "lsp":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_lsp(act)

        if ok:
            lang = (act.arguments or {}).get("language") or "auto"
            mode = (act.arguments or {}).get("mode") or "diagnostics"
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["lsp"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "lsp", "headline": f"LSP {lang}/{mode}"}],
            })
            session._append_action_result(act, aid, f"(lsp returned)\n{val}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(lsp failed: {val})", is_native, ok=ok)
        return

    if act.kind == "peek_history":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_peek_history(act)
        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["peek_history"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "peek_history", "headline": "peek_history"}],
            })
            session._append_action_result(act, aid, f"(peek_history returned)\n{val}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(peek_history failed: {val})", is_native, ok=ok)
        return

    if act.kind == "peek_artifact":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_peek_artifact(act)
        if ok:
            uri = (act.path or act.url or (act.arguments or {}).get("uri") or "artifact")
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["peek_artifact"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "peek_artifact", "headline": f"peek_artifact {uri}"}],
            })
            session._append_action_result(act, aid, f"(peek_artifact returned)\n{val}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(peek_artifact failed: {val})", is_native, ok=ok)
        return

    if act.kind == "job_findings":
        if idx in prefetch:
            ok, status, val = prefetch[idx]
        else:
            ok, status, val = session._do_job_findings(act)
        if ok:
            jid = (act.arguments or {}).get("job_id") or act.path or "job"
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["job_findings"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "job_findings", "headline": f"job_findings {jid}"}],
            })
            session._append_action_result(act, aid, f"(job_findings returned)\n{val}", is_native, ok=ok)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(job_findings failed: {val})", is_native, ok=ok)
        return

    # Unknown READ_ONLY_KINDS member — surface so a catalog drift cannot hang.
    err = f"Unhandled read-only action kind: {act.kind}"
    yield ConvEvent("action_result", {"id": aid, "error": err})
    session._append_action_result(act, aid, err, is_native, ok=False)


def run_auto_verify(
    session: Any,
    *,
    turn_changed_files: list,
    auto_verify_iters: int,
    auto_verify_cap: int,
    plan: bool,
) -> Iterator[Any]:
    """Post-action scoped verify; on failure inject feedback and ask to retry.

    Mechanical lift of the AUTO-VERIFY LOOP from ``_send_locked_inner``.
    Generator return value is ``(auto_verify_iters, should_continue)``.
    Silent (no yields) when the gate conditions are not met.
    """
    import os

    from .conversation import ConvEvent

    if not (
        turn_changed_files
        and getattr(session.config, "auto_verify", True)
        and auto_verify_iters < auto_verify_cap
        and not session._cancel.is_set()
        and not plan
    ):
        return (auto_verify_iters, False)

    from harness import verify as _verify
    override = (getattr(session.config, "verify_command", "") or "").strip()
    _uniq_changed = list(dict.fromkeys(turn_changed_files))
    if override:
        verify_cmd = override
    else:
        try:
            verify_cmd = _verify.detect_verify_command(
                session.config.repo, _uniq_changed)
        except Exception:
            verify_cmd = None
    if verify_cmd and not session._cancel.is_set():
        _verify_display = (
            _verify._command_display(verify_cmd)
            if hasattr(_verify, "_command_display")
            else str(verify_cmd)
        )
        yield ConvEvent("verifying", {"cmd": _verify_display, "auto": True})
        try:
            _timeout = int(os.environ.get("HARNESS_AUTO_VERIFY_TIMEOUT", "30"))
        except ValueError:
            _timeout = 30
        try:
            passed, output = _verify.run_verify(
                session.config.repo, verify_cmd, _uniq_changed,
                timeout=_timeout, cancel_event=session._cancel)
        except Exception as _ve:  # never break the turn on verify
            passed, output = True, f"[auto-verify skipped: {_ve}]"
        excerpt = output[-1500:] if output else ""
        yield ConvEvent("auto_verify", {
            "passed": passed,
            "command": _verify_display,
            "output_excerpt": excerpt,
        })
        # A check that the user ended (Stop or "Send now") did not fail.
        if not passed and output != _verify.STOPPED and not session._cancel.is_set():
            auto_verify_iters += 1
            _note_turn_command(session, "fail")
            feedback = (
                "[auto-verify] The project check failed after your edits:\n"
                f"$ {_verify_display}\n{output}\n"
                "Fix the issue, then continue."
            )
            session._history.append({"role": "user", "content": feedback})
            return (auto_verify_iters, True)
        if passed:
            _note_turn_command(session, "pass")
    return (auto_verify_iters, False)


def dispatch_local_action(
    session: Any,
    act: PilotAction,
    aid: str,
    is_native: bool,
    turn_changed_files: list,
    act_goal: Any = None,
    plan: bool = False,
) -> Iterator[Any]:
    """Assemble tool-results for LOCAL_ACTION_KINDS (workspace / mutate / browse / mcp).

    Mechanical lift of the per-kind local branches from ``_send_locked_inner``
    (everything after read-only dispatch and before ``send_loop_dispatch``).
    Caller must gate on ``act.kind in LOCAL_ACTION_KINDS``. Yields the same
    ConvEvent shapes and history appends; mutates ``turn_changed_files`` on
    successful writes/edits.

    ``plan=True`` is a second gate via ``plan_mode_blocks`` (call_mcp /
    manage_mcp / browser_* / write-edit / run_command) so a caller that forgets
    the actions-layer skip still cannot mutate or drive a live browser in plan
    mode.
    """
    import json
    import os

    from .conversation import ConvEvent
    from .mcp_manager import lost_reply_text
    from .mcp_result import mcp_result_parts
    from .vision import session_supports_native_images
    from .tool_dispatch import is_safe_path

    if act_goal is None:
        act_goal = action_display_goal(act)

    if act.kind == "wait":
        from .pilot_wait import dispatch_wait_action
        yield from dispatch_wait_action(session, act, aid, is_native)
        return

    if act.kind == "todo":
        try:
            ok, status, val = session._do_todo(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)
        if ok:
            tree, payload = val
            yield ConvEvent("action_result", {
                "id": aid,
                "kind": "todo",
                "goal": act_goal,
                "num": 1,
                "types": ["todo"],
                "adapter": "local",
                "mode": "tool",
                "session_id": getattr(session, "harness_session_id", "") or "",
                "todos": payload,
                "artifacts": [{"type": "todo", "headline": tree.splitlines()[0] if tree else "TODO"}],
            })
            session._append_action_result(act, aid, "(todo %s)\n%s" % (payload.get("op") or "view", tree), is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, "(todo failed: %s)" % val, is_native)
        return

    if act.kind == "request_secret":
        from .conversation import ConvEvent
        from .secret_request import already_present, declined_this_breath, register_pending_secret_request
        from .secret_vault import parse_secret_request_payload, presence_payload
        args = act.arguments if isinstance(act.arguments, dict) else {}
        payload = parse_secret_request_payload({
            "label": args.get("label") or act.goal,
            "connector": args.get("connector"),
            "field": args.get("field"),
            "description": args.get("description") or "",
        })
        if not payload:
            err = "request_secret requires label, connector, and field"
            yield ConvEvent("action_result", {"id": aid, "error": err})
            session._append_action_result(act, aid, err, is_native, ok=False)
            return
        if already_present(session, payload["connector"], payload["field"]):
            result = presence_payload(payload["connector"], payload["field"], True)
            yield ConvEvent("action_result", {"id": aid, "kind": "request_secret", "result": result})
            session._append_action_result(act, aid, json.dumps(result), is_native, ok=True)
            return
        if declined_this_breath(session, payload["connector"], payload["field"]):
            result = presence_payload(payload["connector"], payload["field"], False)
            yield ConvEvent("action_result", {"id": aid, "kind": "request_secret", "result": result})
            session._append_action_result(act, aid, json.dumps(result), is_native, ok=True)
            return
        pending = register_pending_secret_request(session, payload)
        yield ConvEvent("secret_request", {
            **(pending or payload),
            "session_id": getattr(session, "harness_session_id", "") or "default",
            "ends_turn": True,
        })
        awaiting = {
            "status": "awaiting_host",
            "connector": payload["connector"],
            "field": payload["field"],
        }
        session._append_action_result(act, aid, json.dumps(awaiting), is_native, ok=True)
        return

    if plan and plan_mode_blocks(act.kind):
        yield ConvEvent("action_result", {
            "id": aid,
            "kind": act.kind,
            "goal": act_goal or act.tool,
            "error": f"(plan mode: skipped {act.kind})",
        })
        session._append_action_result(
            act, aid, f"(plan mode: skipped {act.kind})", is_native, ok=False,
        )
        return

    # ---- open_project branch --------------------------------------
    if act.kind == "open_project":
        target_repo = (act.path or "").strip()
        if not target_repo:
            err_msg = "Error: path is required for open_project action"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native)
            return
        if not os.path.isdir(target_repo):
            err_msg = f"Error: path '{target_repo}' is not an existing directory"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native)
            return

        err_msg = (
            "open_project cannot change the selected workspace. Use cwd or absolute paths "
            "for clones, worktrees, and execution-only work. Use relocate_session only "
            "when the user explicitly requests moving this conversation, or UI Open Folder."
        )
        yield ConvEvent("action_result", {"id": aid, "error": err_msg})
        session._append_action_result(act, aid, err_msg, is_native, ok=False)
        return

    # ---- relocate_session branch ----------------------------------
    if act.kind == "relocate_session":
        args = act.arguments or {}
        target_repo = str(
            (act.path or "").strip()
            or (act.repo or "").strip()
            or (args.get("workspace_root") or args.get("path") or args.get("repo") or "")
        ).strip()
        sid = str(args.get("session_id") or args.get("id") or "").strip()
        own_sid = str(getattr(session, "harness_session_id", "") or "").strip()
        if not sid:
            # Empty id must move THIS turn, not store.active. Mid-turn view
            # switch used to relocate the other chat and hide the owner.
            sid = own_sid
        title = args.get("title")
        if not target_repo:
            err_msg = "Error: workspace_root is required for relocate_session"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            return
        # A relative folder counts from the folder of this chat, not of the chat in view.
        target_repo = os.path.join(
            str(getattr(session.config, "repo", "") or ""), os.path.expanduser(target_repo))
        try:
            from harness.server import _handle_session_relocate
            status, payload = _handle_session_relocate({
                "workspace_root": target_repo,
                "session_id": sid,
                "title": title if isinstance(title, str) else None,
            })
        except Exception as e:
            err_msg = f"Error relocating session: {e}"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            return
        if status != 200 or not payload.get("ok"):
            err_msg = payload.get("error") or f"relocate failed ({status})"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            return
        # The clean folder of the moved session: the model can write "sub" or "~/x".
        target_repo = str(payload.get("workspace_root") or target_repo)
        # Keep this runner's config.repo aligned with the server. A move of
        # another session leaves the folder of this turn as it is.
        if not own_sid or sid == own_sid:
            try:
                session.config.repo = target_repo
                os.environ["HARNESS_REPO"] = target_repo
                # Snapshots go to the new folder, and earlier reads are of the old one.
                session._checkpoint_store_for_repo()
                guard_state = getattr(session, "_turn_guard_state", None)
                if guard_state is not None:
                    record_native_workspace_mutation(guard_state)
            except Exception:
                pass
        abs_target = os.path.abspath(target_repo)
        basename = os.path.basename(abs_target) or "Workspace"
        headline = f"Moved conversation into {basename}"
        yield ConvEvent("action_result", {
            "id": aid,
            "num": 1,
            "types": ["workspace"],
            "adapter": "local",
            "mode": "tool",
            "path": abs_target,
            "workspace_root": abs_target,
            "session_id": payload.get("active") or sid,
            "artifacts": [{"type": "workspace", "headline": headline}],
        })
        session._append_action_result(
            act, aid,
            f"{headline}\nsession={payload.get('active')} workspace_root={target_repo}",
            is_native,
        )
        return

    # ---- nested_session branch -----------------------------------
    if act.kind == "nested_session":
        import json
        from .nested_sessions import supervisor as _nest_supervisor

        args = act.arguments or {}
        action = str(args.get("action") or "list").strip().lower()
        sup = _nest_supervisor()
        if sup is None:
            res = {"ok": False, "error": "Nested sessions need the Marionette app server."}
        elif action == "start":
            res = sup.start(
                session, name=str(args.get("name") or ""), brief=str(args.get("brief") or ""),
                title=str(args.get("title") or ""), todo=str(args.get("todo") or ""),
                model=str(args.get("model") or ""),
                reasoning_effort=str(args.get("reasoning_effort") or ""),
                context=str(args.get("context") or ""),
                project=str(args.get("project") or ""),
            )
        elif action == "message":
            res = sup.message(session, str(args.get("name") or args.get("session_id") or ""),
                              str(args.get("message") or ""))
        elif action == "stop":
            res = sup.stop(session, str(args.get("name") or args.get("session_id") or ""))
        elif action == "read":
            res = sup.read(session, str(args.get("name") or args.get("session_id") or ""))
        elif action == "archive":
            res = sup.archive(session, str(args.get("name") or args.get("session_id") or ""))
        elif action == "unarchive":
            res = sup.unarchive(session, str(args.get("name") or args.get("session_id") or ""))
        elif action == "list":
            kids = sup.children(getattr(session, "harness_session_id", "") or "")
            res = {"ok": True, "children": kids}
        else:
            res = {"ok": False, "error": "action must be start, message, read, stop, list, archive, or unarchive"}
        if not res.get("ok"):
            err_msg = f"nested_session {action} failed: {res.get('error')}"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            return
        todos = res.pop("todos", None)
        if action == "list":
            lines = [f"{len(res['children'])} nested session(s):"]
            for kid in res["children"]:
                lines.append(f"- {kid['name']} ({kid['id']}): {kid['status']}"
                             + (" | archived" if kid.get("archived") else "")
                             + (f" | {kid['branch']}" if kid.get("branch") else "")
                             + (f" | report: {kid['report']}" if kid.get("report") else ""))
            val = "\n".join(lines)
        elif action == "read":
            head = [f"Nested session {res['name']} (id {res['session_id']}): {res['status']}"
                    + (" | archived" if res.get("archived") else "")
                    + (f" | {res['branch']}" if res.get("branch") else "")
                    + (f" | {res['model']}" if res.get("model") else ""),
                    "Last reply:", res["report"] or "(none)", "",
                    f"Last {len(res['tail'])} of {res['messages']} messages:"]
            val = "\n".join(head + [f"[{m['role']}] {m['text']}" for m in res["tail"]])
            res = {k: v for k, v in res.items() if k != "tail"}
        elif action == "start":
            val = (f"Started nested session {res['name']} (id {res['session_id']}) in "
                   f"{res['worktree']}" + (f" on branch {res['branch']}" if res.get("branch") else "")
                   + (f", model {res['model']}" if res.get("model") else "")
                   + (f", effort {res['reasoning_effort']}" if res.get("reasoning_effort") else "")
                   + (f", with {res['forked_messages']} messages of this conversation"
                      if "forked_messages" in res else "")
                   + ". It runs now. Its report comes back as a <nested-session-event> note; "
                   "do not wait or poll for it.")
        else:
            val = json.dumps(res)
        result_event = {
            "id": aid, "num": 1, "kind": "nested_session", "goal": act_goal,
            "types": ["nested_session"], "adapter": "local", "mode": "tool",
            "nested": {k: v for k, v in res.items() if k != "ok"},
            "artifacts": [{"type": "nested_session", "headline": f"nested_session: {act_goal}"}],
        }
        if todos:
            result_event["todos"] = todos
            result_event["session_id"] = getattr(session, "harness_session_id", "") or ""
        yield ConvEvent("action_result", result_event)
        session._append_action_result(act, aid, val, is_native)
        return

    # ---- session_bank branch --------------------------------------
    if act.kind == "session_bank":
        args = act.arguments or {}
        query = str(act.query or args.get("query") or "").strip()
        sid = str(args.get("session_id") or args.get("id") or "").strip()
        try:
            limit = int(args.get("limit") if args.get("limit") is not None else (act.limit or 20))
        except (TypeError, ValueError):
            limit = 20
        try:
            from harness.server import _sessions, _sessions_state_dir
            from harness.sessions import load_transcript
            if sid:
                rows = [r for r in _sessions.list() if r.get("id") == sid]
                meta = rows[0] if rows else {"id": sid, "title": "(unknown)"}
                data = load_transcript(_sessions_state_dir(), sid)
                history = []
                if isinstance(data, dict):
                    history = data.get("history") or data.get("display") or []
                elif isinstance(data, list):
                    history = data
                lines = [
                    f"Session {sid}: {meta.get('title') or '(untitled)'}",
                    f"workspace_root: {meta.get('workspace_root') or meta.get('repo') or ''}",
                    f"created: {meta.get('created')}",
                    f"messages: {len(history)}",
                    "",
                ]
                for msg in history[:40]:
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role") or msg.get("type") or "?"
                    content = msg.get("content") or msg.get("text") or ""
                    if isinstance(content, list):
                        parts = []
                        for p in content:
                            if isinstance(p, dict) and p.get("type") == "text":
                                parts.append(str(p.get("text") or ""))
                            elif isinstance(p, str):
                                parts.append(p)
                        content = "\n".join(parts)
                    text = str(content).strip().replace("\n", " ")
                    if len(text) > 240:
                        text = text[:237] + "..."
                    if text:
                        lines.append(f"[{role}] {text}")
                val = "\n".join(lines)
            else:
                bank = _sessions.list_bank(
                    query=query,
                    limit=limit,
                    state_dir=_sessions_state_dir(),
                )
                lines = [f"Session bank ({len(bank)}):"]
                for row in bank:
                    lines.append(
                        f"- {row.get('id')} | {row.get('title') or '(untitled)'} | "
                        f"{row.get('workspace_root') or row.get('repo') or '(no root)'} | "
                        f"in={row.get('input_tokens', 0)} out={row.get('output_tokens', 0)}"
                    )
                val = "\n".join(lines) if bank else "No sessions found."
        except Exception as e:
            err_msg = f"session_bank failed: {e}"
            yield ConvEvent("action_result", {"id": aid, "error": err_msg})
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            return
        yield ConvEvent("action_result", {
            "id": aid, "num": 1, "types": ["session_bank"], "adapter": "local", "mode": "tool",
            "artifacts": [{"type": "session_bank", "headline": f"session_bank: {sid or query or 'list'}"}],
        })
        session._append_action_result(act, aid, f"(session_bank returned)\n{val}", is_native)
        return

    # ---- write_file branch ----------------------------------------
    if act.kind == "write_file":
        if not session.config.repo:
            error_msg = "No workspace directory (config.repo) is open."
            yield ConvEvent("action_result", {"id": aid, "error": error_msg})
            session._append_action_result(act, aid, f"(write_file {aid} failed: {error_msg})", is_native, ok=False)
            return
        target_path = tool_target_path(act.path, session.config.repo)
        error_msg = _file_tool_write_denial(act.path, session.config.repo, target_path)
        if error_msg is not None:
            yield ConvEvent("action_result", {"id": aid, "error": error_msg})
            session._append_action_result(act, aid, f"(write_file {aid} failed: {error_msg})", is_native, ok=False)
            return
        try:
            ok, status, msg = session._do_write_file(act, write=False)
            if not ok:
                yield ConvEvent("action_result", {"id": aid, "error": msg})
                session._append_action_result(act, aid, f"(write_file {act.path} failed: {msg})", is_native, ok=False)
                return

            try:
                cp_id = session._checkpoints.snapshot(
                    label=f"Before writing {act.path}",
                    trigger="write_file",
                    session_id=session.harness_session_id or None,
                    user_ordinal=session._current_user_ordinal(),
                )
                if cp_id:
                    yield ConvEvent("checkpoint", {
                        "id": cp_id,
                        "trigger": "write_file",
                        "label": f"Before writing {act.path}"
                    })
            except Exception as cp_err:
                import sys
                print(f"Checkpoint error before write_file: {cp_err}", file=sys.stderr)

            diff_before = read_text_for_diff(target_path)
            ok, status, msg = session._do_write_file(act, write=True)
            if not ok:
                yield ConvEvent("action_result", {"id": aid, "error": msg})
                session._append_action_result(act, aid, f"(write_file {act.path} failed: {msg})", is_native, ok=False)
                return

            guard_state = getattr(session, "_turn_guard_state", None)
            if guard_state is not None:
                record_native_workspace_mutation(guard_state)

            bytes_written = msg
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["file"], "adapter": "local", "mode": "tool",
                # Path lets the UI refresh open editors / Files / SCM even when
                # the pre-write checkpoint SSE was skipped or failed.
                "path": act.path,
                "artifacts": [{"type": "file", "headline": f"Wrote {bytes_written} bytes to {act.path}"}],
                **_diff_field(diff_before, target_path, act.path),
            })
            session._append_action_result(act, aid, f"(write_file {act.path} successfully wrote {bytes_written} bytes)", is_native)
            maybe_refresh_workspace_rules(session, act.path)
            try:
                from harness.checkpoint_hunks import record_agent_write
                record_agent_write(
                    session.config.repo,
                    act.path,
                    session_id=session.harness_session_id or None,
                )
            except Exception:
                pass
            turn_changed_files.append(target_path)
            yield from _yield_task_profile_escalation(session, turn_changed_files)
        except Exception as e:
            yield ConvEvent("action_result", {"id": aid, "error": str(e)})
            session._append_action_result(act, aid, f"(write_file {act.path} failed: {e})", is_native, ok=False)
        return
    # ---- edit_file branch -----------------------------------------
    if act.kind == "edit_file":
        if not session.config.repo:
            error_msg = "No workspace directory (config.repo) is open."
            yield ConvEvent("action_result", {"id": aid, "error": error_msg})
            session._append_action_result(act, aid, f"(edit_file {aid} failed: {error_msg})", is_native, ok=False)
            return
        target_path = tool_target_path(act.path, session.config.repo)
        error_msg = _file_tool_write_denial(act.path, session.config.repo, target_path)
        if error_msg is not None:
            yield ConvEvent("action_result", {"id": aid, "error": error_msg})
            session._append_action_result(act, aid, f"(edit_file {aid} failed: {error_msg})", is_native, ok=False)
            return
        try:
            ok, status, msg = session._do_edit_file(act, write=False)
            if not ok:
                yield ConvEvent("action_result", {"id": aid, "error": msg})
                session._append_action_result(act, aid, f"(edit_file {act.path} failed: {msg})", is_native, ok=False)
                return
            if status == "no_op":
                # The file has the target text already: no write, no checkpoint, no changed file.
                yield ConvEvent("action_result", {
                    "id": aid, "num": 1, "types": ["file"], "adapter": "local", "mode": "tool",
                    "path": act.path, "no_op": True,
                    "artifacts": [{"type": "file", "headline": msg}],
                })
                session._append_action_result(act, aid, f"({msg})", is_native)
                return

            try:
                cp_id = session._checkpoints.snapshot(
                    label=f"Before editing {act.path}",
                    trigger="edit_file",
                    session_id=session.harness_session_id or None,
                    user_ordinal=session._current_user_ordinal(),
                )
                if cp_id:
                    yield ConvEvent("checkpoint", {
                        "id": cp_id,
                        "trigger": "edit_file",
                        "label": f"Before editing {act.path}"
                    })
            except Exception as cp_err:
                import sys
                print(f"Checkpoint error before edit_file: {cp_err}", file=sys.stderr)

            diff_before = read_text_for_diff(target_path)
            ok, status, msg = session._do_edit_file(act, write=True)
            if not ok:
                yield ConvEvent("action_result", {"id": aid, "error": msg})
                session._append_action_result(act, aid, f"(edit_file {act.path} failed: {msg})", is_native, ok=False)
                return

            guard_state = getattr(session, "_turn_guard_state", None)
            if guard_state is not None:
                record_native_workspace_mutation(guard_state)

            headline = msg
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["file"], "adapter": "local", "mode": "tool",
                "path": act.path,
                "artifacts": [{"type": "file", "headline": headline}],
                **_diff_field(diff_before, target_path, act.path),
            })
            session._append_action_result(act, aid, f"(edit_file {act.path} successfully edited: {headline})", is_native)
            maybe_refresh_workspace_rules(session, act.path)
            try:
                from harness.checkpoint_hunks import record_agent_write
                record_agent_write(
                    session.config.repo,
                    act.path,
                    session_id=session.harness_session_id or None,
                )
            except Exception:
                pass
            turn_changed_files.append(target_path)
            yield from _yield_task_profile_escalation(session, turn_changed_files)
        except Exception as e:
            yield ConvEvent("action_result", {"id": aid, "error": str(e)})
            session._append_action_result(act, aid, f"(edit_file {act.path} failed: {e})", is_native, ok=False)
        return
    # ---- hash_edit branch -----------------------------------------
    if act.kind == "hash_edit":
        if not session.config.repo:
            error_msg = "No workspace directory (config.repo) is open."
            yield ConvEvent("action_result", {"id": aid, "error": error_msg})
            session._append_action_result(act, aid, f"(hash_edit {aid} failed: {error_msg})", is_native, ok=False)
            return
        target_path = tool_target_path(act.path, session.config.repo)
        error_msg = _file_tool_write_denial(act.path, session.config.repo, target_path)
        if error_msg is not None:
            yield ConvEvent("action_result", {"id": aid, "error": error_msg})
            session._append_action_result(act, aid, f"(hash_edit {aid} failed: {error_msg})", is_native, ok=False)
            return
        try:
            ok, status, msg = session._do_hash_edit(act, write=False)
            if not ok:
                yield ConvEvent("action_result", {"id": aid, "error": msg})
                session._append_action_result(act, aid, f"(hash_edit {act.path} failed: {msg})", is_native, ok=False)
                return

            try:
                cp_id = session._checkpoints.snapshot(
                    label=f"Before hash_edit {act.path}",
                    trigger="hash_edit",
                    session_id=session.harness_session_id or None,
                    user_ordinal=session._current_user_ordinal(),
                )
                if cp_id:
                    yield ConvEvent("checkpoint", {
                        "id": cp_id,
                        "trigger": "hash_edit",
                        "label": f"Before hash_edit {act.path}"
                    })
            except Exception as cp_err:
                import sys
                print(f"Checkpoint error before hash_edit: {cp_err}", file=sys.stderr)

            diff_before = read_text_for_diff(target_path)
            ok, status, msg = session._do_hash_edit(act, write=True)
            if not ok:
                yield ConvEvent("action_result", {"id": aid, "error": msg})
                session._append_action_result(act, aid, f"(hash_edit {act.path} failed: {msg})", is_native, ok=False)
                return

            guard_state = getattr(session, "_turn_guard_state", None)
            if guard_state is not None:
                record_native_workspace_mutation(guard_state)

            headline = f"hash_edit {act.path}: {msg}"
            hash_edit_result = {
                "id": aid, "num": 1, "types": ["file"], "adapter": "local", "mode": "tool",
                "path": act.path,
                "artifacts": [{"type": "file", "headline": headline}],
                **_diff_field(diff_before, target_path, act.path),
            }
            # AST preview (round 6, opt-in): structural diff
            # computed by _do_hash_edit on the write pass.
            ast_preview = getattr(session, "_last_ast_preview", None)
            if ast_preview and ast_preview.get("available"):
                hash_edit_result["ast_preview"] = ast_preview
            session._last_ast_preview = None
            yield ConvEvent("action_result", hash_edit_result)
            session._append_action_result(act, aid, f"(hash_edit {act.path} successfully applied: {headline})", is_native)
            maybe_refresh_workspace_rules(session, act.path)
            try:
                from harness.checkpoint_hunks import record_agent_write
                record_agent_write(
                    session.config.repo,
                    act.path,
                    session_id=session.harness_session_id or None,
                )
            except Exception:
                pass
            turn_changed_files.append(target_path)
            yield from _yield_task_profile_escalation(session, turn_changed_files)
        except Exception as e:
            yield ConvEvent("action_result", {"id": aid, "error": str(e)})
            session._append_action_result(act, aid, f"(hash_edit {act.path} failed: {e})", is_native, ok=False)
        return
    # ---- run_command branch ---------------------------------------
    if act.kind == "run_command":
        command = act.command or ""
        if not session.config.repo:
            error_msg = "No workspace directory (config.repo) is open."
            yield ConvEvent("action_result", {
                "id": aid, "error": error_msg, "kind": "run_command", "command": command,
            })
            session._append_action_result(act, aid, f"(run_command {aid} failed: {error_msg})", is_native, ok=False)
            return
        # Indexing uses the same durable receipt as explicit background work.
        from harness.command_jobs import (
            release_command_job_launch,
            build_pending_receipt,
            claim_command_job_launch,
            finish_foreground_command_job,
            lookup_command_job,
            is_background_run_command,
            codegraph_index_runtime_command,
            register_foreground_command_job,
            secret_free_command_preview,
            start_background_run_command,
        )
        from harness import task_container
        from harness._exec import _puppetmaster_cmd

        # A background job runs on this machine. A command of the task belongs in its container.
        in_container = task_container.active()
        if in_container and is_background_run_command(act):
            error_msg = ("background=true does not work in this task container. Start the command with "
                         "nohup <command> > /tmp/out.log 2>&1 & and read the log.")
            yield ConvEvent("action_result", {
                "id": aid, "error": error_msg, "kind": "run_command", "command": command, "status": "error",
            })
            session._append_action_result(act, aid, f"(run_command {aid} NOT RUN: {error_msg})", is_native, ok=False)
            return
        indexing_command = None if in_container else codegraph_index_runtime_command(
            command,
            _puppetmaster_cmd("codegraph", for_shell=True),
        )
        if indexing_command is not None:
            from dataclasses import replace

            act = replace(act, command=indexing_command, background=True, timeout_s=0)
            command = indexing_command
        if is_background_run_command(act):
            try:
                receipt = start_background_run_command(session, act, aid)
                if indexing_command is not None:
                    receipt['message'] = (
                        'Marionette backgrounded CodeGraph for observable indexing; '
                        'quiet mode was removed. Inspect the tracked job output.'
                    )
            except Exception as exc:
                yield ConvEvent("action_result", {
                    "id": aid,
                    "error": str(exc),
                    "kind": "run_command",
                    "command": secret_free_command_preview(command),
                    "status": "error",
                })
                session._append_action_result(
                    act, aid, f"(run_command {aid} background failed: {exc})",
                    is_native, ok=False,
                )
                return
            result = {
                **receipt,
                "id": aid,
                "kind": "run_command",
                "status": receipt.get("status") or "pending",
                "job_id": receipt.get("job_id"),
                "session_id": receipt.get("session_id"),
                "action_id": receipt.get("action_id") or aid,
                "command_fingerprint": receipt.get("command_fingerprint"),
                "command_preview": receipt.get("command_preview"),
                "cwd": receipt.get("cwd"),
                "started_at": receipt.get("started_at"),
                "terminal_receipt": receipt.get("terminal_receipt"),
                "message": receipt.get("message") or "",
                "goal": receipt.get("command_preview") or "",
                "num": 1,
                "types": ["command"],
                "adapter": "command",
                "mode": "background",
                "source": receipt.get("source") or "harness",
                "accounting_owned": bool(receipt.get("accounting_owned", True)),
                "accounting_scope": receipt.get("accounting_scope") or "marionette",
                "artifacts": [{
                    "type": "command",
                    "headline": (
                        f"background {receipt.get('status')} · job {receipt.get('job_id')}"
                    ),
                }],
            }
            yield ConvEvent("action_result", result)
            session._append_action_result(
                act,
                aid,
                json.dumps(receipt),
                is_native,
            )
            _note_turn_command(session)
            return
        # FULL-AUTO safety + cancellable execution live in
        # ToolDispatchMixin._do_run_command; yield/append stay here.
        # Foreground still holds the turn, but a local-cmd-* row makes Stop
        # and search_state able to find the in-flight/cancelled command.
        job_id = ""
        try:
            job_id = register_foreground_command_job(session, act, aid)
            claimed = claim_command_job_launch(session, job_id)
        except Exception as exc:
            yield ConvEvent("action_result", {
                "id": aid, "kind": "run_command", "status": "error", "error": str(exc),
            })
            session._append_action_result(act, aid, str(exc), is_native, ok=False)
            return
        if not claimed:
            receipt = build_pending_receipt(lookup_command_job(session, job_id) or {})
            yield ConvEvent("action_result", {**receipt, "id": aid, "kind": "run_command"})
            session._append_action_result(act, aid, json.dumps(receipt), is_native)
            return
        command_may_have_run = False
        command_context_recorded = False
        backgrounded = False
        try:
            command_may_have_run = True
            ok, status, val = session._do_run_command(act, job_id=job_id)
            command_may_have_run = status not in {"blocked", "repo_not_open"}
            if command_may_have_run:
                guard_state = getattr(session, "_turn_guard_state", None)
                if guard_state is not None:
                    record_run_command_completion(guard_state, act)
                    command_context_recorded = True
            if status == "backgrounded":
                # The runner thread owns the row now: it settles the receipt
                # and releases the launch claim when the process ends.
                backgrounded = True
                mark_running = getattr(session, "_mark_command_job_running", None)
                if callable(mark_running):
                    mark_running(job_id)
                published = True
            else:
                published = finish_foreground_command_job(session, job_id, ok, status, val)
        except Exception:
            # The executor may have produced effects before losing its result.
            if command_may_have_run and not command_context_recorded:
                guard_state = getattr(session, "_turn_guard_state", None)
                if guard_state is not None:
                    record_run_command_completion(guard_state, act)
            published = False
        finally:
            if not backgrounded:
                release_command_job_launch(session, job_id)
        if backgrounded:
            receipt = val if isinstance(val, dict) else {}
            yield ConvEvent("action_result", {
                **receipt,
                "id": aid,
                "kind": "run_command",
                "status": "running",
                "job_id": job_id,
                "mode": "background",
                "goal": receipt.get("command_preview") or "",
                "artifacts": [{
                    "type": "command",
                    "headline": f"moved to background · job {job_id}",
                }],
            })
            session._append_action_result(act, aid, json.dumps(receipt), is_native)
            _note_turn_command(session)
            return
        if not published:
            receipt = build_pending_receipt(lookup_command_job(session, job_id) or {})
            yield ConvEvent("action_result", {**receipt, "id": aid, "kind": "run_command"})
            session._append_action_result(act, aid, json.dumps(receipt), is_native)
            return
        if not ok:
            if status == "blocked":
                block = val if isinstance(val, dict) else {"message": str(val)}
                block_msg = block.get("message") or str(val)
                command_hash = block.get("command_hash") or ""
                pending = session.register_pending_command_approval(
                    command=command,
                    command_hash=command_hash,
                    action_id=aid,
                    category=block.get("category") or "",
                    reason=block.get("reason") or "",
                    matched=block.get("matched") or "",
                )
                yield ConvEvent("command_approval_pending", {
                    "id": aid,
                    "approval_protocol": pending["approval_protocol"],
                    "approval_id": pending["approval_id"],
                    "action_id": pending["action_id"],
                    "command": command,
                    "command_hash": command_hash,
                    "session_id": pending.get("session_id"),
                    "workspace_root": pending.get("workspace_root"),
                    "category": pending.get("category") or block.get("category"),
                    "reason": pending.get("reason") or block.get("reason"),
                    "matched": pending.get("matched") or block.get("matched"),
                    **(
                        {"suggested_amendment": pending["suggested_amendment"]}
                        if pending.get("suggested_amendment")
                        else {}
                    ),
                    **(
                        {"smart_approve": pending["smart_approve"]}
                        if isinstance(pending.get("smart_approve"), dict)
                        and pending["smart_approve"].get("action")
                        else {}
                    ),
                })
                # Pair action_start so turn-end settle cannot invent opaque
                # "missing action_result" while the approval card is open.
                yield ConvEvent("action_result", {
                    "id": aid,
                    "kind": "run_command",
                    "command": command,
                    "status": "pending_approval",
                    "message": block_msg,
                    "cwd": block.get("cwd") or session.config.repo,
                    # Recovery handle only: the command was not run or saved.
                    "retry_handle": block.get("retry_handle") or command_hash,
                    "command_preview": block.get("command_preview") or "",
                    "recovery": block.get("recovery") or "",
                    **({"job_id": job_id} if job_id else {}),
                })
                session._append_action_result(act, aid, f"(run_command {aid} {block_msg})", is_native)
                return
            # cancelled / timeout / error: preserve partial output + exit_code.
            if status in ("cancelled", "timeout", "error") and isinstance(val, dict):
                output = val.get("output") or ""
                try:
                    exit_code = int(val.get("exit_code"))
                except (TypeError, ValueError):
                    exit_code = -1
                run_status = str(val.get("status") or status)
                ui_output = _truncate_run_command_ui_output(output)
                headline = _run_command_artifact_headline(
                    exit_code, ui_output, status=run_status,
                )
                result = {
                    "id": aid,
                    "kind": "run_command",
                    "goal": command,
                    "command": command,
                    "exit_code": exit_code,
                    "output": ui_output,
                    "status": run_status,
                    "cwd": val.get("cwd") or session.config.repo,
                    "num": 1,
                    "types": ["command"],
                    "adapter": "local",
                    "mode": "tool",
                    "artifacts": [{"type": "command", "headline": headline}],
                }
                if job_id:
                    result["job_id"] = job_id
                for key in ("hint", "spill_uri", "output_spilled", "output_chars"):
                    if val.get(key) not in (None, ""):
                        result[key] = val[key]
                # timeout/error also set error so cards stay expanded; cancelled
                # relies on status so the UI can map it to an interrupted outcome.
                if run_status in ("timeout", "error"):
                    result["error"] = run_status
                yield ConvEvent("action_result", result)
                session._append_action_result(
                    act,
                    aid,
                    _with_command_footer(
                        f"(run_command {aid} {run_status} with exit code {exit_code})\n{output}",
                        val,
                    ),
                    is_native,
                    ok=False,
                )
                _note_turn_command(session)
                return
            yield ConvEvent("action_result", {
                "id": aid, "error": val, "kind": "run_command", "command": command,
                **({"job_id": job_id} if job_id else {}),
            })
            session._append_action_result(act, aid, f"(run_command {aid} failed: {val})", is_native, ok=False)
            return
        output = val["output"]
        exit_code = val["exit_code"]
        run_status = str(val.get("status") or "ok")
        if run_status in ("success", ""):
            run_status = "ok"
        ui_output = _truncate_run_command_ui_output(output)
        headline = _run_command_artifact_headline(
            exit_code, ui_output, status=run_status,
        )
        result = {
            "id": aid,
            "kind": "run_command",
            "goal": command,
            "command": command,
            "exit_code": exit_code,
            "output": ui_output,
            "status": run_status,
            "cwd": val.get("cwd") or session.config.repo,
            "num": 1,
            "types": ["command"],
            "adapter": "local",
            "mode": "tool",
            "artifacts": [{"type": "command", "headline": headline}],
        }
        if job_id:
            result["job_id"] = job_id
        for key in ("hint", "spill_uri", "output_spilled", "output_chars"):
            if val.get(key) not in (None, ""):
                result[key] = val[key]
        if run_status == "ok" and exit_code == 0:
            try:
                verify_fold = session.apply_todo_verification(
                    command, exit_code, run_status,
                )
            except Exception:
                verify_fold = None
            if verify_fold:
                result["todos"] = verify_fold
                todo_sid = str(
                    getattr(session, "harness_session_id", "") or ""
                ).strip()
                if todo_sid:
                    result["session_id"] = todo_sid
        yield ConvEvent("action_result", result)
        if run_status == "ok":
            hist = (
                f"(run_command {aid} completed with exit code {exit_code})\n"
                f"{output}"
            )
        else:
            # e.g. truncated: still a finished process, but not a clean ok.
            hist = (
                f"(run_command {aid} {run_status} with exit code {exit_code})\n"
                f"{output}"
            )
        session._append_action_result(
            act, aid,
            _with_command_footer(hist, val) if run_status == "ok" and exit_code == 0 else
            json.dumps({**val, "output": _with_command_footer(hist, val)}),
            is_native, ok=False if exit_code != 0 else True if run_status == "ok" else None,
        )
        _note_turn_command(session, _command_verification(command, run_status, exit_code))
        return
    # ---- run_command_batch branch (Wave 3) -------------------------
    if act.kind == "run_command_batch":
        from harness.command_batches import (
            COMMAND_BATCH_ADAPTER,
            COMMAND_BATCH_KIND,
            start_command_batch,
        )
        if not session.config.repo:
            error_msg = "No workspace directory (config.repo) is open."
            yield ConvEvent("action_result", {
                "id": aid,
                "error": error_msg,
                "kind": COMMAND_BATCH_KIND,
            })
            session._append_action_result(
                act, aid, f"(run_command_batch {aid} failed: {error_msg})",
                is_native, ok=False,
            )
            return
        try:
            # Replay identity is the provider's call id (a re-sent call must
            # reconcile its earlier batch); aid is only the card's UI identity.
            receipt = start_command_batch(
                session,
                list(getattr(act, "commands", None) or []),
                str(getattr(act, "tool_call_id", None) or "").strip() or aid,
                max_concurrency=int(getattr(act, "max_concurrency", 0) or 0) or None,
            )
        except Exception as exc:
            yield ConvEvent("action_result", {
                "id": aid,
                "error": str(exc),
                "kind": COMMAND_BATCH_KIND,
                "status": "error",
            })
            session._append_action_result(
                act, aid, f"(run_command_batch {aid} failed: {exc})",
                is_native, ok=False,
            )
            return
        result = {
            "id": aid,
            "kind": COMMAND_BATCH_KIND,
            "status": receipt.get("status") or "pending",
            "job_id": receipt.get("job_id") or receipt.get("batch_id"),
            "batch_id": receipt.get("batch_id") or receipt.get("job_id"),
            "session_id": receipt.get("session_id"),
            "action_id": receipt.get("action_id") or aid,
            "child_job_ids": receipt.get("child_job_ids") or [],
            "children": receipt.get("children") or [],
            "child_count": receipt.get("child_count") or 0,
            "max_concurrency": receipt.get("max_concurrency") or 0,
            "mixed_terminal": bool(receipt.get("mixed_terminal")),
            "cwd": receipt.get("cwd"),
            "started_at": receipt.get("started_at"),
            "terminal_receipt": receipt.get("terminal_receipt"),
            "recovery_state": receipt.get("recovery_state"),
            "recovery_receipt": receipt.get("recovery_receipt"),
            "message": receipt.get("message") or "",
            "goal": f"command batch ({receipt.get('child_count') or 0} commands)",
            "num": int(receipt.get("child_count") or 0) or 1,
            "types": ["command_batch"],
            "adapter": COMMAND_BATCH_ADAPTER,
            "role": COMMAND_BATCH_ADAPTER,
            "mode": "batch",
            "source": receipt.get("source") or "harness",
            "accounting_owned": bool(receipt.get("accounting_owned", True)),
            "accounting_scope": receipt.get("accounting_scope") or "marionette",
            "replayed": bool(receipt.get("replayed")),
            "artifacts": [{
                "type": "command_batch",
                "headline": (
                    f"batch {receipt.get('status')} · job {receipt.get('job_id')} · "
                    f"{receipt.get('child_count') or 0} children"
                ),
            }],
        }
        yield ConvEvent("action_result", result)
        session._append_action_result(
            act,
            aid,
            json.dumps(receipt, ensure_ascii=False),
            is_native,
        )
        _note_turn_command(session)
        return
    # ---- run_ipython branch (persistent session kernel) ------------
    if act.kind == "run_ipython":
        ok, status, val = session._do_run_ipython(act)
        if ok:
            from .ipython_kernel import CELL_RESULT_PREFIX

            output = ""
            backend = "stdlib"
            cwd = ""
            if isinstance(val, dict):
                output = str(val.get("output") or "")
                backend = str(val.get("backend") or backend)
                cwd = str(val.get("cwd") or "")
            else:
                output = str(val)
            headline = f"ipython ({backend})"
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["ipython"], "adapter": "local",
                "mode": "tool", "kind": "run_ipython",
                "artifacts": [{"type": "ipython", "headline": headline}],
                "output": output[:4096],
                "backend": backend,
                "cwd": cwd,
            })
            session._append_action_result(
                act, aid,
                f"{CELL_RESULT_PREFIX}{backend}] ok)\n{output}",
                is_native,
            )
            _note_turn_command(session)
        else:
            err = val
            if isinstance(val, dict):
                # What the cell printed before the error is a part of the answer.
                err = "\n".join(str(t) for t in (val.get("output"), val.get("error")) if t) or val
            yield ConvEvent("action_result", {
                "id": aid, "error": err, "kind": "run_ipython", "status": status,
            })
            session._append_action_result(
                act, aid, f"(run_ipython {status}: {err})", is_native, ok=False,
            )
        return
    # ---- search_tools branch ---------------------------------------
    if act.kind == "search_tools":
        try:
            ok, status, val = session._do_search_tools(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)

        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["search_tools"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "search_tools", "headline": f"Tool search: {act.query or 'activate'}"}],
            })
            session._append_action_result(act, aid, f"(search_tools returned)\n{val}", is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(search_tools failed: {val})", is_native)
        return
    # ---- search_state branch ---------------------------------------
    if act.kind == "search_state":
        try:
            ok, status, val = session._do_search_state(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)

        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["search_state"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "search_state", "headline": f"State search: {act.query}"}],
            })
            session._append_action_result(act, aid, f"(search_state returned)\n{val}", is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(search_state failed: {val})", is_native)
        return
    # ---- search_archive / read_archived_chat -----------------------
    if act.kind in ("search_archive", "read_archived_chat"):
        handler = (
            session._do_search_archive if act.kind == "search_archive"
            else session._do_read_archived_chat
        )
        try:
            ok, status, val = handler(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)
        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": [act.kind], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": act.kind, "headline": act_goal or act.kind}],
            })
            session._append_action_result(act, aid, f"({act.kind} returned)\n{val}", is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"({act.kind} failed: {val})", is_native)
        return
    # ---- session scratch bindings ----------------------------------
    if act.kind in ("store_scratch", "load_scratch", "list_scratch", "clear_scratch"):
        handler = {
            "store_scratch": session._do_store_scratch,
            "load_scratch": session._do_load_scratch,
            "list_scratch": session._do_list_scratch,
            "clear_scratch": session._do_clear_scratch,
        }[act.kind]
        try:
            ok, status, val = handler(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)
        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": [act.kind], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": act.kind, "headline": act.kind}],
            })
            session._append_action_result(act, aid, f"({act.kind} returned)\n{val}", is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"({act.kind} failed: {val})", is_native)
        return
    # ---- session kernel L2 bindings --------------------------------
    if act.kind in ("bind_kernel", "show_kernel", "list_kernel", "clear_kernel"):
        handler = {
            "bind_kernel": session._do_bind_kernel,
            "show_kernel": session._do_show_kernel,
            "list_kernel": session._do_list_kernel,
            "clear_kernel": session._do_clear_kernel,
        }[act.kind]
        try:
            ok, status, val = handler(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)
        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": [act.kind], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": act.kind, "headline": act.kind}],
            })
            session._append_action_result(act, aid, f"({act.kind} returned)\n{val}", is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"({act.kind} failed: {val})", is_native)
        return
    # ---- native browser / computer-use tools ----------------------
    if act.kind in ("browser_navigate", "browser_snapshot", "browser_click",
                    "browser_type", "browser_scroll", "browser_back",
                    "browser_get_text", "browser_screenshot",
                    "browser_auth_handoff", "browser_tabs", "browser_tab_activate", "computer_use", "browser_input"):
        from . import seal
        if seal.is_strict(str(getattr(session, "harness_session_id", "") or "")):
            err = (f"{act.kind} is not available in a strict encrypted session: the browser "
                   "keeps one plain-text profile for every session")
            yield ConvEvent("action_result", {"id": aid, "error": err})
            session._append_action_result(act, aid, f"({act.kind} failed: {err})", is_native)
            return
        try:
            from . import browser as _browser
            from .pilot import text_of
            bargs = act.arguments or {}
            url = text_of(bargs, "url") or act.url
            browser_session_id = str(getattr(session, "harness_session_id", "") or "")
            if act.kind == "computer_use":
                from .desktop_browser import call
                res = call(browser_session_id, "computer", bargs)
            elif act.kind == "browser_navigate":
                res = _browser.browser_navigate(url, session_id=browser_session_id)
            elif act.kind == "browser_input":
                res = _browser.browser_input(session_id=browser_session_id, **bargs)
            elif act.kind == "browser_snapshot":
                res = _browser.browser_snapshot(session_id=browser_session_id)
            elif act.kind == "browser_click":
                res = _browser.browser_click(text_of(bargs, "ref") or act.ref, session_id=browser_session_id)
            elif act.kind == "browser_type":
                res = _browser.browser_type(
                    text_of(bargs, "ref") or act.ref, text_of(bargs, "text", "value") or act.text, session_id=browser_session_id)
            elif act.kind == "browser_scroll":
                res = _browser.browser_scroll(text_of(bargs, "direction") or act.direction or "down", session_id=browser_session_id)
            elif act.kind == "browser_back":
                res = _browser.browser_back(session_id=browser_session_id)
            elif act.kind == "browser_get_text":
                res = _browser.browser_get_text(session_id=browser_session_id)
            elif act.kind == "browser_auth_handoff":
                from . import desktop_browser
                if desktop_browser.configured():
                    res = _browser.browser_navigate(url, session_id=browser_session_id)
                    if res.startswith("Navigated"):
                        res += "\nComplete login in the visible Browser pane, then take a new snapshot. Do not paste passwords or cookies into chat."
                else:
                    from .browser_auth import browser_auth_handoff
                    res = browser_auth_handoff(url)
            elif act.kind == "browser_tabs":
                res = _browser.browser_tabs(session_id=browser_session_id)
            elif act.kind == "browser_tab_activate":
                res = _browser.browser_tab_activate(text_of(bargs, "tab_id"), session_id=browser_session_id)
            else:  # browser_screenshot
                res = _browser.browser_screenshot(session_id=browser_session_id)
        except Exception as e:
            res = f"Error: {e}"
        yield ConvEvent("action_result", {
            "id": aid, "num": 1, "types": [act.kind], "adapter": "local", "mode": "tool",
            "artifacts": [{"type": act.kind, "headline": act.kind}],
        })
        session._append_action_result(act, aid, f"({act.kind} returned)\n{res}", is_native)
        return
    # ---- query_wiki branch ----------------------------------------
    if act.kind == "query_wiki":
        question = str(act.arguments.get("question") or "")
        if not session._wiki.configured:
            res = "wiki not configured"
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["query_wiki"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "query_wiki", "headline": f"Wiki: {question}"}],
            })
            session._append_action_result(act, aid, f"(query_wiki '{question}' returned)\n{res}", is_native)
            return

        try:
            res, timed_out = run_with_tool_deadline(
                session, "query_wiki", lambda: session._wiki.query(question),
            )
            if timed_out:
                raise TimeoutError("tool call timed out after %dms" % timed_out)
            # Grounded synthesis: fold the raw wiki result through
            # harness.nl_memory.answer_from_memory so the surfaced
            # text is a concise, cited answer instead of a raw dump.
            # Everything here is best-effort: on ANY failure we fall
            # straight back to the exact prior behavior (raw res).
            surfaced = f"(query_wiki '{question}' returned)\n{res}"
            try:
                grounded = session._grounded_wiki_answer(question, res)
                if grounded:
                    surfaced = (
                        f"(query_wiki '{question}' returned)\n"
                        f"{grounded}\n\n"
                        f"--- raw wiki result ---\n{res}"
                    )
            except Exception:
                # Never regress the raw-dump path.
                surfaced = f"(query_wiki '{question}' returned)\n{res}"
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["query_wiki"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "query_wiki", "headline": f"Wiki: {question}"}],
            })
            session._append_action_result(act, aid, surfaced, is_native)
        except Exception as e:
            yield ConvEvent("action_result", {"id": aid, "error": str(e)})
            session._append_action_result(act, aid, f"(query_wiki '{question}' failed: {e})", is_native)
        return
    # ---- MCP tool call branch -------------------------------------
    if act.kind == "call_mcp":
        if session._mcp is None:
            yield ConvEvent("action_result", {"id": aid, "error": "MCP not available"})
            session._append_action_result(act, aid, f"(mcp {aid} unavailable)", is_native)
            return
        from .send_loop_dispatch import (
            _TRACKABLE_SWARM_REFUSAL,
            is_untracked_pm_start_tool,
        )
        if is_untracked_pm_start_tool(str(act.tool or "")):
            yield ConvEvent("action_result", {
                "id": aid,
                "error": _TRACKABLE_SWARM_REFUSAL,
            })
            session._append_action_result(
                act, aid, f"(mcp {act.tool} refused: untracked start_*)", is_native,
            )
            return
        try:
            if act.tool:
                session._tool_catalog.activate([act.tool])
            out, timed_out = run_with_tool_deadline(
                session, "call_mcp", lambda: session._mcp.call(act.tool, act.arguments),
            )
            if timed_out:
                raise TimeoutError("tool call timed out after %dms" % timed_out)
            text, images = mcp_result_parts(out)
        except Exception as e:
            yield ConvEvent("action_result", {"id": aid, "error": f"mcp: {e}"})
            session._append_action_result(
                act, aid, f"(mcp {act.tool} failed: {e}){lost_reply_text(session._mcp, act.tool, e)}", is_native)
            return
        sees_images = bool(images) and session_supports_native_images(session)
        if images and not sees_images:
            text += f"\n(The pilot model cannot see images, so {len(images)} image(s) are not shown.)"
        yield ConvEvent("action_result", {
            "id": aid, "tool": act.tool, "num": 1,
            "types": ["mcp"], "adapter": "mcp", "mode": "tool",
            "artifacts": [{"type": "mcp", "headline": f"{act.tool}: {text[:120]}"}],
        })
        # The full text: _append_action_result spills a large result to disk.
        session._append_action_result(act, aid, f"(mcp {act.tool} returned)\n{text}", is_native)
        if sees_images:
            from .vision import image_data_url

            parts: list = [{"type": "text", "text": f"[native vision: images from MCP tool {act.tool}]"}]
            for n, (mime, raw) in enumerate(images, 1):
                try:
                    url = image_data_url(raw, mime, f"{act.tool} image {n}")
                except ValueError as exc:
                    parts.append({"type": "text", "text": str(exc)})
                    continue
                parts.append({"type": "image_url", "image_url": {"url": url}})
            session._history.append({"role": "user", "content": parts})
        return
    if act.kind == "manage_mcp":
        if session._mcp is None:
            yield ConvEvent("action_result", {"id": aid, "error": "MCP not available"})
            session._append_action_result(act, aid, "(manage_mcp unavailable)", is_native)
            return
        import json as _json_mcp
        from .mcp_manager import redact_mcp_secrets
        args = act.arguments if isinstance(act.arguments, dict) else {}
        try:
            action = str(args.get("action") or "").strip().lower()
            out = session._mcp.manage(
                action,
                name=str(args.get("name") or act.path or ""),
                url=str(args.get("url") or act.url or ""),
                command=str(args.get("command") or act.command or ""),
                args=args.get("args") if isinstance(args.get("args"), list) else None,
                env=args.get("env") if isinstance(args.get("env"), dict) else None,
                confirm=bool(args.get("confirm")),
            )
            if action in ("add", "remove", "refresh", "reload", "start", "stop"):
                inv = getattr(session, "_invalidate_tools_schema", None)
                if callable(inv):
                    try:
                        inv()
                    except Exception:
                        pass
            # Never echo mcp.json env/headers secrets into the transcript.
            text = _json_mcp.dumps(redact_mcp_secrets(out), indent=2)[:4000]
        except Exception as e:
            yield ConvEvent("action_result", {"id": aid, "error": f"manage_mcp: {e}"})
            session._append_action_result(act, aid, f"(manage_mcp failed: {e})", is_native)
            return
        headline = act_goal or "manage_mcp"
        yield ConvEvent("action_result", {
            "id": aid, "num": 1,
            "types": ["manage_mcp"], "adapter": "mcp", "mode": "tool",
            "artifacts": [{"type": "manage_mcp", "headline": headline}],
        })
        session._append_action_result(
            act, aid, f"(manage_mcp {headline} returned)\n{text}", is_native,
        )
        return

    if act.kind == "cancel_job":
        try:
            ok, status, val = session._do_cancel_job(act)
        except Exception as exc:
            ok, status, val = False, "exception", str(exc)
        if ok:
            yield ConvEvent("action_result", {
                "id": aid, "num": 1, "types": ["cancel_job"], "adapter": "local", "mode": "tool",
                "artifacts": [{"type": "cancel_job", "headline": act_goal or "cancel_job"}],
            })
            session._append_action_result(act, aid, f"(cancel_job returned)\n{val}", is_native)
        else:
            yield ConvEvent("action_result", {"id": aid, "error": val})
            session._append_action_result(act, aid, f"(cancel_job failed: {val})", is_native)
        return

    err = f"Unhandled local action kind: {act.kind}"
    yield ConvEvent("action_result", {"id": aid, "error": err})
    session._append_action_result(act, aid, err, is_native)
