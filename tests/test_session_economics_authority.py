from dataclasses import asdict
from types import SimpleNamespace

import pytest
from puppetmaster.models import Artifact, ArtifactType, Task
from puppetmaster.store_factory import create_store


from harness.api import usage_meters
from harness.api.usage import get_usage
from harness.sessions import SessionStore
from test_api_usage_peel import _svc


@pytest.fixture
def economics(tmp_path, monkeypatch):
    sessions = SessionStore(str(tmp_path / 'sessions.json'))
    sid = sessions.create()['id']
    sessions.accumulate_meters(sid, input_tokens=1000, output_tokens=200,
                              cache_read_tokens=400, nominal_cost_usd=2,
                              billing='plan', value_complete=True)
    monkeypatch.setattr(usage_meters, '_sessions', lambda: sessions)
    store = create_store('sqlite', tmp_path / 'jobs')
    svc, _ = _svc(pilot=SimpleNamespace(harness_session_id=sid))
    svc.active_session_total = usage_meters._active_session_total
    svc.active_session_id = lambda: sid
    rows = []
    svc.scoped_jobs_with_stores = lambda **_: (rows, store, None)
    svc.swarm_registry = lambda: [SimpleNamespace(
        id='model', adapter_model_name='model', billing='api',
        input_per_mtok_usd=1., output_per_mtok_usd=2.,
        estimate_cost_usd=lambda tin, tout: (tin + 2 * tout) / 1e6)]

    def add(billing='plan', provider=0, model='model', replay=False):
        job = store.create_job('worker', origin='marionette', session_id=sid)
        task = Task(id='task-' + job.id, job_id=job.id, role='worker', instruction='work')
        store.save_task(task)
        for n, (kind, payload) in enumerate([
            (ArtifactType.ROUTING, {'model_id': model, 'billing': billing, 'adapter': 'codex', 'policy': 'fixture'}),
            (ArtifactType.VERIFICATION, {'check': 'usage', 'result': 'ok', 'model': model, 'tokens_in': 100,
             'tokens_out': 20, 'real_cost_usd': provider, 'tokens_estimated': False}),
        ]):
            store.save_artifact(Artifact(id=f'{job.id}-{n}', job_id=job.id,
                task_id=task.id, type=kind, payload=payload, confidence=1,
                created_by='router', evidence=['fixture usage']))
        row = {**asdict(job), 'source': 'harness', 'accounting_owned': True}
        rows.append(row)
        if replay:
            rows.append(row)
        return job

    return sessions, sid, svc, add, store


def test_plan_worker_nominal_and_marginal_are_separate(economics):
    _, _, svc, add, _ = economics
    add(replay=True)
    total = get_usage('', svc)[1]['session_total']
    assert total['nominal_cost_usd'] == pytest.approx(2.00014)
    assert total['est_cost_usd'] == 0
    assert total['list_price_complete'] is True
    assert total['cost_source'] == 'plan_estimated'
    assert total['tokens_used'] == 1200
    assert total['prompt_cache_hit_ratio'] == .4
    assert total['job_coverage'] == {'expected': 1, 'read': 1}


def test_provider_spend_is_not_catalog_nominal(economics):
    _, _, svc, add, _ = economics
    add(billing='api', provider=.75)
    total = get_usage('', svc)[1]['session_total']
    assert total['est_cost_usd'] == .75
    assert total['nominal_cost_usd'] == pytest.approx(2.00014)
    assert total['list_price_complete'] is True
