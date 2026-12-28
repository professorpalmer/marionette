"""Accounting isolation: visibility vs Marionette-owned economic attribution."""
from __future__ import annotations

from types import SimpleNamespace

from harness.job_scoping import (
    annotate_job_accounting,
    apply_job_economics_policy,
    cli_cost_merge_enabled,
    job_label_for_session,
    resolve_job_accounting,
    stamp_task_payload,
)
from harness.server import _job_swarm_accounting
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



def test_cli_job_owned_only_with_merge_and_marionette_stamp(monkeypatch):
    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-abc")
    monkeypatch.setenv("HARNESS_CLI_COST_MERGE", "1")
    assert cli_cost_merge_enabled()
    label = job_label_for_session("sess-a")
    acct = resolve_job_accounting(
        job={"id": "cli-1", "source": "cli", "label": label},
        active_session_id="sess-a",
    )
    assert acct["accounting_owned"] is True



def test_cli_job_not_owned_when_app_run_id_mismatch(monkeypatch):
    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-current")
    monkeypatch.setenv("HARNESS_CLI_COST_MERGE", "1")
    label = job_label_for_session("sess-a", app_run_id="run-stale")
    acct = resolve_job_accounting(
        job={"id": "cli-1", "source": "cli", "label": label},
        active_session_id="sess-a",
        cli_cost_merge=True,
    )
    assert acct["accounting_owned"] is False



def _seed_cli_store(tmp_path, repo_root: str):
    cli_dir = tmp_path / "cli-state"
    store = create_store("sqlite", str(cli_dir))
    job = store.create_job("cli goal")
    _save_task(store, job.id, repo_root, model="worker-model")
    store.save_artifact(_verification(job.id, "t-cli", "worker-model", 50_000, 10_000))
    return store, str(cli_dir), job.id



def test_accounting_fields_from_cli_fixture_store(tmp_path):
    """Raw artifact accounting still prices CLI store rows (low-level helper)."""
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

    tagged = annotate_job_accounting(
        {"id": cli_job_id, "source": "cli"},
        active_session_id="sess-a",
    )
    stripped = apply_job_economics_policy({**tagged, "tokens": tokens, "est_cost_usd": cost})
    assert stripped["tokens"] == 0
    assert stripped["est_cost_usd"] == 0
