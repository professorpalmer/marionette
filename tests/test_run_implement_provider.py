import concurrent.futures
import os
import json
import subprocess
from unittest.mock import MagicMock
from types import SimpleNamespace

import pytest

from harness.worker import WorkerResult
from harness.conversation import ConversationalSession
from harness.config import HarnessConfig


@pytest.fixture(autouse=True)
def _workers_ready(monkeypatch):
    # workers_ready() only falls through to agentic_available() when the
    # key/platform probe raises. Isolated CI has no keys, so the send
    # loop refuses run_implement before per-test agentic_available mocks.
    monkeypatch.setattr("harness.edit_engines.workers_ready", lambda: True)

# Bind the real runner at import so a leaked xdist subprocess.run mock
# cannot silently skip git init (macOS then emits run_implement without mode).
_REAL_RUN = subprocess.run


@pytest.fixture
def git_repo(tmp_path):
    repo_dir = os.path.realpath(tmp_path / "repo")
    os.makedirs(repo_dir)
    _REAL_RUN(["git", "init", "-b", "main"], cwd=repo_dir, capture_output=True, check=True)
    _REAL_RUN(["git", "config", "user.name", "Test User"], cwd=repo_dir, capture_output=True, check=True)
    _REAL_RUN(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, capture_output=True, check=True)
    with open(os.path.join(repo_dir, "test.txt"), "w") as f:
        f.write("hello\n")
    _REAL_RUN(["git", "add", "test.txt"], cwd=repo_dir, capture_output=True, check=True)
    _REAL_RUN(["git", "commit", "-m", "initial commit"], cwd=repo_dir, capture_output=True, check=True)
    git_marker = os.path.join(repo_dir, ".git")
    if not (os.path.isdir(git_marker) or os.path.isfile(git_marker)):
        raise RuntimeError("temp git repo is missing .git: " + repo_dir)
    return repo_dir


def _session(repo_dir):
    cfg = HarnessConfig()
    cfg.repo = repo_dir
    return ConversationalSession(cfg)


def _pilot_with_actions(say, actions):
    mock_pilot = MagicMock()
    first_resp = MagicMock()
    first_resp.text = json.dumps({"say": say, "actions": actions})
    first_resp.meta = {}
    first_resp.error = None
    mock_pilot.chat.return_value = first_resp
    return mock_pilot


def _wait_swarm_futures(session, timeout=5):
    with session._swarm_futures_lock:
        pending = set(session._swarm_futures)
    concurrent.futures.wait(pending, timeout=timeout)


def _implement_starts(events):
    return [e for e in events if e.kind == "action_start" and e.data.get("kind") == "run_implement"]


def _action_errors(events):
    return [e.data.get("error") or e.data.get("message") or "" for e in events if e.kind == "action_result"]


def test_run_implement_provider_default(monkeypatch, git_repo):
    repo_dir = git_repo
    session = _session(repo_dir)

    # Supply an available agentic worker independently of host credentials.
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
    monkeypatch.setattr("harness.edit_engines.agentic_platform_enabled", lambda: True)

    # Return a patch at the agentic worker boundary.
    canned_patch = (
        "diff --git a/test.txt b/test.txt\n"
        "--- a/test.txt\n"
        "+++ b/test.txt\n"
        "@@ -1,1 +1,2 @@\n"
        " hello\n"
        "+world\n"
    )
    canned_result = WorkerResult(
        ok=True,
        patch=canned_patch,
        files_changed=["test.txt"],
        summary="worker created a nice patch"
    )

    run_called = []
    def mock_worker_run(self):
        run_called.append(True)
        # Assert correct config parameters flowed to the worker
        # resolve_effective_repo canonicalizes via git toplevel, which can
        # differ textually (Windows 8.3 short paths, macOS /private/var).
        assert os.path.normcase(os.path.realpath(self.repo)) == os.path.normcase(
            os.path.realpath(repo_dir))
        assert self.goal == "Add world to test.txt"
        return canned_result

    monkeypatch.setattr("harness.edit_engines.run_agentic_edit", lambda config, goal, **kwargs: mock_worker_run(SimpleNamespace(goal=goal, repo=config.repo)))

    # Pilot returns a run_implement action with NO adapter.
    session.pilot = _pilot_with_actions(
        "Running provider worker",
        [{"kind": "run_implement", "goal": "Add world to test.txt"}],
    )

    events = list(session.send("start implement"))

    # 1. Assert correct start/pending ConvEvents are emitted
    action_starts = _implement_starts(events)
    assert action_starts, _action_errors(events)
    specific_start = action_starts[-1]
    assert specific_start.data.get("mode") == "agentic", (
        specific_start.data, _action_errors(events)
    )

    swarm_pendings = [e for e in events if e.kind == "swarm_pending"]
    assert len(swarm_pendings) == 1
    job_id = swarm_pendings[0].data["job_ids"][0]
    assert job_id.startswith("local-")

    # 2. Wait for the background worker in the pool to finish.
    _wait_swarm_futures(session)

    # Drain and assert results are correct and patch got applied
    drain_events = list(session.drain_swarm_results())
    swarm_results = [e for e in drain_events if e.kind == "swarm_result"]
    assert len(swarm_results) == 1
    assert swarm_results[0].data["job_id"] == job_id
    assert swarm_results[0].data["result"]["applied"] is True
    assert swarm_results[0].data["result"]["files"] == ["test.txt"]

    # Assert the patch was actually applied to the file
    with open(os.path.join(repo_dir, "test.txt"), "r") as f:
        assert f.read() == "hello\nworld\n"

    assert run_called == [True]



@pytest.mark.parametrize("chosen, expected", [("", "max"), ("low", "low")])
def test_effort_named_by_the_model_pin_reaches_the_worker(monkeypatch, git_repo, chosen, expected):
    from harness.swarm_model_pin import AgenticModelPin

    session = _session(git_repo)
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
    monkeypatch.setattr("harness.edit_engines.agentic_platform_enabled", lambda: True)
    pin = AgenticModelPin(
        requested="GPT Luna Max", provider="openai", model="gpt-5.6-luna",
        router_model_id="agentic/gpt-5.6-luna", reasoning_effort="max",
    )
    monkeypatch.setattr(
        "harness.swarm_model_pin.resolve_agentic_model_pin", lambda _model: (pin, ""))
    efforts = []

    def worker(config, goal, **kwargs):
        efforts.append(kwargs.get("reasoning_effort"))
        return WorkerResult(ok=True, patch="", summary="done")

    monkeypatch.setattr("harness.edit_engines.run_agentic_edit", worker)
    session.pilot = _pilot_with_actions("Running", [{
        "kind": "run_implement", "goal": "Add world to test.txt",
        "model": "GPT Luna Max", "reasoning_effort": chosen,
    }])
    list(session.send("start"))
    _wait_swarm_futures(session)
    assert efforts == [expected]
