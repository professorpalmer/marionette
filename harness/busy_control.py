from __future__ import annotations

"""Busy-lifecycle mixin for ConversationalSession.

Extracted mechanically from harness/conversation.py to continue decomposing the
ConversationalSession god-object, matching ToolDispatchMixin / ReviewMemoryMixin
contract: these methods operate through `self` (``_busy``, ``_busy_since``,
``_busy_gen``, ``_busy_meta``, ``_interrupt_requested``, ``_stop_holds_idle``,
``_cancel``, …) provided by the concrete class -- the mixin defines no state
and no __init__.

``send`` / ``_send_locked_inner`` live on SendLoopMixin (full turn loop body).
Busy lock semantics, generation guards, and stop_holds_idle behavior are
unchanged -- only the method definitions move.

Method Resolution Order keeps behavior identical: ``is_turn_busy``,
``interrupt``, ``_mark_busy_acquired``, etc. still resolve via inheritance.
"""

import os
from contextlib import nullcontext
from typing import Iterator

from harness.diag import note as _diag_note


class BusyControlMixin:
    """Mixin holding busy-lock lifecycle and interrupt helpers.

    The concrete class (ConversationalSession) supplies the state these
    methods read/write via `self`. This mixin defines no __init__ and no
    instance state of its own.
    """

    def is_turn_busy(self) -> bool:
        """True while a pilot turn holds the single-writer busy lock.

        After an explicit Stop, report not-busy so the runners poll and UI Stop
        chrome settle even if the abandoned generator has not released ``_busy``
        yet (blocked in a subprocess / provider call).
        """
        if getattr(self, "_stop_holds_idle", False):
            return False
        try:
            if self._cancel.is_set() and self._interrupt_requested:
                return False
        except Exception:
            pass
        try:
            return bool(self._busy.locked())
        except Exception:
            return False

    def _cooperative_disk_mutations_quarantined(self) -> bool:
        """True after Stop until the next turn acquires the busy lock.

        Fail-closed gate for in-process write/edit/patch apply so an abandoned
        generator or local implement thread cannot mutate the live worktree
        while StatusPill/composer already show idle. Uses the existing cancel
        Event + interrupt / stop-idle flags — not a second control plane.
        ``interrupt`` arms cancel + local-job Events before claiming idle.
        """
        try:
            if getattr(self, "_stop_holds_idle", False):
                return True
        except Exception:
            pass
        try:
            if getattr(self, "_interrupt_requested", False):
                return True
        except Exception:
            pass
        try:
            cancel = getattr(self, "_cancel", None)
            if cancel is not None and cancel.is_set():
                return True
        except Exception:
            pass
        return False

    def _refuse_quarantined_disk_mutation(self) -> tuple[bool, str, str] | None:
        """Return a cancelled refusal tuple when Stop quarantine is armed."""
        if not self._cooperative_disk_mutations_quarantined():
            return None
        return (
            False,
            "cancelled",
            "Stopped: refusing workspace mutation after cancel "
            "(cooperative quarantine)",
        )

    def interrupt(self, *, preserve_input_id=None) -> None:
        """Hard Stop: cancel the turn + owned tool procs, then report idle.

        Python threads are never force-killed. Owned ``run_cancellable`` process
        trees ARE process-group killed (registry-only — never cwd scan) so Stop
        matches Cursor-style hard-cancel for Marionette-spawned tool commands.
        A turn blocked in run_command or a local implement thread may keep
        ``_busy`` locked, so /api/session/state would still report
        runners=running and the UI would re-arm "thinking" after Stop. We:
        1. publish cancel + interrupt_requested together so a follow-up send
           can force-recover the lock,
        2. cancel every in-process local job (cooperative Event + terminal mark),
        3. hard-cancel Marionette-owned foreground/command process groups,
        4. trip PM cancel flags + dual-store mark for session-dispatched jobs
           (harness and CLI durable stores — same seam as /api/swarm/cancel),
        5. hold an idle status surface until the next user send (only after
           owned work is cancelled, or with an orphan notice if a kill stalls),
        6. move any queued steers to the prompt queue, held (S2 boundary — never
           inject into the abandoned generator or a later unrelated send). One
           that cannot be kept gets a durable/streamed notice.

        Cooperative quarantine: steps 1–2 arm cancel Events checked by
        write/edit/hash_edit and late patch-apply before further disk writes.
        """
        from .cache_keep_warm import stop_runner_cache
        stop_runner_cache(self, reason="Stopped with the session.", close=False)
        # Publish Stop atomically with deadline expiry/cleanup. Keep cancel
        # hooks and process/child teardown outside the non-reentrant lock.
        with getattr(self, "_busy_meta", None) or nullcontext():
            self._interrupt_requested = True
            self._cancel.set()
        self.cancel()
        # Only an actually abandoned generation (busy still held) should force
        # acquire-time steer drops. Idle-session Stop must not wipe later
        # ready-session steers on the next legitimate send.
        try:
            self._steer_boundary_drop_on_acquire = bool(self._busy.locked())
        except Exception:
            self._steer_boundary_drop_on_acquire = False
        try:
            with self._local_jobs_lock:
                running_ids = [
                    jid for jid, job in self._local_jobs.items()
                    if (job or {}).get("status") == "running"
                ]
            for jid in running_ids:
                try:
                    self.cancel_local_job(jid)
                except Exception:
                    pass
        except Exception:
            pass
        # Hard-cancel owned tool/command process trees before claiming idle.
        # Prefer the existing process-group teardown; never scan by cwd.
        try:
            self._kill_owned_command_procs_on_interrupt()
        except Exception:
            pass
        # Honest idle: owned work cancelled (or orphan notice recorded above).
        self._stop_holds_idle = True
        try:
            self._state = "idle"
        except Exception:
            pass
        # Best-effort: trip Puppetmaster cancel flags for session-dispatched jobs
        # so workers halt instead of finishing and kicking keep-alive resume.
        # Then drain both durable stores so an actionable job cannot strand
        # in harness-only or CLI-only membership.
        session_job_ids = [jid for jid in list(self._session_job_ids or []) if jid]
        try:
            from puppetmaster.cancellation import request_cancel
            for jid in session_job_ids:
                try:
                    request_cancel(jid)
                except Exception:
                    pass
                try:
                    self.cancel_local_job(jid)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self._drain_session_jobs_dual_store(session_job_ids)
        except Exception:
            pass
        # Flow runs are not Puppetmaster jobs, so the cancels above miss them;
        # stop their walkers too.
        try:
            from .flows import stop_all

            stop_all(self)
        except Exception:
            pass
        # S2 Stop↔steer boundary: drop any queued steers so they cannot inject
        # into the abandoned generator or contaminate a later unrelated send.
        # Cooperative only for Python threads — never force-kills threads.
        try:
            drop = getattr(self, "drop_queued_steers", None)
            # A redirect ("Send now", "Interrupt") is no Stop: the other messages stay live.
            dropped = drop(**({"keep_live": True} if preserve_input_id else {})) if callable(drop) else []
            if dropped:
                record = getattr(self, "_record_steer_drop_notice", None)
                if callable(record):
                    record(dropped)
        except Exception:
            pass
        self._input_stop_error = None
        try:
            retire_inputs = getattr(self, 'retire_input_receipts_after_stop', None)
            if callable(retire_inputs):
                retire_inputs(preserve_input_id)
        except Exception as exc:
            payload = getattr(exc, 'payload', None)
            self._input_stop_error = payload() if callable(payload) else {
                'ok': False, 'code': 'input_stop_uncertain',
                'error': 'Stop completed, but input outcomes could not be saved.'}
        # S3 Windows hygiene: reap the owned warm ACP child so a Stop cannot
        # leave orphan ``agent acp`` processes after a blocked prompt.
        try:
            release = getattr(self, "release_warm_acp", None)
            if callable(release):
                release(reason="interrupt")
        except Exception:
            pass
        try:
            self._emit_stop_assistant_done()
        except Exception:
            pass

    def _emit_stop_assistant_done(self) -> None:
        """Stop must settle the receipt and SSE ring even if the generator is blocked.

        Does not start a new ring generation. Best-effort; never raises.
        """
        try:
            from harness.send_loop_phases import mark_latest_receipt_assistant_done
            mark_latest_receipt_assistant_done(self, stop_cause="cancelled")
        except Exception:
            pass
        try:
            from harness.api.sse import _sse_ring_lookup
            sid = str(getattr(self, "harness_session_id", "") or "").strip()
            if not sid:
                return
            ring = _sse_ring_lookup(sid)
            if ring is None:
                return
            ring.append(
                "assistant_done",
                {"stop_cause": "cancelled", "reason": "user_stop"},
            )
        except Exception:
            return

    def _interrupt_owner_tokens(self) -> list:
        """Cancel Events that own in-flight run_cancellable trees for this session."""
        owners = []
        cancel = getattr(self, "_cancel", None)
        if cancel is not None:
            owners.append(cancel)
        try:
            cancels = getattr(self, "_local_job_cancels", None) or {}
            for ev in list(cancels.values()):
                if ev is not None and ev not in owners:
                    owners.append(ev)
        except Exception:
            pass
        return owners

    def _kill_owned_command_procs_on_interrupt(self) -> dict:
        """Process-group kill Marionette-owned tool procs; notice if orphaned."""
        from harness.command_policy import kill_owned_command_procs

        result = kill_owned_command_procs(self._interrupt_owner_tokens())
        orphaned = list(result.get("orphaned") or [])
        if orphaned:
            try:
                self._record_owned_command_orphan_notice(orphaned)
            except Exception:
                pass
        return result

    def _record_owned_command_orphan_notice(self, orphaned_pids: list) -> None:
        """Durable notice when Stop could not confirm owned proc teardown."""
        n = len(orphaned_pids or [])
        if n <= 0:
            return
        text = (
            f"Stop cancelled owned tool work, but {n} Marionette-owned "
            "command process(es) may still be running outside confirmed "
            "teardown. Workspace edits already written were left intact; "
            "unrelated user terminals were not signaled."
        )
        try:
            display = getattr(self, "_display_transcript", None)
            if display is not None:
                display.append({
                    "type": "message",
                    "role": "assistant",
                    "text": text,
                })
        except Exception:
            pass
        self._pending_owned_command_orphan_notice = {
            "message": text,
            "reason": "owned_command_orphan",
            "count": n,
            "pids": [int(p) for p in orphaned_pids],
        }

    def _flush_owned_command_orphan_notice(self) -> Iterator["ConvEvent"]:
        """Yield a streamed notice for a prior owned-command orphan, if pending.

        Mirrors ``_flush_steer_drop_notice``: display transcript already holds
        the durable row; this live-flushes so Stop honesty is not stuck until
        the next send. Omit ``data.kind`` so the wait-hint path can surface it;
        ``reason`` carries the machine-readable cause for the UI transcript row.
        """
        pending = getattr(self, "_pending_owned_command_orphan_notice", None)
        if not pending:
            return
        self._pending_owned_command_orphan_notice = None
        from .conversation import ConvEvent
        yield ConvEvent("notice", dict(pending))

    def _flush_stop_boundary_notices(self) -> Iterator["ConvEvent"]:
        """Stream Stop-boundary honesty notices (steer drop + owned-command orphan)."""
        flush_steer = getattr(self, "_flush_steer_drop_notice", None)
        if callable(flush_steer):
            yield from flush_steer()
        yield from self._flush_owned_command_orphan_notice()

    def take_post_interrupt_notices(self) -> list[dict]:
        """Take the pending Stop honesty notices.

        ``POST /api/session/interrupt`` gives them to the UI, and the display
        transcript holds them. Left pending, the next turn would say them again.
        """
        out: list[dict] = []
        for attr in (
            "_pending_steer_drop_notice",
            "_pending_owned_command_orphan_notice",
        ):
            pending = getattr(self, attr, None)
            if pending:
                out.append(dict(pending))
                setattr(self, attr, None)
        return out

    def _drain_session_jobs_dual_store(self, job_ids: list | None = None) -> list:
        """Mark session-tracked jobs cancelled in harness + CLI stores.

        Cooperative dual-store drain shared conceptually with
        ``post_swarm_cancel``. Never raises to callers of interrupt; never
        force-kills threads.
        """
        ids = [
            jid for jid in list(
                job_ids if job_ids is not None
                else getattr(self, "_session_job_ids", []) or []
            ) if jid
        ]
        if not ids:
            return []
        harness_store = None
        try:
            durable = self.durable  # ConversationalSession @property
            harness_store = getattr(durable, "store", None)
        except Exception:
            harness_store = None
        repo = ""
        try:
            repo = getattr(getattr(self, "config", None), "repo", "") or ""
        except Exception:
            repo = ""
        from .job_cancel import drain_job_ids_dual_store
        return drain_job_ids_dual_store(
            ids, harness_store=harness_store, repo_root=repo,
        )

    def _mark_busy_acquired(self) -> int:
        """Record that the caller now holds _busy and return this turn's
        generation token. The token is what the finally passes to _release_busy
        so a reaped turn never releases a lock a later turn owns."""
        import time as _t
        with self._busy_meta:
            self._busy_gen += 1
            self._busy_since = _t.monotonic()
            self._busy_last_progress = self._busy_since
            self._open_steps = set()
            # A new turn owns the lock now; clear any stale interrupt / Stop-hold
            # so they can't spuriously force-recover or suppress this healthy turn.
            was_stopped = bool(self._stop_holds_idle)
            drop_abandoned_steers = bool(
                getattr(self, "_steer_boundary_drop_on_acquire", False)
            )
            self._interrupt_requested = False
            self._stop_holds_idle = False
            self._interrupted_swarms = False
            self._steer_boundary_drop_on_acquire = False
            # Before this line said so, a turn that prepared its context read as
            # idle, and the drain of a worker result took it for a dead one.
            self._state = "thinking"
            gen = self._busy_gen
        # After Stop of an abandoned generation: never carry raced late steers
        # into this new unrelated send. (interrupt already drops; this covers
        # races only.) Idle-session Stop leaves drop_abandoned_steers False so
        # ready-session enqueue/drain stays standard.
        # Record the same durable drop notice — never silently discard.
        if was_stopped and drop_abandoned_steers:
            try:
                drop = getattr(self, "drop_queued_steers", None)
                dropped = drop() if callable(drop) else []
                if dropped:
                    record = getattr(self, "_record_steer_drop_notice", None)
                    if callable(record):
                        record(dropped)
            except Exception:
                pass
        return gen

    def _note_step(self, gen: int, kind: str, step_id) -> None:
        """Keep which steps of the turn run now."""
        if not step_id or kind not in ("action_start", "action_result"):
            return
        with self._busy_meta:
            if gen == self._busy_gen:
                (self._open_steps.add if kind == "action_start" else self._open_steps.discard)(str(step_id))

    def _silence_limit(self, seconds: float) -> float:
        """How long a turn can be silent before it counts as stuck.

        A step that runs is silent until its end, and it has a time limit of its
        own. ``seconds`` is for the model; a step gets the longest command time too.
        """
        if not self._open_steps:
            return seconds
        from harness.command_policy import timeout_s_ceiling
        ceiling = timeout_s_ceiling()
        return float("inf") if ceiling is None else seconds + ceiling

    def _stuck_turn_end(self, gen: int) -> dict | None:
        """The end frame of turn ``gen`` when the watchdog ended it, else None."""
        if gen != self._reaped_gen:
            return None
        return {"code": "turn_stuck", "error": (
            "Marionette ended this turn because nothing happened for a long time. "
            "Send a message to go on.")}

    def _note_busy_progress(self, gen: int) -> bool:
        """Record outbound turn progress only for the current lock owner."""
        import time as _t
        with self._busy_meta:
            if gen != self._busy_gen or not self._busy_since:
                return False
            self._busy_last_progress = _t.monotonic()
            return True

    def _release_busy(self, gen: int) -> None:
        """Release _busy only if this turn (identified by gen) still owns it. If a
        watchdog reaped the turn, the generation advanced and this is a no-op --
        preventing a double-release that would corrupt the single-writer lock.

        When an abandoned generation finally unwinds here, clear the
        generation-scoped steer-drop boundary so intentional post-unwind
        ``enqueue_steer`` survives the next turn. Acquire-time drop remains for
        true pre-unwind races (force-recover / reap paths that free the lock
        without this finally).
        """
        with self._busy_meta:
            if gen != self._busy_gen or not self._busy_since:
                return  # reaped (or already released) -- not ours to release
            self._busy_since = 0.0
            self._busy_last_progress = 0.0
            self._state = "idle"
            # Abandoned-generation Stop sets this while _busy is held; once the
            # abandoned owner releases, post-unwind steers are legitimate again.
            self._steer_boundary_drop_on_acquire = False
            try:
                self._busy.release()
            except RuntimeError:
                pass

    def _turn_deadline_seconds(self) -> float:
        """Maximum inactive period before a still-held turn is reaped."""
        try:
            v = float(os.environ.get("HARNESS_TURN_DEADLINE_SECONDS", "").strip() or 600)
        except ValueError:
            v = 600.0
        return v if v > 0 else 0.0

    def _reap_stuck_turn(self) -> bool:
        """Force-recover a turn that has made no outbound progress for too long."""
        deadline = self._turn_deadline_seconds()
        if not deadline:
            return False
        import time as _t
        with self._busy_meta:
            if not self._busy_since:
                return False
            now = _t.monotonic()
            held = now - self._busy_since
            progress_at = getattr(self, "_busy_last_progress", 0.0) or self._busy_since
            inactive = now - progress_at
            if inactive <= self._silence_limit(deadline):
                return False
            # Reap: bump the generation so the stale holder's _release_busy is a
            # no-op, then free the lock and reset visible state. Clear
            # ``_busy_since`` only after a successful release — clearing first
            # then failing RuntimeError left the lock held with since=0 so
            # later reaps could never fire again.
            self._reaped_gen = self._busy_gen
            self._busy_gen += 1
            try:
                self._busy.release()
            except RuntimeError:
                return False
            self._busy_since = 0.0
            self._busy_last_progress = 0.0
            # Publish idle before another owner can finish admission under
            # _busy_meta; a late reaper must not overwrite its streaming state.
            self._state = "idle"
        _diag_note(
            "busy_control.reap_wedged",
            msg=(f"_busy inactive {inactive:.0f}s past {deadline:.0f}s deadline "
                 f"(held {held:.0f}s)"),
        )
        return True
