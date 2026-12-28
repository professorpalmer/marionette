"""Real public PM stores, fixed metadata budgets, and strict HTTP boundary regressions."""
from contextlib import closing
from dataclasses import asdict, replace
import hashlib
import json
import sqlite3

import pytest

from harness.job_metadata_capability import bounded_metadata_available

if not bounded_metadata_available():
    pytest.skip("public PM lacks bounded metadata APIs", allow_module_level=True)
from puppetmaster.models import JobStatus, Task
from puppetmaster.store_factory import create_store

from harness.job_readmodel import ActiveContext, KnownSources, MetadataReader, PMSelection, ReadContext
from harness.api.job_readmodel import (
    get_job_metadata,
)


@pytest.fixture(params=['sqlite', 'file'])
def env(tmp_path, request):
    backend = request.param
    root = tmp_path / 'store'
    store = create_store(backend, root, mode='ensure')
    store.init()
    sources = KnownSources.from_roots([('harness', root, backend, False)])
    ctx = ReadContext('session-A', str(tmp_path), 'generation-1', 'session')
    active = [ActiveContext(ctx.session_id, ctx.repo, ctx.view_generation)]
    reader = MetadataReader(lambda: active[0], sources)
    return store, reader, ctx, sources.stores[0].selection, active


def job(store, n=0, **kw):
    value = store.create_job(f'goal-{n}', origin='marionette', session_id='session-A', **kw)
    return value


def query(ctx, selection=None, **kw):
    values = asdict(ctx)
    if selection:
        values.update(asdict(selection))
    values.update(kw)
    return {k: [str(v)] for k, v in values.items()}


def page(env, **kw):
    _, reader, ctx, selection, _ = env
    return get_job_metadata(query(ctx, selection, mode='snapshot', **kw), reader)


def hashes(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file() and not p.name.endswith(('-shm', '-wal'))}


def trace_metadata(monkeypatch, *, measure=False):
    """Observe the real isolated reader through its forwarded SQLite callbacks."""
    from puppetmaster.readonly import ReadConnection
    metrics = dict(reads=[], queries=[], operations=0)
    initialize, execute = ReadConnection.__init__, ReadConnection.execute
    def instrument(connection, *args, **kwargs):
        initialize(connection, *args, **kwargs)
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ:
                metrics['reads'].append((table, column))
                assert table not in ('jobs', 'tasks', 'artifacts', 'runs',
                                     'execution_attempts', 'usage_observations', 'completions')
            assert action not in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                                  sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_DROP_TABLE)
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorize)
        if measure:
            def progress():
                metrics['operations'] += 100
                return 0
            connection.set_progress_handler(progress, 100)
    def checked(connection, sql, parameters=()):
        metrics['queries'].append((sql, parameters))
        return execute(connection, sql, parameters)
    monkeypatch.setattr(ReadConnection, '__init__', instrument)
    monkeypatch.setattr(ReadConnection, 'execute', checked)
    return metrics


def assert_bounded_page(result, *, checkpoint=0):
    assert result['page']['outcome'] in ('partial', 'complete')
    assert len(result['rows']) <= 50 and result['page']['scanned'] <= 51
    assert len(json.dumps(result).encode()) <= 65536
    assert result['page']['checkpoint'] == (result['page']['revision']
        if result['page']['outcome'] == 'complete' else checkpoint)
    assert bool(result['page']['next_cursor']) == (result['page']['outcome'] == 'partial')



def test_session_removal_does_not_expose_foreign_ownership(env):
    store, reader, ctx, selection, _ = env
    j = job(store)
    _, first = page(env)
    store.save_job(replace(j, session_id='foreign-secret', project_id='foreign-project'))
    code, changed = get_job_metadata(query(ctx, selection, mode='changes', after_revision=first['page']['checkpoint']), reader)
    assert code == 200 and len(changed['rows']) == 1
    row = changed['rows'][0]
    assert row.keys() == {'selection', 'revision', 'deleted'} and row['deleted'] is True
    assert row['selection']['session_id'] == ctx.session_id
    assert 'foreign-secret' not in json.dumps(changed) and 'foreign-project' not in json.dumps(changed)



@pytest.mark.parametrize('env', ['sqlite'], indirect=True)
def test_cursor_tamper_binding_and_captured_snapshot(env):
    store, reader, ctx, selection, active = env
    jobs = [job(store, i) for i in range(70)]
    _, first = page(env)
    cursor = first['page']['next_cursor']
    assert page(env, cursor='!' + cursor)[0] == 400
    assert get_job_metadata(query(replace(ctx, scope='all'), selection, mode='snapshot', cursor=cursor), reader)[0] == 400
    active[0] = replace(active[0], session_id='session-B', generation='generation-2')
    assert page(env, cursor=cursor)[0] == 409
    new_ctx = replace(ctx, session_id='session-B', view_generation='generation-2')
    assert get_job_metadata(query(new_ctx, selection, mode='snapshot', cursor=cursor), reader)[0] == 400
    active[0] = ActiveContext(ctx.session_id, ctx.repo, ctx.view_generation)
    later = job(store, 100)
    unseen = next(j for j in jobs if j.id not in {r['selection']['job_ref']['job_id'] for r in first['rows']})
    removed = next(j for j in jobs if j != unseen and j.id not in {
        r['selection']['job_ref']['job_id'] for r in first['rows']})
    store.save_job(replace(unseen, goal='mutated-preview', status=JobStatus.COMPLETE))
    store.delete_job(removed.id)
    rows = list(first['rows'])
    while cursor:
        code, continued = page(env, cursor=cursor)
        assert code == 200
        assert_bounded_page(continued)
        assert continued['page']['revision'] == first['page']['revision']
        rows.extend(continued['rows'])
        cursor = continued['page']['next_cursor']
    ids = [r['selection']['job_ref']['job_id'] for r in rows]
    assert len(ids) == len(set(ids)) == 70 and set(ids) == {j.id for j in jobs}
    assert later.id not in ids
    old = next(r for r in rows if r['selection']['job_ref']['job_id'] == unseen.id)
    assert old['display']['goal_preview'] == unseen.goal and old['lifecycle'] == 'queued'
    code, delta = get_job_metadata(query(ctx, selection, mode='changes',
        after_revision=continued['page']['checkpoint']), reader)
    assert code == 200 and delta['page']['outcome'] == 'complete', (delta['page'], delta.get('missing'))
    assert {r['selection']['job_ref']['job_id'] for r in delta['rows']} == {later.id, unseen.id, removed.id}
    assert next(r for r in delta['rows'] if r['selection']['job_ref']['job_id'] == unseen.id)['lifecycle'] == 'complete'
    assert next(r for r in delta['rows'] if r['selection']['job_ref']['job_id'] == removed.id)['deleted'] is True




def test_missing_old_store_no_creation(tmp_path):
    for name in ('missing', 'old'):
        root = tmp_path / name
        if name == 'old':
            root.mkdir()
            with closing(sqlite3.connect(root / 'state.sqlite3')) as c, c:
                c.execute('CREATE TABLE metadata (key TEXT, value TEXT)')
                c.execute("INSERT INTO metadata VALUES ('schema_version','1')")
        sources = KnownSources.from_roots([('harness', root, 'sqlite', False)])
        ctx = ReadContext('session-A', str(tmp_path), 'g', 'session')
        reader = MetadataReader(lambda: ActiveContext(ctx.session_id, ctx.repo, 'g'), sources)
        before = hashes(tmp_path)
        code, result = get_job_metadata(query(ctx, sources.stores[0].selection, mode='snapshot'), reader)
        assert code == 200 and result['rows'] == []
        # A never-written root holds no jobs; an incompatible old store is unreadable.
        assert result['page']['outcome'] == ('unavailable' if name == 'old' else 'complete')
        assert hashes(tmp_path) == before
        assert root.exists() == (name == 'old')



def test_corrupt_store_is_503(env):
    store, reader, ctx, selection, _ = env
    database = store.root / ('state.sqlite3' if store.backend_name == 'sqlite' else 'metadata.sqlite3')
    database.write_bytes(b'not a database')
    assert page(env)[0] == 503



def test_source_discovery_is_once_bounded_and_scratch_excluded(tmp_path, monkeypatch):
    from harness.job_readmodel import discover_sources
    primary = tmp_path / 'primary'
    create_store('sqlite', primary, mode='ensure')
    called = []
    monkeypatch.setattr('harness.job_readmodel.resolve_cli_state_dir', lambda workspace: str(primary))
    monkeypatch.setattr('harness.job_readmodel.cross_project_scan_enabled', lambda: True)
    def candidates(primary_resolved, *, max_opens):
        called.append((primary_resolved, max_opens))
        return [str(tmp_path / 'pmh-edit-scratch'), str(tmp_path / 'sibling')]
    monkeypatch.setattr('harness.job_readmodel._foreign_state_dir_candidates', candidates)
    sources = discover_sources(primary, tmp_path)
    assert len(called) == 1 and called[0][1] == 32
    assert len(sources.stores) == 2
    assert sources.stores[0].selection.source == 'harness'
    assert all(s.root.name != 'pmh-edit-scratch' for s in sources.stores)


def test_old_file_store_without_projection_stays_unavailable(tmp_path, monkeypatch):
    root = tmp_path / 'old-file'
    root.mkdir()
    (root / 'legacy-job.json').write_text('{"body":"never read"}')
    before = hashes(root)
    sources = KnownSources.from_roots([('harness', root, 'file', False)])
    ctx = ReadContext('session-A', str(tmp_path), 'g', 'session')
    reader = MetadataReader(lambda: ActiveContext(ctx.session_id, ctx.repo, 'g'), sources)
    monkeypatch.setattr('harness.job_readmodel.create_store', lambda *a, **k: pytest.fail('constructor in poll'))
    _, result = get_job_metadata(query(ctx, sources.stores[0].selection, mode='snapshot'), reader)
    assert result['page']['outcome'] == 'unavailable' and result['rows'] == []
    assert hashes(root) == before and not (root / 'metadata.sqlite3').exists()



@pytest.mark.parametrize('env', ['sqlite'], indirect=True)
@pytest.mark.parametrize('statuses, expected', [(['complete'] * 3, 'complete'), (['complete', 'failed', 'complete'], 'failed')])
def test_complete_task_page_settles_lagging_running_parent(env, statuses, expected):
    from puppetmaster.models import TaskStatus
    store, reader, ctx, source, _ = env
    parent = job(store)
    store.update_job_status(parent.id, JobStatus.RUNNING)
    for status in statuses:
        store.save_task(Task(job_id=parent.id, role='worker', instruction='terminal', status=TaskStatus(status)))
    selection = PMSelection(ctx, source, store.job_ref(parent.id))
    detail = reader.read_selected_metadata(selection)
    assert detail['tasks']['page']['outcome'] == 'complete'
    assert detail['lifecycle'] == expected


@pytest.mark.parametrize('mode', ['snapshot', 'changes'])
def test_list_read_retries_a_lock_burst(env, monkeypatch, mode):
    # A live writer's lock burst is a retry hint, not an unavailable roster: one
    # stale page marks every listed job stale in the tracker.
    from puppetmaster.contracts import MetadataPage
    store, reader, ctx, selection, _ = env
    job(store)
    handle = reader.sources.stores[0].handle
    name = 'list_job_summaries' if mode == 'snapshot' else 'read_job_summary_changes'
    original, calls = getattr(handle, name), []
    def burst(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return MetadataPage((), 'unavailable', 0, next_cursor=None, scanned=0,
                                reason='read_snapshot_unavailable', retry_after_ms=20)
        return original(**kwargs)
    monkeypatch.setattr(handle, name, burst)
    code, result = page(env) if mode == 'snapshot' else get_job_metadata(
        query(ctx, selection, mode='changes', after_revision=0), reader)
    assert code == 200 and result['page']['outcome'] == 'complete', (result['page'], result['missing'])
    assert len(result['rows']) == 1 and len(calls) == 2



def test_changes_page_has_one_row_per_job_newest_wins(env):
    # PM's changes feed is a journal: a job changed twice since the checkpoint
    # appears twice. The wire page is a membership delta, so each job must
    # appear once, at its newest revision (the renderer rejects duplicates).
    store, reader, ctx, selection, _ = env
    j = job(store)
    _, first = page(env)
    store.save_job(replace(j, status=JobStatus.RUNNING))
    store.save_job(replace(j, status=JobStatus.STITCHING))
    code, changed = get_job_metadata(query(ctx, selection, mode='changes', after_revision=first['page']['checkpoint']), reader)
    assert code == 200 and changed['page']['outcome'] == 'complete'
    refs = [json.dumps(r['selection']['job_ref'], sort_keys=True) for r in changed['rows']]
    assert len(refs) == len(set(refs)) == 1
    row = changed['rows'][0]
    assert row['lifecycle'] == 'stitching'
    assert row['revision'] == max(r.revision for r in store.read_job_summary_changes(
        after_revision=first['page']['checkpoint']).items)
