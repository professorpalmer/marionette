from dataclasses import asdict

import pytest

from test_swarm_live_identity import collision, live  # noqa: F401
from test_api_usage_peel import _svc
from harness.api.usage import get_usage
from harness.api.cost import _job_swarm_accounting


def usage(states, configure=lambda svc, rows: None):
    svc, _ = _svc()
    rows = [{**asdict(s.store.get_job('job_collision')), 'source': 'harness' if i == 0 else 'cli',
             'cli_state_dir': str(s.store.root) if i else '', 'accounting_owned': True}
            for i, s in enumerate(states)]
    svc.scoped_jobs_with_stores = lambda **_: (rows, states[0].store, states[1].store)
    svc.job_swarm_accounting = _job_swarm_accounting
    from types import SimpleNamespace
    svc.swarm_registry = lambda: [SimpleNamespace(id=name, adapter_model_name=name, input_per_mtok_usd=1.,
        output_per_mtok_usd=2., billing='metered',
        marginal_cost_usd=lambda tin, tout: (tin + 2*tout)/1e6,
        estimate_cost_usd=lambda tin, tout: (tin + 2*tout)/1e6) for name in ('primary','cli','foreign')]
    svc.active_session_total = lambda keys, get, reg, reports: {'est_cost_usd': sum(_job_swarm_accounting(get(k), reg)[1] for k in keys)}
    svc.sum_job_set_savings_detail = lambda keys, get, reg, **kw: {'routing_tokens_compared': sum(_job_swarm_accounting(get(k), reg)[0] for k in keys)}
    configure(svc, rows)
    return get_usage('', svc)[1]


def test_usage_colliding_sqlite_jobs_keep_all_costs_and_savings(collision):
    result = usage(collision)
    assert [r['tokens'] for r in result['jobs']] == [110, 220, 330]
    assert len({r['job_ref']['state_id'] for r in result['jobs']}) == 3
    assert result['session']['swarm_cost_usd'] == pytest.approx(.00072)
    assert result['session_total']['est_cost_usd'] == pytest.approx(.00072)
    assert result['session']['routing_tokens_compared'] == 660



def test_usage_ledger_savings_stay_in_owning_store(collision):
    import json
    from harness.tool_output_savings import get_ledger
    get_ledger(str(collision[0].store.root)).record(session_id='session-a',
        tool_call_id='same', original_chars=400, compact_chars=0, job_id='job_collision')
    for n, state in enumerate(collision[1:], 2):
        (state.store.root / 'tool_output_savings.jsonl').write_text(json.dumps({
            'job_id': 'job_collision', 'tool_call_id': 'same', 'tokens_saved': n * 100,
            'original_chars': n * 400, 'compact_chars': 0}) + '\n')
    assert [r['tool_output_tokens_saved'] for r in usage(collision)['jobs']] == [100, 200, 300]



def test_live_snapshot_failure_is_not_successful_empty():
    from types import SimpleNamespace
    from harness.api.jobs import get_swarm_live, make_job_services
    def fail(**_):
        raise OSError('snapshot unavailable')
    svc = make_job_services(cfg=SimpleNamespace(repo='', driver='test'),
        sessions=SimpleNamespace(active=''),
        get_session=lambda: SimpleNamespace(state=lambda: None), scoped_jobs_with_stores=fail)
    status, payload = get_swarm_live(None, svc)
    assert status == 200
    assert payload['read_status'] == 'unavailable'


def test_aggregate_failure_marks_partial_and_retries():
    svc, cache = _svc()
    original = svc.scoped_jobs_with_stores
    def fail(**kw):
        raise OSError('snapshot')
    svc.scoped_jobs_with_stores = fail
    failed = get_usage('', svc)[1]
    assert failed['session']['read_status'] == 'unavailable'
    assert failed['session']['est_cost_usd'] == .01
    assert not cache
    svc.scoped_jobs_with_stores = original
    assert get_usage('', svc)[1]['session'].get('read_status') != 'unavailable'
    assert cache


def test_session_only_failure_does_not_poison_boot_or_cache():
    svc, cache = _svc()
    def fail(*args):
        raise OSError('session')
    svc.active_session_total = fail
    failed = get_usage('', svc)[1]
    assert failed['session'].get('read_status') != 'unavailable'
    assert failed['session_total']['read_status'] == 'unavailable'
    assert not cache
    svc.active_session_total = lambda *args: {'session_id': 's', 'est_cost_usd': 2}
    assert get_usage('', svc)[1]['session_total']['est_cost_usd'] == 2
    # A session receipt without an independently captured active identity is
    # correct but deliberately uncached.
    assert not cache



@pytest.mark.parametrize('field', ['swarm_registry', 'sum_job_set_savings_detail', 'boot_usage_meters'])
def test_aggregate_error_branches_are_explicit_and_uncached(field):
    svc, cache = _svc()
    original = getattr(svc, field)
    def fail(*args, **kwargs):
        raise OSError(field)
    setattr(svc, field, fail)
    failed = get_usage('', svc)[1]
    assert failed['session']['read_status'] == 'unavailable'
    assert not cache
    setattr(svc, field, original)
    assert get_usage('', svc)[1]['session'].get('read_status') != 'unavailable'
    assert cache
