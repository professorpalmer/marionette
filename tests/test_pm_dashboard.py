"""Stock Puppetmaster dashboard host — reuse runfile, never a second runtime."""

from harness.pm_dashboard import (
    ensure_local_dashboard,
)
from harness.api.dashboard import get_dashboard
from harness.api.jobs import make_job_services



def test_get_dashboard_strips_benign_local_alias(monkeypatch):
    monkeypatch.setattr(
        "harness.api.dashboard.resolve_dashboard_state_dir",
        lambda repo, job_id: "/tmp/pm-state",
    )
    seen = {}

    def _ensure(**kwargs):
        seen.update(kwargs)
        return {
            "ok": True,
            "reused": True,
            "host": "127.0.0.1",
            "port": 8788,
            "url": "http://127.0.0.1:8788/?embed=1",
        }

    monkeypatch.setattr("harness.api.dashboard.ensure_local_dashboard", _ensure)
    svc = make_job_services(cfg=type("Cfg", (), {"repo": "/work/repo"})())
    status, payload = get_dashboard({"job": ["local-swarm-call_1799376"]}, svc)
    assert status == 200
    assert payload["ok"] is True
    assert seen.get("job_id") in (None, "")
    assert "job=" not in payload["embed_url"]



def test_get_dashboard_reports_missing_state_dir(monkeypatch):
    monkeypatch.setattr(
        "harness.api.dashboard.resolve_dashboard_state_dir",
        lambda repo, job_id: None,
    )
    status, payload = get_dashboard({"job": ["job_abcdef012345"]}, make_job_services())
    assert status == 503
    assert payload["error"] == "state_dir_unavailable"


def test_get_dashboard_heals_missing_store(monkeypatch):
    monkeypatch.setattr(
        "harness.api.dashboard.resolve_dashboard_state_dir",
        lambda repo, job_id: None,
    )
    monkeypatch.setattr(
        "harness.cli_job_merge.ensure_workspace_project_store",
        lambda repo: "/tmp/healed-pm-state" if repo == "/work/new-kit" else None,
    )
    monkeypatch.setattr(
        "harness.api.dashboard.ensure_local_dashboard",
        lambda **_k: {
            "ok": True,
            "reused": False,
            "host": "127.0.0.1",
            "port": 8788,
            "url": "http://127.0.0.1:8788/?embed=1",
        },
    )
    svc = make_job_services(cfg=type("Cfg", (), {"repo": "/work/new-kit"})())
    status, payload = get_dashboard({}, svc)
    assert status == 200
    assert payload["ok"] is True


def test_ensure_local_dashboard_reuses_runfile(monkeypatch):
    calls = []

    monkeypatch.setattr(
        "harness.pm_dashboard._reuse_tracked_dashboard",
        lambda *_a, **_k: {
            "ok": True,
            "reused": True,
            "host": "127.0.0.1",
            "port": 8787,
            "pid": 11,
            "state_dir": "/tmp/pm-state",
        },
    )

    def boom(*_a, **_k):
        calls.append("spawn")
        raise AssertionError("must not spawn a second dashboard")

    monkeypatch.setattr("harness.pm_dashboard._spawn_dashboard_cli", boom)
    out = ensure_local_dashboard(state_dir="/tmp/pm-state", job_id="job_abcdef012345")
    assert out["reused"] is True
    assert out["url"] == "http://127.0.0.1:8787/?job=job_abcdef012345&embed=1"
    assert calls == []



def test_dashboard_resolves_harness_store_before_workspace_fallback(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from puppetmaster.store_factory import create_store
    store = create_store('sqlite', tmp_path / 'harness')
    job = store.create_job('dashboard owner')
    monkeypatch.setattr('puppetmaster.state.find_state_dir_for_job', lambda jid: None)
    monkeypatch.setattr('harness.cli_job_merge.resolve_cli_state_dir', lambda repo: str(tmp_path / 'wrong'))
    seen = {}
    def ensure(**kwargs):
        seen.update(kwargs)
        return dict(ok=True, host='127.0.0.1', port=8787)
    monkeypatch.setattr('harness.api.dashboard.ensure_local_dashboard', ensure)
    svc = make_job_services(cfg=SimpleNamespace(repo='/work'),
        get_session=lambda: SimpleNamespace(state=lambda: SimpleNamespace(store=store)))
    status, _ = get_dashboard({'job': [job.id]}, svc)
    assert status == 200
    assert seen['state_dir'] == str(store.root)
    assert seen['job_id'] == job.id



def test_dashboard_full_ref_selects_owner_among_duplicate_job_ids(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from puppetmaster.store_factory import create_store
    primary = create_store('sqlite', tmp_path / 'primary')
    sibling = create_store('sqlite', tmp_path / 'sibling')
    monkeypatch.setattr('puppetmaster.models.new_id', lambda prefix: 'job_duplicate')
    primary.create_job('primary')
    job = sibling.create_job('sibling')
    monkeypatch.setattr('puppetmaster.state.list_project_state_dirs', lambda: [primary.root, sibling.root])
    seen = {}
    def ensure(**kwargs):
        seen.update(kwargs)
        return dict(ok=True, host='127.0.0.1', port=8787)
    monkeypatch.setattr('harness.api.dashboard.ensure_local_dashboard', ensure)
    svc = make_job_services(cfg=SimpleNamespace(repo=str(tmp_path)),
        get_session=lambda: SimpleNamespace(state=lambda: SimpleNamespace(store=primary)))
    query = {key: [str(value)] for key, value in sibling.job_ref(job.id).as_dict().items()}
    status, payload = get_dashboard(query, svc)
    assert status == 200, payload
    assert seen['state_dir'] == str(sibling.root)
    assert seen['job_id'] == job.id
