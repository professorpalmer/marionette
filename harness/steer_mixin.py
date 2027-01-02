from __future__ import annotations

from .pilot_replacement import (input_projection, input_conversion, input_publication,
                                replacement_gate, note_input_stop, check_input_owner)

from .prompt_queue import PromptQueueError

"""Steer mixin: mid-turn interrupt enqueue/drain/inject helpers.

Extracted mechanically from harness/conversation.py to continue decomposing the
ConversationalSession god-object, matching ToolDispatchMixin / PromptQueueMixin
contract: these methods operate through `self` (``_session_actions`` /
``_steer_queue``, ``_steer_lock``, ``_steer_pending``, ``_history``)
provided by the concrete class -- the mixin defines no state and no __init__.
Pending mid-turn input is stored as SessionAction objects under ``_steer_lock``.

Prompt-queue playlist CRUD stays on PromptQueueMixin. Busy lifecycle lives
on BusyControlMixin; ``_send_locked_inner`` control flow lives on
SendLoopMixin.

Method Resolution Order keeps behavior identical: steer_with_images /
enqueue_steer / drain_steer / _check_and_inject_steer still resolve via
inheritance.
"""

from typing import Iterator, List, Optional

from .session_actions import (
    ActionKind,
    DeliveryPolicy,
    SessionAction,
    SessionActionStore,
    SessionActionIllegalTransition,
    SteerQueueView,
    injectable_kinds,
)


class SteerMixin:
    """Mixin holding mid-turn steer enqueue, drain, and inject helpers.

    The concrete class (ConversationalSession) supplies the state these
    methods read/write via `self`. This mixin defines no __init__ and no
    instance state of its own.
    """

    def _steer_boundary_blocks_inject(self) -> bool:
        """True when Stop has abandoned the active turn — steers must not inject.

        Covers both the sticky idle hold (``_stop_holds_idle``) and the
        cooperative cancel window while an abandoned generator may still be
        unwinding mid-spree.
        """
        if getattr(self, "_stop_holds_idle", False):
            return True
        try:
            cancel = getattr(self, "_cancel", None)
            if cancel is not None and cancel.is_set() and getattr(
                self, "_interrupt_requested", False
            ):
                return True
        except Exception:
            pass
        return False

    def _action_store(self) -> SessionActionStore:
        """Return the session admission store, installing one on minimal hosts."""
        store = getattr(self, "_session_actions", None)
        if not isinstance(store, SessionActionStore):
            view = getattr(self, "_steer_queue", None)
            if isinstance(view, SteerQueueView):
                store = view._store
            elif isinstance(view, SessionActionStore):
                store = view
            else:
                store = SessionActionStore()
                if view is not None:
                    for item in list(view):
                        text = (
                            item.text
                            if isinstance(item, SessionAction)
                            else str(item or "").strip()
                        )
                        if text:
                            store.admit(
                                ActionKind.STEER,
                                text,
                                delivery=DeliveryPolicy.NEXT_TURN_BOUNDARY,
                            )
            self._session_actions = store
        if not isinstance(getattr(self, "_steer_queue", None), SteerQueueView):
            self._steer_queue = SteerQueueView(store)
        if hasattr(self, '_queue_lock'):
            def retain(action):
                from .input_receipts import session_input_store
                receipt = session_input_store(self).admit(
                    action.text, images=action.images,
                    upload_root=getattr(self, '_input_upload_root', None), input_id=action.id)
                action.id = receipt['id']
            store.retain_input = retain
        return store

    @input_projection
    def admit_session_action(self, kind, text: str = "", **kwargs) -> SessionAction:
        """Locked admit into the session store (HTTP RecoverTurn / turn input)."""
        with self._steer_lock:
            return self._action_store().admit(kind, text, **kwargs)

    def waiting_steers(self) -> list:
        """The steers that the running turn did not read yet, as queue rows."""
        from .input_receipts import session_input_store
        with self._steer_lock:
            waiting = [a.id for a in list(self._action_store()) if a.kind is ActionKind.STEER]
            if not waiting:
                return []
            receipts = {r['id']: r for r in session_input_store(self).list()}
            return [self._receipt_fields(receipts[i], receipts[i]['original_text']) for i in waiting if i in receipts]

    def take_back_steer(self, input_id: str) -> bool:
        """The user takes a waiting steer back. False when the turn already read it."""
        from .input_receipts import session_input_store
        with self._steer_lock:
            store = self._action_store()
            if not any(a.id == input_id and a.kind is ActionKind.STEER for a in store):
                return False
            # The receipt first: a write that fails leaves the steer where it is.
            session_input_store(self).transition(input_id, 'dropped', 'taken_back')
            store.remove(input_id)
            return True

    def send_steer_now(self, input_id: str) -> bool:
        """The turn reads its waiting steers at once: the running step ends, the turn goes on.

        A foreground command moves to the background, so its work is not lost.
        A request, a cell or a command that cannot move is cut.
        """
        # The id comes first: a request that starts now reads it.
        self._steer_now_id = input_id
        if not self._steer_waits(input_id):
            return False
        for scope in list(self._stop_scopes):
            scope.abort()
        from .command_live import background_session_commands
        from .command_policy import kill_owned_command_procs
        background_session_commands(getattr(self, "harness_session_id", "") or "")
        kill_owned_command_procs([self._cancel], cut=True)
        return True

    def steer_cut_due(self) -> bool:
        """True while a steer that the user sent now waits for the running step."""
        now = getattr(self, "_steer_now_id", "")
        return bool(now) and not self._cancel.is_set() and self._steer_waits(now)

    def _steer_waits(self, input_id: str) -> bool:
        with self._steer_lock:
            return any(a.id == input_id and a.kind is ActionKind.STEER for a in self._action_store())

    def _shelve_steers(self, actions, reason: str) -> list:
        """Move unread steers to the front of the prompt queue. Returns those that it cannot keep.

        With a *reason* they are held: they show in the queue, and only the user sends them.
        """
        if not actions or not hasattr(self, '_queue_lock'):
            return list(actions)
        try:
            self.put_back_inputs([a.id for a in actions], reason)
            return []
        except Exception as exc:
            from .diag import note
            note("steer.shelve", exc)
            return list(actions)

    def drop_queued_steers(self, keep_live: bool = False, steers_only: bool = False) -> list[str]:
        """Take the pending steers out of the turn and clear the mid-spree pending flag.

        Used at the Stop/interrupt boundary so queued content cannot inject into
        an abandoned generator or contaminate a later unrelated user send. The
        messages go to the prompt queue, so the user does not lose them. Returns
        the texts that could not be kept. *steers_only*: no turn ended, so a
        report of a worker and a recovery wait on.
        """
        with self._steer_lock:
            store = self._action_store()
            # A start is an item of the prompt queue, which decides about it.
            waiting = [action for action in store.clear() if action.kind is not ActionKind.START]
            steers = [action for action in waiting if action.kind is ActionKind.STEER]
            dropped = self._shelve_steers(steers, '' if keep_live else 'stop')
            others = [action for action in waiting if action.kind is not ActionKind.STEER]
            if steers_only:
                store.put_back(others)
                others = []
            if others and hasattr(self, '_queue_lock'):
                from .input_receipts import session_input_store
                receipts = session_input_store(self)
                known = {r['id']: r for r in receipts.list()}
                for action in others:
                    if action.id in known and known[action.id]['status'] not in ('injected', 'dropped'):
                        receipts.transition(action.id, 'dropped', 'stop')
            dropped += others
        try:
            self._steer_pending = False
        except Exception:
            pass
        return [action.text for action in dropped if str(action.text or "").strip()]

    def retire_input_receipts_after_stop(self, preserve_input_id=None):
        with replacement_gate(self):
            check_input_owner(self)
            note_input_stop(self, preserve_input_id)
            receipts = getattr(self, '_input_receipts', None)
            if receipts is not None:
                keep = {item['id'] for item in self.list_prompts()} if preserve_input_id else set()
                receipts.retire_after_stop(preserve_input_id, keep)
                if keep:
                    self.adopt_queued_prompts(keep)

    @staticmethod
    def _steer_drop_notice_text(dropped: list[str]) -> str:
        n = len(dropped)
        return (
            f"Dropped {n} queued steer message(s) after Stop. "
            "They were not injected into the interrupted turn and will not "
            "apply to the next send."
        )

    def _record_steer_drop_notice(self, dropped: list[str]) -> Optional[str]:
        """Persist a durable + streamable notice that steers were dropped."""
        if not dropped:
            return None
        text = self._steer_drop_notice_text(dropped)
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
        # Omit ConvEvent data.kind so the UI wait-hint path surfaces the
        # message live; reason carries the machine-readable drop cause.
        self._pending_steer_drop_notice = {
            "message": text,
            "reason": "steer_dropped",
            "count": len(dropped),
        }
        return text

    def _flush_steer_drop_notice(self) -> Iterator["ConvEvent"]:
        """Yield a streamed notice for a prior drop, if one is pending."""
        pending = getattr(self, "_pending_steer_drop_notice", None)
        if not pending:
            return
        self._pending_steer_drop_notice = None
        from .conversation import ConvEvent
        yield ConvEvent("notice", dict(pending))

    @input_conversion
    def steer_with_images(self, text: str, images: Optional[list] = None, *, input_id=None, expected_turn_id=None) -> str:
        """Enqueue a steer with attached images.

        A steer is a role=user message at a safe boundary, so it can carry
        image parts like a normal send. Policy:

        - Vision-capable pilots (gpt-5.6-luna, etc.): steer with the pixels
          (``_publish_input_actions`` adds them). NEVER run the vision
          sidecar (weaker VLM paraphrase).
        - Text-only pilots: transcribe via sidecar into the steer text (same
          path as view_image for non-vision models).

        Returns the action actually taken (``enqueue_prompt`` or
        ``enqueue_steer``) so HTTP/UI chrome can match. Empty string if
        nothing was enqueued.
        """
        from .delivery_mode import DeliveryAction

        cleaned = text.strip() if text and text.strip() else ""
        paths = [p for p in (images or []) if p]
        if paths:
            receipt_id = input_id
            if receipt_id is None and hasattr(self, '_queue_lock'):
                from .input_receipts import session_input_store
                with input_publication(self):
                    receipt_id = session_input_store(self).admit(
                        text or '', images=paths, upload_root=getattr(self, '_input_upload_root', None))['id']
                input_id = receipt_id
            try:
                from .vision import session_supports_native_images
                if session_supports_native_images(self):
                    self.enqueue_steer(cleaned or "(see attached image)", images=paths,
                                       input_id=input_id, expected_turn_id=expected_turn_id)
                    return DeliveryAction.ENQUEUE_STEER.value
                if receipt_id is not None:
                    from .input_receipts import session_input_store
                    _, paths = session_input_store(self).delivery_content(receipt_id, '')
                from .vision import transcribe_images
                parts = [cleaned] if cleaned else []
                for r in transcribe_images(paths):
                    if getattr(r, "error", None):
                        parts.append(f"[attached image could not be read: {r.error}]")
                    elif getattr(r, "text", ""):
                        parts.append(f"[attached image]\n{r.text}")
                combined = "\n\n".join(p for p in parts if p) or "[attached image produced no transcription]"
                if combined:
                    self.enqueue_steer(combined, input_id=receipt_id, expected_turn_id=expected_turn_id)
                return DeliveryAction.ENQUEUE_STEER.value
            except (PromptQueueError, SessionActionIllegalTransition):
                raise
            except Exception as e:
                parts = [cleaned] if cleaned else []
                parts.append(f"[attached image transcription failed: {e}]")
                combined = "\n\n".join(p for p in parts if p)
                if combined:
                    self.enqueue_steer(combined, input_id=receipt_id, expected_turn_id=expected_turn_id)
                return DeliveryAction.ENQUEUE_STEER.value
        if cleaned:
            self.enqueue_steer(text, input_id=input_id, expected_turn_id=expected_turn_id)
            return DeliveryAction.ENQUEUE_STEER.value
        return ""

    def _abandoned_turn_blocks_steer_enqueue(self) -> bool:
        """True only while a Stop-abandoned generator may still own the turn.

        ``_stop_holds_idle`` alone is sticky for UI/resume suppression and can
        linger on an otherwise ready idle session (including across tests that
        share the module pilot). Refuse enqueue only when that hold coincides
        with ``_busy`` still locked — the actually abandoned generation.
        """
        if not getattr(self, "_stop_holds_idle", False):
            return False
        busy = getattr(self, "_busy", None)
        if busy is None:
            # Minimal hosts without a busy lock: honor the explicit abandon mark.
            return bool(getattr(self, "_steer_boundary_drop_on_acquire", False))
        try:
            return bool(busy.locked())
        except Exception:
            # Fail closed under Stop hold if the lock is unreadable.
            return True

    @input_projection
    def enqueue_steer(self, text: str, *, expected_turn_id: Optional[str] = None, input_id=None,
                      images: Optional[list] = None):
        """Append a pending mid-turn user steer.

        Thin adapter: admits ``kind=steer`` with ``delivery=next_turn_boundary``.
        While an abandoned generator still holds ``_busy`` after Stop, refuse
        to queue: a steer has nowhere truthful to go. Ready/idle sessions keep
        standard enqueue/drain even if ``_stop_holds_idle`` is still sticky for
        runners chrome (cleared on the next real user send).
        """
        cleaned = (text or "").strip()
        if input_id and hasattr(self, '_queue_lock'):
            from .input_receipts import session_input_store
            receipts = session_input_store(self)
            receipt = receipts.get(input_id)
            if receipt['status'] != 'accepted' or receipt['owner_instance'] != receipts.instance:
                from .input_receipts import InputReceiptError
                raise InputReceiptError('input_held', 'Input delivery was stopped or held; keep your draft and review it before sending again.')
            text, _ = receipts.delivery_content(input_id, text)
            cleaned = text.strip()
        if not cleaned:
            return
        with self._steer_lock:
            if self._abandoned_turn_blocks_steer_enqueue():
                if hasattr(self, '_queue_lock'):
                    from .input_receipts import session_input_store
                    receipts = session_input_store(self)
                    receipt = receipts.get(input_id) if input_id else receipts.admit(text)
                    receipts.transition(receipt['id'], 'dropped', 'stop')
                self._record_steer_drop_notice([cleaned])
                return
            return self._action_store().admit(
                ActionKind.STEER,
                text,
                images=images,
                delivery=DeliveryPolicy.NEXT_TURN_BOUNDARY,
                expected_turn_id=expected_turn_id,
                input_id=input_id,
            )

    def _drain_ready_input_actions(self, policy, kinds):
        with self._steer_lock:
            store = self._action_store()
            # The store can keep some for the next boundary. Those stay accepted.
            ready = store.drain_ready(policy, kinds=kinds)
            if ready and hasattr(self, '_queue_lock'):
                from .input_receipts import session_input_store
                try:
                    receipts = session_input_store(self)
                    known = {r['id']: r for r in receipts.list()}
                    for action in ready:
                        if action.id not in known:
                            receipts.admit(action.text, images=action.images, input_id=action.id,
                                           upload_root=getattr(self, '_input_upload_root', None))
                    # One write: a receipt that moved alone could not be drained again.
                    receipts.transition([action.id for action in ready], 'delivering')
                except Exception:
                    store.requeue_front(ready)
                    raise
            return ready

    def has_pending_steer(self) -> bool:
        """True when a user steer waits for the next boundary. Does not consume it.

        Worker mail is not a user steer: it keeps the wait running.
        """
        with self._steer_lock:
            return any(
                a.kind in (ActionKind.STEER, ActionKind.RECOVER) and a.delivery is DeliveryPolicy.NEXT_TURN_BOUNDARY
                for a in self._action_store()
            )

    def _drain_steer_actions(self) -> List[SessionAction]:
        return self._drain_ready_input_actions(DeliveryPolicy.NEXT_TURN_BOUNDARY, injectable_kinds())

    def drain_steer(self) -> list[str]:
        return [action.text for action in self._drain_steer_actions()]

    def _drain_mailbox_actions(self):
        return self._drain_ready_input_actions(DeliveryPolicy.WHEN_RUN_IDLE, (ActionKind.MAILBOX,))

    def drain_mailbox(self) -> list[str]:
        return [a.text for a in self._drain_mailbox_actions() if a.text.strip()]

    def _publish_input_actions(self, actions, contents, *, display=True):
        """Append a complete batch and persist its IDs before releasing events."""
        with self._steer_lock:
            receipts = None
            if hasattr(self, '_queue_lock'):
                from .input_receipts import session_input_store
                receipts = session_input_store(self)
            if self._steer_boundary_blocks_inject():
                lost = self._shelve_steers(actions, 'stop')
                if lost and receipts is not None:
                    receipts.transition([a.id for a in lost], 'dropped', 'stop_before_injection')
                self._settle_input_actions(actions)
                self._record_steer_drop_notice([a.text for a in lost])
                return False
            for action, content in zip(actions, contents):
                content = self._with_input_images(action, content, receipts)
                self._history.append({'role': 'user', 'content': content, 'input_id': action.id})
                transcript = getattr(self, '_display_transcript', None)
                if display and transcript is not None:
                    from .input_receipts import user_display_row
                    transcript.append(user_display_row(
                        self, action.text, action.id,
                        steer=action.kind in (ActionKind.STEER, ActionKind.RECOVER)))
            if receipts is not None:
                from .input_receipts import publish_session_injected
                publish_session_injected(self, [a.id for a in actions])
            self._settle_input_actions(actions)
            return True

    def _steer_event(self, action) -> "ConvEvent":
        """The turn read a steer: the event holds the row that the transcript stores."""
        from .conversation import ConvEvent
        from .input_receipts import user_display_row
        return ConvEvent('steer', user_display_row(self, action.text, action.id, steer=True))

    def _with_input_images(self, action, content, receipts):
        """*content* plus the action's image parts when the pilot takes pixels.

        Images live on the input receipt, or on the action for hosts without
        receipts. A text-only pilot keeps *content* as is: its steer text
        already carries the sidecar transcription.
        """
        images = list(getattr(action, "images", None) or [])
        if receipts is not None and getattr(action, "id", None):
            try:
                _, images = receipts.delivery_content(action.id, "")
            except Exception:
                pass
        if not images or not isinstance(content, str):
            return content
        from .vision import native_multimodal_user_content, session_supports_native_images
        if not session_supports_native_images(self):
            return content
        return native_multimodal_user_content(content, images)

    def _settle_started_input(self, input_id: str) -> None:
        """The turn of a start began, so the start waits no more."""
        with self._steer_lock:
            self._action_store().settle(input_id)

    def _settle_input_actions(self, actions) -> None:
        store = self._action_store()
        settle = getattr(store, "settle", None)
        if not callable(settle):
            return
        for action in actions:
            action_id = getattr(action, "id", None)
            if action_id:
                settle(action_id)

    @staticmethod
    def _format_steer_user_content(text: str) -> str:
        """Clamp and hard-wrap steer text for a first-class role=user message.

        Shared by the safe-boundary inject path and finalization-time delivery
        so both use the same bounded content rules without OUT-OF-BAND wrapping.
        """
        # Lazy imports avoid a conversation <-> steer_mixin cycle at module load.
        from .conversation import _clamp_tool_result, _hardwrap_long_tokens
        text = _clamp_tool_result(text)
        return _hardwrap_long_tokens(text, width=200)

    @staticmethod
    def _steer_marker(text: str) -> str:
        """Legacy OUT-OF-BAND wrapper kept for reading old history / tests.

        Happy-path inject no longer uses this. Prefer
        ``_format_steer_user_content`` for new role=user steers.
        """
        body = SteerMixin._format_steer_user_content(text)
        return (
            "\n\n[OUT-OF-BAND USER MESSAGE - a direct message from the user, "
            "delivered mid-turn; not tool output. Stop your current line of work, "
            "address THIS now, and do not resume the previous task unless the user "
            f"asks.]\n{body}\n[/OUT-OF-BAND USER MESSAGE]"
        )

    def _steer_inject_boundary_is_safe(self) -> bool:
        """True when appending role=user will not break tool_use/tool_result pairing.

        Unsafe while the most recent assistant tool_use still has unanswered
        tool_calls in its contiguous adjacent result run (mid-tool / unpaired).
        Safe after that pair completes, after a prose-only assistant, or when
        no open tool_use exists.
        """
        history = getattr(self, "_history", None) or []
        if not history:
            return True
        last_tool_use = None
        for i in range(len(history) - 1, -1, -1):
            m = history[i]
            role = m.get("role")
            if role == "assistant":
                if m.get("tool_calls"):
                    last_tool_use = i
                break
        if last_tool_use is None:
            return True
        expected = {
            tc.get("id")
            for tc in (history[last_tool_use].get("tool_calls") or [])
            if tc.get("id")
        }
        if not expected:
            return True
        answered: set[str] = set()
        j = last_tool_use + 1
        while j < len(history) and history[j].get("role") == "tool":
            tcid = history[j].get("tool_call_id")
            if tcid:
                answered.add(tcid)
            j += 1
        # A non-tool message already sits between the tool_use and further
        # results (or after a partial run). Only inject when every id is
        # answered in the contiguous adjacent run — never wedge a user row
        # into an open pair.
        if j < len(history) and history[last_tool_use + 1].get("role") != "tool":
            # Something non-tool already follows the assistant tool_use with
            # no adjacent results — pairing is already broken; refuse inject.
            return False
        return answered == expected

    def _check_and_inject_steer(self) -> Iterator["ConvEvent"]:
        """Drain pending steers into a first-class user message at a safe boundary.

        Safe boundary: after the current assistant+tool-pair step is complete
        (all tool_calls answered by contiguous adjacent tool results), before
        the next chat() call. Appends ``role=user`` with clamped/hardwrapped
        content so the next model step sees a normal user message — not a
        piggyback inside tool output.

        If the boundary is not yet safe (mid-tool / unpaired calls), steers
        stay pending. ``_steer_pending`` is still set so the action loop can
        abandon the remaining spree, sanitize dangling pairs, and retry inject
        on the next step once the boundary is safe.

        After Stop / cooperative interrupt, queued steers are dropped (never
        injected into an abandoned generator) and a durable/streamed notice is
        emitted instead.
        """
        from .conversation import ConvEvent
        if self._steer_boundary_blocks_inject():
            dropped = self.drop_queued_steers()
            if dropped:
                self._record_steer_drop_notice(dropped)
            flush_all = getattr(self, "_flush_stop_boundary_notices", None)
            if callable(flush_all):
                yield from flush_all()
            else:
                yield from self._flush_steer_drop_notice()
            return
        if not self._steer_inject_boundary_is_safe():
            # Keep pending until pairs complete (or sanitize heals them). Signal
            # the action loop to abandon remaining tools so the next step can
            # inject at a safe boundary — do NOT insert a user row between
            # assistant tool_use and tool_result.
            if self.has_pending_steer():
                self._steer_pending = True
            return
        actions = self._drain_steer_actions()
        if not actions:
            return
        contents = [self._format_steer_user_content(action.text) for action in actions]
        if self._publish_input_actions(actions, contents):
            self._steer_pending = True
            for action in actions:
                yield self._steer_event(action)

    def _inject_at_step_start(self) -> Iterator["ConvEvent"]:
        """Step start, before the next model call: pending steers, then child reports.

        A child-session report that landed while this turn ran joins the
        history here, so the running turn reads it (``take_reports_into_turn``).
        Not after Stop, and not inside an open tool pair.
        """
        yield from self._check_and_inject_steer()
        if self._steer_boundary_blocks_inject() or not self._steer_inject_boundary_is_safe():
            return
        from .conversation import ConvEvent
        from .nested_sessions import take_reports_into_turn

        for row in take_reports_into_turn(self):
            yield ConvEvent("session_note", row)

    def _tool_result_is_adjacent(self, i: int) -> bool:
        """True when the tool-role message at history index ``i`` is part of the
        contiguous run of tool results IMMEDIATELY following an assistant
        tool_use, with no non-tool message wedged between that assistant and
        ``i``. Kept for pairing diagnostics / callers that still reason about
        adjacent tool runs."""
        history = self._history
        if not (0 <= i < len(history)) or history[i].get("role") != "tool":
            return False
        j = i - 1
        while j >= 0 and history[j].get("role") == "tool":
            j -= 1
        # history[j] must be the assistant tool_use that opened this run.
        return j >= 0 and history[j].get("role") == "assistant" and bool(history[j].get("tool_calls"))
