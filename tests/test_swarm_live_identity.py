from dataclasses import asdict
from types import SimpleNamespace

import pytest
from puppetmaster import models
from puppetmaster.models import Artifact, ArtifactType, Task
from puppetmaster.store_factory import create_store

from harness.api.jobs import get_swarm_live, make_job_services
from harness.job_scoping import job_label_for_session, stamp_task_payload
from harness.state import DurableState


@pytest.fixture
def collision(tmp_path, monkeypatch, request):
    monkeypatch.setattr(models, 'new_id', lambda prefix: prefix + '_collision')
    monkeypatch.setenv('HARNESS_APP_RUN_ID', 'run-current')
    monkeypatch.setenv('HARNESS_CLI_COST_MERGE', '1')
    states = []
    for n, name in enumerate(('primary', 'cli', 'foreign'), 1):
        store = create_store('sqlite', tmp_path / name)
        job = store.create_job(name, label=job_label_for_session('session-a', app_run_id='run-current'))
        store.update_job_status(job.id, 'running')
        task = Task(id='task-' + name, job_id=job.id, role=name, instruction=name,
                    payload=stamp_task_payload({'model': name}, session_id='session-a', cwd=str(tmp_path)))
        store.save_task(task)
        for kind, payload in ((ArtifactType.FINDING, {'claim': name, 'validation_fingerprint': name}),
                              (ArtifactType.VERIFICATION, {'check': 'usage', 'result': 'ok', 'model': name,
                               'tokens_in': n * 100, 'tokens_out': n * 10})):
            if name == getattr(request, "param", None):
                continue
            store.save_artifact(Artifact(id='artifact-' + kind.value, job_id=job.id, task_id=task.id,
                type=kind, created_by=name, payload=payload, confidence=1, evidence=[name]))
        state = DurableState.__new__(DurableState)
        state.store = store
        states.append(state)
    monkeypatch.setattr('harness.cli_job_merge.resolve_cli_state_dir', lambda _: str(states[1].store.root))
    monkeypatch.setattr('harness.cli_job_merge.open_cli_durable_state', lambda _: states[1])
    monkeypatch.setattr('harness.cli_job_merge._foreign_state_dir_candidates', lambda _: [str(states[2].store.root)])
    return states


def live(states, rows=None, cli_available=True):
    from harness.api.swarm_cost import _job_swarm_accounting, _task_swarm_accounting
    if rows is None:
        rows = [{**asdict(s.store.get_job('job_collision')), 'source': 'harness' if i == 0 else 'cli',
                 'cli_state_dir': str(s.store.root) if i else '', 'accounting_owned': True}
                for i, s in enumerate(states)]
    svc = make_job_services(cfg=SimpleNamespace(repo='', driver='test'),
        sessions=SimpleNamespace(active='session-a'),
        get_session=lambda: SimpleNamespace(state=lambda: states[0]),
        get_pilot=lambda: SimpleNamespace(_session_job_ids=[], live_local_jobs=lambda: []),
        scoped_jobs_with_stores=lambda **_: (rows, states[0].store, states[1].store if cli_available else None),
        swarm_registry=lambda: [SimpleNamespace(id=name, adapter_model_name=name, input_per_mtok_usd=1.0,
            output_per_mtok_usd=2.0, billing='metered',
            marginal_cost_usd=lambda tin, tout: (tin + 2 * tout) / 1_000_000,
            estimate_cost_usd=lambda tin, tout: (tin + 2 * tout) / 1_000_000)
                                for name in ('primary', 'cli', 'foreign')],
        slim_swarm_list_artifacts=lambda arts, _: [asdict(a) for a in arts],
        job_swarm_accounting=_job_swarm_accounting, task_swarm_accounting=_task_swarm_accounting)
    status, result = get_swarm_live(None, svc)
    assert status == 200
    return result['jobs']



def test_scoped_snapshot_preserves_store_tasks_and_live_identity(collision, monkeypatch):
    from harness.api import cost
    monkeypatch.setenv('HARNESS_CLI_CROSS_PROJECT', '1')
    primary = collision[0].store
    monkeypatch.setattr(cost, '_jobs_snapshot', lambda: [asdict(primary.get_job('job_collision'))])
    monkeypatch.setattr(cost, '_session', lambda: SimpleNamespace(state=lambda: collision[0]))
    monkeypatch.setattr(cost, '_cfg', lambda: SimpleNamespace(repo=''))
    monkeypatch.setattr(cost, '_sessions', lambda: SimpleNamespace(active='session-a'))
    monkeypatch.setattr(cost, '_pilot', lambda: SimpleNamespace(_session_job_ids=['job_collision']))
    rows, _, _ = cost._scoped_jobs_with_stores()
    assert len(rows) == 3
    assert all(row['accounting_owned'] for row in rows)
    assert [r['tokens'] for r in live(collision, rows=rows)] == [110, 220, 330]
