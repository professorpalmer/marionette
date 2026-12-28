"""
Option A; turns serialize on _history (single-writer); swarm results re-enter as labeled follow-up assistant messages; invariant _history never mutated by two threads at once.
"""
import subprocess
import json
import threading
import time
from unittest.mock import patch, MagicMock
from harness.conversation import ConversationalSession
from harness.config import HarnessConfig


def test_queue_drains_while_swarm_pending(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.edit_engines.workers_ready", lambda: True)
    # Set up a git repo in tmp_path
    subprocess.run(["git", "init"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    
    cfg = HarnessConfig()
    cfg.repo = str(tmp_path)
    session = ConversationalSession(cfg)
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
    monkeypatch.setattr("harness.edit_engines.agentic_platform_enabled", lambda: True)
    
    # Mock puppetmaster being available
    with patch("harness.send_loop_dispatch._puppetmaster_available", return_value=True), \
         patch.object(ConversationalSession, "_external_adapter_available", lambda self, adapter: True):
        # Mock pilot completing and returning run_implement action
        mock_pilot = MagicMock()
        first_resp = MagicMock()
        first_resp.text = json.dumps({
            "say": "I will run implement now.",
            "actions": [{"kind": "run_implement", "goal": "Apply fix to hello.txt", "adapter": "agentic"}]
        })
        first_resp.meta = {}
        first_resp.error = None
        
        second_resp = MagicMock()
        second_resp.text = json.dumps({
            "say": "Turn two prose reply.",
            "actions": []
        })
        second_resp.meta = {}
        second_resp.error = None
        
        mock_pilot.chat.side_effect = [first_resp, second_resp]
        session.pilot = mock_pilot
        
        # Mock subprocess.Popen for launching run_implement
        mock_proc = MagicMock()
        mock_proc.stdout = ["job_123456789012\n"]
        mock_proc.returncode = 0
        mock_proc.wait.return_value = 0
        
        # Control blocking in the background using an Event
        block_event = threading.Event()
        
        original_await_and_apply = session._await_and_apply_job
        
        def mock_await_and_apply(job_id, state_dir=None, objective="", **_kwargs):
            block_event.wait()
            return {
                "job_id": job_id,
                "applied": True,
                "files": ["hello.txt"],
                "tokens_in": 100,
                "tokens_out": 50,
                "summary": "Completed successfully background task",
                "error": None,
                "artifacts": [],
                "has_patch_art": True,
                "apply_msg": "applied cleanly",
                "num_artifacts": 1,
                "artifact_types": ["patch"],
                "ar_list": []
            }
        
        session._await_and_apply_job = mock_await_and_apply

        # Agentic local jobs enter the same background pool; hold the worker
        # boundary so the second user turn can run while the first is pending.
        from harness.worker import WorkerResult
        def blocked_worker(*args, **kwargs):
            block_event.wait()
            return WorkerResult(ok=True, patch="", files_changed=[], summary="completed")

        monkeypatch.setattr(session, "_run_edit_worker_bounded", blocked_worker)
        
        with patch("subprocess.Popen", return_value=mock_proc):
            events_one = list(session.send("turn one"))
            
        # Assert a swarm_pending event was emitted
        pending_events = [e for e in events_one if e.kind == "swarm_pending"]
        assert len(pending_events) == 1
        assert len(pending_events[0].data["job_ids"]) == 1
        assert pending_events[0].data["job_ids"][0].startswith("local-")
        assert pending_events[0].data["objective"] == "Apply fix to hello.txt"
        
        # After send returns, self._busy is NOT held!
        assert session._busy.acquire(blocking=False) is True
        session._busy.release()
        
        # State should be "awaiting_swarm"
        assert session.state() == "awaiting_swarm"
        assert session.has_pending_swarms() is True
        
        # Second send can run concurrently while first is blocked
        events_two = list(session.send("turn two"))
        assert any(e.kind == "message" and "Turn two prose reply" in e.data.get("text", "") for e in events_two)
        
        # Release the event to let the background job finish
        block_event.set()
        
        deadline = time.monotonic() + 10
        while session._swarm_results.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        
        # Drain results
        drain_events = list(session.drain_swarm_results())
        swarm_results = [e for e in drain_events if e.kind == "swarm_result"]
        assert len(swarm_results) == 1
        assert swarm_results[0].data["job_id"] == pending_events[0].data["job_ids"][0]
        
        # Check that history has exactly one follow-up assistant message for the result.
        # Model-visible drain is the complete delivery receipt; full summary stays on
        # display/tracker / ConvEvent, not pasted into _history.
        follow_ups = [m for m in session._history if "[swarm result for:" in m.get("content", "")]
        assert len(follow_ups) == 1
        assert "[swarm result for: Apply fix to hello.txt]" in follow_ups[0]["content"]
        assert "PM SWARM ARTIFACT MANIFEST:" in follow_ups[0]["content"]
        assert "peek_artifact" not in follow_ups[0]["content"]
        assert "FETCH" not in follow_ups[0]["content"]
        assert "Completed successfully background task" not in follow_ups[0]["content"]
        
        # State should be back to "idle" now
        assert session.state() == "idle"
        assert session.has_pending_swarms() is False


def test_apply_lock_serializes_background_applies(tmp_path):
    # Test that self._apply_lock prevents overlapping git apply execution
    cfg = HarnessConfig()
    cfg.repo = str(tmp_path)
    session = ConversationalSession(cfg)
    
    overlap_detected = []
    active_applies = 0
    lock = threading.Lock()
    
    # We instrument _apply_worker_patch to record active parallel applications
    def mock_apply_worker_patch(artifacts, job_id="", repo=""):
        nonlocal active_applies
        with lock:
            active_applies += 1
            if active_applies > 1:
                overlap_detected.append(True)
        time.sleep(0.1)
        with lock:
            active_applies -= 1
        return True, ["hello.txt"], "applied"
        
    session._apply_worker_patch = mock_apply_worker_patch
    
    # We will dispatch two jobs concurrently
    # Both background swarms will invoke _await_and_apply_job which calls _apply_worker_patch
    def run_job(job_id):
        # Ensure _add_worker_tokens_from_artifacts doesn't crash on mocked artifacts
        session._add_worker_tokens_from_artifacts([])
        return session._await_and_apply_job(job_id)
        
    # Mock subprocess.run in _await_and_apply_job to return empty JSON list
    with patch("subprocess.run") as mock_run:
        mock_p = MagicMock()
        mock_p.returncode = 0
        mock_p.stdout = "[]"
        mock_run.return_value = mock_p
        
        t1 = threading.Thread(target=run_job, args=("job_1",))
        t2 = threading.Thread(target=run_job, args=("job_2",))
        
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        
    # Overlap must be empty because self._apply_lock serialized them
    assert len(overlap_detected) == 0
