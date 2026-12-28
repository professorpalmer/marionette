from dataclasses import replace

import pytest
from puppetmaster.models import Artifact, ArtifactType, Job, Task, TaskStatus
from puppetmaster.model_registry import ModelSpec

from harness.job_expert_economics import project_economics

CLOCK = '2026-09-07T12:00:00+00:00'
COVERAGE = dict(tasks='complete', artifacts='complete')


def setup_records():
    job = Job(id='job', goal='economics', created_at=CLOCK, session_id='session')
    task = Task(id='task', job_id=job.id, role='worker', instruction='', created_at=CLOCK, updated_at=CLOCK)
    return job, task


def usage(task, **payload):
    return Artifact(job_id=task.job_id, task_id=task.id, type=ArtifactType.VERIFICATION,
                    created_by='worker', payload=payload, confidence=1, evidence=[], created_at=CLOCK)


def project(job, tasks, arts, **kwargs):
    return project_economics(job, tasks, arts, COVERAGE, **kwargs)


def test_live_cumulative_observations_are_selected_not_summed():
    job, task = setup_records()
    old = usage(task, tokens_in=100, tokens_out=10, real_cost_usd=.1)
    new = usage(task, tokens_in=200, tokens_out=20, real_cost_usd=.2)
    result = project(job, [task], [old, new])
    assert result['header']['usage']['tokens'] == 220
    assert result['header']['cost']['selected_usd'] == .2
    assert result['tasks']['task']['source_artifact_id'] == new.id



def test_provider_zero_overrides_plan_and_catalog_is_estimated():
    job, task = setup_records()
    registry = [ModelSpec(id='api', adapter='agentic', adapter_model_name='api', billing='api', input_per_mtok_usd=1, output_per_mtok_usd=2),
                ModelSpec(id='plan', adapter='codex', adapter_model_name='plan', billing='plan')]
    second = replace(task, id='second', status=TaskStatus.COMPLETE)
    result = project(job, [task, second], [usage(task, model='plan', tokens_in=100, tokens_out=20, real_cost_usd=0),
        usage(second, model='api', tokens_in=1000000, tokens_out=0, tokens_estimated=False)], registry=registry)
    assert result['header']['cost']['basis'] == 'mixed'
    assert result['header']['cost']['measured_cost_usd'] == 0
    assert result['header']['cost']['estimated_cost_usd'] == 1
    assert result['header']['completed_workers'] == 1
    plan = project(job, [task], [usage(task, model='plan', tokens_in=100, tokens_out=0)], registry=registry)
    assert plan['header']['cost']['basis'] == 'plan'
    assert plan['header']['cost']['measured_cost_usd'] is None


def test_compaction_is_exact_and_deduplicated_and_cache_uses_selected_observation():
    job, task = setup_records()
    record = dict(job_id=job.id, session_id=job.session_id, tool_call_id='call', original_chars=800, compact_chars=400)
    registry = [ModelSpec(id='api', adapter='agentic', adapter_model_name='api', billing='api', input_per_mtok_usd=1)]
    result = project(job, [task], [usage(task, model='api', tokens_in=100, tokens_out=0, tokens_cached=50),
        usage(task, model='api', tokens_in=200, tokens_out=0, tokens_cached=100)], registry=registry,
        compaction_records=[record, record, dict(record, job_id='other', tool_call_id='foreign')], compaction_price_in=2)
    assert result['header']['savings']['compact_tokens'] == 100
    assert result['header']['savings']['compaction_usd'] == .0002
    assert result['header']['savings']['cache_usd'] == pytest.approx(.00009)
    assert project(job, [task], [])['header']['savings']['compact_tokens'] is None



def test_source_attested_routing_cache_compaction_values_are_additive():
    job, task = setup_records()
    route = Artifact(job_id=job.id, task_id=task.id, type=ArtifactType.ROUTING,
        created_by='router', payload=dict(model_id='api', policy='cheap', baseline_cost_usd=.06, estimated_cost_usd=.02),
        confidence=1, evidence=[], created_at=CLOCK)
    result = project(job, [task], [route])['header']
    assert result['savings']['routing_usd'] == pytest.approx(.04)
    assert result['savings']['selected_usd'] == pytest.approx(.04)
    assert result['savings']['cache_usd'] is None
