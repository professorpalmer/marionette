"""Characterization tests for the send_loop_phases helpers.

Locks the helper contracts (queue kinds, stream drain, metering,
action-goal labels, prefetch pool, stdout job_id scrape, idle steer/queue
drain, read-only/local tool-result assembly, auto-verify) and the growth
fence on the residual ``_send_locked_inner`` body in send_loop.py.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock


from harness.pilot import PilotAction
from harness.send_loop_phases import (
    action_display_goal,
    dispatch_local_action,
    drain_idle_turn,
    drain_stream_queue,
    StreamIdleStuckError,
    meter_pilot_step,
    resolve_emit_say_texts,
    read_stdout_thread,
    run_auto_verify,
    run_parallel_prefetch,
    STREAM_IDLE_ESCALATE_MESSAGE,
    STREAM_IDLE_ESCALATE_SEC,
    STREAM_IDLE_NOTICE_MESSAGE,
    STREAM_IDLE_NOTICE_SEC,
    STREAM_IDLE_STUCK_MESSAGE,
    STREAM_IDLE_STUCK_SEC,
)

_SEND_LOOP = Path(__file__).resolve().parents[1] / "harness" / "send_loop.py"
_METHOD_MARKER = "def _send_locked_inner"
# Ratchet: max(700, ceil(623 * 1.05)) at introduction — 623 lines from def to EOF.
_MAX_SEND_LOCKED_INNER_LINES = 700



def test_read_stdout_thread_captures_job_id():
    class _Stdout:
        def __iter__(self):
            return iter(
                [
                    "starting…\n",
                    "created job_deadbeef0012 for worker\n",
                    "more\n",
                ]
            )

    p_info = {
        "proc": SimpleNamespace(stdout=_Stdout()),
        "lines": [],
        "job_id": None,
    }
    read_stdout_thread(p_info)
    assert p_info["job_id"] == "job_deadbeef0012"
    assert len(p_info["lines"]) == 3



def test_action_display_goal_by_kind():
    assert action_display_goal(PilotAction(kind="read_file", path="a.py")) == "a.py"
    assert action_display_goal(
        PilotAction(kind="run_command", command="pytest")
    ) == "pytest"
    assert action_display_goal(
        PilotAction(kind="web_search", query="foo")
    ) == "foo"
    assert action_display_goal(
        PilotAction(kind="web_fetch", url="https://x/?token=secret")
    ) == "https://x/?token=REDACTED"
    assert action_display_goal(
        PilotAction(kind="manage_mcp", arguments={"action": "list", "name": "x"})
    ) == "list x"
    assert action_display_goal(
        PilotAction(kind="browser_navigate", arguments={"url": "https://ex"})
    ) == "https://ex"
    assert action_display_goal(
        PilotAction(kind="relocate_session", arguments={"workspace_root": "/w"})
    ) == "/w"
    assert action_display_goal(
        PilotAction(kind="peek_artifact", path="artifact://job_1/findings")
    ) == "artifact://job_1/findings"
    assert action_display_goal(
        PilotAction(
            kind="peek_artifact",
            arguments={"uri": "artifact://job_2/summary"},
        )
    ) == "artifact://job_2/summary"
    # Unknown kinds keep the PilotAction.goal default.
    bare = PilotAction(kind="run_swarm", goal="ship it")
    assert action_display_goal(bare) == "ship it"


def test_drain_stream_queue_yields_deltas_and_returns_resp():
    q: queue.Queue = queue.Queue()
    resp = SimpleNamespace(text="done")
    # Minimal JSON say-envelope so StreamingSayExtractor emits prose.
    q.put(("delta", '{"say": "Hello'))
    q.put(("delta", ' world"}'))
    q.put(("reasoning", "think"))
    q.put(("tool_hint", "read_file"))
    q.put(("tool_hint", {"name": "edit_file", "goal": "fix", "id": "c1"}))
    q.put(("wait", "still working"))
    q.put(("done", resp))

    events = []
    gen = drain_stream_queue(q)
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        streamed, got = stop.value

    kinds = [e.kind for e in events]
    assert "message_delta" in kinds
    assert ("thinking", {"text": "think", "delta": True, "channel": "reasoning"}) in [
        (e.kind, e.data) for e in events
    ]
    assert any(e.kind == "tool_prep" and e.data.get("name") == "read_file" for e in events)
    assert any(
        e.kind == "tool_prep"
        and e.data.get("name") == "edit_file"
        and e.data.get("id") == "c1"
        for e in events
    )
    assert any(e.kind == "notice" and e.data.get("kind") == "wait" for e in events)
    assert got is resp
    assert "Hello" in streamed



def _mock_stream_queue_get(clock, script):
    """Deterministic queue.get script: items, queue.Empty, or ('advance', secs)."""

    def fake_get(timeout=None):
        if not script:
            raise queue.Empty
        step = script.pop(0)
        if step is queue.Empty:
            raise queue.Empty
        if isinstance(step, tuple) and step[0] == "advance":
            clock["t"] += step[1]
            raise queue.Empty
        return step

    return fake_get



def test_drain_stream_queue_escalates_stream_idle_notice(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr("harness.send_loop_phases.STREAM_IDLE_POLL_SEC", 0)

    resp = SimpleNamespace(text="ok")
    script = [
        ("reasoning", "partial thought"),
        ("advance", STREAM_IDLE_NOTICE_SEC + 1),
        queue.Empty,
        ("advance", STREAM_IDLE_ESCALATE_SEC - STREAM_IDLE_NOTICE_SEC),
        queue.Empty,
        ("advance", STREAM_IDLE_STUCK_SEC - STREAM_IDLE_ESCALATE_SEC),
        queue.Empty,
        ("done", resp),
    ]
    q = MagicMock()
    q.get = _mock_stream_queue_get(clock, script)

    events = []
    gen = drain_stream_queue(q)
    raised = None
    for _ in range(32):
        try:
            events.append(next(gen))
        except StreamIdleStuckError as exc:
            raised = exc
            break
        except StopIteration:
            raise AssertionError("drain finished without aborting the stuck stream")
    else:
        raise AssertionError("drain did not abort")
    idle = [
        e.data.get("message")
        for e in events
        if e.kind == "notice" and e.data.get("kind") == "wait"
    ]
    assert idle == [
        STREAM_IDLE_NOTICE_MESSAGE,
        STREAM_IDLE_ESCALATE_MESSAGE,
        STREAM_IDLE_STUCK_MESSAGE,
    ]
    assert raised is not None
    assert STREAM_IDLE_STUCK_MESSAGE in str(raised)



def test_resolve_emit_promotes_long_non_cursor_reasoning_when_say_empty():
    body = (
        "Coverage map. ACE is in modules/cloud-ai-agent. RCE is not a first-class "
        "playbook. Command injection is named in source-review. That is the inventory."
    )
    assert len(body) >= 120
    resp = SimpleNamespace(
        text="",
        assistant_phase="final_answer",
        meta={"reasoning": body, "finish_reason": "stop"},
    )
    cleaned, commentary, promoted = resolve_emit_say_texts(
        cleaned_say_text="", resp=resp,
    )
    assert cleaned == ""
    assert commentary == ""
    assert promoted == body



def test_run_parallel_prefetch_maps_multiple(monkeypatch):
    session = MagicMock()
    session._do_read_file.side_effect = lambda act: (True, "ok", act.path)
    session._do_list_dir.side_effect = lambda act: (True, "ok", ["x"])
    targets = [
        (0, PilotAction(kind="read_file", path="a.py")),
        (1, PilotAction(kind="list_dir", path=".")),
    ]
    out = run_parallel_prefetch(session, targets)
    assert out[0] == (True, "ok", "a.py")
    assert out[1] == (True, "ok", ["x"])


def test_meter_pilot_step_accumulates_tokens_and_provider_cost(monkeypatch):
    meters = {}

    def accumulate(**kwargs):
        meters.update(kwargs)

    session = SimpleNamespace(
        _tokens_used=0,
        _tokens_out=0,
        _turn_output_tokens=0,
        _tokens_in=0,
        _last_prompt_tokens=0,
        _tokens_cached=0,
        _tokens_cache_write=0,
        _tokens_cache_write_5m=0,
        _tokens_cache_write_1h=0,
        _plan_billing=False,
        _price_source="",
        _provider_cost_usd=0.0,
        _provider_billed_tokens_in=0,
        _provider_billed_tokens_out=0,
        _provider_billed_tokens_cached=0,
        _provider_billed_tokens_cache_write=0,
        _provider_billed_tokens_cache_write_5m=0,
        _provider_billed_tokens_cache_write_1h=0,
        config=SimpleNamespace(driver="openai/gpt-test"),
        _accumulate_session_meters=accumulate,
    )
    resp = SimpleNamespace(
        tokens_out=10,
        tokens_in=100,
        meta={
            "cache_read_tokens": 40,
            "cache_write_tokens": 5,
            "provider_cost_usd": 0.0123,
        },
    )
    meter_pilot_step(session, resp, prompt="x" * 400)
    assert session._tokens_out == 10
    assert session._tokens_in == 100
    assert session._tokens_used == 110
    assert session._tokens_cached == 40
    assert session._tokens_cache_write == 5
    assert session._last_prompt_tokens == 100
    assert session._provider_cost_usd == 0.0123
    assert session._provider_billed_tokens_in == 100
    assert session._tokens_in_measured == 100
    assert getattr(session, "_tokens_in_estimated", 0) == 0
    assert resp.meta["tokens_in_basis"] == "provider"
    assert meters["estimated_cost_usd"] == 0.0123
    assert meters["input_tokens"] == 100
    assert meters["output_tokens"] == 10


def test_meter_pilot_step_cursor_cli_full_prompt_and_cache_buckets(monkeypatch):
    """Cursor CLI reports uncached input + cache buckets; driver expands tin.

    StatusBar previously undercounted tok/$ because _session_cost clamped
    cache_read to the tiny uncached tin. Drivers now pass full prompt tin
    plus cache meta so meters match Cursor's dashboard token sum.
    """
    meters = {}
    session = SimpleNamespace(
        _tokens_used=0,
        _tokens_out=0,
        _turn_output_tokens=0,
        _tokens_in=0,
        _last_prompt_tokens=0,
        _tokens_cached=0,
        _tokens_cache_write=0,
        _tokens_cache_write_5m=0,
        _tokens_cache_write_1h=0,
        _plan_billing=False,
        _price_source="",
        _provider_cost_usd=0.0,
        _provider_billed_tokens_in=0,
        _provider_billed_tokens_out=0,
        _provider_billed_tokens_cached=0,
        _provider_billed_tokens_cache_write=0,
        _provider_billed_tokens_cache_write_5m=0,
        _provider_billed_tokens_cache_write_1h=0,
        config=SimpleNamespace(driver="cursor-cli/test"),
        _accumulate_session_meters=lambda **kw: meters.update(kw),
    )
    uncached, cached, write, tout = 7, 147_695, 39_331, 412
    full_in = uncached + cached + write
    resp = SimpleNamespace(
        tokens_out=tout,
        tokens_in=full_in,
        meta={
            "billing": "plan",
            "cache_read_tokens": cached,
            "cache_write_tokens": write,
        },
    )
    monkeypatch.setattr(
        "pmharness.registry.resolve_price_with_source",
        lambda _name: (1.0, 5.0, "catalog"),
        raising=False,
    )
    from harness.api.cost_accounting import _session_cost

    monkeypatch.setattr(
        "harness.server._session_cost",
        _session_cost,
        raising=False,
    )
    meter_pilot_step(session, resp, prompt="hi")
    assert session._plan_billing is True
    assert session._tokens_in == full_in
    assert session._tokens_used == full_in + tout
    assert session._tokens_cached == cached
    assert session._tokens_cache_write == write
    expected = _session_cost(
        full_in, tout, cached, 1.0, 5.0, cache_write=write,
    )
    assert meters["estimated_cost_usd"] == 0
    assert meters["nominal_cost_usd"] == expected
    # Clamping bug would bill ~uncached-only and collapse cache to tin=7.
    assert expected > _session_cost(7, tout, 7, 1.0, 5.0)



def _meter_session(*, driver: str = "anthropic/claude-test") -> SimpleNamespace:
    meters: dict = {}
    session = SimpleNamespace(
        _tokens_used=0,
        _tokens_out=0,
        _turn_output_tokens=0,
        _tokens_in=0,
        _last_prompt_tokens=0,
        _tokens_cached=0,
        _tokens_cache_write=0,
        _tokens_cache_write_5m=0,
        _tokens_cache_write_1h=0,
        _plan_billing=False,
        _price_source="",
        _provider_cost_usd=0.0,
        _provider_billed_tokens_in=0,
        _provider_billed_tokens_out=0,
        _provider_billed_tokens_cached=0,
        _provider_billed_tokens_cache_write=0,
        _provider_billed_tokens_cache_write_5m=0,
        _provider_billed_tokens_cache_write_1h=0,
        config=SimpleNamespace(driver=driver),
        _accumulate_session_meters=lambda **kw: meters.update(kw),
        meters=meters,
    )
    return session



def test_meter_pilot_step_provider_ttl_is_measured(monkeypatch):
    """Provider-reported Anthropic TTL splits populate measured counters."""
    session = _meter_session()
    uncached, write_5m, write_1h, read, tout = 50, 15, 25, 5, 10
    write = write_5m + write_1h
    full_in = uncached + write + read
    resp = SimpleNamespace(
        tokens_out=tout,
        tokens_in=full_in,
        meta={
            "cache_read_tokens": read,
            "cache_write_tokens": write,
            "cache_write_5m_tokens": write_5m,
            "cache_write_1h_tokens": write_1h,
            "cache_write_ttl_basis": "provider",
            "provider_cost_usd": 0.42,
        },
    )
    meter_pilot_step(session, resp, prompt="hi")

    assert session._tokens_cache_write == write
    assert session._tokens_cache_write_5m == write_5m
    assert session._tokens_cache_write_1h == write_1h
    assert session._provider_cost_usd == 0.42
    assert session._provider_billed_tokens_cache_write == write
    assert session._provider_billed_tokens_cache_write_5m == write_5m
    assert session._provider_billed_tokens_cache_write_1h == write_1h
    assert session.meters["estimated_cost_usd"] == 0.42



def test_drain_idle_turn_delivers_steers_and_continues():
    history = [{"role": "assistant", "content": "done"}]
    steers = ["course correct"]

    session = SimpleNamespace(
        drain_steer=lambda: list(steers),
        _history=history,
        _format_steer_user_content=lambda t: t,
        _steer_pending=True,
        _next_queued_needs_driver_swap=lambda: False,
        _pop_next_prompt=lambda: None,
        _submit_housekeeping=MagicMock(),
        _maybe_ingest=MagicMock(),
    )
    events = []
    gen = drain_idle_turn(
        session,
        user_message="orig",
        step=0,
        swarms=0,
        turn_prose=[],
        turn_findings=[],
    )
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        disposition, user_message = stop.value
    assert disposition == "continue"
    assert user_message == "orig"
    assert session._steer_pending is False
    assert events[0].kind == "steer"
    assert history[-1] == {"role": "user", "content": "course correct"}
    session._submit_housekeeping.assert_not_called()



def test_drain_idle_turn_delivers_mailbox_and_skips_duplicate_playlist():
    from harness.session_actions import ActionKind, DeliveryPolicy, SessionActionStore, WakePolicy
    from harness.steer_mixin import SteerMixin

    class Host(SteerMixin):
        def __init__(self):
            import threading
            self._steer_lock = threading.Lock()
            self._session_actions = SessionActionStore()
            self._steer_queue = self._session_actions
            self._steer_pending = False
            self._history = []
            self._prompts = [{"id": "p1", "text": "later please", "images": []}]

        def _next_queued_needs_driver_swap(self):
            return False

        def _pop_next_prompt(self):
            return self._prompts.pop(0) if self._prompts else {}

    host = Host()
    host._session_actions.admit(
        ActionKind.MAILBOX,
        "later please",
        delivery=DeliveryPolicy.WHEN_RUN_IDLE,
        wake=WakePolicy.ON_IDLE,
    )
    events = []
    gen = drain_idle_turn(
        host,
        user_message="orig",
        step=0,
        swarms=0,
        turn_prose=[],
        turn_findings=[],
    )
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        disposition, user_message = stop.value
    assert disposition == "continue"
    assert user_message == "later please"
    assert [ev.kind for ev in events] == ["queued_prompt"]
    assert host._history[-1]["content"] == "later please"
    assert host._prompts == []


def test_drain_idle_turn_fires_self_paced_loop_into_queue():
    from harness.session_actions import SessionActionStore
    from harness.session_loop import start_session_loop

    prompts = []

    def enqueue_prompt(text, images=None, model=None):
        prompts.append({"id": "loop1", "text": text, "images": images or []})
        return prompts[-1]

    def pop_next():
        return prompts.pop(0) if prompts else None

    session = SimpleNamespace(
        drain_steer=lambda: [],
        _history=[],
        _steer_pending=False,
        _next_queued_needs_driver_swap=lambda: False,
        _pop_next_prompt=pop_next,
        enqueue_prompt=enqueue_prompt,
        _session_actions=SessionActionStore(),
        _loop_state=None,
        _submit_housekeeping=MagicMock(),
        _maybe_ingest=MagicMock(),
    )
    start_session_loop(session, "self_paced", "keep going", now=1.0)
    events = []
    gen = drain_idle_turn(
        session,
        user_message="orig",
        step=0,
        swarms=0,
        turn_prose=[],
        turn_findings=[],
    )
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        disposition, user_message = stop.value
    assert disposition == "continue"
    assert user_message == "keep going"
    assert events[0].kind == "queued_prompt"
    assert events[0].data["text"] == "keep going"
    assert session._history[-1]["content"] == "keep going"
    session._submit_housekeeping.assert_not_called()



def test_dispatch_local_action_open_project_requires_path():
    act = PilotAction(kind="open_project", path="")
    session = SimpleNamespace(
        config=SimpleNamespace(repo=None),
        _append_action_result=MagicMock(),
    )
    events = list(dispatch_local_action(session, act, "a1", True, []))
    assert events[0].data.get("error")
    assert "path is required" in events[0].data["error"]
    session._append_action_result.assert_called_once()


def test_dispatch_local_action_relocate_empty_id_uses_turn_session(
    monkeypatch, tmp_path,
):
    """Empty relocate session_id must move the turn owner, not store.active.

    Live 54c2d5c1ed2a (Home) called relocate_session with session_id=\"\" while
    the view had already switched to 3f50c50e8a50 (marionette). The move
    landed on the other chat and Home vanished from the selected project.
    """
    dest = tmp_path / "marionette"
    dest.mkdir()
    captured = {}

    def fake_relocate(body):
        captured.update(body)
        sid = (body.get("session_id") or "").strip()
        return 200, {
            "ok": True,
            "active": sid or "3f50c50e8a50",
            "repo": body["workspace_root"],
        }

    monkeypatch.setattr(
        "harness.server._handle_session_relocate", fake_relocate,
    )
    act = PilotAction(
        kind="relocate_session",
        arguments={
            "workspace_root": str(dest),
            "session_id": "",
            "title": "Astra product audit: onboarding, economics, durability",
        },
    )
    session = SimpleNamespace(
        config=SimpleNamespace(repo=str(tmp_path / "home")),
        harness_session_id="54c2d5c1ed2a",
        _append_action_result=MagicMock(),
    )
    events = list(dispatch_local_action(session, act, "a-rel", True, []))
    assert captured.get("session_id") == "54c2d5c1ed2a"
    assert events[0].data.get("session_id") == "54c2d5c1ed2a"
    assert "3f50c50e8a50" not in (events[0].data.get("session_id") or "")
    session._append_action_result.assert_called_once()


def test_dispatch_local_action_write_file_requires_repo():
    act = PilotAction(kind="write_file", path="a.py", content="x")
    session = SimpleNamespace(
        config=SimpleNamespace(repo=""),
        _append_action_result=MagicMock(),
        _do_write_file=MagicMock(),
    )
    changed: list = []
    events = list(dispatch_local_action(session, act, "a1", False, changed))
    assert "No workspace directory" in events[0].data.get("error", "")
    session._do_write_file.assert_not_called()
    assert changed == []



def _durable_command_session(tmp_path, **overrides):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    session = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=str(tmp_path), repo=str(tmp_path),
    ))
    for name, value in overrides.items():
        setattr(session, name, value)
    return session



def test_dispatch_local_action_run_command_action_result_includes_ui_output(tmp_path):
    """Run cards need command/exit_code/output on action_result for the UI."""
    from harness.send_loop_phases import (
        _RUN_COMMAND_UI_OUTPUT_CAP,
        _truncate_run_command_ui_output,
    )

    long_output = ("line-head\n" + ("x" * 5000) + "\nline-tail\n")
    assert len(long_output) > _RUN_COMMAND_UI_OUTPUT_CAP
    act = PilotAction(kind="run_command", command="pytest -q")
    session = _durable_command_session(tmp_path,
        config=SimpleNamespace(repo="/repo"),
        _do_run_command=MagicMock(
            return_value=(
                True,
                "success",
                {"output": long_output, "exit_code": 1, "status": "ok"},
            ),
        ),
        _append_action_result=MagicMock(),
    )
    events = list(dispatch_local_action(session, act, "a-run", True, []))
    assert len(events) == 1
    data = events[0].data
    assert data["kind"] == "run_command"
    assert data["command"] == "pytest -q"
    assert data["goal"] == "pytest -q"
    assert data["exit_code"] == 1
    assert data["status"] == "ok"
    assert data["output"] == _truncate_run_command_ui_output(long_output)
    assert len(data["output"]) <= _RUN_COMMAND_UI_OUTPUT_CAP + 120  # marker room
    assert "line-head" in data["output"]
    assert "line-tail" in data["output"]
    assert "middle elided" in data["output"]
    headline = data["artifacts"][0]["headline"]
    assert headline.startswith("exit 1 ·")
    assert "line-head" in headline
    # Model history still gets the full (pre-UI-cap) tool output wrapper.
    session._append_action_result.assert_called_once()
    receipt = json.loads(session._append_action_result.call_args[0][2])
    assert receipt["exit_code"] == 1
    assert "completed with exit code 1" in receipt["output"]
    assert long_output in receipt["output"]
    assert session._append_action_result.call_args.kwargs["ok"] is False



def test_dispatch_local_action_call_mcp_refuses_untracked_start():
    """MCP start_* must not create jobs outside the Swarm Tracker."""
    mcp = MagicMock()
    session = SimpleNamespace(
        _mcp=mcp,
        _append_action_result=MagicMock(),
        _tool_catalog=SimpleNamespace(activate=MagicMock()),
    )
    act = PilotAction(
        kind="call_mcp",
        tool="puppetmaster_start_cursor_swarm",
        arguments={"goal": "audit"},
    )
    events = list(dispatch_local_action(session, act, "a-mcp", False, []))
    assert events
    err = events[0].data.get("error") or ""
    assert "Untracked swarm" in err or "run_swarm" in err
    assert "python -m puppetmaster" not in err
    mcp.call.assert_not_called()
    session._append_action_result.assert_called_once()



def test_run_auto_verify_retries_on_failure(monkeypatch):
    import harness.verify as verify_mod

    cancel = threading.Event()
    session = SimpleNamespace(
        config=SimpleNamespace(
            auto_verify=True, repo="/repo", verify_command="pytest -q"
        ),
        _cancel=cancel,
        _history=[],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_verify",
        lambda *a, **k: (False, "FAILED tests/test_x.py"),
    )
    monkeypatch.setattr(
        verify_mod, "_command_display", lambda cmd: str(cmd), raising=False
    )

    events = []
    gen = run_auto_verify(
        session,
        turn_changed_files=["a.py"],
        auto_verify_iters=0,
        auto_verify_cap=2,
        plan=False,
    )
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        iters, again = stop.value
    assert again is True
    assert iters == 1
    assert [e.kind for e in events] == ["verifying", "auto_verify"]
    assert events[1].data["passed"] is False
    assert session._history[-1]["role"] == "user"
    assert "[auto-verify]" in session._history[-1]["content"]
