from types import SimpleNamespace

import pytest
from puppetmaster import models
from puppetmaster.models import Artifact, ArtifactType, Task
from puppetmaster.state import state_identity
from puppetmaster.store_factory import create_store

from harness.api import jobs
from harness.job_scoping import job_label_for_session, stamp_task_payload
from harness.state import DurableState


@pytest.fixture
def stores(tmp_path, monkeypatch):
    repo = str(tmp_path / 'repo')
    monkeypatch.setattr(models, 'new_id', lambda prefix: prefix + '_collision')
    states = []
    for name in ('primary', 'cli'):
        store = create_store('sqlite', tmp_path / name)
        job = store.create_job('goal', label=job_label_for_session('session-a'))
        store.save_task(Task(job_id=job.id, role='test', instruction='test',
            payload=stamp_task_payload({}, session_id='session-a', cwd=repo)))
        state = DurableState.__new__(DurableState)
        state.store = store
        states.append(state)
    primary, cli = states
    cli.store.save_artifact(Artifact(job_id=job.id, task_id='task_collision', type=ArtifactType.GATE,
        created_by='test', payload={'gate': 'test', 'passed': True}, confidence=1, evidence=['test'] ))
    monkeypatch.setattr('harness.cli_job_merge.resolve_cli_state_dir', lambda _: str(cli.store.root))
    monkeypatch.setattr('harness.cli_job_merge.open_cli_durable_state', lambda _: cli)
    svc = jobs.make_job_services(cfg=SimpleNamespace(repo=repo, state_dir=str(primary.store.root)),
        sessions=SimpleNamespace(active='session-a'), get_pilot=lambda: SimpleNamespace(_session_job_ids=[]),
        get_session=lambda: SimpleNamespace(state=lambda: primary))
    qs = {'job_id': [job.id], 'state_id': [state_identity(primary.store.root)],
          'source': ['harness'], 'session_id': ['session-a'], 'repo': [repo]}
    return primary, cli, svc, qs



def test_cli_collision_reads_only_selected_store(stores):
    _, cli, svc, qs = stores
    qs.update(source=['cli'], state_id=[state_identity(cli.store.root)])
    status, data = jobs.get_scoped_artifacts(qs, svc)
    assert status == 200
    assert len(data['artifacts']) == 1
    assert data['artifacts'][0]['headline'] == ''



def test_foreign_task_scope_cannot_read_artifacts(stores):
    primary, _, svc, qs = stores
    task = primary.store.list_tasks(qs['job_id'][0])[0]
    from dataclasses import replace
    primary.store.save_task(replace(task, payload={**task.payload, 'session_id': 'foreign'}))
    primary.store.list_artifacts = lambda _: pytest.fail('foreign read')
    assert jobs.get_scoped_artifacts(qs, svc)[0] == 409



def test_cli_cannot_use_harness_ref(stores):
    _, _, svc, qs = stores
    assert jobs.get_scoped_artifacts({**qs, 'source': ['cli']}, svc)[0] == 409
