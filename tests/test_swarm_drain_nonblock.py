"""drain_swarm_results must NOT block on the _busy lock. It's called from an HTTP
handler (the frontend swarm-results poll); a blocking acquire there hangs the
server thread whenever a turn holds the lock -- the 'swarm running forever / app
hung' symptom. It must return immediately (draining nothing) when busy, and the
queued results survive for the next poll.

When results are already queued and the holder is stale / Stop-abandoned /
reports not-busy, drain must recover the lock so idle FE keep-alive can receive
swarm_result + pilot_resume (busy-held starve after has_pending_swarms clears).
"""
import tempfile
import time

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)


def _queued_result(job_id: str = "abc123", objective: str = "fix the parser"):
    return {
        "job_id": job_id,
        "objective": objective,
        "result": {
            "applied": True,
            "files": ["parser.py"],
            "summary": "patched the tokenizer",
        },
    }



def test_drain_does_not_steal_from_healthy_inflight_turn():
    """Fresh thinking hold must keep the lock; queued results survive for end-drain."""
    s = _session()
    s._busy.acquire(blocking=False)
    s._busy_since = time.monotonic()
    s._state = "thinking"
    s._swarm_results.put(_queued_result("alive1"))
    try:
        events = list(s.drain_swarm_results())
        assert events == []
        assert not s._swarm_results.empty()
        assert s._busy.locked()
    finally:
        if s._busy.locked():
            s._busy.release()
        s._busy_since = 0.0


def test_drain_recovers_stale_idle_busy_and_emits_pilot_resume():
    """Idle leaked lock + queued results must surface swarm_result + pilot_resume."""
    s = _session()
    s._busy.acquire(blocking=False)
    s._busy_since = time.monotonic() - 2.0
    s._state = "idle"
    s._swarm_results.put(_queued_result("stale1"))
    events = list(s.drain_swarm_results())
    kinds = [e.kind for e in events]
    assert "swarm_result" in kinds
    assert "pilot_resume" in kinds
    assert s._swarm_results.empty()



def test_drain_coalesces_multiple_results_to_one_pilot_resume():
    """Three queued results emit per-job swarm_result badges but exactly one
    pilot_resume and one merged user continuation naming all finished job ids."""
    s = _session()
    for i in range(3):
        s._swarm_results.put({
            "job_id": f"job{i}",
            "objective": f"goal {i}",
            "result": {
                "applied": True,
                "files": [f"f{i}.py"],
                "summary": f"done {i}",
            },
        })
    events = list(s.drain_swarm_results())
    kinds = [e.kind for e in events]
    assert kinds.count("swarm_result") == 3
    assert kinds.count("pilot_resume") == 1
    resume_ev = next(e for e in events if e.kind == "pilot_resume")
    assert set(resume_ev.data.get("job_ids") or []) == {"job0", "job1", "job2"}

    resumes = [
        m for m in s._history
        if m["role"] == "user" and "finished]" in m["content"]
    ]
    assert len(resumes) == 1
    assert "job0" in resumes[0]["content"]
    assert "job1" in resumes[0]["content"]
    assert "job2" in resumes[0]["content"]
