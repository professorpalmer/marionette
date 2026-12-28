"""Tests for 'full gas' pilot orchestration capabilities: run_implement, run_parallel, and route_task."""
import pytest
from unittest.mock import MagicMock, patch
import json
import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


@pytest.fixture(autouse=True)
def _mock_worker_readiness(monkeypatch):
    # These tests stub worker execution; host credentials are not a prerequisite.
    monkeypatch.setattr("harness.edit_engines.workers_ready", lambda: True)



def _wait_for_swarms(session, timeout=10.0):
    """Wait for background swarm futures to finish, then drain results.
    Under the offload model, run_implement/run_parallel apply the worker patch
    in a background thread; this blocks until that completes so tests can then
    assert the file landed. Returns the list of drained swarm_result events."""
    import time as _t
    deadline = _t.time() + timeout
    while session.has_pending_swarms() and _t.time() < deadline:
        _t.sleep(0.05)
    return list(session.drain_swarm_results())

def test_executor_smoke_run_implement(monkeypatch):
    import os
    import shutil
    import subprocess
    from unittest.mock import patch, MagicMock
    
    real_run = subprocess.run
    real_popen = subprocess.Popen
    
    # Set up config with a real temp git repo
    temp_repo = tempfile.mkdtemp()
    try:
        subprocess.run(["git", "init"], cwd=temp_repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=temp_repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=temp_repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        
        # Commit a base file
        with open(os.path.join(temp_repo, "base.txt"), "w") as f:
            f.write("Line 1")
        subprocess.run(["git", "add", "base.txt"], cwd=temp_repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=temp_repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
        cfg.repo = temp_repo
        
        with patch("subprocess.Popen") as mock_popen, patch("subprocess.run") as mock_run:
            # Mock subprocess.Popen for start command
            mock_p = MagicMock()
            mock_p.stdout = ["Started job job_1234567890ab"]
            
            # Setup conditional Popen side effect
            def popen_side_effect(args, *a, **k):
                is_pm = False
                if isinstance(args, list):
                    is_pm = any("puppetmaster" in str(arg) for arg in args)
                elif isinstance(args, str):
                    is_pm = "puppetmaster" in args
                    
                if is_pm:
                    return mock_p
                return real_popen(args, *a, **k)
                
            mock_popen.side_effect = popen_side_effect
            
            # We need a conditional side effect to allow real git commands
            def side_effect(args, *a, **k):
                is_pm = False
                if isinstance(args, list):
                    is_pm = any("puppetmaster" in str(arg) for arg in args)
                elif isinstance(args, str):
                    is_pm = "puppetmaster" in args
                    
                if is_pm:
                    if "codegraph" in args:
                        return MagicMock(returncode=0, stdout="")
                    if "await" in args:
                        return MagicMock(returncode=0)
                    elif "artifacts" in args:
                        mock_res_art = MagicMock()
                        mock_res_art.stdout = json.dumps([
                            {
                                "job_id": "job_1234567890ab",
                                "type": "patch",
                                "payload": {
                                    "files": ["src/main.py"],
                                    "unified_diff": "diff --git a/src/main.py b/src/main.py\nnew file mode 100644\n--- /dev/null\n+++ b/src/main.py\n@@ -0,0 +1 @@\n+print('hello')\n"
                                }
                            }
                        ])
                        return mock_res_art
                return real_run(args, *a, **k)
                
            mock_run.side_effect = side_effect
            
            session = ConversationalSession(cfg)
            from harness.worker import WorkerResult
            monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
            monkeypatch.setattr("harness.edit_engines.agentic_platform_enabled", lambda: True)
            monkeypatch.setattr(
                "harness.edit_engines.run_agentic_edit",
                lambda config, goal, **kwargs: WorkerResult(
                    ok=True,
                    patch="diff --git a/src/main.py b/src/main.py\nnew file mode 100644\n--- /dev/null\n+++ b/src/main.py\n@@ -0,0 +1 @@\n+print('hello')\n",
                    files_changed=["src/main.py"],
                    summary="agentic patch",
                ),
            )
            
            # Keep the old process probes installed so this test proves the
            # agentic path does not launch a provider CLI.
            import harness.conversation as _convmod
            monkeypatch.setattr(_convmod, "_puppetmaster_available", lambda: True)
            session._external_adapter_available = lambda adapter: True
            
            # Send a prompt triggering an explicit agentic action.
            from harness.pilot import PilotAction
            action = PilotAction(kind="run_implement", goal="Add print statement", adapter="agentic")
            
            # Directly invoke our send logic or trigger actions processing
            class FakePilot:
                name = "fake"
                def __init__(self):
                    self.calls = 0
                def complete(self, prompt, *, system=None):
                    from pmharness.drivers.openai_compat import DriverResponse
                    self.calls += 1
                    if self.calls == 1:
                        txt = '{"say": "Starting implement worker.", "actions": [{"kind": "run_implement", "goal": "Add print statement", "adapter": "agentic"}]}'
                    else:
                        txt = '{"say": "Done.", "actions": []}'
                    return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)
                    
            session.pilot = FakePilot()
            events = list(session.send("Implement something!"))
            
            # Verify events
            kinds = [e.kind for e in events]
            assert "action_start" in kinds
            assert "action_result" in kinds
            # New offload model: the dispatch emits swarm_pending and returns; the
            # patch applies in a background future.
            assert "swarm_pending" in kinds
            
            # Product dispatch is agentic and must not launch a provider CLI.
            assert not any(
                any("puppetmaster" in str(arg) for arg in call.args[0])
                for call in mock_popen.call_args_list
                if call.args
            )
            
            # Wait for the background apply to complete, then assert the file landed.
            _wait_for_swarms(session)
            # The KEY assertion: once the background swarm completes, the file exists.
            target_path = os.path.join(temp_repo, "src/main.py")
            assert os.path.exists(target_path)
            with open(target_path, "r") as f:
                assert f.read() == "print('hello')\n"
            
    finally:
        shutil.rmtree(temp_repo, ignore_errors=True)



@patch("shutil.which")
@patch("tempfile.mkdtemp")
@patch("shutil.rmtree")
@patch("subprocess.Popen")
@patch("subprocess.run")
def test_run_parallel_explicit_cursor_is_rejected(mock_run, mock_popen, mock_rmtree, mock_mkdtemp, mock_which, tmp_path):
    mock_which.return_value = None
    mock_mkdtemp.side_effect = ["/tmp/pmh-par-1", "/tmp/pmh-par-2"]

    # Marker-only checkout: subprocess.run is mocked below, so a real
    # `git init` would hit the mock. The soft-refuse guard accepts a .git dir.
    repo = tmp_path / "mock-repo"
    repo.mkdir()
    (repo / ".git").mkdir()

    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir="/tmp/test-state-dir")
    cfg.repo = str(repo)
    
    mock_p1 = MagicMock()
    mock_p1.stdout = ["Started job job_111111111111"]
    
    mock_p2 = MagicMock()
    mock_p2.stdout = ["Success but stdout missed the job_id line"]
    
    mock_popen.side_effect = [mock_p1, mock_p2]
    
    mock_res_last = MagicMock(returncode=0, stdout="job_222222222222")
    mock_res_await = MagicMock(returncode=0)
    mock_res_art = MagicMock()
    mock_res_art.stdout = json.dumps([
        {
            "job_id": "job_111111111111",
            "type": "finding",
            "payload": {"report": "Worker 1 results"}
        }
    ])
    
    def _run_side(*a, **k):
        argv = a[0] if a else k.get("args", [])
        if isinstance(argv, list):
            if "last" in argv:
                return mock_res_last
            elif "artifacts" in argv:
                if "job_111111111111" in argv:
                    return mock_res_art
                else:
                    res2 = MagicMock()
                    res2.stdout = json.dumps([
                        {
                            "job_id": "job_222222222222",
                            "type": "finding",
                            "payload": {"report": "Worker 2 results"}
                        }
                    ])
                    return res2
            elif "await" in argv:
                return mock_res_await
        return mock_res_await
        
    mock_run.side_effect = _run_side
    
    session = ConversationalSession(cfg)
    session._detect_default_implement_adapter = MagicMock(return_value="hermes")
    # Explicit unsupported adapters fail even when their CLI is available.
    session._external_adapter_available = lambda adapter: True
    
    class FakeParallelPilot:
        name = "fake"
        def __init__(self):
            self.calls = 0
        def complete(self, prompt, *, system=None):
            from pmharness.drivers.openai_compat import DriverResponse
            self.calls += 1
            if self.calls == 1:
                txt = '{"say": "Running in parallel.", "actions": [{"kind": "run_parallel", "adapter": "cursor", "goals": ["Goal One", "Goal Two"], "mode": "analysis"}]}'
            else:
                txt = '{"say": "Done.", "actions": []}'
            return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)
            
    session.pilot = FakeParallelPilot()
    events = list(session.send("Run parallel checks!"))
    # Explicit CLI adapters are unsupported product inputs and fail closed.
    kinds = [e.kind for e in events]
    assert "swarm_pending" not in kinds
    results = [e for e in events if e.kind == "action_result"]
    assert results and "unsupported" in (results[-1].data.get("error") or "").lower()
    assert mock_popen.call_count == 0
