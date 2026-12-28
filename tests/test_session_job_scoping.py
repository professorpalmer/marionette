"""Session-scoped job visibility, per-session meters, and model-badge fallback."""
from __future__ import annotations

import json
import os
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace


from harness.job_scoping import (
    cwd_under_repo,
    filter_local_jobs,
    filter_store_jobs_with_tasks,
    job_label_for_session,
    job_repo_cwd,
    resolve_job_model,
    stamp_task_payload,
)
from harness.server import _job_swarm_accounting
from harness.sessions import SessionStore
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


def _routing(task_id: str, model_id: str, cost: float = 0.05):
    return Artifact(
        job_id="job-1",
        task_id=task_id,
        type=ArtifactType.ROUTING,
        created_by="router",
        payload={"model_id": model_id, "estimated_cost_usd": cost},
        confidence=0.9,
        evidence=[],
    )


def _verification(task_id: str, model: str, tin: int, tout: int):
    return Artifact(
        job_id="job-1",
        task_id=task_id,
        type=ArtifactType.VERIFICATION,
        created_by="worker",
        payload={"model": model, "tokens_in": tin, "tokens_out": tout},
        confidence=0.9,
        evidence=[],
    )



def test_registered_local_job_visible_without_session_stamp():
    rows = [
        {"id": "local-heal", "status": "running"},
    ]
    visible = filter_local_jobs(
        rows,
        active_session_id="sess-b",
        repo_root="/work/b",
        registered_job_ids=["local-heal"],
    )
    assert [j["id"] for j in visible] == ["local-heal"]
    assert visible[0]["session_id"] == "sess-b"



def test_filter_store_jobs_keeps_pre_origin_harness_session(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    store = create_store("sqlite", str(tmp_path / "state"))
    job = store.create_job("legacy sess", label=json.dumps({"session_id": "sess-a"}))
    task = Task(
        job_id=job.id,
        role="implement",
        instruction="do work",
        adapter="agentic",
        payload={"cwd": str(repo), "session_id": "sess-a"},
    )
    store.save_task(task)
    rows = [{"id": job.id, "goal": "legacy sess", "status": "complete"}]
    visible = filter_store_jobs_with_tasks(rows, store, active_session_id="sess-b", repo_root=str(repo))[0]
    assert [j["id"] for j in visible] == [job.id]
    assert visible[0]["session_id"] == "sess-a"



def test_session_meta_meter_accumulation(tmp_path):
    path = tmp_path / "harness_sessions.json"
    store = SessionStore(str(path))
    created = store.create(title="Meter test", repo="/repo", branch="main")
    sid = created["id"]

    store.accumulate_meters(sid, input_tokens=100, output_tokens=40, cache_read_tokens=10, estimated_cost_usd=0.25)
    store.accumulate_meters(sid, input_tokens=50, output_tokens=10, estimated_cost_usd=0.05)

    listed = store.list()
    row = next(s for s in listed if s["id"] == sid)
    assert row["input_tokens"] == 150
    assert row["output_tokens"] == 50
    assert row["cache_read_tokens"] == 10
    assert abs(row["estimated_cost_usd"] - 0.30) < 1e-9


def test_resolve_job_model_prefers_routing_then_task_then_adapter():
    arts = [_routing("t1", "router-model")]
    tasks = [SimpleNamespace(payload={"cwd": "/repo", "model": "task-model"})]
    assert resolve_job_model(arts, tasks, "agentic") == "router-model"

    assert resolve_job_model([], tasks, "agentic") == "task-model"
    assert resolve_job_model([], [], "agentic") == "agentic"


def test_resolve_job_model_prefers_fallback_over_initial_router():
    """Failed first pick must not badge the job; final fallback wins."""
    arts = [
        Artifact(
            job_id="job-1",
            task_id="t1",
            type=ArtifactType.ROUTING,
            created_by="router",
            payload={"model_id": "cursor/gpt-5-4", "estimated_cost_usd": 0.0},
            confidence=0.9,
            evidence=[],
        ),
        Artifact(
            job_id="job-1",
            task_id="t1",
            type=ArtifactType.ROUTING,
            created_by="router-fallback",
            payload={"model_id": "agentic/z-ai/glm-5.2", "estimated_cost_usd": 0.0048},
            confidence=0.9,
            evidence=[],
        ),
    ]
    assert resolve_job_model(arts, [], "cursor") == "agentic/z-ai/glm-5.2"


def test_job_swarm_accounting_uses_verification_when_no_routing():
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
    arts = [_verification("t1", "worker-model", 100_000, 20_000)]
    tokens, cost = _job_swarm_accounting(arts, registry)
    assert tokens == 120_000
    assert abs(cost - 0.14) < 1e-6


def test_cwd_under_repo_longest_prefix():
    assert cwd_under_repo("/work/a/sub", "/work/a")
    assert not cwd_under_repo("/work/b", "/work/a")
    assert job_repo_cwd([
        SimpleNamespace(payload={"cwd": "/work/a"}),
        SimpleNamespace(payload={"cwd": "/work/a/deep/nested"}),
    ]) == os.path.normcase(os.path.abspath("/work/a/deep/nested"))
    assert job_repo_cwd([
        {"payload": {"cwd": "/work/a"}},
        {"payload": {"cwd": "/work/a/deep/nested"}},
    ]) == os.path.normcase(os.path.abspath("/work/a/deep/nested"))



def _api_server(tmp_state_dir):
    import harness.server as srv

    srv._session.state_dir = tmp_state_dir
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _api_get(port, path, token):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"X-Harness-Token": token},
        method="GET",
    )
    return urllib.request.urlopen(req, timeout=10)


def _seed_two_repo_jobs(tmp_path):
    """Marionette-stamped jobs under two repo roots plus an unstamped leftover."""
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    store = create_store("sqlite", str(tmp_path / "state"))

    job_a = store.create_job("job in repo a", label=job_label_for_session("sess-a"))
    _save_task(store, job_a.id, str(repo_a), session_id="sess-a")

    job_b = store.create_job("job in repo b", label=job_label_for_session("sess-b"))
    _save_task(store, job_b.id, str(repo_b), session_id="sess-b")

    legacy = store.create_job("legacy leftover")
    _save_task(store, legacy.id, str(repo_a))

    return store, str(repo_a), str(repo_b), job_a.id, job_b.id, legacy.id



def test_api_swarm_live_lists_owned_jobs_not_cwd_scope(tmp_path, monkeypatch):
    store, repo_a, repo_b, job_a_id, job_b_id, legacy_id = _seed_two_repo_jobs(tmp_path)
    try:
        httpd, port, srv = _api_server(str(tmp_path / "state"))
        try:
            monkeypatch.setattr(srv, "_jobs_snapshot", lambda: [
                {"id": job_a_id, "goal": "job in repo a", "status": "complete", "adapter": "agentic"},
                {"id": job_b_id, "goal": "job in repo b", "status": "complete", "adapter": "agentic"},
                {"id": legacy_id, "goal": "legacy leftover", "status": "complete", "adapter": "agentic"},
            ])
            monkeypatch.setattr(srv._session, "state", lambda: SimpleNamespace(
                store=store,
                format_artifacts=lambda arts: [],
                job_artifacts=lambda jid: [],
            ))
            monkeypatch.setattr(srv, "_swarm_registry", lambda: [])
            monkeypatch.setattr(srv, "_job_swarm_accounting", lambda arts, registry: (0, 0.0))
            monkeypatch.setattr(srv._pilot, "live_local_jobs", lambda: [])
            srv._cfg.repo = repo_b

            scoped_a = urllib.parse.quote(repo_a, safe="")
            data = json.loads(
                _api_get(port, f"/api/swarm/live?repo={scoped_a}", srv._TOKEN).read().decode()
            )
            ids = {j["id"] for j in data["jobs"]}
            assert job_a_id in ids
            assert job_b_id in ids
            assert legacy_id not in ids
        finally:
            httpd.shutdown()
    finally:
        pass


def test_api_jobs_and_swarm_live_keep_registered_legacy_job(tmp_path, monkeypatch):
    store, repo_a, _repo_b, _job_a_id, _job_b_id, legacy_id = _seed_two_repo_jobs(tmp_path)
    httpd, port, srv = _api_server(str(tmp_path / "state"))
    try:
        monkeypatch.setattr(srv, "_jobs_snapshot", lambda: [
            {"id": legacy_id, "goal": "legacy leftover", "status": "running", "adapter": "agentic"},
        ])
        monkeypatch.setattr(srv._session, "state", lambda: SimpleNamespace(
            store=store,
            format_artifacts=lambda arts: [],
            job_artifacts=lambda jid: [],
        ))
        monkeypatch.setattr(srv, "_swarm_registry", lambda: [])
        monkeypatch.setattr(srv, "_job_swarm_accounting", lambda arts, registry: (0, 0.0))
        monkeypatch.setattr(srv._pilot, "live_local_jobs", lambda: [])
        monkeypatch.setattr(srv._pilot, "_session_job_ids", [legacy_id], raising=False)
        srv._cfg.repo = repo_a
        srv._sessions._active = "sess-live"

        jobs = json.loads(_api_get(port, "/api/jobs", srv._TOKEN).read().decode())
        assert {j["id"] for j in jobs} == {legacy_id}
        assert all(j.get("session_id") == "sess-live" for j in jobs)

        live = json.loads(_api_get(port, "/api/swarm/live", srv._TOKEN).read().decode())
        assert {j["id"] for j in live["jobs"]} == {legacy_id}
        assert all(j.get("session_id") == "sess-live" for j in live["jobs"])
    finally:
        httpd.shutdown()
