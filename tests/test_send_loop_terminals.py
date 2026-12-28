"""Send-loop consults the terminal classifier; close paths stay truthful."""
from __future__ import annotations

import json

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.stream_performance_store import StreamPerformanceReceiptStore
from pmharness.drivers.base import DriverResponse


def _assert_dirty_settle(events, tmp_path, sid, *, cause):
    kinds = [e.kind for e in events]
    assert "error" in kinds
    done = next(e for e in events if e.kind == "assistant_done")
    assert done.data.get("stop_cause") == cause
    rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts(sid)
    assert rows
    assert rows[-1].get("assistant_done_emitted") is True


def _session(tmp_path, monkeypatch, pilot, *, sid="sess-term"):
    monkeypatch.setattr(
        "harness.send_loop.profile_skips_auto_inject",
        lambda session, user_message="": (True, True),
    )
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path),
        repo=str(tmp_path),
    )
    session = ConversationalSession(cfg)
    session.harness_session_id = sid
    session.pilot = pilot
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    monkeypatch.setattr(session, "_get_codegraph_context", lambda msg: "")
    monkeypatch.setattr(session, "_maybe_compact_history", lambda **k: iter(()))
    return session


class _Scripted:
    name = "scripted-terminal"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, messages, tools=None, system=None):
        self.calls += 1
        if self.replies:
            return self.replies.pop(0)
        return DriverResponse(
            text='{"say": "fallback", "actions": []}',
            tokens_out=1,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        )

    def complete(self, prompt, system=None):
        return self.chat([])



def test_provider_eof_after_visible_text_emits_dirty_assistant_done(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch, _Scripted([
        DriverResponse(
            text="visible then drop",
            tokens_out=3,
            latency_ms=1.0,
            meta={
                "finish_reason": "",
                "stream_started": True,
            },
        ),
    ]))
    events = list(session.send("hello"))
    err = next(e for e in events if e.kind == "error")
    assert err.data.get("terminal_cause") == "provider_eof"
    _assert_dirty_settle(events, tmp_path, "sess-term", cause="provider_eof")



def test_hard_turn_budget_stop_cause(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_TURN_BUDGET", "1")
    session = _session(tmp_path, monkeypatch, _Scripted([
        DriverResponse(
            text=json.dumps({
                "say": "step 1",
                "actions": [{"kind": "run_command", "command": "echo 1"}],
            }),
            tokens_out=60,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        ),
        DriverResponse(
            text=json.dumps({"say": "step 2", "actions": []}),
            tokens_out=60,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        ),
    ]))
    events = list(session.send("Work on this +100!"))
    done = next(e for e in events if e.kind == "assistant_done")
    assert done.data.get("turn_budget_exhausted") is True
    assert done.data.get("stop_cause") == "turn_budget"


def test_stagnation_stop_cause(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STAGNATION_STREAK_CAP", "3")
    monkeypatch.setenv("HARNESS_MAX_PILOT_STEPS", "0")
    payload = json.dumps({
        "say": "I will keep checking the same thing.",
        "actions": [{"kind": "list_dir", "path": "."}],
    })
    replies = [
        DriverResponse(
            text=payload, tokens_out=5, latency_ms=1.0,
            meta={"finish_reason": "stop"},
        )
        for _ in range(6)
    ]
    session = _session(tmp_path, monkeypatch, _Scripted(replies))
    monkeypatch.setattr(
        "harness.send_loop_actions.dispatch_readonly_action",
        lambda *a, **k: iter(()),
    )
    monkeypatch.setattr(
        "harness.send_loop_actions.run_parallel_prefetch",
        lambda *a, **k: {},
    )
    events = list(session.send("look around"))
    done = next(e for e in events if e.kind == "assistant_done")
    assert done.data.get("stagnation_halt") is True
    assert done.data.get("stop_cause") == "stagnation"



def test_the_last_step_under_the_cap_gives_a_closing_account(tmp_path, monkeypatch):
    # Idea from Hermes Agent 89e2ffee50 (MIT): the turn ends on a model-written
    # account, not only on the limit line, and the last step runs no tool.
    monkeypatch.setenv("HARNESS_MAX_PILOT_STEPS", "1")

    def reply(say, command):
        return DriverResponse(
            text=json.dumps({"say": say, "actions": [
                {"kind": "run_command", "command": command}]}),
            tokens_out=4, latency_ms=1.0, meta={"finish_reason": "stop"},
        )

    class _Recording(_Scripted):
        seen = []

        def chat(self, messages, tools=None, system=None):
            self.seen.append([m.get("content") for m in messages])
            return super().chat(messages, tools=tools, system=system)

    pilot = _Recording([reply("first", "echo one > one.txt"),
                        reply("found X, Y is not done", "echo two > two.txt")])
    session = _session(tmp_path, monkeypatch, pilot)
    events = list(session.send("keep going"))
    messages = [e.data.get("text") for e in events
                if e.kind == "message" and e.data.get("role") == "assistant"]
    assert messages[-2:] == ["found X, Y is not done",
                             "(Reached the investigation step limit for this message.)"]
    assert (tmp_path / "one.txt").exists() and not (tmp_path / "two.txt").exists()
    assert "step limit is reached" in str(pilot.seen[-1][-1])
    assert not any("step limit is reached" in str(c) for c in pilot.seen[0])
    done = next(e for e in events if e.kind == "assistant_done")
    assert done.data.get("stop_cause") == "step_cap"



def test_incomplete_tool_args_never_reach_execute(tmp_path, monkeypatch):
    called = {"n": 0}

    def tracked(*_a, **_k):
        called["n"] += 1
        if False:
            yield None
        return "return", []

    monkeypatch.setattr("harness.send_loop.execute_turn_actions", tracked)
    session = _session(tmp_path, monkeypatch, _Scripted([
        DriverResponse(
            text="",
            tokens_out=2,
            latency_ms=1.0,
            meta={
                "finish_reason": "tool_calls",
                "stream_terminal": "tool_calls",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path":',
                    },
                }],
                "incomplete_tool_calls": [{
                    "id": "call_1",
                    "function": {"name": "read_file", "arguments": '{"path":'},
                }],
            },
        ),
    ]))
    events = list(session.send("read it"))
    assert called["n"] == 0
    assert any(e.kind == "error" for e in events)
    _assert_dirty_settle(events, tmp_path, "sess-term", cause="incomplete")
