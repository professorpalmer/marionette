"""Read-model projection for local jobs at /api/swarm/live merge boundary."""
from __future__ import annotations


import json
import shutil
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace


from harness.local_job_swarm_view import (
    merge_local_jobs_into_swarm_live,
    project_local_job_for_swarm_live,
)
from puppetmaster.models import Task
from puppetmaster.store_factory import create_store


_STORE_LIVE_KEYS = frozenset({
    "id",
    "goal",
    "status",
    "role",
    "adapter",
    "model",
    "created_at",
    "task_count",
    "tokens",
    "est_cost_usd",
    "cost_provenance",
    "estimated",
    "tokens_in",
    "tokens_cached",
    "routing_saved_usd",
    "routing_savings_basis",
    "routing_tokens_compared",
    "routing_savings_counted",
    "delegation_saved_usd",
    "delegation_savings_basis",
    "delegation_tokens_compared",
    "delegation_savings_counted",
    "cache_saved_usd",
    "artifacts",
    "artifacts_complete",
    "tasks",
    "source",
})


def _sample_local_job(**overrides) -> dict:
    base = {
        "id": "local-abc",
        "goal": "edit files",
        "status": "running",
        "role": "implement",
        "adapter": "agentic",
        "model": "agentic/cheap-model",
        "session_id": "sess-1",
        "cwd": "/tmp/repo",
        "created_at": 1_700_000_000.0,
        "updated_at": 1_700_000_010.0,
        "task_count": 1,
        "tokens": 0,
        "est_cost_usd": 0.01,
        "routing_saved_usd": 0.04,
        "routing_savings_basis": "estimated",
        "artifacts": [{
            "type": "ROUTING",
            "headline": "Routed to cheap-model",
            "policy": "balanced",
            "est_cost_usd": 0.01,
        }],
        "tasks": [{
            "id": "local-abc-w0",
            "role": "implement (agentic)",
            "instruction": "edit files",
            "status": "running",
            "adapter": "agentic",
        }],
        "actions": [{
            "action_id": "a1",
            "kind": "read_file",
            "status": "running",
        }],
    }
    base.update(overrides)
    return base



def test_merge_replaces_placeholder_by_exact_dispatch_identity():
    store = [{
        "id": "job_durable",
        "goal": "Durable PM goal may be normalized",
        "status": "running",
        "dispatch_id": "call_abc",
        "created_at": "2030-01-01T00:00:00+00:00",
    }]
    local = [_sample_local_job(
        id="local-swarm-call_abc",
        goal="Original pilot goal",
        created_at=1_700_000_000.0,
    )]

    merged = merge_local_jobs_into_swarm_live(store, local)

    assert [job["id"] for job in merged] == ["job_durable"]



def test_merge_drops_store_row_owned_by_host_local_dispatch():
    """Scratch/hashed Orchestrator rows stamped dispatch_id=<local-*> stay hidden."""
    store = [{
        "id": "job_scratch",
        "goal": "same implement goal",
        "status": "running",
        "source": "cli",
        "dispatch_id": "local-e0d790a9",
    }]
    local = [_sample_local_job(
        id="local-e0d790a9",
        goal="same implement goal",
        model="",
    )]
    merged = merge_local_jobs_into_swarm_live(store, local)
    assert [job["id"] for job in merged] == ["local-e0d790a9"]



def test_terminal_parent_reconciles_nonterminal_child_tasks():
    """Authoritative /api/swarm/live projection normalizes stale pending children."""
    job = _sample_local_job(
        id="local-wave-done",
        status="completed",
        tasks=[
            {"id": "w1", "role": "explore", "instruction": "a", "status": "complete", "adapter": "x"},
            {"id": "w2", "role": "review", "instruction": "b", "status": "pending", "adapter": "x"},
            {"id": "w3", "role": "audit", "instruction": "c", "status": "", "adapter": "x"},
            {"id": "w4", "role": "map", "instruction": "d", "status": "running", "adapter": "x"},
            {"id": "w5", "role": "tests", "instruction": "e", "status": "pending", "adapter": "x"},
        ],
        task_count=5,
    )
    row = project_local_job_for_swarm_live(job)
    assert [t["status"] for t in row["tasks"]] == [
        "complete", "completed", "completed", "completed", "completed",
    ]

    with_receipt = _sample_local_job(
        id="local-wave-receipt",
        status="completed",
        tasks=[
            {"id": "w1", "role": "explore", "instruction": "a", "status": "pending", "adapter": "x"},
            {"id": "w2", "role": "review", "instruction": "b", "status": "pending", "adapter": "x"},
        ],
        terminal_receipt={
            "status": "completed",
            "children": [
                {"id": "w1", "status": "completed"},
                {"id": "w2", "status": "failed"},
            ],
        },
    )
    row2 = project_local_job_for_swarm_live(with_receipt)
    assert [t["status"] for t in row2["tasks"]] == ["completed", "failed"]
    assert isinstance(row2.get("terminal_receipt"), dict)



def _server(tmp_state_dir):
    import harness.server as srv

    srv._boot_usage_reset_for_tests()
    srv._session.state_dir = tmp_state_dir
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers=headers or {},
        method="GET",
    )
    return urllib.request.urlopen(req, timeout=10)


def test_swarm_live_merge_uses_projected_local_shape(monkeypatch):
    tmp_dir = tempfile.mkdtemp()
    try:
        httpd, port, srv = _server(tmp_dir)
        try:
            headers = {"X-Harness-Token": srv._TOKEN}
            workspace = str(tmp_dir)
            srv._cfg.repo = workspace
            if not srv._sessions.active:
                srv._sessions.create(
                    "mapper test", repo=workspace, workspace_root=workspace,
                )
            srv._sync_pilot_session_id()
            monkeypatch.setattr(
                "harness.local_job_routing.preview_agentic_route",
                lambda goal, role="implement": {
                    "model_id": "cheap",
                    "est_cost_usd": 0.01,
                    "routing_saved_usd": 0.03,
                    "routing_savings_basis": "estimated",
                    "artifact": {
                        "type": "ROUTING",
                        "headline": "Routed to cheap",
                        "policy": "balanced",
                        "est_cost_usd": 0.01,
                    },
                },
            )
            srv._pilot._register_local_job(
                "local-mapper",
                "Build mapper",
                cwd=workspace,
                engine="agentic",
                model="",
            )
            data = json.loads(
                _get(port, "/api/swarm/live", headers=headers).read().decode()
            )

            live = [j for j in data["jobs"] if j.get("id") == "local-mapper"]
            assert len(live) == 1
            job = live[0]
            assert _STORE_LIVE_KEYS.issubset(job.keys())
            assert job["artifacts_complete"] is False
            assert job["routing_savings_basis"] == "estimated"
            assert job["routing_savings_counted"] is True
            assert job["source"] == "harness"
        finally:
            httpd.shutdown()
            srv._pilot._local_jobs.clear()
    finally:
        shutil.rmtree(tmp_dir)



def test_swarm_live_session_savings_exclude_external_cli_jobs(tmp_path, monkeypatch):
    """Unstamped CLI rows stay off Marionette live and do not inflate session savings."""
    repo = tmp_path / "repo"
    repo.mkdir()
    harness_dir = tmp_path / "harness-state"
    harness_store = create_store("sqlite", str(harness_dir))
    cli_dir = tmp_path / "cli-external"
    cli_store = create_store("sqlite", str(cli_dir))
    cli_job = cli_store.create_job("external swarm")
    cli_store.save_task(Task(
        job_id=cli_job.id,
        role="implement",
        instruction="do work",
        adapter="agentic",
        payload={"cwd": str(repo)},
    ))

    httpd, port, srv = _server(str(harness_dir))
    try:
        monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-test")
        monkeypatch.delenv("HARNESS_CLI_COST_MERGE", raising=False)
        monkeypatch.setattr(srv, "_jobs_snapshot", lambda: [])
        monkeypatch.setattr(srv._session, "state", lambda: SimpleNamespace(
            store=harness_store,
            format_artifacts=lambda arts: [],
            job_artifacts=lambda jid: [],
        ))
        monkeypatch.setattr(
            "harness.cli_job_merge.resolve_cli_state_dir",
            lambda workspace_root="": str(cli_dir),
        )
        monkeypatch.setattr(
            "harness.cli_job_merge.merge_running_cli_jobs_all_projects",
            lambda **kwargs: [],
        )
        monkeypatch.setattr(srv, "_swarm_registry", lambda: [])
        monkeypatch.setattr(srv._pilot, "live_local_jobs", lambda: [])
        srv._cfg.repo = str(repo)
        srv._sessions._active = "sess-live"
        srv._pilot.harness_session_id = "sess-live"

        scoped = urllib.parse.quote(str(repo), safe="")
        data = json.loads(
            _get(port, f"/api/swarm/live?repo={scoped}", {"X-Harness-Token": srv._TOKEN}).read().decode()
        )
        cli_rows = [j for j in data["jobs"] if j.get("id") == cli_job.id]
        assert cli_rows == []
        assert data["session"]["routing_saved_usd"] == 0.0
    finally:
        httpd.shutdown()



def test_canonical_terminal_workers_settle_local_wrapper_monotonically(tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from puppetmaster.models import TaskStatus, JobStatus
    pilot = ConversationalSession(HarnessConfig(driver='stub-oracle-v2', state_dir=str(tmp_path / 'state')))
    pilot.harness_session_id = 'session-terminal'
    store = create_store('sqlite', tmp_path / 'state')
    job = store.create_job('all terminal', origin='marionette', session_id=pilot.harness_session_id)
    store.update_job_status(job.id, JobStatus.RUNNING)
    tasks = [Task(job_id=job.id, role='worker', instruction='terminal', status=TaskStatus.COMPLETE) for _ in range(3)]
    for task in tasks:
        store.save_task(task)
    alias = 'local-swarm-terminal'
    pilot._register_local_job(alias, 'all terminal', cwd=str(tmp_path), dispatch_id='dispatch-terminal', skip_routing_preview=True)
    pilot._associate_local_job_with_pm(alias, dict(source='harness', job_ref=store.job_ref(job.id).as_dict(),
        session_id=pilot.harness_session_id, dispatch_id='dispatch-terminal'))
    assert pilot.get_local_job(alias).get('canonical')
    assert pilot.live_local_jobs()[0]['status'] == 'completed'
    from dataclasses import replace
    store.save_task(replace(tasks[0], status=TaskStatus.RUNNING))
    assert pilot.live_local_jobs()[0]['status'] == 'completed'
