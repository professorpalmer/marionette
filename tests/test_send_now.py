""""Send now" under a steer ends the running step. The turn goes on and reads the steer."""
from __future__ import annotations

import json
import sys
import threading
import time

import pytest

from harness.api.session_control import post_session_queue, post_session_steer
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from pmharness.drivers.abort import RequestAborted, attach
from pmharness.drivers.base import DriverResponse
from test_input_receipts_integration import services

# A guard for a hang. Each step below waits this long when nothing cuts it.
_HANG = 15


class _Pilot:
    """The first step is *step*. A step that sees the steer answers it."""

    model = "m"
    supports_streaming = True

    def __init__(self, step):
        self.step, self.calls, self.histories, self.working = step, 0, [], threading.Event()

    def chat(self, history, **_kw):
        raise AssertionError("the reply streams")

    def chat_stream(self, history, on_delta=None, on_tool_hint=None, **_kw):
        self.calls += 1
        self.histories.append(json.loads(json.dumps(history)))
        if any(m.get("role") == "user" and "wrong room" in str(m.get("content")) for m in history):
            on_delta("Going back.")
            return DriverResponse(text="Going back.", tokens_out=2, meta={"stream_terminal": "stop"})
        if self.step is _call_that_is_still_written:
            return self.step(self, on_delta, on_tool_hint)
        return self.step(self, on_delta)


def _tool(name, **arguments):
    def step(pilot, _on_delta):
        pilot.working.set()
        return DriverResponse(text="", tokens_out=2, meta={"stream_terminal": "tool_calls", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]})
    return step


def _long_reply(pilot, on_delta):
    gone = threading.Event()
    attach(gone.set)
    on_delta("I look at the first ")
    pilot.working.set()
    assert gone.wait(_HANG), "nothing cut the reply"
    raise RequestAborted("The request was stopped.")


def _session(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    session = ConversationalSession(HarnessConfig(repo=str(tmp_path), state_dir=str(state)))
    session.harness_session_id = "now"
    session.bind_prompt_queue(str(state), "now")
    return session, services(session)


def _run(tmp_path, step, ready):
    """One turn. The user steers when *ready* says so, then presses "Send now"."""
    session, svc = _session(tmp_path)
    session.pilot = _Pilot(step)
    events, done = [], threading.Event()

    def turn():
        try:
            events.extend(session.send("find the save room"))
        finally:
            done.set()

    threading.Thread(target=turn, daemon=True).start()
    while not session.pilot.working.wait(0.05) and not done.is_set():
        pass
    assert session.pilot.working.is_set(), [(e.kind, e.data) for e in events]
    end = time.monotonic() + _HANG
    while not ready(session):
        assert time.monotonic() < end and not done.is_set(), "the step did not start"
        time.sleep(0.01)
    code, sent = post_session_steer({"text": "wrong room"}, svc)
    assert code == 200, sent
    code, reply = post_session_queue({"send_now": sent["input_id"]}, svc)
    assert code == 200 and reply["steer"] is True and reply["interrupted"] is False
    assert done.wait(_HANG / 2), "the running step did not end"
    return session, events


def _check(session, events):
    kinds = [e.kind for e in events]
    assert kinds.count("steer") == 1 and kinds.count("assistant_done") == 1 and "interrupted" not in kinds
    assert "error" not in kinds
    assert events[-1].data.get("stop_cause") != "cancelled"
    assert session.pilot.calls == 2, "the turn went on with one more step"
    assert not session._cancel.is_set() and not session.steer_cut_due()
    rows = [(r.get("role"), r.get("text")) for r in session._display_transcript if r.get("role")]
    assert rows[-2:] == [("user", "wrong room"), ("assistant", "Going back.")]


def _command_runs(session):
    from harness import command_live
    return any(r["running"] for r in command_live.list_commands("now"))


def test_a_running_command_goes_to_the_background(tmp_path):
    from harness import command_live
    command = f'"{sys.executable}" -c "import time; time.sleep({_HANG})"'
    session, events = _run(tmp_path, _tool("run_command", command=command, description="Wait"), _command_runs)
    try:
        _check(session, events)
        row = next(r for r in command_live.list_commands("now") if r["running"])
        assert row["mode"] == command_live.BACKGROUND, "the work of the command is not lost"
        result = [m for m in session.pilot.histories[1] if m.get("role") == "tool"]
        assert len(result) == 1 and "background" in result[0]["content"]
    finally:
        assert command_live.stop_session_commands("now") == 1


def test_a_reply_is_cut_and_its_text_stays(tmp_path):
    session, events = _run(tmp_path, _long_reply, lambda _s: True)
    _check(session, events)
    texts = [r.get("text") for r in session._display_transcript if r.get("role")]
    assert texts == ["find the save room", "I look at the first", "wrong room", "Going back."]
    assert [m["content"] for m in session.pilot.histories[1][-2:]] == ["I look at the first", "wrong room"]


def _call_that_is_still_written(pilot, on_delta, on_tool_hint):
    gone = threading.Event()
    attach(gone.set)
    on_delta("I start the workers.")
    on_tool_hint("run_parallel")
    pilot.working.set()
    assert gone.wait(_HANG), "nothing cut the reply"
    raise RequestAborted("The request was stopped.")


def test_the_model_reads_that_its_cut_call_did_not_run(tmp_path):
    session, events = _run(tmp_path, _call_that_is_still_written, lambda _s: True)
    _check(session, events)
    said, note, steer = [m["content"] for m in session.pilot.histories[1][-3:]]
    assert said == "I start the workers." and steer == "wrong room"
    assert note.startswith("[harness]") and "run_parallel" in note and "did not run" in note
    assert "[harness]" not in json.dumps(session._display_transcript)


def test_a_python_cell_ends(tmp_path):
    session, events = _run(
        tmp_path, _tool("run_ipython", code=f"import time; open('on', 'w').close(); time.sleep({_HANG})"),
        lambda _s: (tmp_path / "on").exists())
    _check(session, events)
    session._ipython_kernel.close()


@pytest.mark.parametrize("busy", [True, False])
def test_send_now_of_a_steer_that_was_read_sends_nothing(tmp_path, busy):
    session, svc = _session(tmp_path)
    if busy:
        assert session._busy.acquire(blocking=False)
    sent = post_session_steer({"text": "wrong room"}, svc)[1]["input_id"]
    assert len(list(session._check_and_inject_steer())) == 1
    assert post_session_queue({"send_now": sent}, svc)[0] == 409
    assert not session.steer_cut_due() and not session._cancel.is_set()


def test_send_now_after_the_turn_makes_the_steer_the_next_prompt(tmp_path):
    session, svc = _session(tmp_path)
    sent = post_session_steer({"text": "wrong room"}, svc)[1]["input_id"]
    code, reply = post_session_queue({"send_now": sent}, svc)
    assert code == 200 and reply["item"]["text"] == "wrong room"
    assert session.handoff_prompt()["id"] == sent


def test_a_later_steer_does_not_cut_after_a_stop(tmp_path):
    session, _svc = _session(tmp_path)
    first = session.enqueue_steer("wrong room")
    session.send_steer_now(first.id)
    assert session.steer_cut_due()
    session.drop_queued_steers()
    session.enqueue_steer("go back up")
    assert not session.steer_cut_due()


def test_the_facts_of_a_read_only_worker_are_no_failure():
    from harness.conversation_jobs import _worker_provenance_text
    text = _worker_provenance_text({"requested_mode": "analysis", "worktree_diff_empty": True})
    assert "expected for read-only" in text
