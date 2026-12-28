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


def test_a_turn_that_closes_early_frees_its_lock():
    s = _session()
    s._pending_stop_boundary_notices = [{"message": "x"}]
    turn = s.send("hello")
    next(turn)
    turn.close()
    assert not s._busy.locked() and s._state == "idle"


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


def test_a_cancelled_last_worker_does_not_hold_the_wake():
    s = _session()
    _wave(s, "a", "b")
    _finish(s, "a")
    assert "pilot_resume" not in _kinds(s)
    s.cancel_local_job("b")
    assert "pilot_resume" in _kinds(s)


def test_a_turn_that_read_the_results_gets_no_wake_for_them():
    s = _session()
    _wave(s, "a", "b")
    _finish(s, "a")
    _kinds(s)
    list(s.send("what is the state?"))
    s.cancel_local_job("b")
    assert "pilot_resume" not in _kinds(s)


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


def test_the_tracker_gets_names():
    s = _session()
    _wave(s, "SHOP", "DRAFT")
    from harness.local_job_metadata import operator_facts

    rows = s._local_jobs
    title = lambda jid, kind: operator_facts(jid, rows[jid], kind)["display"]["goal_preview"]  # noqa: E731
    assert title("SHOP", "provider") == "Redesign, slice SHOP"
    rows["local-wave-1"]["title"] = "Dugout redesign"
    assert title("local-wave-1", "parallel_wave") == "Dugout redesign"


def test_a_stop_of_a_finished_worker_marks_nothing():
    s = _session()
    s._register_local_job("done1", "edit", role="implement", cwd="")
    s._finish_local_job("done1", ok=True, summary="done")
    assert s.cancel_local_job("done1") is False and not s._local_job_cancelled("done1")


def test_the_shared_words_name_the_wave():
    from harness.local_jobs import shared_title

    assert shared_title(["Dugout UI redesign, slice SHOP. x", "Dugout UI redesign, slice DRAFT. y"]) == "Dugout UI redesign"
    assert shared_title(["Fix a", "Write b"]) == ""
    assert shared_title(["One task only"]) == ""
    assert shared_title(["Update v1.2 docs for SHOP", "Update v1.2 docs for DRAFT"]) == "Update v1.2 docs for"


def test_the_title_of_a_task_is_its_first_sentence():
    from harness.local_job_metadata import task_title

    assert task_title("Fix step 2. Then write the tests") == "Fix step 2"
    assert task_title("Add plan B. Then more") == "Add plan B"
    assert task_title("Use a queue, e.g. a list, for it. Then more") == "Use a queue, e.g. a list, for it"
    assert task_title("1. Fix the parser. 2. Test it") == "Fix the parser"
    assert task_title("Fix the\nparser of the shop. Then test") == "Fix the parser of the shop"
    assert task_title("Redesign the shop\nTouch only shop.py") == "Redesign the shop"
    assert task_title("10. Fix the parser") == "Fix the parser" and task_title("3.") == "3"


def test_the_command_line_gets_a_mode_that_it_knows():
    from harness.send_loop_dispatch import _cli_mode

    assert [_cli_mode(m) for m in ("implement", "analysis", "review")] == ["implement", "analyze", "analyze"]




def test_a_stop_of_the_wave_stops_each_worker():
    s = _session()
    _wave(s, "a", "b", "c")
    _finish(s, "a")
    assert s.cancel_local_job("local-wave-1") is True
    assert [s._local_jobs[j]["status"] for j in ("a", "b", "c")] == ["completed", "cancelled", "cancelled"]
    assert s._local_jobs["local-wave-1"]["status"] not in ("running", "registered")
    assert s.cancel_local_job("local-wave-1") is False


def test_each_turn_end_in_the_dispatch_names_its_cause():
    """A turn that hands its work to workers ends clean, and says so."""
    import ast
    import inspect

    from harness import send_loop, send_loop_dispatch

    bare = []
    for module in (send_loop, send_loop_dispatch):
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            if isinstance(node, ast.Call) and len(node.args) == 2 and isinstance(node.args[1], ast.Dict) \
                    and getattr(node.args[0], "value", None) == "assistant_done":
                keys = {getattr(key, "value", None) for key in node.args[1].keys}
                if "stop_cause" not in keys:
                    bare.append((module.__name__, node.lineno))
    assert bare == []
