"""An empty reply with no tool batch before it does not end the turn in silence."""
from __future__ import annotations

from harness.session_goal import CONTINUATION_HEAD
from harness.terminal_empty_recovery import EMPTY_STEP_LIMIT, EMPTY_STEP_PROMPT
from pmharness.drivers.base import DriverResponse
from test_send_loop_terminals import _Scripted, _session


def _reply(say: str, finish: str = "stop") -> DriverResponse:
    return DriverResponse(
        text='{"say": "%s", "actions": []}' % say, tokens_out=1, latency_ms=1.0,
        meta={"finish_reason": finish})


def _run(tmp_path, monkeypatch, replies):
    pilot = _Scripted(replies)
    session = _session(tmp_path, monkeypatch, pilot)
    events = list(session.send("go"))
    done = next(e for e in events if e.kind == "assistant_done")
    said = [e.data["text"] for e in events if e.kind == "message"]
    prompts = [m for m in session._history if m.get("content") == EMPTY_STEP_PROMPT]
    return pilot, done.data.get("stop_cause"), said, len(prompts)


def test_an_empty_first_reply_is_asked_again(tmp_path, monkeypatch):
    pilot, cause, said, prompts = _run(
        tmp_path, monkeypatch, [_reply(""), _reply("The answer is 4.")])
    assert (pilot.calls, cause, said, prompts) == (2, "natural", ["The answer is 4."], 1)


def test_a_model_that_stays_empty_ends_as_an_empty_loop(tmp_path, monkeypatch):
    pilot, cause, _, prompts = _run(tmp_path, monkeypatch, [_reply("")] * 6)
    assert (pilot.calls, cause, prompts) == (EMPTY_STEP_LIMIT + 1, "empty_loop", EMPTY_STEP_LIMIT)


def test_an_empty_reply_that_was_cut_is_not_asked_again(tmp_path, monkeypatch):
    pilot, cause, _, prompts = _run(
        tmp_path, monkeypatch, [_reply("", finish="content_filter"), _reply("no")])
    assert (pilot.calls, prompts) == (1, 0)
    assert cause != "natural"


def test_a_goal_continuation_can_end_without_a_reply(tmp_path, monkeypatch):
    pilot = _Scripted([_reply("")] * 3)
    session = _session(tmp_path, monkeypatch, pilot)
    list(session.send(CONTINUATION_HEAD + ": ship it"))
    assert pilot.calls == 1
