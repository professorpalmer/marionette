from __future__ import annotations

"""Send-loop mixin for ConversationalSession.

Extracted mechanically from harness/conversation.py to continue decomposing the
ConversationalSession god-object, matching ToolDispatchMixin / BusyControlMixin
contract: these methods operate through `self` (history, busy lock, cancel,
display transcript, pilot, …) provided by the concrete class -- the mixin
defines no state and no __init__.

Owns the turn orchestration entrypoints ``send`` / ``_send_locked`` /
``_send_locked_inner`` plus the small private helpers that exist only to
support that loop (``_is_correction``, ``_get_codegraph_context``). Native /
sidecar image prep lives in ``send_image_prep``. Background thread targets,
stream-queue drain, per-step metering, prefetch pool, idle steer/queue
finalization, read-only/local tool-result assembly, auto-verify, and
action-goal labeling live in ``send_loop_phases``; the per-step action
spree (guards / prefetch / advisor / fan-out) lives in ``send_loop_actions``;
swarm/implement/parallel/route_task/memory dispatch lives in
``send_loop_dispatch`` so the kernel stays the public orchestration surface.
Busy lock lifecycle stays on BusyControlMixin; per-tool ``_do_*`` handlers
stay on ToolDispatchMixin.

CRITICAL invariants — zero behavior change:
- ConvEvent kinds/shapes unchanged
- busy acquire/release/generation unchanged
- SSE detach != cancel
- steer/queue/interrupt/resume semantics unchanged
- tool dispatch still calls mixin ``_do_*`` methods

Method Resolution Order keeps behavior identical: ``send`` still resolves via
inheritance on ConversationalSession.
"""

import os
import re
import subprocess
import sys
import time
from typing import Any, Generator, Iterator, Optional

from ._exec import _puppetmaster_available, _puppetmaster_cmd  # noqa: F401 — test patch surface
from ._exec import module_argv
from .pilot import (
    PilotError,
    parse_pilot_turn,
)
from .pilot_tool_recovery import (
    apply_invalid_only_streak,
    invalid_only_halt_reason,
    parse_native_tool_turn,
)
from .display_rows import assistant_message_row, card_result
from .local_models import local_send_stale_seconds
from .send_image_prep import prepare_turn_images
from .send_loop_actions import execute_turn_actions, refuse_unreadable_calls
from .send_loop_dispatch import DISPATCH_ACTION_KINDS
from .terminal_empty_recovery import (
    last_batch_had_error,
    note_tool_batch,
    step_recovery,
)
from .reasoning_effort import session_reasoning
from .send_loop_phases import (
    reset_fresh_turn_state,
    account_provider_attempt,
    classified_finish_kwargs,
    dispatch_pilot_provider_call,
    drain_idle_turn,
    settle_provider_step_terminal,
    begin_step_limit_close,
    emit_loop_exit_close,
    emit_stagnation_halt,
    finalize_assistant_turn,
    native_tools_blocked,
    record_provider_dispatch_error_receipt,
    place_step_prose,
    record_step_reasoning,
    iter_stream_fault_retry,
    resolve_emit_say_texts,
    StreamFaultWaits,
    cut_for_steer,
    run_auto_verify,
    stoppable_request,
    stoppable_steps,
    yield_dispatch_failure,
    yield_session_interrupted,
)
from .terminal_cause import (
    TERMINAL_DRIVER_SWAP,
    TERMINAL_EMPTY_LOOP,
    TERMINAL_INVALID_TOOL,
    TERMINAL_NATURAL,
    TERMINAL_TURN_BUDGET,
    finalize_stop_cause,
)
from .stream_performance import (
    StreamTimingAccumulator,
    make_stream_timing_accumulator,
    reset_provider_step_timing,
    reset_timing_before_step,
    timed_phase,
    yield_timed_phase,
)
from .text_clean import clean_say
from pmharness.drivers.base import stamp_assistant_phase
from .tool_dispatch import _strip_ansi, is_safe_path
from .send_loop_secrets import (
    iter_extracted_secret_turn,
    iter_secret_action_turn,
    peel_secret_request_message,
)
from .goal_mode import (
    ACTING_PLACEHOLDER,
    maybe_enqueue_session_goal_continuation,
    maybe_inject_goal_continue,
    reset_turn_goal_state,
    goal_mode_continue_cap,
    turn_progress,
)
from .session_goal import CONTINUATION_HEAD, NO_PROGRESS_LIMIT


POST_SWARM_SYNTHESIS_NUDGE = (
    "(system) The synchronous swarm has completed. "
    "Summarize its completed findings from the complete PM swarm artifact "
    "manifest already pushed into the result. Preserve any partial-delivery warning. "
    "Do not call tools, make plans, or emit progress updates; "
    "return only a concise user-facing synthesis."
)
POST_SWARM_SYNTHESIS_FALLBACK = (
    "The completed swarm did not return a user-facing synthesis. "
    "Its machine-owned PM artifact receipt and inspectable artifact links remain "
    "available in the swarm result above."
)


def _display_card(rows: Any, card_id: str) -> Optional[dict]:
    """Newest display card with this id, or None."""
    for row in reversed(rows or ()):
        if isinstance(row, dict) and row.get("type") == "card" and row.get("id") == card_id:
            return row
    return None


def post_swarm_synthesis_decision(
    *,
    synchronous_swarms: int,
    step_emitted_user_prose: bool,
    nudge_sent: bool,
) -> str:
    """Choose whether a completed synchronous swarm needs one final synthesis."""
    if not synchronous_swarms or step_emitted_user_prose:
        return "none"
    return "fallback" if nudge_sent else "nudge"


def _reply_due(classified: Any, user_message: str, resume: bool, synchronous_swarms: int) -> bool:
    """Whether a person waits for text after a clean finish.

    A job notice or a goal continuation can end without a reply, and a turn
    with a synchronous swarm has its own synthesis nudge."""
    return (
        finalize_stop_cause(classified) == TERMINAL_NATURAL
        and not resume
        and not synchronous_swarms
        and not (user_message or "").startswith(CONTINUATION_HEAD)
    )


def _synthesis_only_turn(
    active: bool, turn: Any, tool_calls: list,
) -> tuple[Any, list]:
    """Strip provider tool calls from the hidden synthesis retry."""
    if not active:
        return turn, tool_calls
    turn.actions = []
    return turn, []


def _build_step_tools(synthesis_nudge_active: bool, build_tools: Any) -> list:
    """Hide visible tools during the tool-free synthesis retry."""
    return [] if synthesis_nudge_active else build_tools()


def emit_turn_task_profile(session: Any, user_message: str) -> Iterator[Any]:
    """Classify adaptive depth for a fresh user turn and emit a ConvEvent."""
    from .conversation import ConvEvent
    from .send_loop_phases import begin_turn_task_kernel

    begin_turn_task_kernel(session, user_message)
    try:
        try:
            from .jev.judge import prefetch_turn_judgment

            prefetch_turn_judgment(session, user_message)
        except Exception:
            pass
        profile = session._resolve_task_profile_for_turn(user_message)
        yield ConvEvent("task_profile", {
            "profile": profile,
            "source": getattr(session, "_task_profile_source", "") or "",
            "escalated_from": getattr(session, "_task_profile_escalated_from", None),
        })
    except Exception:
        session._task_profile = "STANDARD"
        session._task_profile_source = "heuristic"
        session._task_profile_escalated_from = None


def profile_skips_auto_inject(session: Any, user_message: str = "") -> tuple[bool, bool]:
    """Skip automatic grounding for MICRO and conversational follow-ups."""
    try:
        from .task_profile import profile_skips_codegraph, profile_skips_wiki

        profile = getattr(session, "_task_profile", "") or ""
        return (
            profile_skips_codegraph(profile, user_message),
            profile_skips_wiki(profile, user_message),
        )
    except Exception:
        return False, False


# After emergency compact, a remaining "overflow" on a tiny history is almost
# always a misclassified provider 400 (completion max_tokens), not a window blow.
OVERFLOW_RETRY_SMALL_CONTEXT_TOKENS = 16_000
# HTTP 413 is a byte-size error. Retry while serialized history shrinks, not
# forever and not on a flat token heuristic (images are priced cheap).
OVERFLOW_RETRY_MAX_ATTEMPTS = 3


def format_overflow_persist_error(
    raw: str,
    estimated_tokens: int,
    humanize: Any,
) -> str:
    """Humanize a second overflow after emergency compact. Never the raw persist string."""
    text = str(raw or "").strip() or "the provider rejected the compacted turn"
    if int(estimated_tokens or 0) < OVERFLOW_RETRY_SMALL_CONTEXT_TOKENS:
        try:
            from harness.api.redaction import redact_api_secrets

            tail = str(redact_api_secrets(text) or text)[:160]
        except Exception:
            tail = text[:160]
        return (
            "pilot: the provider rejected this turn after history was "
            "compacted, and the remaining context is small -- this is "
            "not a full context window. Try another model, or send again."
            + (f" [provider said: {tail}]" if tail else "")
        )
    try:
        return str(humanize(text) or text)
    except Exception:
        return (
            "pilot: this turn still exceeded the model's context window "
            "after compaction. Start a fresh session or pick a "
            "longer-context model."
        )


def iter_overflow_byte_recovery(session, resp, attempt, timing):
    """Emergency-compact after CONTEXT_OVERFLOW; retry only if bytes drop.

    Yields compaction (and possibly persist-error) events. Return value is
    True when the caller should ``continue`` the provider loop.
    """
    from .conversation import ConvEvent
    from .context_budget import serialized_history_bytes

    def _persist():
        try:
            est = int(session._estimate_context_tokens() or 0)
        except Exception:
            est = 0
        return ConvEvent("error", {
            "error": format_overflow_persist_error(
                (getattr(resp, "error", None) or ""),
                est,
                session._humanize_pilot_error,
            ),
        })

    if attempt >= OVERFLOW_RETRY_MAX_ATTEMPTS - 1:
        yield _persist()
        return False
    try:
        bytes_before = serialized_history_bytes(session._history)
    except Exception:
        bytes_before = 0
    reset_provider_step_timing(timing)
    yield from yield_timed_phase(
        timing, "advisory_compaction",
        session._maybe_compact_history(force=True, emergency=True),
    )
    try:
        bytes_after = serialized_history_bytes(session._history)
    except Exception:
        bytes_after = bytes_before
    if bytes_after >= bytes_before:
        yield _persist()
        return False
    return True


def maybe_retry_reasoning_mandatory(session, resp) -> bool:
    """One-shot retry when the provider rejects disabled reasoning.

    First matching error on this session sets ``_omit_reasoning_disable``
    on the pilot and returns True so the attempt loop continues. A second
    hit returns False and the existing settle path terminals as today.
    Never raises.
    """
    from .reasoning_effort import is_reasoning_mandatory_error

    try:
        if getattr(session, "_reasoning_disable_rejected", False):
            return False
        if not is_reasoning_mandatory_error(getattr(resp, "error", None)):
            return False
        session._reasoning_disable_rejected = True
        pilot = getattr(session, "pilot", None)
        if pilot is not None:
            try:
                pilot._omit_reasoning_disable = True
            except Exception:
                pass
        return True
    except Exception:
        return False


def maybe_retry_rejected_effort(session, resp) -> bool:
    """Retry once at a weaker listed level, then once with no effort field.

    A server that refuses the sent reasoning effort often lists the levels it
    takes. The pilot keeps what it learned, so later calls send an accepted
    level. Never raises.
    """
    from .reasoning_effort import rejected_effort_levels, weaker_listed_level

    try:
        state = getattr(getattr(session, "pilot", None), "_effort_state", None)
        if not isinstance(state, dict) or state.get("sent") is None:
            return False
        listed = rejected_effort_levels(getattr(resp, "error", None))
        if listed is None:
            return False
        target = weaker_listed_level(state["sent"], listed)
        if target and "clamp" not in state:
            state["clamp"] = target
            return True
        if not state.get("drop"):
            state["drop"] = True
            return True
        return False
    except Exception:
        return False


PROVIDER_ATTEMPT_RETRY = "retry"
PROVIDER_ATTEMPT_ABORT = "abort"
PROVIDER_ATTEMPT_SETTLE = "settle"


def iter_provider_attempt_recovery(session, resp, attempt, timing):
    """Classify a failed provider attempt: retry the loop, abort, or settle.

    Yields overflow persist/compaction events. Return value is one of
    ``PROVIDER_ATTEMPT_*``.
    """
    cancel = getattr(session, "_cancel", None)
    if (cancel is not None and cancel.is_set()) or not (resp and getattr(resp, "error", None)):
        return PROVIDER_ATTEMPT_SETTLE
    from pmharness.drivers import error_classifier

    from pmharness.drivers.retry import extract_status

    err_cls = error_classifier.classify(extract_status(str(resp.error)), resp.error)
    if err_cls == error_classifier.ErrorClass.CONTEXT_OVERFLOW:
        retry = yield from iter_overflow_byte_recovery(
            session, resp, attempt, timing,
        )
        if retry:
            return PROVIDER_ATTEMPT_RETRY
        return PROVIDER_ATTEMPT_ABORT
    if maybe_retry_reasoning_mandatory(session, resp):
        return PROVIDER_ATTEMPT_RETRY
    if maybe_retry_rejected_effort(session, resp):
        return PROVIDER_ATTEMPT_RETRY
    return PROVIDER_ATTEMPT_SETTLE


_NOTHING_IS_WRONG_RE = re.compile(r"(?i)\b(?:nothing(?:['\u2019]s)?|not)\s+(?:(?:is|was|looks|seems|went)\s+)?wrong\b")
# Whole words: a stopwatch and a stop-loss are no "stop". "That is correct" and "no changes
# needed" correct nothing.
_CORRECTION_RE = re.compile(
    r"(?i)\bno,|(?<![\w-])(?:don['\u2019]?t|stop|actually|wrong|not like that|should be|instead)(?![\w-])"
)
_FAULT_NOUN = r"(?:changes?|errors?|bugs?|fix(?:es)?|mistakes?|failures?)\b"
# A singular word counts only in a list that ends with "or": "no errors, fix the title" asks for work.
_NOTHING_WRONG_RE = re.compile(
    r"(?i)\b(?:no|any|without)\s+(?:\w+\s+){0,2}?" + _FAULT_NOUN
    + r"(?:(?:,\s*" + _FAULT_NOUN + r")*,?\s+(?:or|nor)\s+(?:no\s+)?" + _FAULT_NOUN
    + r"(?!\s+to\b)"  # "no errors or changes to the title please" asks for work.
    + r"|(?:,\s*|\s+)(?:(?:or|and|nor)\s+)?(?:no\s+)?(?:changes|errors|bugs|fixes|mistakes|failures)\b"
    # "no errors, changes to the title please" asks for work: the list must end here.
    + r"(?=\s*(?:[.,;:!?)]|$|(?:and|or|nor|needed|required|necessary|found|left)\b)))*"
)
_AFTER_WORK_CORRECTION_RE = re.compile(
    r"(?i)(?<![\w-])(?:fix(?:es|ed|ing)?|correct (?:it|this|that|the)|incorrect|errors?|fail(?:s|ed|ing|ure|ures)?"
    r"|bugs?|buggy|mistakes?|chang(?:e|es|ed|ing))(?![\w-])"
)


class SendLoopMixin:
    """Mixin holding send-loop orchestration for ConversationalSession.

    The concrete class supplies the state these methods read/write via `self`.
    This mixin defines no __init__ and no instance state of its own.
    """

    def _is_correction(self, text: str) -> bool:
        text = _NOTHING_IS_WRONG_RE.sub("", text)
        if _CORRECTION_RE.search(text):
            return True
        text = _NOTHING_WRONG_RE.sub("", text)
        return getattr(self, "_total_tool_calls", 0) > 0 and bool(_AFTER_WORK_CORRECTION_RE.search(text))

    @staticmethod
    def _settle_turn_native_tool_prep_cards(
        cards: dict,
        *,
        complete: bool,
        error: str = "cancelled",
    ) -> None:
        """Settle still-null Cursor-native prep cards owned by this send().

        Only the exact card objects tracked for the current turn are touched —
        older / background / unrelated ``call_id`` rows are left alone.
        """
        for card in list(cards.values()):
            if not isinstance(card, dict) or card.get("result") is not None:
                continue
            if complete:
                card["result"] = {"status": "complete"}
            else:
                card["result"] = {"status": "interrupted", "error": error}
        cards.clear()

    @staticmethod
    def _current_turn_display_start(display: list) -> int:
        """Index after the latest user message — current-turn card lookup bound."""
        for i in range(len(display) - 1, -1, -1):
            row = display[i]
            if (
                isinstance(row, dict)
                and row.get("type") == "message"
                and row.get("role") == "user"
            ):
                return i + 1
        return 0

    def _persist_cursor_tool_prep(self, data: dict) -> Optional[dict]:
        """Persist Cursor-native tool_prep into ``_display_transcript``.

        Cursor CLI/ACP tools never emit Marionette ``action_start`` /
        ``action_result``. Without this, reload drops investigation rows and
        the Explored group can reappear after final prose. Stable ``call_id``
        is the only correlation key — anonymous kind-only hints are skipped.
        Matching is confined to the current user turn so older / background
        ``call_id`` rows are never rewritten.

        Returns the card dict created or updated, or None when skipped.
        """
        if not isinstance(data, dict):
            return None
        call_id = str(data.get("id") or "").strip()
        if not call_id:
            return None
        kind = str(data.get("name") or "tool_call").strip() or "tool_call"
        goal = str(data.get("goal") or "").strip()
        status = str(data.get("status") or "").strip().lower()
        terminal = status in ("completed", "failed", "cancelled", "canceled", "error")
        display = getattr(self, "_display_transcript", None)
        if not isinstance(display, list):
            return None

        existing = None
        card_id = call_id
        turn_start = self._current_turn_display_start(display)
        for row in display[turn_start:]:
            if not isinstance(row, dict) or row.get("type") != "card":
                continue
            row_call = str(row.get("call_id") or "").strip()
            row_id = str(row.get("id") or "").strip()
            if row_call == call_id or row_id == call_id or row_id == f"tool-prep:{call_id}":
                if not status and row.get("result") is not None:
                    # A host hint for a call id that a finished call had before.
                    card_id = f"tool-prep:{call_id}"
                    continue
                existing = row
                break

        if existing is not None:
            if kind and kind != "tool_call":
                existing["kind"] = kind
            if goal:
                existing["goal"] = goal
            existing["call_id"] = call_id
            if terminal:
                if status in ("failed", "error", "cancelled", "canceled"):
                    existing["result"] = {
                        "status": "failed" if status in ("failed", "error") else "interrupted",
                        "error": status if status in ("failed", "error") else "cancelled",
                    }
                else:
                    prior = existing.get("result") if isinstance(existing.get("result"), dict) else {}
                    existing["result"] = {**(prior or {}), "status": "complete"}
            return existing

        card = {
            "type": "card",
            "id": card_id,
            "kind": kind,
            "goal": goal,
            "call_id": call_id,
            "result": None,
        }
        if terminal:
            if status in ("failed", "error", "cancelled", "canceled"):
                card["result"] = {
                    "status": "failed" if status in ("failed", "error") else "interrupted",
                    "error": status if status in ("failed", "error") else "cancelled",
                }
            else:
                card["result"] = {"status": "complete"}
        if status:
            card["native_tool"] = True

        # A hint with a lifecycle status is a Cursor-native tool event. Cursor
        # CLI often flushes final prose before its buffered tool_call events,
        # so a late first card (started or completed) goes immediately before
        # the rightmost assistant of this turn — appending after that readout
        # puts Explored under the summary. Multiple late call_ids stack in
        # arrival order before that final message.
        # A host hint (call id, no status) comes in stream order: its card
        # goes at the end, below the message that announced the step.
        insert_at = len(display)
        for i in range(len(display) - 1, turn_start - 1, -1) if status else ():
            row = display[i]
            if not isinstance(row, dict):
                continue
            if row.get("type") == "message" and row.get("role") == "user":
                break
            if row.get("type") == "message" and row.get("role") == "assistant":
                insert_at = i
                break
        display.insert(insert_at, card)
        return card

    def _acquire_send_turn(self):
        from .pilot_replacement import replacement_gate
        with replacement_gate(self):
            if (getattr(self, '_replacement_pending', False)
                    or getattr(self, '_replacement_retired', False)):
                return None
            return self._acquire_send_turn_unreserved()

    def _acquire_send_turn_unreserved(self):
        if not self._busy.acquire(blocking=False):
            # The lock is held. Normally that means a turn is genuinely streaming.
            # But if a previous turn's generator was never closed (hard crash /
            # abandoned stream), the lock LEAKS and the pilot looks dead forever.
            # Detect a stale lock -- held with no live stream for too long -- and
            # forcibly recover it so the user isn't permanently wedged.
            import time as _t
            held_for = _t.monotonic() - self._busy_since if self._busy_since else 0.0
            progress_at = getattr(self, "_busy_last_progress", 0.0) or self._busy_since
            inactive_for = _t.monotonic() - progress_at if self._busy_since else 0.0
            stale = self._busy_since and held_for > 1.5 and self._state == "idle"
            # If the user EXPLICITLY interrupted the previous turn, recover the
            # lock even when _state is still 'executing' (the abandoned turn is
            # blocked in a subprocess/tool and may never reach its finally). A
            # shorter grace here is safe because the user asked to stop -- this is
            # the "stop a chat right as it runs tool calls" case that wrongly
            # errored 'session busy'.
            if not stale and self._interrupt_requested and self._busy_since and held_for > 0.5:
                stale = True
            # Hard deadline reaper (also used by swarm drain) — Cursor CLI/ACP
            # hangs leave state=thinking, so the idle 1.5s path never fires and
            # follow-up prompts looked permanently ignored.
            if not stale:
                try:
                    if self._reap_stuck_turn():
                        stale = True
                except Exception as exc:
                    try:
                        from harness.diag import note as _diag_note
                        _diag_note("send_loop.reap_stuck_turn", exc)
                    except Exception:
                        pass
            # Shorter send-path recovery for wedged thinking/executing turns
            # (default 180s). Without this, users wait the full 600s reap.
            # Intentional race window: the interrupted turn's generator/finally may
            # still unwind on another thread after we release. Prefer recover-over-
            # wedge; _busy_gen below makes the old finally's release a no-op.
            if not stale and self._busy_since and self._state in (
                "thinking", "executing", "streaming",
            ):
                driver_spec = str(getattr(getattr(self, "config", None), "driver", "") or "")
                send_stale_s = local_send_stale_seconds(driver_spec)
                if send_stale_s > 0 and inactive_for > send_stale_s:
                    try:
                        pilot = getattr(self, "pilot", None)
                        on_int = getattr(pilot, "on_interrupt", None)
                        if callable(on_int):
                            on_int()
                    except Exception as exc:
                        try:
                            from harness.diag import note as _diag_note
                            _diag_note("send_loop.on_interrupt_stale", exc)
                        except Exception:
                            pass
                    # Always force-unwedge after the send-stale window even when
                    # on_interrupt raises — prefer recover-over-wedge.
                    stale = True
            if stale:
                self._interrupt_requested = False
                # Advance the generation as we force-release so the leaked holder's
                # own finally (if it ever runs) treats its release as a no-op and
                # cannot free the lock this new turn is about to take.
                with self._busy_meta:
                    self._busy_gen += 1
                    self._busy_since = 0.0
                    self._busy_last_progress = 0.0
                    try:
                        self._busy.release()
                    except RuntimeError:
                        pass
                if not self._busy.acquire(blocking=False):
                    return None
            else:
                return None
        return self._mark_busy_acquired()

    @session_reasoning
    def send(self, user_message: str, images: Optional[list] = None, plan: bool = False, resume: bool = False, *, input_id=None, handoff_token=None) -> Iterator[ConvEvent]:
        """Process one user message: drive the pilot loop until it yields back.

        ``resume=True`` is the keep-alive continuation path: a background swarm
        finished and ``drain_swarm_results`` already appended the result record
        plus a user-role continuation to history. We generate off that existing
        history WITHOUT appending a new user turn, so the pilot autonomously
        assesses the result and takes the next step -- no new user message and no
        autopilot required.
        """
        from .conversation import ConvEvent
        # Keep-alive must not restart a turn the user just stopped. Real user /
        # autopilot sends clear the Stop hold in _mark_busy_acquired once they
        # own the lock.
        if resume and (
            getattr(self, '_cold_input_hold', False)
            or getattr(self, "_stop_holds_idle", False)
            or getattr(self, "_interrupted_swarms", False)
        ):
            return
        busy_gen = self._acquire_send_turn()
        if busy_gen is None:
            yield ConvEvent("error", {"error": "session busy or replaced: another request owns this runner"})
            return
        try:
            yield from self._send_owned(
                busy_gen, user_message, images, plan, resume, input_id, handoff_token)
        finally:
            self._release_busy(busy_gen)  # Does nothing when the turn did it.

    def _send_owned(self, busy_gen, user_message, images, plan, resume, input_id, handoff_token) -> Iterator[ConvEvent]:
        """The turn of ``send``, which holds the lock as ``busy_gen``."""
        from .conversation import ConvEvent
        # The model reads the results that wait for their wave in this turn.
        self._wave_results = []
        cache_controller = getattr(self, "cache_keep_warm", None)
        if cache_controller:
            cache_controller.foreground_start()
        if not resume:
            self._cold_input_hold = False
        self._cancel.clear()
        self._pending_advisor_warnings = []
        # Bind turn identity for allowlist attribution during this send.
        from .turn_identity import new_turn_id, reset_turn_id, set_turn_id
        _turn_token = set_turn_id(new_turn_id())
        # Stream any Stop-boundary honesty notices recorded by interrupt or
        # post-Stop late-steer cleanup.
        yield from self._yield_stop_boundary_notices()
        # Nested-session reports that landed while this session was idle.
        notes = getattr(self, "_nest_note_events", None)
        while notes:
            yield ConvEvent("session_note", notes.pop(0))
        # Time-travel journal (round 6): snapshot the active check specs and
        # behavior toggles for this turn. Observability only; never raises.
        try:
            from .turn_context import record_turn_context
            from .memory_layers import (
                record_memory_layer_snapshot,
                snapshot_memory_layers,
            )

            _turn_index = sum(
                1 for m in self._history if m.get("role") == "user"
            ) + (0 if resume else 1)
            record_turn_context(
                self.state_dir,
                self.harness_session_id or "default",
                _turn_index,
                repo=self.config.repo or "",
            )
            record_memory_layer_snapshot(
                self.state_dir,
                self.harness_session_id or "default",
                _turn_index,
                snapshot_memory_layers(
                    self,
                    self.state_dir,
                    self.harness_session_id or "default",
                    repo=self.config.repo or "",
                ),
            )
        except Exception:
            pass
        if not resume and self._is_correction(user_message):
            self._corrections.append(user_message)
        self._bind_sealed_memory_block()
        original_sys = self._history[0]["content"]
        # Plan mode must NOT mutate the system prefix (busts prompt cache for
        # every provider under append-only). PLAN_SYSTEM_SUFFIX rides on the
        # user turn in _send_locked_inner instead; action filtering still uses
        # the plan= flag.
        pending_cards: dict = {}
        # Cursor-native tool_prep cards created/updated during THIS send() only.
        # Settled on assistant_done (complete) or cancel/error finally (interrupted).
        turn_native_prep_cards: dict = {}
        native_prep_settled_at_done = False
        turn_error = ""
        from .secret_vault import mask_secrets_in
        from .turn_end import note_turn_end
        rows_before = len(self._display_transcript)
        try:
            import time
            action_starts = {}
            for ev in self._send_locked(user_message, images=images, plan=plan, resume=resume, **({"input_id": input_id, "handoff_token": handoff_token} if input_id else {})):
                with self._busy_meta:
                    still_owned = busy_gen == self._busy_gen
                if not still_owned:
                    return
                if ev.data:
                    ev.data = mask_secrets_in(ev.data)
                # Synthetic wait/idle notices prove the SSE transport is alive,
                # not that the provider or tool owner made forward progress.
                if ev.kind != "notice":
                    self._note_busy_progress(busy_gen)
                if ev.kind == "tool_prep":
                    # Cursor-native tools (CLI/ACP) emit tool_prep only — persist
                    # by stable call_id so reload keeps chronological slots.
                    touched = self._persist_cursor_tool_prep(ev.data or {})
                    if isinstance(touched, dict):
                        cid = str(touched.get("call_id") or "").strip()
                        if cid:
                            turn_native_prep_cards[cid] = touched
                elif ev.kind == "action_start":
                    self._total_tool_calls += 1
                    aid = ev.data.get("id")
                    if aid:
                        action_starts[aid] = time.time()
                        goals = ev.data.get("goals")
                        if not isinstance(goals, list):
                            goals = None
                        call_id = str(ev.data.get("call_id") or "").strip()
                        if not call_id and (
                            not str(aid).startswith("a")
                            or (len(str(aid)) > 1 and not str(aid)[1:].isdigit())
                        ):
                            # Stable provider ids double as call_id for prep promotion.
                            call_id = str(aid)
                        # Promote a prior tool_prep row with the same call_id in
                        # place — never append a duplicate after Cursor-native
                        # persistence (or a streamed prep hint). Only the current
                        # user turn is searched so older call_id rows stay put.
                        existing = None
                        if call_id:
                            turn_start = self._current_turn_display_start(
                                self._display_transcript,
                            )
                            for row in self._display_transcript[turn_start:]:
                                if not isinstance(row, dict) or row.get("type") != "card":
                                    continue
                                row_call = str(row.get("call_id") or "").strip()
                                row_id = str(row.get("id") or "").strip()
                                if row.get("result") is not None and row_id != aid:
                                    # Some models give one call id to more than
                                    # one call. A finished row is an older call.
                                    continue
                                if (
                                    row_call == call_id
                                    or row_id == call_id
                                    or row_id == f"tool-prep:{call_id}"
                                ):
                                    existing = row
                                    break
                        if existing is not None:
                            existing["id"] = aid
                            existing["kind"] = ev.data.get("kind") or existing.get("kind")
                            if ev.data.get("goal"):
                                existing["goal"] = ev.data.get("goal")
                            if ev.data.get("cwd") is not None:
                                existing["cwd"] = ev.data.get("cwd")
                            if goals is not None:
                                existing["goals"] = [
                                    str(g) for g in goals if str(g or "").strip()
                                ]
                            if call_id:
                                existing["call_id"] = call_id
                            if ev.data.get("note"):
                                existing["note"] = ev.data["note"]
                            existing["result"] = None
                            pending_cards[aid] = existing
                            # Marionette action lifecycle owns this card now.
                            if call_id:
                                turn_native_prep_cards.pop(call_id, None)
                        else:
                            card = {
                                "type": "card",
                                "id": aid,
                                "kind": ev.data.get("kind"),
                                "goal": ev.data.get("goal"),
                                "cwd": ev.data.get("cwd"),
                                # None = still running. Append immediately so session
                                # transcript polls / reattach see the tool row instead
                                # of wiping the live Investigating UI mid-command.
                                "result": None,
                            }
                            if goals is not None:
                                card["goals"] = [
                                    str(g) for g in goals if str(g or "").strip()
                                ]
                            if call_id:
                                card["call_id"] = call_id
                            if ev.data.get("note"):
                                card["note"] = ev.data["note"]
                            pending_cards[aid] = card
                            self._display_transcript.append(card)
                elif ev.kind == "action_result":
                    aid = ev.data.get("id")
                    if aid and aid in action_starts:
                        duration_ms = int((time.time() - action_starts[aid]) * 1000)
                        ev.data["duration_ms"] = duration_ms
                    # Enrich sparse results so ring-miss / missing-start clients
                    # can still create a durable card with kind/goal/status.
                    if aid and aid in pending_cards:
                        prior = pending_cards[aid]
                        if not ev.data.get("kind") and prior.get("kind"):
                            ev.data["kind"] = prior.get("kind")
                        if not ev.data.get("goal") and prior.get("goal"):
                            ev.data["goal"] = prior.get("goal")
                        if prior.get("goals") and not ev.data.get("goals"):
                            ev.data["goals"] = list(prior.get("goals") or [])
                        if prior.get("call_id") and not ev.data.get("call_id"):
                            ev.data["call_id"] = prior.get("call_id")
                        if prior.get("cwd") and not ev.data.get("cwd"):
                            ev.data["cwd"] = prior.get("cwd")
                    # Advisor warnings (round 6): surface once, on the first
                    # action_result after the advisor ran. Advisory only.
                    pending_warnings = getattr(self, "_pending_advisor_warnings", None)
                    if pending_warnings:
                        ev.data["advisor_warnings"] = list(pending_warnings)
                        self._pending_advisor_warnings = []
                    if ev.data.get("error"):
                        self._has_tool_failure = True
                    else:
                        if getattr(self, "_has_tool_failure", False):
                            self._error_then_recovery_seen = True

                    if aid and aid in pending_cards:
                        card = pending_cards[aid]
                        # In-place update of the action_start row (already in display).
                        card["result"] = card_result(ev.data)
                        del pending_cards[aid]
                    elif aid:
                        # Result without a tracked start -- still persist a card.
                        res_data = card_result(ev.data)
                        existing_card = _display_card(self._display_transcript, aid)
                        if existing_card is not None:
                            # A later receipt for an earlier card (a background
                            # command settling during wait) updates that card,
                            # not a new copy per wait.
                            if existing_card.get("result") is None:
                                existing_card["result"] = res_data
                        else:
                            card = {
                                "type": "card",
                                "id": aid,
                                "kind": ev.data.get("kind"),
                                "goal": ev.data.get("goal"),
                                "cwd": ev.data.get("cwd"),
                                "result": res_data,
                            }
                            goals = ev.data.get("goals")
                            if isinstance(goals, list):
                                card["goals"] = [str(g) for g in goals if str(g or "").strip()]
                            call_id = str(ev.data.get("call_id") or "").strip()
                            if call_id:
                                card["call_id"] = call_id
                            self._display_transcript.append(card)
                elif ev.kind == "checkpoint":
                    # The restore point row stays after a reload: the turn's
                    # changed-files footer undoes to the first one.
                    cp_id = str((ev.data or {}).get("id") or "").strip()
                    if cp_id:
                        self._display_transcript.append({
                            "type": "checkpoint",
                            "id": cp_id,
                            "label": str(ev.data.get("label") or ""),
                            "trigger": str(ev.data.get("trigger") or ""),
                        })

                # An Autopilot run ends with auto_halt, not with a round.
                if ev.kind == "interrupted" or (ev.kind == "error" and not self._auto_mode) or (
                    ev.kind == "assistant_done" and (not self._auto_mode or self._cancel.is_set())
                ):
                    note_turn_end(self, ev.kind, ev.data, rows_before)
                if ev.kind == "error":
                    turn_error = str((ev.data or {}).get("error") or "")[:200]
                if ev.kind == "assistant_done":
                    self._turn_count += 1
                    # Close calls this turn issued but never ran (budget, step
                    # cap, halt) with the real cause instead of a bare stub.
                    try:
                        from .terminal_cause import describe_unanswered_cause

                        self._sanitize_tool_pairs(reason=describe_unanswered_cause(
                            str((ev.data or {}).get("stop_cause") or ""),
                        ))
                    except Exception:
                        pass
                    # Settle leftover result:null display cards owned by this
                    # turn so reload/export cannot resurrect forever-spinning
                    # rows after a missing action_result. Background jobs that
                    # already received a dispatch ack are not in pending_cards.
                    for _aid, _card in list(pending_cards.items()):
                        if isinstance(_card, dict) and _card.get("result") is None:
                            _card["result"] = {
                                "status": "interrupted",
                                "error": "missing action_result",
                            }
                        pending_cards.pop(_aid, None)
                    # Cursor-native prep cards from THIS turn only (no whole-
                    # transcript sweep — leave older/background call_ids alone).
                    self._settle_turn_native_tool_prep_cards(
                        turn_native_prep_cards, complete=True,
                    )
                    native_prep_settled_at_done = True
                    # Emit assistant_done first so the UI paints the final answer
                    # before any non-blocking Save/Skip cards.
                    yield ev
                    if self._auto_mode:
                        # Full-auto: never propose memory (no human to Save/Skip).
                        self._turn_memory_queue.clear()
                        try:
                            self._turn_refine_queue.clear()
                        except Exception:
                            pass
                        # Full-auto mode: run synchronously to ensure sequential consistency
                        if self._auto_distill:
                            d = self._maybe_auto_distill()
                            if d:
                                yield ConvEvent("distilled", d)
                        if self._wiki_orchestrate:
                            try:
                                w = self.prepare_wiki_pages()
                                if w and w.get("status") == "prepared" and w.get("pages"):
                                    yield ConvEvent("wiki_prepared", w)
                            except Exception:
                                pass
                    else:
                        # Interactive: emit non-blocking memory Save/Skip cards
                        # AFTER the final answer (never mid-tool-loop).
                        for prop in self._flush_turn_memory_proposals():
                            yield ConvEvent("memory_propose", prop)
                        # Continual harness refine cards (supplemental only).
                        try:
                            from .harness_refine import get_refine_controller

                            for prop in get_refine_controller(self).flush_queued():
                                yield ConvEvent("refine_propose", prop)
                        except Exception:
                            pass
                        # Host quality GATE before settle-to-idle (blocks finish on fail).
                        gate_blocks_idle = False
                        try:
                            from .quality_gate import (
                                gate_retry_prompt,
                                maybe_run_quality_gates,
                            )

                            gate_result = maybe_run_quality_gates(
                                self, auto_mode=False,
                            )
                            if gate_result is not None and gate_result.outcome != "disabled":
                                yield ConvEvent("quality_gate", gate_result.event_data())
                                if gate_result.block_finish and gate_result.outcome in (
                                    "failed", "skipped_unchanged",
                                ):
                                    gate_blocks_idle = True
                                    nudge = gate_retry_prompt(gate_result)
                                    if nudge and hasattr(self, "enqueue_prompt"):
                                        try:
                                            self.enqueue_prompt(nudge)
                                        except Exception:
                                            pass
                                elif gate_result.outcome == "budget_halt":
                                    gate_blocks_idle = True
                        except Exception:
                            gate_blocks_idle = False
                        # Sticky session goal: record turn usage. Optional gentle
                        # continuation is host-gated (goal_auto_continue) so an
                        # active goal cannot drain-loop the prompt queue forever.
                        try:
                            goal = getattr(self, "_session_goal", None)
                            if goal is not None and goal.is_active():
                                tokens = int(
                                    getattr(self, "_last_turn_tokens", 0)
                                    or getattr(self, "_turn_output_tokens", 0)
                                    or 0
                                )
                                goal.record_turn_usage(tokens=tokens)
                                if not goal.is_active():  # the budget is used up
                                    self._persist_session_goal()
                                    yield ConvEvent("notice", {
                                        "message": (
                                            "Session goal paused: token_budget "
                                            "reached (%s / %s)."
                                            % (goal.token_count, goal.token_budget)
                                        ),
                                        "reason": "token_budget",
                                    })
                            if (
                                goal is not None and goal.is_active()
                                and (ev.data or {}).get("stop_cause") == "cancelled"
                            ):
                                # The user stopped the turn: a continuation
                                # would start the work again at once. Idea
                                # from opencode goal plugin (MIT).
                                goal.pause()
                                self._persist_session_goal()
                                yield ConvEvent("notice", {
                                    "message": (
                                        "Session goal paused: you stopped the turn. "
                                        "Resume the goal to continue."
                                    ),
                                    "reason": "goal_user_stop",
                                })
                            elif goal is not None and goal.is_active():
                                stalled = goal.record_turn_outcome(
                                    automatic=(user_message or "").startswith(CONTINUATION_HEAD),
                                    **turn_progress(self._history),
                                )
                                self._persist_session_goal()
                                if stalled:
                                    yield ConvEvent("notice", {
                                        "message": (
                                            "Session goal paused: %d turns in a row "
                                            "made no progress (%s). Resume the goal "
                                            "to continue." % (NO_PROGRESS_LIMIT, stalled)
                                        ),
                                        "reason": "goal_no_progress",
                                    })
                                maybe_enqueue_session_goal_continuation(
                                    self, gate_blocks_idle=gate_blocks_idle,
                                )
                        except Exception:
                            pass
                        try:
                            from .session_trace import maybe_export_session_trace

                            maybe_export_session_trace(self)
                        except Exception:
                            pass
                        # Interactive mode: background the work to keep the UI
                        # responsive. Use housekeeping (not _submit_swarm) so
                        # distill/wiki never flip runners=running / Still working
                        # after assistant_done.
                        if self._auto_distill or self._wiki_orchestrate:
                            if not self._submit_housekeeping(
                                self._run_distill_and_wiki_background, user_message
                            ):
                                yield ConvEvent("notice", {
                                    "message": (
                                        "Could not start background distill/wiki "
                                        "this turn (best-effort)."
                                    )
                                })
                else:
                    yield ev
        finally:
            # Cancel/error unwind (or any path that skipped assistant_done): settle
            # owned result:null cards so export/reload cannot resurrect spinners.
            for _aid, _card in list(pending_cards.items()):
                if isinstance(_card, dict) and _card.get("result") is None:
                    _card["result"] = {
                        "status": "interrupted",
                        "error": "missing action_result",
                    }
                pending_cards.pop(_aid, None)
            # Cancel/error before assistant_done: interrupt still-null current-
            # turn native prep only. Never re-settle after a successful done.
            if not native_prep_settled_at_done:
                self._settle_turn_native_tool_prep_cards(
                    turn_native_prep_cards, complete=False, error="cancelled",
                )
                with self._busy_meta:
                    owned = busy_gen == self._busy_gen
                if owned:
                    try:
                        self._sanitize_tool_pairs(reason=(
                            f"turn failed: {turn_error}" if turn_error
                            else "turn ended without completing (client or "
                            "provider connection lost)"
                        ))
                    except Exception:
                        pass
            else:
                turn_native_prep_cards.clear()
            # Append-only freezes an enriched system prompt (MCP catalog, pilot
            # identity, …). Restoring the pre-turn base would desync history
            # from the frozen prefix and break prompt.startswith stability.
            with self._busy_meta:
                if busy_gen == self._busy_gen:
                    if self._resolve_append_only() and self._frozen_system_prompt is not None:
                        self._history[0]["content"] = self._frozen_system_prompt
                    else:
                        self._history[0]["content"] = original_sys
            reset_turn_id(_turn_token)
            self._release_busy(busy_gen)
            if cache_controller:
                cache_controller.foreground_end()

    def _send_locked(self, user_message: str, images: Optional[list] = None, plan: bool = False, resume: bool = False, *, input_id=None, handoff_token=None) -> Iterator[ConvEvent]:
        from .conversation import ConvEvent
        from .prompt_queue import PromptQueueError
        with self._busy_meta:
            retired = (getattr(self, '_replacement_pending', False)
                       or getattr(self, '_replacement_retired', False))
            busy_gen = self._busy_gen
            if not retired:
                self._state = "thinking"
        if retired:
            yield ConvEvent("error", {"error": "session pilot was replaced"})
            return
        try:
            if not resume and (user_message or "").strip().lower() == "/reload-mcp":
                yield from self._dispatch_reload_mcp()
                return
            from . import seal
            if (getattr(self.pilot, "keeps_own_history", False)
                    and seal.is_strict(getattr(self, "harness_session_id", "") or "")):
                yield ConvEvent("error", {
                    "code": "sealed_pilot_unsupported",
                    "error": ("This pilot keeps its own plain-text history on disk. "
                              "Choose an API pilot for a strict encrypted session."),
                })
                return
            yield from self._send_locked_inner(user_message, images=images, plan=plan, resume=resume, **({"input_id": input_id, "handoff_token": handoff_token} if input_id else {}))
        except PromptQueueError as exc:
            yield ConvEvent('error', exc.payload())
        finally:
            with self._busy_meta:
                if busy_gen == self._busy_gen:
                    self._state = "idle"

    def _dispatch_reload_mcp(self) -> Iterator[Any]:
        """User hatch: reconnect MCP and drop the frozen tools[] snapshot."""
        from .conversation import ConvEvent
        from .mcp_manager import _sanitize_lifecycle_error

        try:
            payload = self.reload_mcp_tools()
            text = "Reloaded MCP tools schema."
            servers = payload.get("servers") or {}
            if servers:
                bits = ["%s=%s" % (name, _sanitize_lifecycle_error(str(servers[name]))) for name in servers]
                text += " " + ", ".join(bits)
        except Exception as exc:
            inv = getattr(self, "_invalidate_tools_schema", None)
            if callable(inv):
                try:
                    inv()
                except Exception:
                    pass
            text = "Reloaded MCP tools schema (refresh failed: %s)." % _sanitize_lifecycle_error(str(exc))
        yield ConvEvent("message", {"role": "assistant", "text": text})
        yield ConvEvent("assistant_done", {"turns": 0, "swarms": 0, "stop_cause": "natural"})

    def _get_codegraph_context(self, query: str) -> str:
        """Build a relevance-ranked CodeGraph context block for ``query``.

        Shells out to ``python -m puppetmaster codegraph search <query>`` (same
        interpreter, cwd = the open repo), parses ``path:line`` hit locations,
        reads a small +/-8 line source window for the top hits, and returns a
        single <codegraph-context> ... </codegraph-context> block. Returns "" on
        any failure or when there are no hits. Fully exception-guarded: this
        NEVER raises into the pilot loop and degrades to a pure no-op.
        """
        MAX_HITS = 5
        WINDOW = 8
        MAX_BYTES = 4096
        repo = getattr(self.config, "repo", None)
        if not repo or not query or not query.strip():
            return ""
        from .codegraph_inject import index_in_scope

        if not index_in_scope(repo):
            return ""
        from harness.context_budget import truncate_bytes
        try:
            cmd = module_argv(sys.executable, "puppetmaster", "codegraph", "search", "--", query)
            p = subprocess.run(
                cmd,
                cwd=repo,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                timeout=15,
            )
            if p.returncode != 0:
                return ""
            output = _strip_ansi((p.stdout or ""))
        except Exception:
            return ""

        # Parse "path:line" hit locations (first two colon-separated fields where
        # the second is an integer line number). Dedupe, preserve rank order.
        hit_re = re.compile(r"([^\s:]+):(\d+)")
        line_no_re = re.compile(r":(\d+)(?!\d)")

        def _hit(line: str):
            # The text before a line number is the path when that file
            # exists, so a path with a space is kept.
            for number in line_no_re.finditer(line):
                path = line[:number.start()].strip()
                if path and os.path.isfile(os.path.join(repo, path)):
                    return path, int(number.group(1))
            m = hit_re.search(line)
            # Text such as localhost:8001 is not a hit: the path must exist.
            if m and os.path.isfile(os.path.join(repo, m.group(1))):
                return m.group(1), int(m.group(2))
            return None

        seen: set = set()
        hits: list[tuple[str, int]] = []
        for line in output.splitlines():
            hit = _hit(line)
            if hit is None:
                continue
            path, lineno = hit
            key = (path, lineno)
            if key in seen:
                continue
            seen.add(key)
            hits.append((path, lineno))
            if len(hits) >= MAX_HITS:
                break
        if not hits:
            return ""

        blocks: list[str] = []
        for path, lineno in hits:
            try:
                abs_path = path if os.path.isabs(path) else os.path.join(repo, path)
                if not is_safe_path(abs_path, repo):
                    continue
                from .privacy_paths import refuse_path

                if refuse_path(abs_path, state_dir=getattr(self, "state_dir", None)):
                    continue
                with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
            except Exception:
                continue
            if not 1 <= lineno <= len(lines):
                # A stale index: the file no longer has this line.
                continue
            start = max(0, lineno - 1 - WINDOW)
            end = min(len(lines), lineno + WINDOW)
            snippet = "".join(lines[start:end]).rstrip("\n")
            if not snippet.strip():
                continue
            blocks.append(f"# {path}:{lineno}\n{snippet}")

        if not blocks:
            return ""
        body = "\n\n".join(blocks)
        body = truncate_bytes(body, MAX_BYTES)
        return f"<codegraph-context>\n{body}\n</codegraph-context>"

    def _yield_stop_boundary_notices(self) -> Iterator[ConvEvent]:
        """Stream Stop-boundary honesty notices (steer drop + owned-command orphan).

        Prefers ``_flush_stop_boundary_notices`` when BusyControl is mixed in;
        falls back to steer-only flush for partial mixin compositions in tests.
        """
        flush = getattr(self, "_flush_stop_boundary_notices", None)
        if callable(flush):
            yield from flush()
            return
        flush_steer = getattr(self, "_flush_steer_drop_notice", None)
        if callable(flush_steer):
            yield from flush_steer()

    def _iter_invalid_tool_halt(
        self, *, user_message, step, swarms, turn_prose, turn_findings, last_classified,
    ):
        from .conversation import ConvEvent
        from .send_loop_phases import classified_finish_kwargs, finalize_assistant_turn
        halt_reason = invalid_only_halt_reason(self)
        if not halt_reason:
            return False
        self._sanitize_tool_pairs(reason="turn auto-halted on invalid tool calls")
        yield ConvEvent("auto_halt", {"reason": halt_reason})
        yield ConvEvent("error", {"error": halt_reason})
        yield from finalize_assistant_turn(
            self, user_message=user_message, step=step,
            swarms=swarms, turn_prose=turn_prose,
            turn_findings=turn_findings,
            extra={"invalid_tool_halt": True},
            stop_cause=TERMINAL_INVALID_TOOL,
            **classified_finish_kwargs(last_classified),
        )
        return True

    def _prepare_user_turn(
        self, user_message: str, images: Optional[list], plan: bool,
        timing: StreamTimingAccumulator, *, input_id=None, handoff_token=None,
    ) -> Generator[ConvEvent, None, Optional[str]]:
        """Retain and publish a user input before the model turn begins."""
        from .conversation import ConvEvent

        # What the user sent, without the document blocks and referenced
        # files that delivery adds. The model gets the delivery text; each
        # read of the user's intent (row, budget, depth, context) gets this.
        sent_message = user_message
        if hasattr(self, '_queue_lock') and (input_id is not None or not getattr(self, '_auto_mode', False)):
            from .input_receipts import session_input_store, InputReceiptError, without_layout_marks
            try:
                receipts = session_input_store(self)
                if input_id is None:
                    input_id = receipts.admit(user_message, images=images,
                        upload_root=getattr(self, '_input_upload_root', None))['id']
                receipts.prepare_delivery(input_id, handoff_token=handoff_token)
                receipt = receipts.get(input_id)
                sent_message = without_layout_marks(str(receipt.get('delivery_text', receipt['original_text']) or ''))
                user_message, images = receipts.delivery_content(input_id, user_message)
            except InputReceiptError as exc:
                yield ConvEvent('error', exc.payload())
                return
        # Native multimodal vs sidecar transcription; abort if images unusable.
        image_prep = yield from yield_timed_phase(
            timing, "image_prep",
            prepare_turn_images(self, user_message, images),
        )
        if image_prep is None:
            if input_id:
                receipts.transition(input_id, 'uncertain', 'image_conversion_failed')
            return
        processed_message, native_image_paths = image_prep

        reset_fresh_turn_state(self)
        yield from yield_timed_phase(
            timing, "task_profile",
            stoppable_steps(self, emit_turn_task_profile(self, sent_message)),
        )
        try:
            from .turn_budget import turn_budget_enabled

            if turn_budget_enabled():
                self._turn_budget = self._turn_economy.parse_output_directive(
                    sent_message
                )
        except Exception:
            pass

        image_encode_error = None
        # Exact order: user content, append-only trailer, plan suffix,
        # then native image encode/append. user_append_ms is additive
        # around trailer + encode/append; suffix stays outside the clock.
        if self._resolve_append_only():
            with timed_phase(timing, "user_append"), stoppable_request(self):
                processed_message = self._append_turn_context_trailer(
                    processed_message, sent_message, timing,
                )
        else:
            from .task_profile import is_conversational_followup

            if is_conversational_followup(sent_message):
                from .pilot_guards import swarm_policy_turn_note

                processed_message += (
                    self._TURN_CONTEXT_TRAILER + swarm_policy_turn_note(sent_message)
                )

        if plan:
            from .pilot import PLAN_SYSTEM_SUFFIX
            processed_message = (
                processed_message.rstrip() + "\n\n" + PLAN_SYSTEM_SUFFIX
            )

        with timed_phase(timing, "user_append"):
            if native_image_paths:
                from .vision import native_multimodal_user_content
                try:
                    history_content = native_multimodal_user_content(
                        processed_message, native_image_paths,
                    )
                except Exception as e:
                    image_encode_error = e
                    history_content = None
            else:
                history_content = processed_message

            # Preserve strict user/assistant alternation in _history: if the last
            # message is already a user turn (e.g. a background job just drained a
            # pilot-resume continuation before the user typed), merge into it rather
            # than appending a second adjacent user message, which some chat APIs
            # (Anthropic) reject and the concurrency stress test forbids.
            if history_content is not None:
                if self._history and self._history[-1].get("role") == "user":
                    from .vision import merge_user_contents
                    self._history[-1]["content"] = merge_user_contents(
                        self._history[-1].get("content"), history_content,
                    )
                else:
                    self._history.append({"role": "user", "content": history_content})
                # Autopilot writes the prompt of each round after the first one.
                own_prompt = getattr(self, "_auto_mode", False) and not input_id
                # Compaction pins rows the human typed, not injected user rows.
                if not own_prompt:
                    self._history[-1]["_user_request"] = True
                if input_id:
                    ids = self._history[-1].setdefault('input_ids', [])
                    if input_id not in ids:
                        ids.append(input_id)
                from .input_receipts import user_display_row
                if not own_prompt:
                    self._display_transcript.append(user_display_row(self, sent_message, input_id))
                    # A new message replaces the turns that an edit took away.
                    self.clear_rewind_stash()
                if input_id:
                    from .input_receipts import InputReceiptError, publish_session_injected
                    try:
                        with timed_phase(timing, "turn_publish"):
                            publish_session_injected(self, [input_id])
                    except InputReceiptError:
                        # A Stop retired the receipt while this turn still looked things up. The message
                        # is in the saved chat, and the first step ends the turn as each stopped turn.
                        if not self._cancel.is_set():
                            raise
                    self._settle_started_input(input_id)

        if image_encode_error is not None:
            if input_id:
                receipts.transition(input_id, 'uncertain', 'image_encoding_failed')
            yield ConvEvent("error", {
                "error": f"Failed to load attached image(s): {image_encode_error}",
            })
            return

        # Inject relevance-ranked CodeGraph context (best-effort, exception-guarded)
        # so the driver sees the most relevant code BEFORE it starts calling tools.
        # Skip for no_delegation worker sessions (they run in a fresh worktree with
        # no CodeGraph index). Degrades to a no-op when codegraph is unavailable.
        _skip_cg, _ = profile_skips_auto_inject(self, sent_message)
        if (
            not getattr(self.config, "no_delegation", False)
            and not self._resolve_append_only()
            and not _skip_cg
        ):
            with timed_phase(timing, "auto_codegraph"):
                from .codegraph_inject import working_query
                from .conversation import (
                    TURN_CONTEXT_BUDGET_S,
                    _submit_turn_context,
                    _turn_context_result,
                )
                # A `codegraph search` subprocess: bounded like the other
                # pre-request lookups, left out when it is late.
                cg_context = _turn_context_result(
                    _submit_turn_context(self._get_codegraph_context, working_query(self, sent_message)),
                    time.monotonic() + TURN_CONTEXT_BUDGET_S,
                )
                if cg_context:
                    # One user row for the turn: see the alternation note above.
                    if self._history and self._history[-1].get("role") == "user":
                        from .vision import merge_user_contents
                        self._history[-1]["content"] = merge_user_contents(
                            self._history[-1].get("content"), cg_context,
                        )
                    else:
                        self._history.append({"role": "user", "content": cg_context})
        return sent_message

    def _send_locked_inner(self, user_message: str, images: Optional[list] = None, plan: bool = False, resume: bool = False, *, input_id=None, handoff_token=None) -> Iterator[ConvEvent]:
        from .conversation import (
            ConvEvent,
            _format_mcp_tools_section,
            _hard_pilot_steps,
            _prewarm_worker_imports,
        )
        timing = make_stream_timing_accumulator()
        if resume:
            # Keep-alive continuation: drain_swarm_results already appended the
            # result record + a user-role continuation. Generate off that history
            # WITHOUT appending anything. If the last turn is not a user message
            # there is nothing to respond to -- bail cleanly so a stray resume
            # trigger never fabricates an empty turn.
            if not (self._history and self._history[-1].get("role") == "user"):
                return
        else:
            prepared_message = yield from self._prepare_user_turn(
                user_message, images, plan, timing,
                input_id=input_id, handoff_token=handoff_token,
            )
            if prepared_message is None:
                return
            user_message = prepared_message

        swarms = 0
        synchronous_swarms = 0
        action_seq = 0
        demo_swarms = 0  # count swarms that returned the demo substrate
        turn_findings: list = []   # accumulate real findings for wiki ingest
        turn_prose: list = []      # accumulate pilot prose for the digest
        post_swarm_nudge_sent = False
        post_swarm_nudge_active = False

        consecutive_non_productive = 0
        envelope_retried = False
        loop_exit_cause = None
        last_classified = None
        # AUTO-VERIFY LOOP: after a turn that edited files, run a fast, scoped
        # project check and feed a FAILURE back as a tool observation IN THE SAME
        # user message so the pilot can self-correct. Bounded per user message so
        # it cannot loop forever.
        auto_verify_iters = 0
        try:
            _auto_verify_cap = int(os.environ.get("HARNESS_AUTO_VERIFY_MAX", "2"))
        except ValueError:
            _auto_verify_cap = 2
        try:
            _goal_mode_cap = goal_mode_continue_cap() if resume else reset_turn_goal_state(self)
        except Exception:
            _goal_mode_cap = 2
        goal_mode_iters = 0
        # Step ceiling per user message, read LIVE from the env each turn so a
        # Settings change applies without a restart. 0 (or negative) means
        # UNLIMITED -- true autopilot: loop until the pilot is done, the budget
        # governor halts it, or the user stops it. Otherwise cap at 2x the
        # configured pilot-step budget.
        import itertools as _itertools
        _hard_steps = _hard_pilot_steps()
        if _hard_steps <= 0:
            _step_iter = _itertools.count()
            max_steps = 0  # 0 == unlimited (used by the limit message below)
        else:
            max_steps = 2 * _hard_steps
            _step_iter = range(max_steps)

        # Advisory compaction once per user turn (after the new user message is
        # in history), NOT at the start of every tool-loop step. Mid-turn
        # history rewrites bust prefix cache for all providers. CONTEXT_OVERFLOW
        # still force-compacts inside the step loop as a last resort.
        # Tool-result aging runs first, and only on a cold prompt cache.
        if not resume:
            from .tool_result_aging import maybe_age_session_tool_results

            aged_payload = maybe_age_session_tool_results(self)
            if aged_payload is not None:
                yield ConvEvent("compaction", aged_payload)
        yield from yield_timed_phase(
            timing, "advisory_compaction",
            self._maybe_compact_history(),
        )

        for step in _step_iter:
            # Heal dangling tool pairs from a prior mid-spree abandon (steer/
            # cancel) BEFORE the cancel check so an interrupt never freezes
            # invalid history into the next request / export.
            reset_timing_before_step(timing, step)
            self._sanitize_tool_pairs()
            if self._cancel.is_set():
                yield from self._yield_stop_boundary_notices()
                yield from yield_session_interrupted(self)
                return

            # The model sees a pending steer in this step, so clear the flag.
            # (_check_and_inject_steer itself refuses inject after Stop.)
            self._steer_pending = False
            yield from self._inject_at_step_start()
            self._steer_pending = False

            from .turn_split import local_turn_split_steps, split_due

            if split_due(step, local_turn_split_steps(self)):
                yield from yield_timed_phase(
                    timing, "advisory_compaction",
                    self._maybe_compact_history(force=True),
                )

            # 1. Ask the pilot for its next conversational turn.
            step_emitted_user_prose = False
            synthesis_nudge_active, post_swarm_nudge_active = post_swarm_nudge_active, False
            step_limit_close = begin_step_limit_close(self, step, max_steps, synthesis_nudge_active)
            from .conversation import SESSION_CONTEXT_MARKER, static_system_base

            base_sys = static_system_base(self._history[0]["content"])
            cg_section = ""
            # Skip the per-turn CodeGraph context build for no_delegation worker sessions:
            # a worker runs in a fresh git worktree with NO .codegraph index, so this call
            # blocks on a 30s timeout EVERY turn and returns nothing -- it was ~93% of worker
            # wall-time. Workers edit directly and do not use codegraph (it is also excluded
            # from their toolset), so skipping it is pure win.
            _no_deleg = getattr(self.config, "no_delegation", False)
            cg_symbol_count = 0
            append_only = self._resolve_append_only()
            _skip_cg, _skip_wiki = profile_skips_auto_inject(self, user_message)
            cg_event = None
            want_cg = bool(self.config.repo) and not _no_deleg and not append_only and not _skip_cg
            if want_cg:
                from .codegraph_inject import index_in_scope

                want_cg = index_in_scope(self.config.repo)
            want_wiki = self._wiki.configured and not append_only and not _skip_wiki
            # CodeGraph (a Node subprocess) and the wiki search (HTTP) are
            # independent: start both, then wait for them together under one
            # budget. The slices are cached per user message, so later steps
            # of this turn reuse them; a lookup that misses the budget is left
            # out rather than holding the pilot request.
            from .conversation import (
                TURN_CONTEXT_BUDGET_S,
                _submit_turn_context,
                _turn_context_result,
            )
            deadline = time.monotonic() + TURN_CONTEXT_BUDGET_S
            cg_future = wiki_future = None
            _cg_query = ""
            if want_cg:
                from .codegraph_inject import open_context, working_query, wrap_slice
                _cg_query = working_query(self, user_message)
                if self._cg_cache_key == _cg_query:
                    cg_section = self._cg_cache_section
                    cg_symbol_count = self._cg_cache_symbols
                else:
                    try:
                        cg_future = _submit_turn_context(
                            open_context, _cg_query, self.config.repo, getattr(self, "state_dir", None))
                    except Exception:
                        pass
            if want_wiki and self._wiki_cache_key != user_message:
                wiki_future = _submit_turn_context(self._build_turn_wiki_section, user_message)
            if cg_future is not None:
                with timed_phase(timing, "step_codegraph"):
                    try:
                        cg_slice = _turn_context_result(cg_future, deadline)
                        if cg_slice:
                            cg_section, cg_symbol_count = wrap_slice(cg_slice)
                        self._cg_cache_key = _cg_query
                        self._cg_cache_section = cg_section
                        self._cg_cache_symbols = cg_symbol_count
                        if cg_section:
                            cg_event = {
                                "symbols": cg_symbol_count,
                                "query": (_cg_query or "")[:120],
                            }
                    except Exception:
                        pass
            if cg_event is not None:
                yield ConvEvent("codegraph_context", cg_event)

            wiki_section = ""
            if want_wiki:
                with timed_phase(timing, "step_wiki"):
                    if wiki_future is None:
                        wiki_section = self._wiki_cache_section
                    else:
                        wiki_section = _turn_context_result(wiki_future, deadline)
                        if not wiki_future.done():
                            self._wiki_cache_key = user_message
                            self._wiki_cache_section = ""
            vault_section, vault_cite = self._turn_vault_context(
                user_message, append_only
            )
            if vault_cite is not None:
                yield ConvEvent("vault_cite", vault_cite)

            resp = None
            self._streamed_prose = ""  # reset per step; set if this step streams
            self._shown_prose = []
            self._hinted_calls = []
            step_display_start = len(self._display_transcript)
            fault_waits = StreamFaultWaits()
            for attempt in fault_waits.attempts(OVERFLOW_RETRY_MAX_ATTEMPTS):
                # Sanitize BEFORE rendering/dispatch so both chat() and
                # complete() see healed tool_use/tool_result pairs. (A prior
                # interrupted spree — cancel/steer/worker-ceiling/exception —
                # otherwise 400s the next provider request.)
                self._sanitize_tool_pairs()
                # prompt_tools_ms is additive: this render block plus
                # dispatch_pilot_provider_call's tool-schema assembly.
                with timed_phase(timing, "prompt_tools"):
                    if append_only:
                        sys_prompt = self._ensure_frozen_system_prompt(base_sys)
                        prompt = self._render_history()
                        self._record_prompt_stability(prompt)
                    else:
                        sys_prompt = base_sys + SESSION_CONTEXT_MARKER.rstrip("\n")
                        if cg_section:
                            sys_prompt += "\n\n" + cg_section
                        if wiki_section:
                            sys_prompt += "\n\n" + wiki_section
                        if vault_section:
                            sys_prompt += "\n\n" + vault_section
                        mcp_section = _format_mcp_tools_section(
                            self._mcp,
                            self._tool_catalog,
                            no_delegation=getattr(self.config, "no_delegation", False),
                            browser_enabled=self._browser_tools_enabled(),
                        )
                        if mcp_section:
                            sys_prompt += "\n\n" + mcp_section
                        turn_note = self._turn_budget_system_note()
                        if turn_note:
                            sys_prompt += "\n\n" + turn_note
                        try:
                            from . import sizing_gate  # noqa: F401  registers its provider
                            from .system_reminder import system_reminder_note

                            sr_note = system_reminder_note(
                                self,
                                model=str(getattr(self.pilot, "model", "") or "")
                                or str(getattr(self.config, "driver", "") or ""),
                            )
                            if sr_note:
                                sys_prompt += "\n\n" + sr_note
                        except Exception:
                            pass
                        identity_note = self._pilot_identity_system_note()
                        if identity_note:
                            sys_prompt += "\n\n" + identity_note
                        adapter_note = self._active_adapters_system_note()
                        if adapter_note:
                            sys_prompt += "\n\n" + adapter_note
                        from .pilot_guards import swarm_policy_turn_note

                        policy_note = swarm_policy_turn_note(
                            user_message,
                            delegation_available=self._worker_delegation_available(),
                        )
                        if policy_note:
                            sys_prompt += "\n\n" + policy_note
                        from .output_style import output_style_turn_note

                        style_note = output_style_turn_note()
                        if style_note:
                            sys_prompt += "\n\n" + style_note

                        self._history[0]["content"] = sys_prompt
                        prompt = self._render_history()

                try:
                    streamed_prose, resp = yield from dispatch_pilot_provider_call(
                        self,
                        plan=plan,
                        sys_prompt=sys_prompt,
                        prompt=prompt,
                        synthesis_nudge_active=synthesis_nudge_active,
                        accumulator=timing,
                    )
                    fault = fault_waits.fault(resp, step)
                    if fault is not None:
                        raise fault
                    self._streamed_prose = streamed_prose
                    step_emitted_user_prose = bool(streamed_prose.strip())
                except Exception as e:
                    record_provider_dispatch_error_receipt(
                        self, timing, provider_step=step, provider_attempt=attempt,
                    )
                    if self._cancel.is_set():
                        yield from yield_session_interrupted(self, step_display_start)
                        return
                    if cut_for_steer(self, step_display_start):
                        resp = None
                        break
                    if (yield from iter_stream_fault_retry(
                            self, e, attempt, OVERFLOW_RETRY_MAX_ATTEMPTS, fault_waits)):
                        if self._cancel.is_set():
                            yield from yield_session_interrupted(self, step_display_start)
                            return
                        continue
                    yield from yield_dispatch_failure(self, e, step_display_start)
                    return
                finally:
                    if not append_only:
                        self._history[0]["content"] = base_sys

                account_provider_attempt(
                    self, resp, prompt,
                    provider_step=step, provider_attempt=attempt,
                )
                if cut_for_steer(self, step_display_start, resp):
                    resp = None
                    break
                action = yield from iter_provider_attempt_recovery(
                    self, resp, attempt, timing,
                )
                if action == PROVIDER_ATTEMPT_RETRY:
                    continue
                if action == PROVIDER_ATTEMPT_ABORT:
                    return
                break
            if resp is None:
                continue  # The next step reads the steer.
            record_step_reasoning(self, resp, step_display_start)
            last_classified, blocked = yield from settle_provider_step_terminal(
                self,
                resp,
                user_message=user_message,
                step=step,
                swarms=swarms,
                turn_prose=turn_prose,
                turn_findings=turn_findings,
                step_display_start=step_display_start,
            )
            if blocked:
                return

            is_native = False
            tool_calls = []
            reasoning = ""
            pure_content = ""

            if hasattr(self.pilot, "chat"):
                tool_calls = resp.meta.get("tool_calls") or []
                reasoning = resp.meta.get("reasoning") or ""
                pure_content = resp.text or ""

                if tool_calls or reasoning:
                    is_native = True
                elif pure_content:
                    from .pilot import _extract_json_object
                    obj = _extract_json_object(pure_content)
                    if obj and isinstance(obj, dict) and ("say" in obj or "actions" in obj or "thinking" in obj):
                        is_native = False
                    else:
                        is_native = True
                else:
                    is_native = True

            if is_native:
                try:
                    schema = getattr(self, "_step_tools_schema", None)
                    turn, tool_calls, pure_content = parse_native_tool_turn(
                        pure_content, tool_calls, reasoning, schema,
                        session=self,
                    )
                except Exception as e:
                    yield ConvEvent("error", {"error": f"native tool parsing error: {e}"})
                    return
            else:
                try:
                    turn = parse_pilot_turn(resp.text)
                except PilotError as e:
                    if synthesis_nudge_active:
                        from .pilot import PilotTurn
                        turn = PilotTurn(say="", actions=[])
                    elif envelope_retried:
                        # A second invalid envelope in a row: another identical
                        # correction just buys another paid call. End the turn.
                        loop_exit_cause = TERMINAL_EMPTY_LOOP
                        break
                    else:
                        # One lenient retry. Keep the rejected reply in history
                        # so the pilot can see what it is being asked to fix.
                        envelope_retried = True
                        self._history.append({"role": "assistant", "content": resp.text})
                        self._history.append({"role": "user",
                            "content": f"(system) Your last reply was not valid. {e}. "
                                       f"Reply with the JSON envelope {{\"say\":...,\"actions\":[...]}}."})
                        continue
                envelope_retried = False

            turn, tool_calls = _synthesis_only_turn(synthesis_nudge_active or step_limit_close, turn, tool_calls)
            refuse_unreadable_calls(turn)
            apply_invalid_only_streak(self, turn)

            # 2. Emit the pilot's prose to the user.
            # Do not emit a post-answer "thinking"/reasoning ConvEvent — live
            # deltas already painted reasoning mid-turn. Pilot JSON "thinking"
            # stays on turn.thinking for internals only.
            #
            # Exception: Cursor CLI/ACP (Grok) often ends the step with the real
            # readout only on the thought channel. That becomes a message.
            cleaned_say_text, _extracted_secret = peel_secret_request_message(
                clean_say(turn.say) if turn.say else "")
            cleaned_say_text, commentary_history_text, _promoted_say = (
                resolve_emit_say_texts(
                    cleaned_say_text=cleaned_say_text,
                    resp=resp,
                    turn_thinking=turn.thinking or "",
                    display=self._display_transcript, step_display_start=step_display_start,
                )
            )
            if cleaned_say_text:
                step_emitted_user_prose = True
                # Streamed prose has a flag: the client ends its open bubble in place.
                _already_streamed = bool(self._streamed_prose.strip())
                _say_row = assistant_message_row(cleaned_say_text)
                yield ConvEvent("message", {"role": "assistant", "text": cleaned_say_text, "streamed": _already_streamed, "ts": _say_row["ts"]})
                turn_prose.append(cleaned_say_text)
                place_step_prose(self._display_transcript, _say_row, step_display_start, resp)
            if _promoted_say and _promoted_say.strip() != (cleaned_say_text or "").strip():
                step_emitted_user_prose = True
                _promoted_row = assistant_message_row(_promoted_say)
                yield ConvEvent("message", {
                    "role": "assistant",
                    "text": _promoted_say,
                    "streamed": False,
                    "promoted_from_reasoning": True,
                    "ts": _promoted_row["ts"],
                })
                turn_prose.append(_promoted_say)
                self._display_transcript.append(_promoted_row)
            _history_text = commentary_history_text or cleaned_say_text or ""
            if _promoted_say:
                if _history_text and _promoted_say.strip() != _history_text.strip():
                    _history_text = f"{_history_text}\n\n{_promoted_say}"
                else:
                    _history_text = _promoted_say
            # record the pilot's turn in transcript (prose only -- the conversation)
            assistant_msg: dict[str, Any] = {"role": "assistant"}
            if is_native:
                assistant_msg["content"] = _history_text or ""
                if "reasoning_content" in (resp.meta or {}):
                    assistant_msg["reasoning_content"] = resp.meta["reasoning_content"]
                if tool_calls:
                    from .secret_vault import mask_secrets_in
                    assistant_msg["tool_calls"] = mask_secrets_in(tool_calls)
            else:
                assistant_msg["content"] = _history_text or ACTING_PLACEHOLDER
            stamp_assistant_phase(
                assistant_msg, getattr(resp, "assistant_phase", None),
            )
            if getattr(self, "retain_reasoning", False):
                from pmharness.drivers.reasoning_envelope import retain_reasoning
                retain_reasoning(assistant_msg, getattr(resp, "reasoning_envelope", None))
            self._history.append(assistant_msg)

            if (yield from iter_extracted_secret_turn(
                self, _extracted_secret, turn, user_message=user_message, step=step,
                swarms=swarms, turn_prose=turn_prose, turn_findings=turn_findings,
                last_classified=last_classified)):
                return
            if self._turn_budget_exhausted() and not (
                synchronous_swarms
                and not step_emitted_user_prose
                and not turn.has_actions
            ):
                # Close the turn for the UI before wiki ingest (network I/O).
                yield from finalize_assistant_turn(
                    self, user_message=user_message, step=step, swarms=swarms,
                    turn_prose=turn_prose, turn_findings=turn_findings,
                    extra={"turn_budget_exhausted": True},
                    stop_cause=TERMINAL_TURN_BUDGET,
                    **classified_finish_kwargs(last_classified),
                )
                return

            if step_limit_close:
                break  # emit_loop_exit_close ends the turn as the step cap.
            productive = (
                len(turn.actions) > 0
                or (cleaned_say_text and len(cleaned_say_text.strip()) > 0)
                or (_promoted_say and len(_promoted_say.strip()) > 0)
            )
            empty_decision = step_recovery(self, productive, turn, cleaned_say_text, _promoted_say, _reply_due(last_classified, user_message, resume, synchronous_swarms))
            if empty_decision == "ok":
                consecutive_non_productive = 0
            elif empty_decision == "retry":
                consecutive_non_productive = 0
                continue
            elif empty_decision == "fail":
                loop_exit_cause = TERMINAL_EMPTY_LOOP
                break
            else:
                consecutive_non_productive += 1

            if consecutive_non_productive >= 3:
                loop_exit_cause = TERMINAL_EMPTY_LOOP
                break

            # Stagnation governor: repeated normalized assistant prose plus the
            # same action fingerprint with no new progress ends the turn calmly
            # (including when HARNESS_MAX_PILOT_STEPS=0). Distinct actions or
            # real progress reset the streak. Invalid-only steps have their
            # own 3-strike guard after results are appended — skip them here
            # so the third pair still closes before auto_halt.
            from .pilot import is_invalid_only_step as _is_invalid_only_step
            _step_actions = getattr(turn, "actions", None)
            # Wait-only steps are a live swarm-await, not stalled progress.
            # Repeating list_dir/read_file still increment; run_command is not exempt.
            _wait_only = bool(_step_actions) and all(
                (getattr(a, "kind", "") or "") == "wait" for a in _step_actions
            )
            if not _is_invalid_only_step(_step_actions) and not _wait_only:
                try:
                    from .pilot_guards import (
                        fingerprint_turn_actions,
                        normalize_assistant_prose,
                        stagnation_streak_cap,
                    )
                    prose_key = normalize_assistant_prose(_history_text or cleaned_say_text)
                    action_key = fingerprint_turn_actions(turn.actions)
                    # Empty turns (no prose, no actions) are handled by the
                    # consecutive_non_productive break above — skip fingerprinting.
                    if prose_key or action_key:
                        prev_prose = getattr(self, "_stagnation_last_prose", None)
                        prev_actions = getattr(self, "_stagnation_last_actions", None)
                        if (
                            prev_prose is not None
                            and prev_actions is not None
                            and prose_key == prev_prose
                            and action_key == prev_actions
                        ):
                            self._stagnation_streak = int(
                                getattr(self, "_stagnation_streak", 0) or 0
                            ) + 1
                        else:
                            # First sighting of this fingerprint starts the streak.
                            self._stagnation_streak = 1
                        self._stagnation_last_prose = prose_key
                        self._stagnation_last_actions = action_key
                        if self._stagnation_streak >= stagnation_streak_cap(turn.actions):
                            # Heal any tool_call pairing from this assistant turn
                            # before exiting so history stays valid for the next send.
                            self._sanitize_tool_pairs(
                                reason="turn auto-halted for repeating the same actions",
                            )
                            yield from emit_stagnation_halt(
                                self, last_classified=last_classified,
                                user_message=user_message, step=step,
                                swarms=swarms, turn_prose=turn_prose,
                                turn_findings=turn_findings,
                            )
                            return
                except Exception:
                    pass

            # 3. No actions => the pilot is done talking unless a wait tool
            # kept the step productive. drain_idle_turn delivers pending
            # steers or finalizes. Mid-spree / step-start inject in
            # _check_and_inject_steer is the other steer delivery point.
            if not turn.has_actions:
                synthesis_decision = post_swarm_synthesis_decision(
                    synchronous_swarms=synchronous_swarms,
                    step_emitted_user_prose=step_emitted_user_prose,
                    nudge_sent=post_swarm_nudge_sent,
                )
                if synthesis_decision == "nudge":
                    post_swarm_nudge_sent = True
                    post_swarm_nudge_active = True
                    self._history.append({
                        "role": "user",
                        "content": POST_SWARM_SYNTHESIS_NUDGE,
                    })
                    continue

                if synthesis_decision in ("none", "fallback"):
                    try:
                        _did_goal = maybe_inject_goal_continue(
                            self, iters=goal_mode_iters, cap=_goal_mode_cap,
                        )
                    except Exception:
                        _did_goal = False
                    if _did_goal:
                        goal_mode_iters += 1
                        continue

                if synthesis_decision == "fallback":
                    fallback = POST_SWARM_SYNTHESIS_FALLBACK
                    if self._history and self._history[-1].get("role") == "assistant":
                        self._history[-1]["content"] = fallback
                    else:
                        self._history.append({"role": "assistant", "content": fallback})
                    _fallback_row = assistant_message_row(fallback)
                    yield ConvEvent("message", {"role": "assistant", "text": fallback, "ts": _fallback_row["ts"]})
                    turn_prose.append(fallback)
                    self._display_transcript.append(_fallback_row)
                disposition, user_message = yield from drain_idle_turn(
                    self,
                    user_message=user_message,
                    step=step,
                    swarms=swarms,
                    turn_prose=turn_prose,
                    turn_findings=turn_findings,
                    stop_cause=finalize_stop_cause(last_classified),
                    **classified_finish_kwargs(last_classified),
                )
                if disposition == "continue":
                    continue
                if disposition == "break":
                    loop_exit_cause = TERMINAL_DRIVER_SWAP
                    break
                return

            # 4. Execute each action as a collapsible tool-call.
            if native_tools_blocked(last_classified, resp, tool_calls, is_native=is_native, has_actions=turn.has_actions):
                yield ConvEvent("error", {
                    "error": "Incomplete tool arguments cannot be executed.",
                })
                return
            _action_counters = {
                "action_seq": action_seq,
                "swarms": swarms,
                "demo_swarms": demo_swarms,
                "synchronous_swarms": synchronous_swarms,
            }
            _action_disposition, turn_changed_files = yield from execute_turn_actions(
                self,
                turn=turn,
                user_message=user_message,
                is_native=is_native,
                plan=plan,
                counters=_action_counters,
                step=step,
                turn_findings=turn_findings,
            )
            action_seq = _action_counters["action_seq"]
            swarms = _action_counters["swarms"]
            demo_swarms = _action_counters["demo_swarms"]
            synchronous_swarms = _action_counters["synchronous_swarms"]
            try:
                kinds = {
                    (getattr(act, "kind", "") or "")
                    for act in (getattr(turn, "actions", None) or ())
                }
                if not synchronous_swarms and not (kinds & DISPATCH_ACTION_KINDS):
                    n_actions = len(getattr(turn, "actions", None) or [])
                    note_tool_batch(
                        self,
                        had_actions=bool(n_actions),
                        had_error=last_batch_had_error(self, n_actions),
                    )
            except Exception:
                pass
            if (yield from iter_secret_action_turn(
                self, _action_disposition, user_message=user_message, step=step,
                swarms=swarms, turn_prose=turn_prose, turn_findings=turn_findings,
                last_classified=last_classified)):
                return
            if _action_disposition == "return":
                # Cancel mid-spree: heal unanswered tool_calls before exit so
                # the next send/resume/export never sees a dangling tool_use.
                self._sanitize_tool_pairs(
                    reason=self._auto_limit or "cancelled by the user (Stop)")
                return

            if (yield from self._iter_invalid_tool_halt(
                user_message=user_message, step=step, swarms=swarms,
                turn_prose=turn_prose, turn_findings=turn_findings,
                last_classified=last_classified)):
                return

            # ---- AUTO-VERIFY LOOP ----------------------------------------
            # After this batch of actions, IF the pilot edited any files AND
            # auto-verify is enabled, run a FAST, scoped project check and, on
            # FAILURE, inject the output as a tool observation into history and
            # re-ask the model IN THE SAME user message so it self-corrects
            # without the user pointing out the mistake. Bounded by
            # _auto_verify_cap so it cannot loop forever. Silent on pass.
            auto_verify_iters, _verify_again = yield from run_auto_verify(
                self,
                turn_changed_files=turn_changed_files,
                auto_verify_iters=auto_verify_iters,
                auto_verify_cap=_auto_verify_cap,
                plan=plan,
            )
            if _verify_again:
                continue

        # Distinct post-loop closes: empty-loop, driver-swap, or true step cap.
        yield from emit_loop_exit_close(
            self,
            loop_exit_cause=loop_exit_cause,
            last_classified=last_classified,
            user_message=user_message,
            step=step,
            swarms=swarms,
            turn_prose=turn_prose,
            turn_findings=turn_findings,
        )
