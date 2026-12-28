from contextlib import closing
from puppetmaster.cancellation import is_cancelled
from tests.test_scoped_job_artifacts import stores
from harness.api import jobs



def store_dump(store):
    import sqlite3
    with closing(sqlite3.connect(store.root / 'state.sqlite3')) as connection:
        return list(connection.iterdump())


def selection(qs, **changes):
    values = {key: value[0] for key, value in qs.items()}
    values.update(changes)
    return {'version': 1, 'job_ref': {'job_id': values.pop('job_id'),
            'state_id': values.pop('state_id')}, **values}


def test_local_real_event_and_record_are_scoped(stores, tmp_path):
    import threading
    from harness.local_jobs import LocalJobsMixin
    _, _, svc, qs = stores
    pilot = LocalJobsMixin()
    pilot.harness_session_id = 'session-a'
    pilot.config = svc.cfg
    pilot._local_jobs_lock = threading.RLock()
    pilot._local_jobs_path = str(tmp_path / 'local-jobs.json')
    pilot._local_jobs = {jid: {'id': jid, 'session_id': 'session-a', 'cwd': svc.cfg.repo,
                              'status': 'running'} for jid in ('local-selected', 'local-other')}
    pilot._local_job_cancels = {jid: threading.Event() for jid in pilot._local_jobs}
    svc.get_pilot = lambda: pilot
    pilot._initialize_local_metadata_locked()
    ref = {**selection(qs, source='local', job_id='local-selected', state_id=None),
           'local_incarnation': pilot.local_metadata_handle().incarnation}
    assert jobs.post_swarm_cancel({'selection': ref}, svc)[0] == 200
    assert pilot._local_job_cancels['local-selected'].is_set()
    assert not pilot._local_job_cancels['local-other'].is_set()
    assert pilot.get_local_job('local-selected')['status'] == 'cancelled'
    assert pilot.get_local_job('local-other')['status'] == 'running'
    assert not is_cancelled('local-selected')
