"""CLI Puppetmaster job merge into harness job views."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.cli_job_merge import (
    mark_marionette_host_scratch,
    merge_scoped_cli_jobs,
    resolve_cli_state_dir,
)
from harness.job_scoping import (
    stamp_task_payload,
)
from harness.server import _job_swarm_accounting, _scoped_jobs_snapshot
from puppetmaster.models import Artifact, ArtifactType, Task
from puppetmaster.store_factory import create_store


def _save_task(store, job_id: str, cwd: str, session_id: str = "", model: str = ""):
    payload = stamp_task_payload({"cwd": cwd}, session_id=session_id, cwd=cwd)
    if model:
        payload["model"] = model
    task = Task(
        job_id=job_id,
        role="implement",
        instruction="do work",
        adapter="agentic",
        payload=payload,
    )
    store.save_task(task)
    return task


def _verification(job_id: str, task_id: str, model: str, tin: int, tout: int):
    return Artifact(
        job_id=job_id,
        task_id=task_id,
        type=ArtifactType.VERIFICATION,
        created_by="worker",
        payload={
            "model": model,
            "tokens_in": tin,
            "tokens_out": tout,
            "check": "usage",
            "result": "ok",
        },
        confidence=0.9,
        evidence=["usage"],
    )


def _seed_cli_store(tmp_path, repo_root: str, goal: str = "cli goal"):
    cli_dir = tmp_path / "cli-state"
    store = create_store("sqlite", str(cli_dir))
    job = store.create_job(goal)
    _save_task(store, job.id, repo_root, model="worker-model")
    store.save_artifact(_verification(job.id, "t-cli", "worker-model", 50_000, 10_000))
    return store, str(cli_dir), job.id



def test_one_store_seen_as_harness_and_cli_lists_each_job_once(tmp_path, monkeypatch):
    """Harness and workspace CLI state can be one directory: one job, one row.

    Economics summed this job twice (2 jobs, 6 tasks, double savings).
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    shared_dir = tmp_path / "shared-state"
    harness_store = create_store("sqlite", str(shared_dir))
    job = harness_store.create_job("one swarm")
    _save_task(harness_store, job.id, str(repo))

    class _SameDirCliState:
        store = create_store("sqlite", str(shared_dir))

        def list_jobs(self):
            return [{"id": job.id, "goal": "one swarm", "status": "complete", "adapter": "agentic"}]

    monkeypatch.setattr(
        "harness.cli_job_merge.open_cli_durable_state",
        lambda workspace_root="": _SameDirCliState(),
    )
    monkeypatch.setattr(
        "harness.job_scoping.filter_store_jobs_with_tasks",
        lambda rows, store, **kwargs: (rows, {}),
    )
    monkeypatch.setattr(
        "harness.cli_job_merge.merge_running_cli_jobs_all_projects",
        lambda **kwargs: [],
    )

    merged, _, _ = merge_scoped_cli_jobs(
        [{"id": job.id, "goal": "one swarm", "status": "complete", "adapter": "agentic"}],
        harness_store=harness_store,
        active_session_id="sess-x",
        repo_root=str(repo),
        workspace_root=str(repo),
    )
    assert [(row["id"], row["source"]) for row in merged] == [(job.id, "harness")]



def test_resolve_cli_state_dir_honors_non_scratch_env(tmp_path, monkeypatch):
    override = tmp_path / "operator-store"
    override.mkdir()
    (override / "state.sqlite3").write_bytes(b"x")
    monkeypatch.setenv("PUPPETMASTER_STATE_DIR", str(override))
    got = resolve_cli_state_dir(str(tmp_path / "unused"))
    assert Path(got).resolve() == override.resolve()



def test_foreign_candidates_skip_host_scratch(tmp_path, monkeypatch):
    from harness.cli_job_merge import _foreign_state_dir_candidates

    scratch = tmp_path / "pmh-edit-foreign"
    durable = tmp_path / "durable-ok"
    scratch.mkdir()
    durable.mkdir()
    (scratch / "state.sqlite3").write_bytes(b"")
    (durable / "state.sqlite3").write_bytes(b"")
    mark_marionette_host_scratch(scratch)
    monkeypatch.setattr(
        "puppetmaster.state.list_project_state_dirs",
        lambda: [scratch, durable],
    )
    got = _foreign_state_dir_candidates("", max_opens=8, max_age_s=48 * 3600)
    assert not any("pmh-edit" in p for p in got)
    assert any("durable-ok" in p for p in got)



def test_accounting_fields_from_cli_fixture_store(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    cli_store, _cli_dir, cli_job_id = _seed_cli_store(tmp_path, str(repo))

    registry = [
        SimpleNamespace(
            id="worker-model",
            adapter_model_name="worker-model",
            input_per_mtok_usd=1.0,
            output_per_mtok_usd=2.0,
            billing="metered",
            marginal_cost_usd=lambda tin, tout: (tin / 1_000_000.0) + (tout / 1_000_000.0) * 2.0,
            estimate_cost_usd=lambda tin, tout: (tin / 1_000_000.0) + (tout / 1_000_000.0) * 2.0,
        )
    ]
    raw_arts = cli_store.list_artifacts(cli_job_id)
    tokens, cost = _job_swarm_accounting(raw_arts, registry)
    assert tokens == 60_000
    assert abs(cost - 0.07) < 1e-6



@pytest.fixture
def scoped_server(monkeypatch):
    """Point the server globals at one repo and store. Monkeypatch restores them."""
    import harness.server as srv

    def apply(repo, harness_store, cli_dir=None, active_session="sess-live", jobs=()):
        monkeypatch.setattr(srv, "_jobs_snapshot", lambda: list(jobs))
        monkeypatch.setattr(srv._session, "state", lambda: SimpleNamespace(store=harness_store))
        if cli_dir is not None:
            monkeypatch.setattr(
                "harness.cli_job_merge.resolve_cli_state_dir",
                lambda workspace_root="": str(cli_dir),
            )
        monkeypatch.setattr(
            "harness.cli_job_merge.merge_running_cli_jobs_all_projects",
            lambda **kwargs: [],
        )
        monkeypatch.setattr(srv._cfg, "repo", str(repo))
        monkeypatch.setattr(srv._sessions, "_active", active_session)
        monkeypatch.setattr(srv._pilot, "harness_session_id", active_session, raising=False)
        return srv

    return apply


def _save_unstamped_external_task(store, job_id: str, cwd: str):
    """Plain cwd-only task — external Cursor MCP with no Marionette stamp."""
    task = Task(
        job_id=job_id,
        role="implement",
        instruction="do work",
        adapter="agentic",
        payload={"cwd": cwd},
    )
    store.save_task(task)
    return task


def _seed_unstamped_cli_store(tmp_path, repo_root: str, goal: str = "external cli"):
    cli_dir = tmp_path / "cli-external"
    store = create_store("sqlite", str(cli_dir))
    job = store.create_job(goal)
    _save_unstamped_external_task(store, job.id, repo_root)
    store.save_artifact(_verification(job.id, "t-ext", "worker-model", 50_000, 10_000))
    return store, str(cli_dir), job.id


def test_scoped_jobs_snapshot_unstamped_external_cli_absent(tmp_path, monkeypatch, scoped_server):
    """External Cursor MCP row (cwd only) must not appear on Marionette surfaces."""
    repo = tmp_path / "repo"
    repo.mkdir()
    harness_dir = tmp_path / "harness-state"
    harness_store = create_store("sqlite", str(harness_dir))
    _cli_store, cli_dir, cli_job_id = _seed_unstamped_cli_store(tmp_path, str(repo))

    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-test")
    monkeypatch.setenv("HARNESS_CLI_COST_MERGE", "1")
    scoped_server(repo, harness_store, cli_dir=cli_dir)

    rows = _scoped_jobs_snapshot(repo_root=str(repo))
    cli_rows = [r for r in rows if r.get("id") == cli_job_id]
    assert cli_rows == []


def test_scoped_jobs_snapshot_task_only_marionette_stamp_owned(tmp_path, monkeypatch, scoped_server):
    """Task payload stamps alone can own CLI economics when merge opt-in is on."""
    repo = tmp_path / "repo"
    repo.mkdir()
    harness_dir = tmp_path / "harness-state"
    harness_store = create_store("sqlite", str(harness_dir))
    cli_dir = tmp_path / "cli-task-stamp"
    cli_store = create_store("sqlite", str(cli_dir))
    job = cli_store.create_job("stamped via task")
    payload = stamp_task_payload(
        {"cwd": str(repo)},
        session_id="sess-live",
        origin="marionette",
        app_run_id="run-test",
    )
    cli_store.save_task(Task(
        job_id=job.id,
        role="implement",
        instruction="do work",
        adapter="agentic",
        payload=payload,
    ))

    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-test")
    monkeypatch.setenv("HARNESS_CLI_COST_MERGE", "1")
    scoped_server(repo, harness_store, cli_dir=cli_dir)

    rows = _scoped_jobs_snapshot(repo_root=str(repo))
    cli_rows = [r for r in rows if r.get("id") == job.id]
    assert len(cli_rows) == 1
    assert cli_rows[0]["accounting_owned"] is True
    assert cli_rows[0]["session_id"] == "sess-live"
