"""Real native producers through the selected API and authenticated HTTP boundary."""
import copy
import json

import pytest

pytest.importorskip('harness.job_readmodel', reason='requires companion PR2 metadata reader')

from harness.api.job_readmodel import get_local_metadata_detail
from harness.job_readmodel import ActiveContext, KnownSources, MetadataReader
from harness.local_job_routing import _routing_artifact
from test_local_job_metadata import Runner, forbidden


def producer(tmp_path, monkeypatch):
    runner = Runner(tmp_path)
    route = _routing_artifact('cheap-model', 0.01, role='implement', reason='Policy chose forecast',
                              rejected=[], policy='balanced')
    monkeypatch.setattr('harness.local_job_routing.preview_agentic_route',
                        lambda *a, **kw: {'artifact': route})
    runner._register_local_job('local-native', 'Keyboard disclosure', role='implement', engine='agentic')
    return runner


def endpoint(runner):
    index = runner.local_metadata_handle()
    ctx = dict(session_id='A', repo=runner.config.repo, view_generation='generation', scope='session')
    reader = MetadataReader(lambda: ActiveContext('A', runner.config.repo, 'generation'),
                            KnownSources(()), local_handle=index)
    def read(lane, **kwargs):
        values = dict(ctx, job_id='local-native', incarnation=index.incarnation, lane=lane)
        values.update(kwargs)
        return get_local_metadata_detail({k: [v] for k, v in values.items()}, reader)
    return read



def test_caps_scan_budget_refusal_and_no_read_writes(tmp_path, monkeypatch):
    runner = producer(tmp_path, monkeypatch)
    job = runner._local_jobs['local-native']
    job['goal'] = 'g' * 10000
    job['tasks'][0].update(instruction='\U0001f600' * 10000, role='r' * 1000)
    job['tasks'] = [dict(job['tasks'][0], id=f'task-{i}') for i in range(90)]
    job['artifacts'] = [{'type': 'FINDING', 'body': object()} for _ in range(60)] + [
        dict(type='ROUTING', model='m' * 10000, detail='d' * 10000)]
    read = endpoint(runner)
    index = runner.local_metadata_handle()
    revision = index.revision
    monkeypatch.setattr(runner, '_persist_local_jobs_locked', forbidden)
    monkeypatch.setattr(runner, '_publish_local_metadata_locked', forbidden)
    monkeypatch.setattr(copy, 'deepcopy', forbidden)
    monkeypatch.setattr('builtins.open', forbidden)
    for lane in ('tasks', 'routing'):
        status, first = read(lane)
        assert status == 200 and first['page']['outcome'] == 'partial'
        assert first['page']['scanned'] <= 51 and len(first['rows']) <= 50
        assert len(json.dumps(first).encode()) <= 32768
        cursor = first['page']['next_cursor']
        assert read(lane, job_id='foreign', cursor=cursor)[0] == 400
        assert read('routing' if lane == 'tasks' else 'tasks', cursor=cursor)[0] == 400
        assert read(lane, incarnation='stale')[1]['page']['outcome'] == 'expired'
        assert read(lane, incarnation='stale', cursor=cursor)[0] == 400
        assert read(lane, job_id='foreign')[1]['rows'] == []
        assert read(lane, session_id='B')[0] == 409
        assert read(lane, cursor=cursor)[0] == 200
    task = read('tasks')[1]['rows'][0]
    assert len(task['instruction']) == 1024 and len(task['role']) == 160 and task['truncated']
    assert read('routing')[1]['rows'] == []
    summary = index.read_page(dict(session_id='A', repo=runner.config.repo,
                                  view_generation='generation', scope='session'))['rows'][0]
    assert 'goal_preview' not in summary and 'g' * 240 not in json.dumps(summary)
    assert 'instruction' not in json.dumps(summary) and 'body' not in json.dumps(summary)
    assert index.revision == revision
