"""Native foreground lane regressions extracted from the combined suite."""
import json
import pytest

pytest.importorskip('harness.job_readmodel', reason='requires companion PR2 metadata reader')
from harness.local_job_metadata import JOURNAL_SIZE
from test_local_job_metadata import Runner, ctx, row, seed


def native_fixture(path, terminal_count=3200, active_count=1):
    """Callable integration fixture: real LocalJobsMixin; foreground IDs sort last."""
    runner = Runner(path)
    seed(runner, terminal_count)
    with runner._local_jobs_lock:
        for i in range(active_count):
            jid = f'zz-active-{i:04d}'
            runner._local_jobs[jid] = dict(row(jid), status='running', terminal_receipt=None)
    return runner



def test_native_active_continuation_survives_busy_and_terminal_writes(tmp_path):
    runner = native_fixture(tmp_path, active_count=121)
    index = runner.local_metadata_handle()
    first = index.read_page(ctx(), lane='active')
    checkpoint = first['page']['revision']
    assert first['page']['checkpoint'] == 0
    ids = [r['local_ref']['job_id'] for r in first['rows']]
    cursor = first['page']['next_cursor']
    while cursor:
        # Saturating HISTORY's journal must not erase the active journal.
        for i in range(JOURNAL_SIZE + 1):
            runner._local_jobs['local-0000']['updated_at'] = i
        runner._local_jobs['zz-active-0120']['updated_at'] += 1
        page = index.read_page(ctx(), lane='active', cursor=cursor)
        assert page['page']['outcome'] in ('partial', 'complete')
        assert page['page']['revision'] == checkpoint
        assert page['page']['scanned'] <= 51 and len(page['rows']) <= 50
        assert len(json.dumps(page).encode()) <= 32768
        ids.extend(r['local_ref']['job_id'] for r in page['rows'])
        cursor = page['page']['next_cursor']
    assert len(ids) == len(set(ids)) == 121
    assert page['page']['checkpoint'] == checkpoint
    changes = index.read_page(ctx(), lane='active', mode='changes', after_revision=checkpoint)
    assert changes['page']['outcome'] == 'complete'
    assert changes['page']['checkpoint'] == index.active_revision
    assert {r['local_ref']['job_id'] for r in changes['rows']} == {'zz-active-0120'}
    assert index.read_page(ctx(), mode='changes', after_revision=0)['page']['outcome'] == 'expired'
