from __future__ import annotations

"""Action-spree execution peeled from ``_send_locked_inner``.

Owns guard setup / prefetch planning / advisor / per-action plan+delegation
gates / pilot-guard suppress+replay / and the thin dispatch fan-out into
read-only, local, and delegate helpers. Same ConvEvent shapes, same history
appends, same steer-abandon and cancel early-exit behavior.

Public orchestration stays on ``SendLoopMixin``; this helper takes an explicit
``session`` plus the small counters the kernel owns.
"""

import os
from typing import Any, Iterator

from .agent_work import agent_starts
from .answer_keys import answer_key_refusal
from .diag import note as _diag_note
from .pilot import InvalidAction, is_invalid_action
from .pilot_guards import (
    DELEGATION_KINDS,
    apply_session_pending_swarm_mandate,
    check_backend_restart,
    check_cli_redirect,
    check_pilot_guards,
    clear_session_pending_swarm_mandate,
    cli_redirect_enabled,
    dedupe_dispatch_actions,
    guards_active,
    normalize_action_args,
    record_action_execution,
    record_loop_refusal,
    reuse_or_new_turn_guard_state,
    session_pending_swarm_active,
    session_pending_swarm_goal,
    session_pending_swarm_model,
    translate_puppetmaster_cli_action,
)
from .repo_resolve import resolve_effective_repo
from .send_loop_dispatch import (
    DISPATCH_ACTION_KINDS,
    dispatch_flow_action,
    dispatch_flow_control_action,
    dispatch_implement_action,
    dispatch_memory_action,
    dispatch_parallel_action,
    dispatch_route_task_action,
    dispatch_swarm_action,
)
from .send_loop_phases import (
    LOCAL_ACTION_KINDS,
    READ_ONLY_KINDS,
    WAITS_FOR_A_SERVER,
    action_display_goal,
    dispatch_local_action,
    dispatch_readonly_action,
    plan_mode_blocks,
    run_parallel_prefetch,
    stoppable_steps,
    yield_session_interrupted,
)



# Actions that never change a workspace file. Reads after one of them can still
# run early. Every other action that is not a read ends the early reads.
_KEEPS_WORKSPACE_KINDS = frozenset({
    "todo", "search_tools", "search_state", "search_archive", "read_archived_chat",
    "store_scratch", "load_scratch", "list_scratch", "clear_scratch",
    "show_kernel", "list_kernel", "query_wiki",
})


def _session_action_id(session: Any, base: str) -> str:
    """``base`` if this session has not used it for a card yet, else ``base~n``."""
    used = getattr(session, "_used_action_ids", None)
    if used is None:
        used = {
            row.get("id") for row in getattr(session, "_display_transcript", ())
            if isinstance(row, dict) and row.get("type") == "card"
        }
        session._used_action_ids = used
    aid, n = base, 1
    while aid in used:
        n += 1
        aid = f"{base}~{n}"
    used.add(aid)
    return aid


def refuse_unreadable_calls(turn: Any) -> None:
    """Make an invalid call of each one with arguments of a wrong type.

    The card label and the guards read the arguments before the dispatch, so
    its catch-all does not see their errors. As an invalid call the model gets
    the error as the result, and the cap on such steps counts it.
    """
    for idx, act in enumerate(turn.actions):
        if is_invalid_action(act):
            continue
        try:
            action_display_goal(act)
            normalize_action_args(act.kind, act)
        except Exception as e:
            turn.actions[idx] = InvalidAction(
                tool=act.kind,
                tool_call_id=act.tool_call_id,
                content=(f"INVALID TOOL CALL '{act.kind}': {e}. Re-issue the tool call "
                         "with arguments of the types in its schema."),
            )


def execute_turn_actions(session: Any, **kwargs: Any) -> Iterator[Any]:
    """Run one step's actions, then give the model its meter line."""
    result = yield from _execute_turn_actions(session, **kwargs)
    from .cache_drop import drain_events

    yield from drain_events(session)
    if result[0] is None:
        from .step_meter import stamp_step

        yield from stamp_step(session)
    return result


def _execute_turn_actions(
    session: Any,
    *,
    turn: Any,
    user_message: str,
    is_native: bool,
    plan: bool,
    counters: dict,
    step: int,
    turn_findings: list,
) -> Iterator[Any]:
    """Execute one pilot turn's action list (peeled from ``_send_locked_inner``).

    Mutates ``counters`` in place for action sequencing, completed swarms, and
    attempted synchronous swarms.
    Yields the same ConvEvent stream as the former inline block.

    Generator return value is ``(disposition, turn_changed_files)`` where
    disposition is ``None`` (continue to auto-verify) or ``"return"`` (close
    the turn / exit send). Mid-spree steer abandons remaining actions and
    returns ``None`` so the step loop re-asks the model.
    """
    from .conversation import ConvEvent

    action_seq = counters["action_seq"]
    swarms = counters["swarms"]
    demo_swarms = counters["demo_swarms"]
    synchronous_swarms = int(counters.get("synchronous_swarms", 0) or 0)

    # Per-operation cwd for action cards — resolve Home → git child without
    # mutating boot-restorable config.repo.
    _raw_cwd = (session.config.repo or "").strip()
    action_cwd = resolve_effective_repo(_raw_cwd) if _raw_cwd else None

    # 4. Execute each action as a collapsible tool-call.
    # Persist TurnGuardState across model steps and keep-alive resume for the
    # same originating user turn (execution counts, result cache, broad-intent,
    # delegation/swarm progress). Fresh user messages clear the session attr.
    prior_guard = getattr(session, "_turn_guard_state", None)
    if prior_guard is None:
        try:
            from .repeat_tool_reminder import reset_repeat_chain
            from .runaway_guard import reset_runaway_state

            reset_repeat_chain(session)
            reset_runaway_state(session)
        except Exception:
            pass
    nested_implement = bool(getattr(session, "_nested_implement_worker", False))
    if prior_guard is None:
        apply_session_pending_swarm_mandate(session, user_message)
    availability_probe = getattr(session, "_worker_delegation_available", None)
    if callable(availability_probe):
        delegation_available = bool(availability_probe())
    else:
        # Lightweight test/session doubles predate the capability probe. Real
        # ConversationalSession instances always use the authoritative method.
        delegation_available = not bool(
            getattr(session.config, "no_delegation", False)
        )
    spill_root = ""
    try:
        spill_root = os.path.join(
            os.path.abspath(session._state_dir_or_tempdir), "pmharness-results"
        )
    except Exception:
        pass
    guard_state = reuse_or_new_turn_guard_state(
        prior_guard,
        user_message,
        repo_path=action_cwd,
        nested_implement=nested_implement,
        task_profile=getattr(session, "_task_profile", "") or "",
        delegation_available=delegation_available,
        spill_root=spill_root,
    )
    if session_pending_swarm_active(session):
        guard_state.explicit_swarm = True
    session._turn_guard_state = guard_state
    _note_issued = getattr(session, "_note_tool_calls_issued", None)
    _note_started = getattr(session, "_note_tool_call_started", None)
    if not callable(_note_started):
        _note_started = None
    if callable(_note_issued):
        # A stub for a call that never ran can say a rerun is safe.
        _note_issued(getattr(a, "tool_call_id", None) for a in turn.actions)
    # Bulletproof same-turn dedupe: twin run_implement tool_calls with
    # near-identical goals never both reach dispatch. It runs before the
    # guard pass, whose bookkeeping is keyed by the action index.
    turn.actions = dedupe_dispatch_actions(turn.actions)
    guard_suppressed: dict[int, Any] = {}
    guard_recorded_indices: set[int] = set()
    prefetch = {}
    prefetch_targets = []
    for idx, act in enumerate(turn.actions):
        if act.kind not in READ_ONLY_KINDS and act.kind not in _KEEPS_WORKSPACE_KINDS:
            # This action can change files. A read after it runs in its place,
            # not here: it must see the new text, not a cached or early read.
            break
        if act.kind in READ_ONLY_KINDS:
            if guards_active():
                guard_verdict = check_pilot_guards(guard_state, act.kind, act)
                if guard_verdict.suppress:
                    if getattr(guard_verdict, "replay", False):
                        guard_suppressed[idx] = guard_verdict
                        # Replay still counts toward the loop-repeat cap.
                        try:
                            record_action_execution(guard_state, act.kind, act)
                        except Exception:
                            pass
                        continue
                    # Defer hard loop-suppress to execution time so an
                    # earlier identical action in this turn can populate
                    # the successful-result cache for replay. Other
                    # guards (swarm_gate, delegate, budget) still apply
                    # immediately.
                    if getattr(guard_verdict, "reason", "") == "loop":
                        continue
                    guard_suppressed[idx] = guard_verdict
                    continue
                record_action_execution(guard_state, act.kind, act)
                guard_recorded_indices.add(idx)
            if not answer_key_refusal(act):
                prefetch_targets.append((idx, act))

    if len(prefetch_targets) >= 2 and not session._cancel.is_set():
        if _note_started is not None:
            # Prefetch runs these reads now, before the dispatch loop.
            for _idx, _act in prefetch_targets:
                _note_started(getattr(_act, "tool_call_id", None))
        prefetch = run_parallel_prefetch(session, prefetch_targets)

    # Advisor pass (round 6, opt-in): one read-only review of this
    # turn's pending action list. Warnings are attached to the first
    # action_result of the turn in send(); execution never blocks.
    try:
        from .advisor import advise, advisor_enabled

        if turn.actions and advisor_enabled():
            session._pending_advisor_warnings = advise(
                turn.actions, session.config.repo or "", session.pilot
            )
    except Exception:
        session._pending_advisor_warnings = []

    history_len_before_actions = len(session._history)
    # Track files edited THIS turn (for the auto-verify loop below).
    turn_changed_files: list[str] = []
    for idx, act in enumerate(turn.actions):
        if idx > 0:
            # Cancel before steer inject so a Stop mid-spree never delivers
            # queued steers into an abandoned generator (S2 boundary).
            if session._cancel.is_set():
                session._sanitize_tool_pairs(reason="cancelled by the user (Stop)")
                flush = getattr(session, "_flush_stop_boundary_notices", None)
                if callable(flush):
                    yield from flush()
                else:
                    flush_steer = getattr(session, "_flush_steer_drop_notice", None)
                    if callable(flush_steer):
                        yield from flush_steer()
                yield from yield_session_interrupted(session)
                counters["action_seq"] = action_seq
                counters["swarms"] = swarms
                counters["demo_swarms"] = demo_swarms
                counters["synchronous_swarms"] = synchronous_swarms
                return ("return", turn_changed_files)
            limit = getattr(session, "_auto_limit", "")
            if limit:
                session._sanitize_tool_pairs(reason=f"Autopilot stopped: {limit}")
                break
            yield from session._check_and_inject_steer()
            if session._steer_pending:
                # A user steer arrived mid-spree. Abandon the REMAINING queued
                # actions so sanitize can close open tool pairs, then loop back.
                # Inject only happens at a safe boundary (after pairs are
                # complete); if inject deferred, the next step-start drain
                # appends the first-class user message before chat().
                session._sanitize_tool_pairs(reason="superseded by a user steer")
                break
        if session._cancel.is_set():
            # Heal unanswered sibling tool_calls before abandoning the spree.
            session._sanitize_tool_pairs(reason="cancelled by the user (Stop)")
            flush = getattr(session, "_flush_stop_boundary_notices", None)
            if callable(flush):
                yield from flush()
            else:
                flush_steer = getattr(session, "_flush_steer_drop_notice", None)
                if callable(flush_steer):
                    yield from flush_steer()
            yield from yield_session_interrupted(session)
            counters["action_seq"] = action_seq
            counters["swarms"] = swarms
            counters["demo_swarms"] = demo_swarms
            counters["synchronous_swarms"] = synchronous_swarms
            return ("return", turn_changed_files)
        action_seq += 1
        # Prefer the provider's stable tool_call_id so tool_prep:{callId}
        # can promote in place; fall back to a{n} for JSON / synthetic turns.
        # The card id is unique per session: providers reuse call ids across
        # turns, and call_id carries the provider's id separately.
        _tcid = str(getattr(act, "tool_call_id", None) or "").strip()
        aid = _session_action_id(session, _tcid or f"a{action_seq}")
        if act.kind not in READ_ONLY_KINDS and act.kind not in _KEEPS_WORKSPACE_KINDS:
            agent_starts(session)
        if _note_started is not None:
            # From here the call can have side effects. A lost result must
            # tell the model to check state before a rerun.
            _note_started(_tcid)
        # Malformed/truncated tool call: do NOT silently drop it. Surface the error
        # back to the model so it re-issues the call with all required arguments, and
        # count it as activity so the autonomous loop does not mistake it for "done".
        if is_invalid_action(act):
            err = act.content or f"invalid tool call '{act.tool}'"
            yield ConvEvent("action_result", {
                "id": aid, "kind": str(act.tool or "tool"), "goal": "", "error": err,
            })
            session._append_action_result(act, aid, err, is_native, ok=False)
            turn_had_invalid = True  # noqa: F841 — preserved from former inline block
            continue
        # Kernel-translate launch-shaped Puppetmaster CLI before chrome so
        # action_start names run_swarm / run_implement, not run_command.
        if act.kind == "run_command" and cli_redirect_enabled():
            pending_goal = (
                session_pending_swarm_goal(session)
                if session_pending_swarm_active(session)
                else ""
            )
            pending_model = (
                session_pending_swarm_model(session)
                if session_pending_swarm_active(session)
                else ""
            )
            translated = translate_puppetmaster_cli_action(
                act,
                guard_state,
                pending_goal=pending_goal,
                pending_model=pending_model,
            )
            if translated is not None:
                act = translated
                turn.actions[idx] = act
                translated_tcid = str(getattr(act, "tool_call_id", None) or "").strip()
                if translated_tcid and translated_tcid != _tcid:
                    _tcid = translated_tcid
                    aid = _session_action_id(session, _tcid)
                    if _note_started is not None:
                        _note_started(_tcid)
        act_goal = action_display_goal(act)
        # A refused or replayed call has no action_start, so its result names it.
        refused_call = {"id": aid, "kind": act.kind, "goal": act_goal or ""}

        # run_implement / run_parallel emit their own action_start after
        # engine selection (includes mode=agentic|native). Emitting here
        # too produced twin "Investigated 2 run implements" chrome.
        if act.kind == "request_secret":
            ended = False
            for ev in dispatch_local_action(
                session, act, aid, is_native, turn_changed_files,
                act_goal=act_goal, plan=plan,
            ):
                if getattr(ev, "kind", "") == "secret_request" and (ev.data or {}).get("ends_turn"):
                    ended = True
                yield ev
            if ended:
                counters["action_seq"] = action_seq
                counters["swarms"] = swarms
                counters["demo_swarms"] = demo_swarms
                counters["synchronous_swarms"] = synchronous_swarms
                return ("secret_request", turn_changed_files)
            continue

        if act.kind not in ("run_implement", "run_parallel"):
            yield ConvEvent("action_start", {
                "id": aid, "kind": act.kind, "goal": act_goal or act.tool,
                "cwd": action_cwd,
                "adapter": session.config.swarm_adapter,
                "call_id": _tcid or None,
                **({"note": act.note} if getattr(act, "note", "") else {}),
            })

        if plan and plan_mode_blocks(act.kind):
            if act.kind in ("run_implement", "run_parallel"):
                yield ConvEvent("action_start", {
                    "id": aid, "kind": act.kind, "goal": act_goal or act.tool,
                    "cwd": action_cwd,
                    "call_id": _tcid or None,
                })
            yield ConvEvent("action_result", {
                "id": aid,
                "kind": act.kind,
                "goal": act_goal or act.tool,
                "error": f"(plan mode: skipped {act.kind})"
            })
            session._append_action_result(act, aid, f"(plan mode: skipped {act.kind})", is_native, ok=False)
            continue

        if getattr(session.config, "no_delegation", False) and act.kind in DELEGATION_KINDS:
            if act.kind in ("run_implement", "run_parallel"):
                yield ConvEvent("action_start", {
                    "id": aid, "kind": act.kind, "goal": act_goal or act.tool,
                    "cwd": action_cwd,
                    "call_id": _tcid or None,
                })
            err_msg = "delegation is disabled for workers; edit the files directly with write_file, edit_file, or hash_edit"
            yield ConvEvent("action_result", {
                "id": aid,
                "kind": act.kind,
                "goal": act_goal or act.tool,
                "error": err_msg
            })
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            continue

        if not delegation_available and act.kind in DELEGATION_KINDS:
            if act.kind in ("run_implement", "run_parallel"):
                yield ConvEvent("action_start", {
                    "id": aid, "kind": act.kind, "goal": act_goal or act.tool,
                    "cwd": action_cwd,
                    "call_id": _tcid or None,
                })
            err_msg = (
                "no working worker route is available for this session; "
                "continue directly with native tools"
            )
            yield ConvEvent("action_result", {
                "id": aid,
                "kind": act.kind,
                "goal": act_goal or act.tool,
                "error": err_msg,
            })
            session._append_action_result(act, aid, err_msg, is_native, ok=False)
            continue

        # Never let the pilot POST /api/restart mid-turn (drops SSE).
        if act.kind in ("run_command", "run_command_batch"):
            restart_verdict = check_backend_restart(guard_state, act.kind, act)
            if restart_verdict.suppress:
                _diag_note(
                    "pilot_guards",
                    msg=f"{restart_verdict.reason} suppressed {act.kind}: {restart_verdict.message[:200]}",
                )
                yield ConvEvent("action_result", {**refused_call, "error": restart_verdict.message})
                session._append_action_result(act, aid, restart_verdict.message, is_native, ok=False)
                continue

        # Kernel-force native Puppetmaster verbs: CLI redirect runs every turn
        # (independent of broad-intent gate and other guard kill switches).
        if act.kind == "run_command" and cli_redirect_enabled():
            cli_verdict = check_cli_redirect(guard_state, act.kind, act)
            if cli_verdict.suppress:
                _diag_note(
                    "pilot_guards",
                    msg=f"{cli_verdict.reason} suppressed {act.kind}: {cli_verdict.message[:200]}",
                )
                yield ConvEvent("action_result", {**refused_call, "error": cli_verdict.message})
                session._append_action_result(act, aid, cli_verdict.message, is_native, ok=False)
                continue

        answer_key = answer_key_refusal(act)
        if answer_key:
            _diag_note("pilot_guards", msg=f"answer_key suppressed {act.kind}")
            yield ConvEvent("action_result", {**refused_call, "error": answer_key})
            session._append_action_result(act, aid, answer_key, is_native, ok=False)
            continue

        if guards_active():
            if idx in guard_suppressed:
                guard_verdict = guard_suppressed[idx]
                if getattr(guard_verdict, "replay", False):
                    _diag_note(
                        "pilot_guards",
                        msg=f"{guard_verdict.reason} replayed {act.kind}",
                    )
                    _replay_headline = (
                        "swarm gate redirect already issued"
                        if getattr(guard_verdict, "reason", "") == "swarm_gate_replay"
                        else "cached repeat of identical call"
                    )
                    yield ConvEvent("action_result", {
                        **refused_call,
                        "num": 1,
                        "types": ["cached"],
                        "adapter": "local",
                        "mode": "tool",
                        "artifacts": [{"type": "cached", "headline": _replay_headline}],
                    })
                    session._append_action_result(act, aid, guard_verdict.message, is_native, ok=True)
                    continue
                _diag_note(
                    "pilot_guards",
                    msg=f"{guard_verdict.reason} suppressed {act.kind}: {guard_verdict.message[:200]}",
                )
                yield ConvEvent("action_result", {**refused_call, "error": guard_verdict.message})
                session._append_action_result(act, aid, guard_verdict.message, is_native, ok=False)
                continue
            if idx not in guard_recorded_indices:
                guard_verdict = check_pilot_guards(guard_state, act.kind, act)
                if guard_verdict.suppress:
                    if getattr(guard_verdict, "replay", False):
                        try:
                            record_action_execution(guard_state, act.kind, act)
                        except Exception:
                            pass
                        _diag_note(
                            "pilot_guards",
                            msg=f"{guard_verdict.reason} replayed {act.kind}",
                        )
                        _replay_headline = (
                            "swarm gate redirect already issued"
                            if getattr(guard_verdict, "reason", "") == "swarm_gate_replay"
                            else "cached repeat of identical call"
                        )
                        yield ConvEvent("action_result", {
                            **refused_call,
                            "num": 1,
                            "types": ["cached"],
                            "adapter": "local",
                            "mode": "tool",
                            "artifacts": [{"type": "cached", "headline": _replay_headline}],
                        })
                        session._append_action_result(act, aid, guard_verdict.message, is_native, ok=True)
                        continue
                    if getattr(guard_verdict, "reason", "") == "loop":
                        record_loop_refusal(guard_state, act.kind, act)
                    _diag_note(
                        "pilot_guards",
                        msg=f"{guard_verdict.reason} suppressed {act.kind}: {guard_verdict.message[:200]}",
                    )
                    yield ConvEvent("action_result", {**refused_call, "error": guard_verdict.message})
                    session._append_action_result(act, aid, guard_verdict.message, is_native, ok=False)
                    continue
                record_action_execution(guard_state, act.kind, act)

        # ---- read-only tool-result assembly (prefetch or live) ----
        if act.kind in READ_ONLY_KINDS:
            try:
                steps = dispatch_readonly_action(session, act, idx, aid, prefetch, is_native)
                yield from (stoppable_steps(session, steps) if act.kind in WAITS_FOR_A_SERVER else steps)
            except Exception as e:
                err = str(e) or e.__class__.__name__
                try:
                    yield ConvEvent("action_result", {"id": aid, "error": err})
                except Exception:
                    pass
                try:
                    session._append_action_result(
                        act, aid, f"({act.kind} {aid} failed: {err})", is_native, ok=False,
                    )
                except Exception:
                    pass
            continue

        # ---- local tool-result assembly (workspace / mutate / browse / mcp) ----
        if act.kind in LOCAL_ACTION_KINDS:
            try:
                steps = dispatch_local_action(
                    session, act, aid, is_native, turn_changed_files,
                    act_goal=act_goal, plan=plan,
                )
                yield from (stoppable_steps(session, steps) if act.kind in WAITS_FOR_A_SERVER else steps)
            except Exception as e:
                # Same contract as DISPATCH_ACTION_KINDS: never leave action_start
                # hanging for the opaque turn-end "missing action_result" settle.
                err = str(e) or e.__class__.__name__
                try:
                    yield ConvEvent("action_result", {"id": aid, "error": err})
                except Exception:
                    pass
                try:
                    session._append_action_result(
                        act, aid, f"({act.kind} {aid} failed: {err})", is_native, ok=False,
                    )
                except Exception:
                    pass
            continue

        # ---- delegate / swarm / memory tool-result assembly ----
        if act.kind in DISPATCH_ACTION_KINDS:
            disposition = None
            try:
                if act.kind == "run_swarm":
                    clear_session_pending_swarm_mandate(session)
                    synchronous_swarms += 1
                    _counters = {"swarms": swarms, "demo_swarms": demo_swarms}
                    disposition = yield from dispatch_swarm_action(
                        session, act, aid, is_native,
                        counters=_counters,
                        turn_findings=turn_findings,
                    )
                    swarms = _counters["swarms"]
                    demo_swarms = _counters["demo_swarms"]
                elif act.kind == "run_implement":
                    disposition = yield from dispatch_implement_action(
                        session, act, aid, is_native,
                        turn_actions=turn.actions,
                        action_idx=idx,
                        action_seq=action_seq,
                        step=step,
                        swarms=swarms,
                    )
                elif act.kind == "run_parallel":
                    clear_session_pending_swarm_mandate(session)
                    disposition = yield from dispatch_parallel_action(
                        session, act, aid, is_native,
                        turn_actions=turn.actions,
                        action_idx=idx,
                        action_seq=action_seq,
                        step=step,
                        swarms=swarms,
                    )
                elif act.kind == "run_flow":
                    # A flow satisfies an explicit swarm ask like run_parallel.
                    clear_session_pending_swarm_mandate(session)
                    disposition = yield from dispatch_flow_action(
                        session, act, aid, is_native,
                        turn_actions=turn.actions,
                        action_idx=idx,
                        action_seq=action_seq,
                        step=step,
                        swarms=swarms,
                    )
                elif act.kind == "flow_control":
                    disposition = yield from dispatch_flow_control_action(
                        session, act, aid, is_native,
                    )
                elif act.kind == "route_task":
                    disposition = yield from dispatch_route_task_action(
                        session, act, aid, is_native,
                    )
                elif act.kind == "memory":
                    disposition = yield from dispatch_memory_action(
                        session, act, aid, is_native,
                    )
            except Exception as e:
                # Never leave an action_start without a real action_result —
                # the turn-end "missing action_result" settle is last resort.
                err = str(e) or e.__class__.__name__
                try:
                    yield ConvEvent("action_result", {"id": aid, "error": err})
                except Exception:
                    pass
                try:
                    session._append_action_result(
                        act, aid, f"({act.kind} {aid} failed: {err})", is_native, ok=False,
                    )
                except Exception:
                    pass
                continue
            if disposition == "return":
                counters["action_seq"] = action_seq
                counters["swarms"] = swarms
                counters["demo_swarms"] = demo_swarms
                counters["synchronous_swarms"] = synchronous_swarms
                return ("return", turn_changed_files)
            continue

    # Enforce turn budget on the newly appended actions
    new_messages = session._history[history_len_before_actions:]
    session._turn_economy.enforce_tool_batch(new_messages)
    session._history[history_len_before_actions:] = new_messages

    counters["action_seq"] = action_seq
    counters["swarms"] = swarms
    counters["demo_swarms"] = demo_swarms
    counters["synchronous_swarms"] = synchronous_swarms
    return ("return" if getattr(session, "_auto_limit", "") else None, turn_changed_files)
