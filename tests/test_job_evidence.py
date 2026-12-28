import json
from dataclasses import replace

import pytest
from puppetmaster.attempts import ExecutionAttempt, UsageObservation, LedgerConflictError
from puppetmaster.models import AgentRun, TaskStatus

from types import SimpleNamespace

from puppetmaster.models import Artifact, ArtifactType, Task
from puppetmaster.store_factory import create_store

from harness.job_evidence import project_job_evidence
from harness.api.jobs import make_job_services
from harness.job_scoping import job_label_for_session, stamp_task_payload
from harness.api.job_evidence import get_job_evidence


def setup_job(tmp_path, session='session-a'):
    repo = tmp_path / 'repo'
    repo.mkdir(exist_ok=True)
    store = create_store('sqlite', tmp_path / 'state')
    job = store.create_job('SECRET PROMPT', label=job_label_for_session(session))
    task = Task(job_id=job.id, role='test', instruction='SECRET PROMPT',
                payload=stamp_task_payload({}, session_id=session, cwd=str(repo)))
    store.save_task(task)
    svc = make_job_services(cfg=SimpleNamespace(repo=str(repo)),
        sessions=SimpleNamespace(active='session-a'),
        get_pilot=lambda: SimpleNamespace(harness_session_id='session-a'),
        get_session=lambda: SimpleNamespace(state=lambda: SimpleNamespace(store=store)))
    from puppetmaster.state import state_identity
    qs = {'state_id': [state_identity(store.root)], 'job_id': [job.id], 'session_id': ['session-a'], 'repo': [str(repo)], 'source': ['harness']}
    return store, job, task, svc, qs


def test_real_store_artifacts_are_not_success_proof(tmp_path):
    store, job, task, svc, qs = setup_job(tmp_path)
    store.save_artifact(Artifact(job_id=job.id, task_id=task.id, type=ArtifactType.FINDING,
        created_by='worker', payload={'claim': 'SECRET PROMPT'}, confidence=1, evidence=['SECRET TOKEN']))
    store.save_artifact(Artifact(job_id=job.id, task_id=task.id, type=ArtifactType.GATE,
        created_by='worker', payload={'gate': 'test', 'passed': False, 'stderr': 'SECRET TOKEN'}, confidence=1, evidence=['fixture failing test']))
    code, data = get_job_evidence(qs, svc)
    assert code == 200
    assert data['job_ref']['job_id'] == job.id
    assert data['job_ref']['state_id'].startswith('state_')
    assert data['artifacts'][0]['presence'] == 'recorded'
    assert any(a['check_result'] == 'failed' for a in data['artifacts'])
    assert data['cost']['selected_usd'] is None
    assert data['links']['request'] is None
    assert data['links']['attempts'] == 'unavailable'
    assert 'SECRET' not in json.dumps(data)


def test_foreign_session_refused_before_artifacts(tmp_path):
    store, _, _, svc, qs = setup_job(tmp_path, 'session-b')
    store.list_artifacts = lambda _: (_ for _ in ()).throw(AssertionError('foreign read'))
    assert get_job_evidence(qs, svc) == (200, {
        'code': 'job_evidence_unavailable',
        'message': 'Evidence is unavailable for this job in the active workspace and session.',
    })



def test_active_session_switch_during_read_discards_result(tmp_path):
    store, _, _, svc, qs = setup_job(tmp_path)
    original = store.list_artifacts
    def switch(job_id):
        svc.sessions.active = 'session-b'
        return original(job_id)
    store.list_artifacts = switch
    assert get_job_evidence(qs, svc) == (200, {
        'code': 'job_evidence_unavailable',
        'message': 'Evidence is unavailable for this job in the active workspace and session.',
    })



@pytest.mark.parametrize('backend', ['sqlite'])
def test_attempt_ledger_costs_are_not_selected_delivery_or_complete_history(tmp_path, backend):
    store = create_store(backend, tmp_path / backend)
    job = store.create_job('SECRET')
    task = Task(job_id=job.id, role='test', instruction='SECRET', attempts=3)
    store.save_task(task)
    attempts = []
    for index, status in enumerate([TaskStatus.FAILED, TaskStatus.FAILED, TaskStatus.COMPLETE]):
        run = AgentRun(job_id=job.id, task_id=task.id, role='test', worker_id='worker', status=status)
        store.save_run(run)
        attempt = ExecutionAttempt.from_run(run, adapter='local', model='model', provider='provider')
        assert store.record_attempt(attempt)
        assert not store.record_attempt(attempt)
        with pytest.raises(LedgerConflictError):
            store.record_attempt(replace(attempt, model='changed'))
        attempts.append(attempt)
        if index < 2:
            store.record_usage_observation(UsageObservation(job.id, attempt.attempt_id, 'obs', 'provider',
                '2026-09-06', cost_state='measured' if index == 0 else 'estimated',
                cost_usd=0 if index == 0 else 2, cost_basis='plan_marginal' if index == 0 else 'api'))
    before = store.list_attempts(job.id)
    data = project_job_evidence(store, job, [task])
    assert store.list_attempts(job.id) == before
    assert data['links']['attempts'] == 'recorded'
    assert {row['attempt_id'] for row in data['attempts']} == {a.attempt_id for a in attempts}
    assert all(row['outcome'] == 'unavailable' for row in data['attempts'])
    metrics = data['cost']['recorded_attempts']
    assert metrics['plan_marginal_cost_usd']['known_subtotal'] == 0
    assert metrics['api_cost_usd']['known_subtotal'] == 2
    assert metrics['api_cost_usd']['estimated_attempts'] == 1
    assert metrics['api_cost_usd']['unknown_attempts'] == 2
    assert data['cost']['total_attempt_usd'] is None
    assert data['attempt_coverage'] == 'unverified'
    assert data['totals'] == {'tasks': 1, 'artifacts': 0, 'attempts': 3}
    assert 'SECRET' not in json.dumps(data)



def test_wheel_terminal_report_selects_one_usage_record_per_task(tmp_path):
    from puppetmaster.cost import build_current_registry_cost_report, PRICING_SOURCE_TERMINAL
    from puppetmaster.models import JobStatus
    store, job, task, _, _ = setup_job(tmp_path)
    store.save_artifact(Artifact(job_id=job.id, task_id=task.id, type=ArtifactType.VERIFICATION,
        created_by='orchestrator', payload={'check': 'execution_billing', 'result': 'pinned', 'billing': 'api'},
        confidence=1, evidence=['fixture']))
    for result, cost in [('failed', 7), ('success', 3)]:
        store.save_artifact(Artifact(job_id=job.id, task_id=task.id, type=ArtifactType.VERIFICATION,
            created_by='worker', payload={'check': 'execution', 'result': result, 'tokens_in': 10, 'tokens_out': 2,
                'tokens_estimated': False, 'real_cost_usd': cost}, confidence=1, evidence=['fixture']))
    receipt = build_current_registry_cost_report(job.id, store.list_artifacts(job.id), registry=[])
    assert receipt['actual_cost']['total_marginal_cost_usd'] == 3
    assert receipt['actual_cost']['priced_tasks'] == 1
    assert receipt['actual_cost']['unpriced_tasks'] == 0
    receipt['pricing_source'] = PRICING_SOURCE_TERMINAL
    data = project_job_evidence(store, replace(job, status=JobStatus.COMPLETE, cost_receipt=receipt), [task])
    assert data['cost']['selected_usd'] == 3
    assert data['cost']['total_attempt_usd'] is None
    receipt['actual_cost']['unpriced_tasks'] = False
    assert project_job_evidence(store, replace(job, status=JobStatus.COMPLETE, cost_receipt=receipt), [task])['cost']['selected_usd'] is None


def test_usage_read_failure_and_foreign_attempt_fail_closed(tmp_path):
    store, job, _, svc, qs = setup_job(tmp_path)
    store.record_attempt(ExecutionAttempt(job.id, 'foreign-task', 'run', 'attempt', 'today', 'local'))
    assert get_job_evidence(qs, svc)[0] == 503
    store.list_usage_observations = lambda _: (_ for _ in ()).throw(OSError('SECRET'))
    assert get_job_evidence(qs, svc) == (503, {'error': 'Evidence records could not be read.'})
