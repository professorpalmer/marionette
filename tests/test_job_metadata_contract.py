"""Selected history and economics through public Puppetmaster contracts."""
from dataclasses import asdict, replace


from uuid import uuid4


import json




import pytest

from harness.job_metadata_capability import bounded_metadata_available

if not bounded_metadata_available():
    pytest.skip("public PM lacks bounded metadata APIs", allow_module_level=True)




from puppetmaster.models import Artifact, ArtifactType, JobRef, Task


from puppetmaster.store_factory import create_store


from puppetmaster.usage import token_usage


from harness.api.job_readmodel import get_job_metadata, get_job_metadata_detail, post_job_metadata_pins


from harness.job_readmodel import ActiveContext, KnownSources, MetadataReader, PMSelection, ReadContext



@pytest.fixture(params=['sqlite', 'file'])
def case(tmp_path, request):
    store = create_store(request.param, tmp_path / 'store')
    job = store.create_job('expert goal', origin='marionette', session_id='session-a')
    ctx = ReadContext('session-a', str(tmp_path / 'repo'), 'view-a', 'session')
    sources = KnownSources.from_roots([('harness', store.root, request.param, False)])
    reader = MetadataReader(lambda: ActiveContext(ctx.session_id, ctx.repo, ctx.view_generation), sources)
    selection = PMSelection(ctx, sources.stores[0].selection, store.job_ref(job.id))
    return store, job, reader, selection


def query(selection, **extra):
    return {k: [str(v)] for k, v in dict(asdict(selection.context), source=selection.store.source,
                                      **selection.job_ref.as_dict(), **extra).items()}


def detail(case, **extra):
    return get_job_metadata_detail(query(case[3], **extra), case[2])


def test_v2_pins_display_and_explicit_legacy(case):
    store, job, reader, selection = case
    code, selected = detail(case)
    assert code == 200 and selected['selection']['job_ref'] == store.job_ref(job.id).as_dict()
    assert selected['display'] == dict(kind='available', goal_preview='expert goal',
        goal_preview_truncated=False, delivery='pending', quality='unverified')
    assert selected['cost']['kind'] == 'unavailable' and selected['cost']['reason'] == 'no_terminal_receipt'
    assert selected['history']['counts']['captured_attempts'] == 0
    assert selected['history']['counts']['complete_invocation_history'] is False
    legacy = replace(selection, job_ref=JobRef(job.id, selection.store.state_id))
    code, old = get_job_metadata_detail(query(legacy), reader)
    assert code == 200 and old['selection']['job_ref'] == legacy.job_ref.as_dict()
    assert old['cost']['reason'] == old['history']['reason'] == 'legacy_ref'
    code, pinned = post_job_metadata_pins(dict(asdict(selection.context), selections=[selection.wire(), legacy.wire()]), reader)
    assert code == 200
    assert [row['result']['row']['selection']['job_ref'] for row in pinned['results']] == [selection.job_ref.as_dict(), legacy.job_ref.as_dict()]




def test_ownership_change_during_selected_read_discards_all_lanes(case, monkeypatch):
    store, job, reader, _ = case
    handle = reader.sources.stores[0].handle
    original = handle.list_run_refs
    def changed(*a, **kw):
        result = original(*a, **kw)
        store.save_job(replace(job, session_id='foreign'))
        return result
    monkeypatch.setattr(handle, 'list_run_refs', changed)
    code, selected = detail(case)
    assert code == 200 and selected['missing'][0] == 'selection_changed'
    assert selected['lifecycle'] is None and selected['tasks']['rows'] == selected['artifacts']['rows'] == []
    assert selected['history']['kind'] == selected['cost']['kind'] == 'unavailable'
    assert 'foreign' not in json.dumps(selected)




def expert_fixture(case, *, passed=False):
    store, job, _, _ = case
    task = Task(job.id, 'Reviewer', 'Inspect the real diff; token=private-value',
                adapter='codex', payload={'model': 'gpt-6-astra', 'api_key': 'never serialize this'})
    store.save_task(task)
    route = Artifact(job.id, task.id, ArtifactType.ROUTING, 'router-escalation',
        {'model_id': 'codex/gpt-6-astra', 'adapter_model_name': 'gpt-6-astra', 'adapter': 'codex',
         'policy': 'quality', 'provider': 'openai', 'role': 'Reviewer',
         'rejected': [{'model': 'smaller-model', 'reason': 'insufficient context'}]}, 1, ['router'])
    store.save_artifact(route)
    payload = dict(check='Regression suite', result='passed' if passed else 'failed',
                   passed=passed, detail='All green' if passed else 'Expected two rows; got one',
                   model='gpt-6-astra', real_cost_usd=0)
    payload.update(token_usage(sdk_usage={'inputTokens': 120, 'outputTokens': 0}))
    check = Artifact(job.id, task.id, ArtifactType.VERIFICATION, 'worker', payload, 1, ['pytest'])
    store.save_artifact(check)
    store.save_artifact(Artifact(job.id, task.id, ArtifactType.FINDING, 'worker',
                                {'claim': 'Exact routing matched the selected worker'}, 1, ['test']))
    return task, route, check


def test_expert_projects_current_identity_routing_failures_and_attested_zero(case):
    task, route, check = expert_fixture(case)
    code, selected = detail(case)
    assert code == 200
    expert = selected['expert']
    assert expert['kind'] == 'available'
    assert expert['coverage'] == {'tasks': 'complete', 'artifacts': 'complete'}
    assert expert['quality'] == 'degraded'
    worker = expert['tasks'][0]
    assert worker['id'] == task.id and worker['role'] == 'Reviewer'
    assert worker['model'] == 'gpt-6-astra' and worker['adapter'] == 'codex'
    assert worker['instruction'] == 'Inspect the real diff; token=REDACTED'
    assert worker['usage'] == dict(tokens_in=120, tokens_out=0, est_cost_usd=0,
                                  estimated=False, cost_provenance='provider')
    artifacts = {a['id']: a for a in expert['artifacts']}
    assert artifacts[route.id]['model'] == 'gpt-6-astra'
    assert artifacts[route.id]['created_by'] == 'router-escalation'
    assert artifacts[route.id]['rejected'] == [{'model': 'smaller-model', 'reason': 'insufficient context'}]
    assert artifacts[check.id]['headline'] == 'Regression suite'
    assert artifacts[check.id]['detail'] == 'Expected two rows; got one'
    assert artifacts[check.id]['check_result'] == 'failed'
    assert 'never serialize this' not in json.dumps(selected)



def test_explicit_header_is_cached_and_lists_stay_body_free(case, monkeypatch):
    store, job, reader, selection = case
    handle = reader.sources.stores[0].handle
    original = handle.get_job
    reads = []
    def exact(job_id):
        reads.append(job_id)
        assert job_id == job.id
        return original(job_id)
    monkeypatch.setattr(handle, 'get_job', exact)
    list_qs = {k: [str(v)] for k, v in dict(asdict(selection.context), **asdict(selection.store), mode='snapshot').items()}
    assert get_job_metadata(list_qs, reader)[0] == 200
    assert reads == []
    for _ in range(2):
        code, response = post_job_metadata_pins(dict(asdict(selection.context), selections=[selection.wire()]), reader)
        assert code == 200
        assert response['results'][0]['result']['row']['header']['created_at'] == job.created_at
    assert reads == [job.id]



def test_expert_never_opens_foreign_or_wrong_incarnation_bodies(case, monkeypatch):
    store, job, reader, selection = case
    expert_fixture(case)
    handle = reader.sources.stores[0].handle
    monkeypatch.setattr(handle, 'get_job', lambda *a: pytest.fail('unauthorized job body'))
    foreign = replace(selection, job_ref=replace(selection.job_ref, incarnation=str(uuid4())))
    code, selected = get_job_metadata_detail(query(foreign), reader)
    assert code == 200 and selected['tasks']['rows'] == []
    store.save_job(replace(job, origin='other', session_id='foreign'))
    code, selected = detail(case)
    assert code == 200 and selected['tasks']['rows'] == []
    assert selected['display']['kind'] == 'unavailable'
