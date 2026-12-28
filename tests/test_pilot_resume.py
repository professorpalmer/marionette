"""Keep-alive: after a background swarm finishes, the pilot must continue on its
own -- assess the result and take the next step -- without a new user message and
without autopilot. drain_swarm_results injects a user-role continuation into
history; send(resume=True) then generates OFF that history without appending any
new user turn. These tests pin that contract so the pilot never again "launches
swarms then sleeps"."""
import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)


def _user_turns(history):
    return [m for m in history if m.get("role") == "user"]



def test_resume_after_drain_is_the_full_keep_alive_loop():
    """End to end: a finished job drains (injecting the continuation), then a
    resume turn consumes it and drives the pilot -- the exact 'wait, assess,
    continue' behavior the user asked for."""
    s = _session()
    s._swarm_results.put({
        "job_id": "job-1",
        "objective": "add a helper",
        "result": {"applied": True, "files": ["helper.py"], "summary": "added it"},
    })
    drain_events = list(s.drain_swarm_results())
    assert any(e.kind == "pilot_resume" for e in drain_events)
    assert s._history[-1]["role"] == "user"  # continuation is pending

    resume_events = list(s.send("", resume=True))
    assert resume_events, "resume must drive a turn off the drained continuation"
    # And the continuation was consumed as the turn's basis, not re-appended.
    assert len(_user_turns(s._history)) == 1
