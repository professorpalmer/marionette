"""Bounded operator facts through real native writers, without provider calls."""
import json

import pytest

pytest.importorskip('harness.job_readmodel', reason='requires companion PR2 metadata reader')

from harness.financial_receipt import build_local_financial_receipt
from test_local_job_metadata import Runner, ctx, forbidden


def register(runner, jid='local-native'):
    runner._register_local_job(jid, 'Audit the parser. PRIVATE FULL PROMPT', role='implement',
                               engine='native', model='test-model')
    return runner._local_jobs[jid]


def projected(runner, jid='local-native'):
    return runner.local_metadata_handle().rows[jid]



def test_cancelled_result_and_restart_preserve_facts(tmp_path):
    runner = Runner(tmp_path)
    register(runner)
    runner._local_jobs['local-native']['status'] = 'cancelled'
    runner._update_cancelled_local_job_provenance('local-native', tokens=17, est_cost_usd=0.5)
    before = projected(runner)
    assert before['lifecycle'] == 'cancelled'
    assert before['economics']['kind'] == 'provider'
    restarted = Runner(tmp_path)
    after = projected(restarted)
    assert after['economics'] == before['economics']
    assert after['usage'] == before['usage']
    assert after['local_ref']['incarnation'] != before['local_ref']['incarnation']



def test_command_supplied_preview_and_provider_goal_never_become_labels(tmp_path):
    runner = Runner(tmp_path)
    runner._register_command_job('local-command', command='echo PRIVATE_SECRET',
                                 command_preview='PRIVATE_SECRET', action_id='a')
    register(runner)
    index = runner.local_metadata_handle()
    page = index.read_page(ctx())
    assert 'PRIVATE' not in json.dumps(page)
    assert projected(runner, 'local-command')['display']['label'] == 'Command'
    for lane in ('actions', 'children', 'output'):
        detail = index.read_selected(ctx(), index.ref('local-command'), lane=lane)
        assert 'PRIVATE' not in json.dumps(detail.get('summary'))
    runner._finish_local_job('local-native', ok=True, model='selected-new', engine='agentic')
    assert projected(runner)['display']['model'] == 'agentic/selected-new'


class NoTraversal(dict):
    def __iter__(self):
        forbidden()
    items = values = keys = __iter__
    def __deepcopy__(self, memo):
        forbidden()



def test_malformed_receipt_never_becomes_known_cost(tmp_path):
    runner = Runner(tmp_path)
    job = register(runner)
    receipt = build_local_financial_receipt('local-native', spend_usd=0.25,
                                            provider_cost_usd=0.25)
    for change in (dict(job_id='other'), dict(owner='pm'), dict(spend_usd=float('nan')),
                   dict(spend_usd=True), dict(spend_usd=-1), dict(spend_usd=10**1000),
                   dict(spend_basis={'nested': 'provider'}), dict(estimated=True),
                   dict(cost_provenance='provider' + 'x' * 100000)):
        job['financial_receipt'] = dict(receipt, **change)
        assert projected(runner)['economics']['kind'] == 'unavailable'



def test_recorded_native_events_keep_active_revision_and_unknown_economics(tmp_path):
    runner = Runner(tmp_path)
    register(runner)
    index = runner.local_metadata_handle()
    before = index.active_revision
    runner._ingest_local_job_events('local-native', [
        {'kind': 'action_start', 'data': {'id': 'read-1', 'kind': 'read', 'goal': 'inspect file'}},
        {'kind': 'action_end', 'data': {'id': 'read-1', 'kind': 'read', 'status': 'completed'}},
    ])
    changes = index.read_page(ctx(), lane='active', mode='changes', after_revision=before)
    assert changes['page']['outcome'] == 'complete'
    assert changes['rows'][-1]['action_count'] == 1
    assert changes['rows'][-1]['economics']['kind'] == 'unavailable'
    assert changes['rows'][-1]['usage']['kind'] == 'unknown'
    ref = index.ref('local-native')
    detail = index.read_selected(ctx(), ref, lane='actions')
    assert detail['summary']['local_ref'] == ref
    assert detail['rows'][0]['action_id'] == 'read-1'
    hidden = index.read_selected(dict(ctx(), session_id='B'), ref, lane='actions')
    assert 'summary' not in hidden
    expired = index.read_selected(ctx(), dict(ref, incarnation='other'), lane='actions')
    assert 'summary' not in expired



def test_enriched_fields_reach_existing_api_without_parser_changes(tmp_path):
    from harness.api.job_readmodel import get_local_metadata, get_local_metadata_detail
    from harness.job_readmodel import ActiveContext, KnownSources, MetadataReader, ReadContext
    from dataclasses import asdict
    def query(context, **kwargs):
        return {k: [str(v)] for k, v in dict(asdict(context), **kwargs).items()}
    runner = Runner(tmp_path)
    register(runner)
    runner._finish_local_job('local-native', ok=True, tokens=12, est_cost_usd=0.3)
    index = runner.local_metadata_handle()
    context = ReadContext(**ctx())
    reader = MetadataReader(lambda: ActiveContext('A', '/repo', 'generation'), KnownSources(()), index)
    status, page = get_local_metadata(query(context, lane='history'), reader)
    assert status == 200 and page['rows'][0]['economics']['spend_usd'] == 0.3
    for lane in ('actions', 'children', 'output'):
        status, detail = get_local_metadata_detail(query(context, job_id='local-native',
            incarnation=index.incarnation, lane=lane), reader)
        assert status == 200
        assert detail['summary']['display']['model'] == 'native/test-model'
        assert detail['summary']['economics']['kind'] == 'provider'
        assert len(json.dumps(detail).encode()) <= 32768
