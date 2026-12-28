from __future__ import annotations

from types import SimpleNamespace

from harness.pilot import PilotAction
from harness.runaway_guard import (
    PLUGIN_SOURCE,
    SIGNAL_ABAB,
    SIGNAL_POLLING,
    SIGNAL_SAME_ERROR,
    SIGNAL_UNCHANGED,
    observe_step,
    take_preferred_steer,
)


def _session():
    return SimpleNamespace(_runaway_guard=None)


def _cmd(command="echo hi"):
    return PilotAction(kind="run_command", command=command, arguments={"command": command})


def _wait(job="job_1"):
    return PilotAction(kind="wait", arguments={"job_id": job})



def test_exact_action_is_not_a_steer_candidate():
    session = _session()
    act = _cmd("echo hi")
    observe_step(session, "run_command", act, "ok", False)
    observe_step(session, "run_command", act, "ok", False)
    third = observe_step(session, "run_command", act, "ok", False)
    assert SIGNAL_SAME_ERROR not in third
    assert take_preferred_steer(session, third) is None


def test_polling_wait_steers_and_progress_outranks():
    session = _session()
    act = _wait()
    status = '{"status":"running","next_offset":0}'
    observe_step(session, "wait", act, status, False)
    observe_step(session, "wait", act, status, False)
    third = observe_step(session, "wait", act, status, False)
    assert SIGNAL_POLLING in third
    assert SIGNAL_UNCHANGED in third
    picked = take_preferred_steer(session, third)
    assert picked is not None
    assert picked[0] == SIGNAL_UNCHANGED


def test_abab_is_observe_only():
    session = _session()
    a = _cmd("echo a")
    b = _cmd("echo b")
    observe_step(session, "run_command", a, "a", False)
    observe_step(session, "run_command", b, "b", False)
    observe_step(session, "run_command", a, "a", False)
    fourth = observe_step(session, "run_command", b, "b", False)
    assert SIGNAL_ABAB not in fourth
    obs = session._runaway_guard["observations"]
    assert any(item.get("kind") == SIGNAL_ABAB for item in obs)
    assert take_preferred_steer(session, fourth) is None



def test_append_action_result_suffixes_runaway_without_extra_row(tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    cfg = HarnessConfig(state_dir=str(tmp_path))
    session = ConversationalSession(cfg)
    act = PilotAction(
        kind="run_command",
        command="python missing.py",
        arguments={"command": "python missing.py"},
    )
    err = json_error()
    session._append_action_result(act, "c1", err, True, ok=False)
    session._append_action_result(act, "c2", err, True, ok=False)
    before = len(session._history)
    session._append_action_result(act, "c3", err, True, ok=False)
    assert len(session._history) == before + 1
    last = session._history[-1]
    assert last["role"] == "tool"
    assert PLUGIN_SOURCE in last["content"]


def json_error():
    return '{"ok": false, "error": "ModuleNotFoundError: missing"}'



def test_repeat_reminder_never_tells_the_pilot_to_stop_waiting():
    from harness.repeat_tool_reminder import note_repeat_and_maybe_nudge

    session = _session()
    act = _wait()
    outs = [note_repeat_and_maybe_nudge(session, act, "running 1/5") for _ in range(8)]
    assert not any("Do not call this tool" in o for o in outs)
