"""A wave of workers wakes the pilot one time, and never ends a turn that runs."""
from __future__ import annotations

import io
import json
import tempfile
import time
from types import SimpleNamespace

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    return ConversationalSession(
        HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp()))


def _finish(session, job_id, error=""):
    session._swarm_results.put({
        "job_id": job_id, "objective": f"task {job_id}",
        "result": {"applied": not error, "files": [] if error else [f"{job_id}.py"],
                   "summary": error or "done", "error": error, "artifacts": []},
    })
    session._finish_local_job(job_id, ok=not error, summary=error or "done")


def _wave(session, *job_ids):
    for job_id in job_ids:
        session._register_local_job(job_id, f"Redesign, slice {job_id}. Edit nothing else.",
                                    role="implement", cwd="")
    session._register_parallel_wave("local-wave-1", child_job_ids=list(job_ids))


def _kinds(session):
    return [ev.kind for ev in session.drain_swarm_results()]


def test_a_worker_result_does_not_end_a_turn_that_prepares():
    """16 workers made the preparation take 2.9 s, and the drain took its lock."""
    s = _session()
    s._busy.acquire(blocking=False)
    s._mark_busy_acquired()
    s._busy_since = time.monotonic() - 30.0
    gen = s._busy_gen
    _wave(s, "a")
    _finish(s, "a")
    assert _kinds(s) == []
    assert s._busy.locked() and s._busy_gen == gen
    s._release_busy(gen)
    assert s._state == "idle"
    assert "pilot_resume" in _kinds(s)



def test_a_wave_wakes_the_pilot_one_time():
    s = _session()
    _wave(s, "a", "b", "c")
    _finish(s, "a", error="no model")
    first = _kinds(s)
    assert "swarm_result" in first and "pilot_resume" not in first
    _finish(s, "b")
    assert "pilot_resume" not in _kinds(s)
    _finish(s, "c")
    events = list(s.drain_swarm_results())
    wakes = [ev for ev in events if ev.kind == "pilot_resume"]
    assert len(wakes) == 1 and wakes[0].data["job_ids"] == ["a", "b", "c"]
    note = s._history[-1]
    assert note["role"] == "user" and "FAILED: a" in note["content"]



def test_a_resume_with_nothing_to_say_still_ends(monkeypatch):
    from harness.api import streams

    s = _session()
    s._stop_holds_idle = True
    wfile = io.BytesIO()
    handler = SimpleNamespace(wfile=wfile, send_response=lambda *a: None, _cors=lambda: None,
                              send_header=lambda *a: None, end_headers=lambda: None)
    nothing = lambda *a, **k: None  # noqa: E731
    svc = SimpleNamespace(
        get_runners=None, ensure_session_driver=None, ensure_pilot_matches_driver=nothing,
        pilot_preflight=nothing, checkpoint_transcript=nothing, finalize_turn=nothing,
        maybe_refresh_codegraph=nothing, sessions=SimpleNamespace(active=""))
    monkeypatch.setattr(streams, "_stream_session_pilot", lambda *a: s)
    monkeypatch.setattr(streams, "_stream_turn_config", lambda *a: SimpleNamespace(repo=""))
    streams.stream_chat(handler, "", None, svc, resume=True)
    frames = [json.loads(line[6:]) for line in wfile.getvalue().decode().splitlines() if line]
    assert [f["kind"] for f in frames] == ["assistant_done", "done"]
    assert frames[0]["data"]["stop_cause"] == "natural"



def test_a_stop_of_a_finished_worker_marks_nothing():
    s = _session()
    s._register_local_job("done1", "edit", role="implement", cwd="")
    s._finish_local_job("done1", ok=True, summary="done")
    assert s.cancel_local_job("done1") is False and not s._local_job_cancelled("done1")



def test_a_stop_of_the_wave_stops_each_worker():
    s = _session()
    _wave(s, "a", "b", "c")
    _finish(s, "a")
    assert s.cancel_local_job("local-wave-1") is True
    assert [s._local_jobs[j]["status"] for j in ("a", "b", "c")] == ["completed", "cancelled", "cancelled"]
    assert s._local_jobs["local-wave-1"]["status"] not in ("running", "registered")
    assert s.cancel_local_job("local-wave-1") is False
