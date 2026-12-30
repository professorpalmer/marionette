"""Focused tests for truthful provider-worker provenance."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import tempfile
import threading
from unittest.mock import patch

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.conversation_jobs import (
    EMPTY_MANAGED_IMPLEMENT_EXHAUSTED,
    ConversationJobsMixin,
    _empty_implement_recovery_eligible,
    _is_empty_diff_implement_failure,
    _worker_provenance_text,
    _worker_stopped_by_guard_or_budget,
)
from harness.local_jobs import LocalJobsMixin
from harness.worker import WorkerResult, scope_goal_paths_to_worktree


def _git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"],
                   cwd=str(repo), check=True)
    tracked = repo / "tracked.txt"
    tracked.write_text("before\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True,
                   capture_output=True)
    return repo



class _LocalJobHost(LocalJobsMixin):
    def __init__(self, state_dir, repo):
        self._local_jobs = {}
        self._local_jobs_lock = threading.RLock()
        self._local_job_cancels = {}
        self._local_jobs_path = str(state_dir / "jobs.json")
        self.harness_session_id = "session"
        self.config = type("Config", (), {"repo": str(repo), "driver": "driver"})()


class _CancelledWorkerHost(ConversationJobsMixin, _LocalJobHost):
    def __init__(self, state_dir, repo):
        _LocalJobHost.__init__(self, state_dir, repo)
        self._swarm_results = queue.Queue()
        self._apply_lock = threading.RLock()
        self._release_objective = lambda _objective: None



def test_cancelled_worker_adds_late_provenance_without_enqueuing_or_applying(
    monkeypatch, tmp_path
):
    repo = _git_repo(tmp_path)
    host = _CancelledWorkerHost(tmp_path, repo)
    host._register_local_job(
        "cancelled-worker", "audit", role="analysis", cwd=str(repo), engine="native"
    )
    apply_calls = []
    host._apply_worker_patch = lambda *args, **kwargs: apply_calls.append((args, kwargs))

    def run_worker(*_args, **_kwargs):
        assert host.cancel_local_job("cancelled-worker") is True
        return WorkerResult(
            ok=True,
            summary="late result",
            patch="must not apply",
            tokens_in=11,
            tokens_out=7,
            managed_worktree_path="/tmp/managed",
            managed_worktree_mode="managed",
            worktree_diff_empty=False,
        )

    host._run_edit_worker_bounded = run_worker
    monkeypatch.setattr(
        "harness.worktree_seed._list_git_status_porcelain_paths",
        lambda _repo: ["before.txt"],
    )

    host._run_provider_worker_background("cancelled-worker", "audit")

    assert host._local_jobs["cancelled-worker"]["status"] == "cancelled"
    assert host._swarm_results.empty()
    assert apply_calls == []
    saved = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
    job = saved["jobs"][0]
    assert job["status"] == "cancelled"
    assert job["tokens"] == 18
    assert job["worker_provenance"]["live_dirty_paths_before"] == ["before.txt"]
    assert job["worker_provenance"]["live_dirty_paths_after"] == ["before.txt"]
    assert job["worker_provenance"]["managed_worktree_path"] == "/tmp/managed"
    assert job["worker_provenance"]["managed_worktree_mode"] == "managed"
    assert job["worker_provenance"]["worktree_diff_empty"] is False
    terminal = next(item for item in job["artifacts"] if item["id"].endswith("-result"))
    assert terminal["worker_provenance"] == {
        k: v for k, v in job["worker_provenance"].items()
        if k not in ("live_dirty_paths_before", "live_dirty_paths_after",
                     "live_dirty_added", "live_dirty_removed")
    }
    assert terminal["worker_provenance"]["dirty_count_before"] == 1



def test_empty_diff_implement_failure_detector():
    empty = WorkerResult(
        ok=False,
        summary="no changes produced",
        worktree_diff_empty=True,
        patch="",
    )
    assert _is_empty_diff_implement_failure(empty, expects_diff=True) is True
    assert _is_empty_diff_implement_failure(empty, expects_diff=False) is False
    ok_patch = WorkerResult(
        ok=True,
        summary="done",
        worktree_diff_empty=False,
        patch="diff --git a/a b/a\n",
    )
    assert _is_empty_diff_implement_failure(ok_patch, expects_diff=True) is False


_NO_CHANGES = "Worker produced no changes in disposable managed worktree"
_ENGINE_ERROR = "Agentic engine error: swarm exited with incomplete tasks"


@pytest.mark.parametrize("error,worktree_diff_empty,mode,summary,live_dirty", [
    pytest.param("agentic_orchestrator_failed", True, "managed", _NO_CHANGES,
                 "src/lib/db/schema.ts", id="agentic_orchestrator_failed_empty_managed"),
    pytest.param("agentic_no_diff", True, "managed", _NO_CHANGES,
                 "src/lib/db/schema.ts", id="agentic_no_diff_empty_managed"),
    pytest.param("agentic_orchestrator_failed", False, "managed",
                 "provider process exited unexpectedly", "src/lib/db/schema.ts",
                 id="agentic_orchestrator_failed_without_empty_worktree_evidence"),
    pytest.param("agentic_error", True, "managed", _ENGINE_ERROR, "report.ts",
                 id="agentic_engine_error"),
    pytest.param("agentic_orchestrator_failed", True, "managed", _ENGINE_ERROR, "report.ts",
                 id="agentic_orchestrator_failed_engine_error"),
    pytest.param("worktree_create_failed", True, "none", None, "report.ts",
                 id="stage_worktree_create_failed"),
    pytest.param("patch_capture_failed", True, "managed", None, "report.ts",
                 id="stage_patch_capture_failed"),
    pytest.param("worker_cleanup_failed", True, "managed", None, "report.ts",
                 id="stage_worker_cleanup_failed"),
])
def test_empty_implement_recovery_not_eligible(
    error, worktree_diff_empty, mode, summary, live_dirty,
):
    extra = {} if summary is None else {"summary": summary}
    result = WorkerResult(
        ok=False,
        error=error,
        patch="",
        worktree_diff_empty=worktree_diff_empty,
        managed_worktree_mode=mode,
        **extra,
    )
    assert _empty_implement_recovery_eligible(
        result,
        expects_diff=True,
        live_dirty_before=[live_dirty],
        cancelled=False,
    ) is False



def test_empty_managed_implement_recovery_exhausted_is_honest(monkeypatch):
    """Still-empty after one recovery must soft-refuse further identical retries."""
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)
    job_id = "job_empty_exhausted"
    session._register_local_job(
        job_id, goal="polish mockup", role="implement", engine="native",
    )

    def empty_result(tokens_in: int, tokens_out: int) -> WorkerResult:
        return WorkerResult(
            ok=False,
            summary="no changes produced",
            patch="",
            files_changed=[],
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tokens_cached=0,
            engine="native",
            model="stub",
            managed_worktree_path="/tmp/managed-wt",
            managed_worktree_mode="managed",
            worktree_diff_empty=True,
        )

    calls: list[str] = []

    def fake_worker(objective, *_args, **_kwargs):
        calls.append(objective)
        return empty_result(11 if len(calls) == 1 else 9, 3)

    monkeypatch.setattr(
        "harness.worktree_seed._list_git_status_porcelain_paths",
        lambda _repo: ["app.js", "index.html", "styles.css"],
    )

    with patch.object(session, "_run_edit_worker_bounded", side_effect=fake_worker):
        session._run_provider_worker_background(
            job_id, "polish the mockup", expects_diff=True,
        )

    assert len(calls) == 2
    item = session._swarm_results.get_nowait()
    assert session._swarm_results.empty()
    result = item["result"]
    assert result["applied"] is False
    assert result["error"]
    summary = result.get("summary") or ""
    assert EMPTY_MANAGED_IMPLEMENT_EXHAUSTED in summary
    assert "Do NOT call run_implement again" in summary
    assert result["tokens_in"] == 20
    assert result["tokens_out"] == 6
    finished = session._local_jobs[job_id]
    assert finished["status"] == "failed"
    assert finished["worker_provenance"]["empty_managed_implement_exhausted"] is True



def test_scope_goal_paths_to_worktree_rewrites_live_absolute(tmp_path):
    repo = tmp_path / "freeze"
    repo.mkdir()
    (repo / "app.js").write_text("x\n", encoding="utf-8")
    live = str(repo)
    abs_app = str(repo / "app.js")
    goal = f"Polish the mockup in {abs_app} and keep styles.css"
    scoped = scope_goal_paths_to_worktree(goal, live, "/tmp/managed-wt")
    assert abs_app not in scoped
    assert "app.js" in scoped
    assert "styles.css" in scoped


def test_scope_goal_paths_rewrites_each_live_path_and_no_other(tmp_path):
    live = str(tmp_path / "my app")
    upper, lower = os.path.join(live, "A.js"), os.path.join(live, "a.js")
    assert scope_goal_paths_to_worktree(f"Edit {upper},{lower}.", live) == "Edit ./A.js,./a.js."
    assert scope_goal_paths_to_worktree(f"Look at {live}. Then ({live}{os.sep})", live) == "Look at ./. Then (./)"
    for other in (f"/mnt{lower}", f"/mnté{lower}", f"file://{lower}", f"{live}2/a.js", f"{live}../x", f"{live}.old",
                  f"{live}́/a.js", os.path.join(live, "..", "b.js"), os.path.join(live, "x", "..", "..")):
        assert scope_goal_paths_to_worktree(f"Read {other}, now", live) == f"Read {other}, now"


def test_empty_implement_recovery_skips_guard_exhausted_first_attempt(monkeypatch):
    """Guard/budget exhaustion must not launch a second full recovery attempt,
    but must still annotate empty_managed_implement_exhausted for soft-refuse."""
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)
    job_id = "job_guard_no_recover"
    session._register_local_job(
        job_id, goal="polish mockup", role="implement", engine="native",
    )

    empty = WorkerResult(
        ok=False,
        summary="no changes produced",
        patch="",
        files_changed=[],
        tokens_in=40,
        tokens_out=12,
        tokens_cached=0,
        engine="native",
        model="stub",
        managed_worktree_path="/tmp/managed-wt",
        managed_worktree_mode="managed",
        worktree_diff_empty=True,
        stopped_by_guard_or_budget=True,
    )
    calls: list[str] = []

    def fake_worker(objective, *_args, **_kwargs):
        calls.append(objective)
        return empty

    monkeypatch.setattr(
        "harness.worktree_seed._list_git_status_porcelain_paths",
        lambda _repo: ["app.js"],
    )

    with patch.object(session, "_run_edit_worker_bounded", side_effect=fake_worker):
        session._run_provider_worker_background(
            job_id, "polish the mockup", expects_diff=True,
        )

    assert len(calls) == 1
    assert "[recovery]" not in calls[0]
    item = session._swarm_results.get_nowait()
    result = item["result"]
    summary = result.get("summary") or ""
    assert EMPTY_MANAGED_IMPLEMENT_EXHAUSTED in summary
    assert "Do NOT call run_implement again" in summary
    finished = session._local_jobs[job_id]
    assert finished["worker_provenance"]["empty_implement_recovery"] is False
    assert finished["worker_provenance"]["empty_managed_implement_exhausted"] is True
    assert _worker_stopped_by_guard_or_budget(empty) is True
    assert _empty_implement_recovery_eligible(
        empty,
        expects_diff=True,
        live_dirty_before=["app.js"],
        cancelled=False,
    ) is False


def test_agentic_engine_error_keeps_unapplied_files_without_apply(monkeypatch):
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)
    job_id = "job_agentic_crash"
    session._register_local_job(
        job_id, goal="harden scoring", role="implement", engine="agentic",
    )
    crashed = WorkerResult(
        ok=False,
        error="agentic_error",
        summary=(
            "Agentic engine error: swarm exited with incomplete tasks\n"
            "require_diff: no PATCH artifact\n"
            "unapplied worktree files: src/lib/scoring/report.ts"
        ),
        patch="diff --git a/src/lib/scoring/report.ts b/src/lib/scoring/report.ts\n",
        files_changed=["src/lib/scoring/report.ts"],
        tokens_in=40,
        tokens_out=12,
        engine="agentic",
        model="agentic/openai-codex/gpt-5.6-luna",
        managed_worktree_path="/tmp/managed-wt",
        managed_worktree_mode="managed",
        worktree_diff_empty=False,
    )
    applied = []

    def fake_apply(*_a, **_k):
        applied.append("ran")
        return True, ["src/lib/scoring/report.ts"], "ok"

    session._apply_worker_patch = fake_apply
    monkeypatch.setattr(
        "harness.worktree_seed._list_git_status_porcelain_paths",
        lambda _repo: [],
    )
    with patch.object(session, "_run_edit_worker_bounded", return_value=crashed):
        session._run_provider_worker_background(
            job_id, "harden scoring", expects_diff=True,
        )
    item = session._swarm_results.get_nowait()
    result = item["result"]
    assert result["error"] == "agentic_error"
    assert result["applied"] is False
    assert result["has_patch_art"] is False
    assert result["files"] == ["src/lib/scoring/report.ts"]
    assert "require_diff" in (result["summary"] or "")
    assert "managed" in (result["summary"] or "")
    assert applied == []
    finished = session._local_jobs[job_id]
    assert finished["status"] == "failed"
    assert finished["worker_provenance"]["managed_worktree_mode"] == "managed"
    assert finished["worker_provenance"]["worktree_diff_empty"] is False



def test_cleanup_failed_provenance_is_secondary():
    text = _worker_provenance_text({
        "requested_mode": "implement",
        "managed_worktree_mode": "managed",
        "worktree_diff_empty": False,
        "error": "agentic_orchestrator_failed",
        "cleanup_status": "failed",
        "cleanup_stage": "store",
        "cleanup_error": "store: rmtree denied",
        "live_dirty_paths_before": [],
        "live_dirty_paths_after": [],
    })
    assert text.startswith("[provenance] agentic_orchestrator_failed:")
    assert "Cleanup failed (store)" in text
    assert "rmtree denied" in text


def test_empty_managed_implement_triggers_one_recovery_when_live_dirty(monkeypatch):
    """Empty managed implement + dirty live tree re-invokes the edit engine once."""
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)
    job_id = "job_empty_recover"
    session._register_local_job(
        job_id, goal="polish mockup", role="implement", engine="native",
    )

    empty = WorkerResult(
        ok=False,
        summary="no changes produced",
        patch="",
        files_changed=[],
        tokens_in=10,
        tokens_out=4,
        tokens_cached=0,
        engine="native",
        model="stub",
        managed_worktree_path="/tmp/managed-wt",
        managed_worktree_mode="managed",
        worktree_diff_empty=True,
    )
    recovered = WorkerResult(
        ok=True,
        summary="patched styles",
        patch=(
            "diff --git a/styles.css b/styles.css\n"
            "--- a/styles.css\n"
            "+++ b/styles.css\n"
            "@@ -1 +1,2 @@\n"
            " body{}\n"
            "+html{}\n"
        ),
        files_changed=["styles.css"],
        tokens_in=20,
        tokens_out=8,
        tokens_cached=0,
        engine="native",
        model="stub",
        managed_worktree_path="/tmp/managed-wt",
        managed_worktree_mode="managed",
        worktree_diff_empty=False,
    )
    calls: list[str] = []

    def fake_worker(objective, *_args, **_kwargs):
        calls.append(objective)
        if len(calls) == 1:
            return empty
        return recovered

    monkeypatch.setattr(
        "harness.worktree_seed._list_git_status_porcelain_paths",
        lambda _repo: ["app.js", "index.html", "styles.css"],
    )
    # Avoid mutating a real checkout when the recovered patch is applied.
    session._apply_worker_patch = lambda *_a, **_k: (True, ["styles.css"], "ok")

    with patch.object(session, "_run_edit_worker_bounded", side_effect=fake_worker):
        session._run_provider_worker_background(
            job_id, "polish the mockup", expects_diff=True,
        )

    assert len(calls) == 2
    assert "[recovery]" in calls[1]
    assert "original objective" in calls[1]
    assert "styles.css" not in calls[1]
    item = session._swarm_results.get_nowait()
    assert session._swarm_results.empty()
    result = item["result"]
    assert result["error"] is None
    assert result["applied"] is True
    assert result["files"] == ["styles.css"]
    # Both attempts' tokens roll up onto the same job_id.
    assert result["tokens_in"] == 30
    assert result["tokens_out"] == 12
    assert EMPTY_MANAGED_IMPLEMENT_EXHAUSTED not in (result.get("summary") or "")
    finished = session._local_jobs[job_id]
    assert finished["status"] == "completed"
    assert finished["worker_provenance"]["empty_implement_recovery"] is True
    assert finished["worker_provenance"]["empty_managed_implement_exhausted"] is False
