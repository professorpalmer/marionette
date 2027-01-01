"""Native writer and bounded observation regressions (no model/network calls)."""
import json
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip('harness.job_readmodel', reason='requires companion PR2 metadata reader')

from harness.local_jobs import LocalJobsMixin
from harness.local_job_metadata import JOURNAL_SIZE


class Runner(LocalJobsMixin):
    def __init__(self, path):
        self.config = SimpleNamespace(repo=str(path), driver='stub')
        self.state_dir = str(path)
        self.harness_session_id = 'A'
        self._local_jobs = {}
        self._local_jobs_lock = threading.Lock()
        self._local_job_cancels = {}
        self._local_jobs_path = str(path / 'swarm_local_jobs.json')
        self._display_transcript = []
        self._load_local_jobs()


def row(jid, session='A'):
    return dict(id=jid, session_id=session, role='command', job_kind='run_command',
                status='completed', created_at=1, updated_at=1,
                terminal_receipt={'status': 'completed', 'exit_code': 0},
                tasks=[], artifacts=[], actions=[], output='')


def seed(runner, n=1100):
    # Real native storage and metadata publication, no fake readmodel/store.
    with runner._local_jobs_lock:
        for i in range(n):
            runner._local_jobs[f'local-{i:04d}'] = row(f'local-{i:04d}')


def ctx():
    return dict(session_id='A', repo='/repo', view_generation='generation', scope='session')


def forbidden(*args, **kwargs):
    pytest.fail('unbounded/body operation reached metadata poll')



def test_a_busy_wave_reads_in_one_page(tmp_path):
    """16 workers wrote 960 states; one page gave some 20 of them, so the tracker was late for a minute."""
    runner = Runner(tmp_path)
    seed(runner, 16)
    index = runner.local_metadata_handle()
    for n in range(16):
        runner._local_jobs[f'local-{n:04}']['status'] = 'running'
    start, active_start = index.revision, index.active_revision
    for step in range(60):
        for n in range(16):
            runner._local_jobs[f'local-{n:04}']['updated_at'] = 1000.0 + step
    for n in range(15):
        runner._local_jobs[f'local-{n:04}']['status'] = 'completed'
    assert index.revision - start > 900
    page = index.read_page(ctx(), mode='changes', after_revision=start)
    assert page['page']['outcome'] == 'complete' and page['page']['checkpoint'] == index.revision
    assert sorted(r['local_ref']['job_id'] for r in page['rows']) == [f'local-{n:04}' for n in range(16)]
    assert [r['lifecycle'] for r in page['rows']].count('completed') == 15
    live = index.read_page(ctx(), mode='changes', after_revision=active_start, lane='active')
    assert live['page']['outcome'] == 'complete'
    assert sum(r['deleted'] for r in live['rows']) == 15



def test_the_workers_lane_has_no_commands_and_starts_with_the_newest(tmp_path):
    runner = Runner(tmp_path)
    seed(runner, 120)
    with runner._local_jobs_lock:
        for i in range(60):
            runner._local_jobs[f'provider-{i:04d}'] = dict(
                row(f'provider-{i:04d}'), job_kind='', role='implement', created_at=100 + i)
    index = runner.local_metadata_handle()
    page = index.read_page(ctx(), lane='workers')
    ids = [r['local_ref']['job_id'] for r in page['rows']]
    assert page['page']['outcome'] == 'partial'
    # A command that ends between two pages does not expire the cursor.
    runner._local_jobs['local-0000']['updated_at'] = 2
    while page['page']['next_cursor']:
        page = index.read_page(ctx(), lane='workers', cursor=page['page']['next_cursor'])
        ids += [r['local_ref']['job_id'] for r in page['rows']]
    assert page['page']['outcome'] == 'complete'
    assert ids == [f'provider-{i:04d}' for i in reversed(range(60))]
    del runner._local_jobs['provider-0059']
    assert index.read_page(ctx(), lane='workers')['rows'][0]['local_ref']['job_id'] == 'provider-0058'


def test_changes_frozen_revision_removals_scope_and_journal(tmp_path):
    runner = Runner(tmp_path)
    seed(runner, 100)
    index = runner.local_metadata_handle()
    before = index.revision
    runner._local_jobs['local-0001']['status'] = 'failed'
    runner._local_jobs['local-0002']['session_id'] = 'B'
    del runner._local_jobs['local-0003']
    changes = index.read_page(ctx(), mode='changes', after_revision=before)
    assert changes['page']['outcome'] == 'complete'
    byid = {r['local_ref']['job_id']: r for r in changes['rows']}
    assert byid['local-0001']['lifecycle'] == 'failed'
    assert byid['local-0002']['deleted'] and byid['local-0003']['deleted']
    assert all(r['local_ref']['incarnation'] == index.incarnation for r in byid.values())
    first = index.read_page(ctx(), mode='changes', after_revision=0)
    upper = first['page']['revision']
    assert first['page']['checkpoint'] == 0
    runner._local_jobs['local-0000']['updated_at'] = 2
    cursor = first['page']['next_cursor']
    while cursor:
        page = index.read_page(ctx(), mode='changes', after_revision=0, cursor=cursor)
        assert page['page']['revision'] == upper
        cursor = page['page']['next_cursor']
    assert page['page']['checkpoint'] == upper < index.revision
    for i in range(JOURNAL_SIZE + 1):
        runner._local_jobs['local-0000']['updated_at'] = i
    assert index.read_page(ctx(), mode='changes', after_revision=0)['page']['outcome'] == 'expired'
    assert index.read_page(ctx(), mode='changes', after_revision=0, cursor=first['page']['next_cursor'])['page']['outcome'] == 'expired'



def test_a_failed_worker_says_why(tmp_path):
    runner = Runner(tmp_path)
    from harness.conversation_jobs import _worker_provenance_text
    headline = "[provenance] agentic_no_diff: require_diff: edit task produced no diff. Worker produced no changes in disposable"
    with runner._local_jobs_lock:
        runner._local_jobs['local-a'] = dict(row('local-a'), status='failed', role='implement', job_kind='',
                                             artifacts=[dict(type='error', headline=headline), None])
        runner._local_jobs['local-b'] = dict(row('local-b'), artifacts=[dict(type='error', headline=headline)])
    handle = runner.local_metadata_handle()
    why = lambda jid: handle.read_selected(ctx(), handle.ref(jid), lane='tasks', include_context=True)['selected_context']['failure']
    assert why('local-a')['text'] == 'edit task produced no diff'
    assert why('local-b') is None
    for empty in (True, False, None):
        facts = dict(worktree_diff_empty=empty, requested_mode='analysis' if empty else 'implement', failure_reason='disk full')
        runner._local_jobs['local-a']['artifacts'] = [dict(type='error', headline=_worker_provenance_text(facts))]
        assert why('local-a')['text'] == 'disk full'
    runner._local_jobs['local-a']['artifacts'] = [dict(type='error', headline='[provenance] agentic_no_diff: Worker produced no changes')]
    assert why('local-a') is None


def test_retained_history_and_classifications(tmp_path):
    runner = Runner(tmp_path)
    seed(runner, 1001)
    for i in range(205):
        runner._local_jobs[f'provider-{i:04d}'] = dict(row(f'provider-{i:04d}'), job_kind='', role='implement')
    runner._local_jobs['wave'] = dict(row('wave'), job_kind='parallel_wave', role='parallel_wave')
    runner._local_jobs['batch'] = dict(row('batch'), job_kind='run_command_batch', role='command_batch')
    runner._persist_local_jobs()
    # Memory keeps what disk keeps: a restart would reload the same 700.
    assert len(runner._local_jobs) == 700
    stored = json.loads((tmp_path / 'swarm_local_jobs.json').read_text())['jobs']
    # Newest 500 terminal command receipts + 200 provider/wave history.
    assert len(stored) == 700
    assert 'batch' in {r['id'] for r in stored}
    restarted = Runner(tmp_path)
    assert len(restarted._local_jobs) == 700
    kinds = set()
    cursor = None
    while True:
        page = runner.local_metadata_handle().read_page(ctx(), cursor=cursor)
        kinds.update(r['kind'] for r in page['rows'])
        cursor = page['page']['next_cursor']
        if cursor is None:
            break
    assert kinds == {'run_command', 'run_command_batch', 'parallel_wave', 'provider'}


def test_colon_identity_does_not_poison_retained_roster(tmp_path):
    runner = Runner(tmp_path)
    seed(runner, 3)
    index = runner.local_metadata_handle()
    runner._local_jobs['local-swarm-run_swarm:3'] = dict(
        row('local-swarm-run_swarm:3'), job_kind='', role='explore',
    )
    assert index.describe()['available'] is True
    page = index.read_page(ctx())
    assert page['page']['outcome'] == 'complete'
    ids = [r['local_ref']['job_id'] for r in page['rows']]
    assert 'local-0000' in ids
    assert 'local-swarm-run_swarm:3' not in ids



def test_failed_command_receipt_remains_unknown_in_projection(tmp_path, monkeypatch):
    runner = Runner(tmp_path)
    runner._register_command_job('local-command', command='echo safe', action_id='action')
    runner._checkpoint_command_job_launch('local-command')
    def fail(*args):
        raise OSError('disk failure')
    monkeypatch.setattr('harness.local_jobs_store.os.replace', fail)
    assert runner._finish_command_job('local-command', status='completed', summary='done', exit_code=0, output='done') is False
    row = runner.local_metadata_handle().read_page(ctx())['rows'][0]
    assert row['lifecycle'] == 'unknown' and row['receipts']['terminal'] is False
    assert row['receipts']['recovery'] is True


@pytest.mark.parametrize('contents', ['{"jobs":[null]}', '{"jobs":[{"id":""}]}', '{"jobs":{}}'])
def test_malformed_cold_history_never_claims_complete_empty(tmp_path, contents):
    (tmp_path / 'swarm_local_jobs.json').write_text(contents)
    runner = Runner(tmp_path)
    page = runner.local_metadata_handle().read_page(ctx())
    assert page['page']['outcome'] == 'unavailable'
    assert page['rows'] == []
