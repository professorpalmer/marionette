"""Candidate PM stores are the cancellation oracle; no mocked receipts."""
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from harness.api.scoped_cancellation import runtime_available
if not runtime_available():
    pytest.skip("requires exact PM cancellation contracts", allow_module_level=True)
from puppetmaster.contracts import JobRef
from puppetmaster.models import Task, TaskStatus
from puppetmaster.state import state_identity
from puppetmaster.store_contracts import task_binding
from puppetmaster.store_factory import create_store

from harness.api.jobs import make_job_services, post_swarm_cancel, get_cancellation_receipt
from harness.job_scoping import job_label_for_session, stamp_task_payload


@pytest.fixture
def case(tmp_path):
    store = create_store('sqlite', tmp_path / 'primary')
    job = store.create_job('cancel test', label=job_label_for_session('session-a'),
                           origin='marionette', session_id='session-a')
    repo = str(tmp_path / 'repo')
    store.save_task(Task(job_id=job.id, role='worker', instruction='test',
                        payload=stamp_task_payload({}, session_id='session-a', cwd=repo)))
    task = store.claim_next_task(job.id, 'owner-a')
    assert task is not None
    state = SimpleNamespace(store=store)
    svc = make_job_services(cfg=SimpleNamespace(repo=repo), sessions=SimpleNamespace(active='session-a'),
                            get_session=lambda: SimpleNamespace(state=lambda: state),
                            get_pilot=lambda: None)
    selection = {'version': 2, 'source': 'harness', 'session_id': 'session-a', 'repo': repo,
                 'job_ref': store.job_ref(job.id).as_dict(),
                 'bindings': [asdict(task_binding(task))]}
    return store, task, svc, {'selection': selection, 'request_id': 'request-a'}


def query(body):
    s = body['selection']
    return {k: [str(v)] for k, v in {**s['job_ref'], 'source': s['source'], 'repo': s['repo'],
                                'session_id': s['session_id'], 'request_id': body['request_id']}.items()}


def receipt(store, body):
    return store.get_cancellation_receipt(JobRef(**body['selection']['job_ref']), body['request_id'])



@pytest.mark.parametrize('change', [{'generation': 99}, {'lease_id': 'other'}])
def test_changed_generation_or_lease_never_cancels_successor(case, change):
    store, task, svc, body = case
    successor = replace(task, **change)
    store.save_task(successor)
    code, result = post_swarm_cancel(body, svc)
    assert code == 200 and result['receipt']['outcome'] == 'stale_binding'
    ref = JobRef(**body['selection']['job_ref'])
    assert not store.cancellation_pending(ref, task_binding(successor))
    assert not store.cancellation_pending(ref, task_binding(task))


def test_same_job_id_other_store_unchanged(case, tmp_path, monkeypatch):
    store, task, svc, body = case
    other = create_store('sqlite', tmp_path / 'other')
    monkeypatch.setattr('puppetmaster.models.new_id', lambda _: task.job_id)
    other.create_job('collision', label=job_label_for_session('session-a'))
    other.save_task(task)
    assert post_swarm_cancel(body, svc)[0] == 200
    other_ref = other.job_ref(task.job_id)
    assert other.get_cancellation_receipt(other_ref, body['request_id']) is None
    assert not other.cancellation_pending(other_ref, task_binding(task))
    wrong = {**body, 'selection': {**body['selection'], 'job_ref': other_ref.as_dict()}}
    assert post_swarm_cancel(wrong, svc)[0] == 409


@pytest.mark.parametrize('field', ['session', 'repo', 'store'])
def test_context_changes_before_write_have_no_receipt(case, field, tmp_path):
    store, _, svc, body = case
    original = store.list_task_refs
    def switch(*args, **kwargs):
        page = original(*args, **kwargs)
        if field == 'session': svc.sessions.active = 'other'
        elif field == 'repo': svc.cfg.repo = str(tmp_path / 'other')
        else: svc.get_session = lambda: SimpleNamespace(state=lambda: SimpleNamespace(store=None))
        return page
    store.list_task_refs = switch
    assert post_swarm_cancel(body, svc)[0] == 409
    assert receipt(store, body) is None



def test_terminal_receipt_and_missing_receipt_are_honest(case):
    store, task, svc, body = case
    assert get_cancellation_receipt(query(body), svc)[0] == 404
    store.save_task(replace(task, status=TaskStatus.COMPLETE))
    assert post_swarm_cancel(body, svc)[1]['receipt']['outcome'] == 'already_terminal'



def test_a_stop_follows_a_worker_that_moved_on(case):
    """The view of a busy swarm is always a little old, so the store follows each worker."""
    store, task, svc, body = case
    seen, original = body['selection']['bindings'][0], store.request_cancellation
    store.save_task(replace(task, status=TaskStatus.COMPLETE, lease_id=None, lease_owner=None))
    moved = store.get_task_by_id(task.id)

    def kernel(job_ref, request_id, bindings, *, follow=False):
        assert follow and [asdict(b) for b in bindings] == [seen]
        return original(job_ref, request_id, (task_binding(moved),))

    store.request_cancellation = kernel
    code, result = post_swarm_cancel(body, svc)
    assert code == 200 and result['selection']['bindings'] == [seen]
    assert list(result['receipt']['bindings']) == [asdict(task_binding(moved))]



def test_real_supervised_command_stops(case, tmp_path, monkeypatch):
    """PM supervises a real subprocess; its cancellation scope records observation."""
    import sys
    import threading
    import time
    import traceback
    from harness.local_model_manager import _pid_alive
    from puppetmaster.cancellation import cancellation_scope, JobCancelled
    from puppetmaster.adapters._streaming import run_streamed_subprocess
    store, task, svc, body = case
    monkeypatch.setenv('PUPPETMASTER_STATE_DIR', str(store.root))
    pid_file = tmp_path / 'command.pid'
    command = [sys.executable, '-c',
               'import os,time,pathlib; pathlib.Path(' + repr(str(pid_file)) + ').write_text(str(os.getpid())); time.sleep(30)']
    errors = []
    stopped = []
    def worker():
        try:
            with cancellation_scope(store, task):
                run_streamed_subprocess(command=command, env=None, task=task,
                                        sidecar_name='cancel-proof', timeout_seconds=15,
                                        cwd=str(tmp_path), start_new_session=True)
        except JobCancelled:
            stopped.append(True)
        except BaseException:
            errors.append(traceback.format_exc())
    thread = threading.Thread(target=worker)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        # write_text creates the file before it writes the pid: wait for the
        # content, not just the path (a fast macOS runner read '').
        while not (pid_file.exists() and pid_file.read_text().strip()) \
                and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert pid_file.exists() and pid_file.read_text().strip(), errors
        pid = int(pid_file.read_text())
        assert _pid_alive(pid)
        # The child writes its pid while the worker thread is still binding the
        # process and the store may refuse a snapshot read under that write
        # (Windows CI hit 409 here). The proof is that the process stops, so
        # retry the cancel briefly instead of asserting on the first attempt.
        # A loaded Windows runner can report job_cancel_unavailable for over
        # 3 s while the job is still binding (2026-09-09 and 2026-10-05).
        cancel_deadline = time.monotonic() + 10
        code, result = post_swarm_cancel(body, svc)
        while code != 200 and time.monotonic() < cancel_deadline:
            time.sleep(0.05)
            code, result = post_swarm_cancel(body, svc)
        assert code == 200, result
        thread.join(8)
        assert not thread.is_alive(), 'supervised worker did not stop'
        assert not errors, '\n'.join(errors)
        assert stopped, 'worker exited without observing cancellation'
        dead_deadline = time.monotonic() + 2
        while _pid_alive(pid) and time.monotonic() < dead_deadline:
            time.sleep(0.05)
        assert not _pid_alive(pid)
        code, result = get_cancellation_receipt(query(body), svc)
        assert code == 200 and result['receipt']['outcome'] == 'observed_stop'
        assert result['receipt']['cleanup'] == 'unknown'
    finally:
        thread.join(20)


def test_reconcile_original_receipt_after_new_tasks_appear(case):
    store, task, svc, body = case
    assert post_swarm_cancel(body, svc)[0] == 200
    extra = replace(task, id='new-task', generation=20)
    store.save_task(extra)
    assert get_cancellation_receipt(query(body), svc)[0] == 200
    assert post_swarm_cancel(body, svc)[0] == 200
    assert not store.cancellation_pending(JobRef(**body['selection']['job_ref']), task_binding(extra))



@pytest.mark.parametrize('case_fixture', ['case', 'real_session_case'])
def test_http_route_wiring_for_request_and_receipt(request, case_fixture):
    import json
    from harness.http_routes import build_get_routes, build_post_json_routes
    _, _, svc, body = request.getfixturevalue(case_fixture)
    class Services:
        def __getattr__(self, _):
            return lambda: svc
    sent = []
    handler = SimpleNamespace(_send=lambda code, value: sent.append((code, json.loads(value))))
    build_post_json_routes(Services())['/api/swarm/cancel'](handler, body)
    assert sent[-1][0] == 200 and sent[-1][1]['receipt']['outcome'] == 'requested'
    from urllib.parse import urlencode, urlsplit
    url = urlsplit('/api/swarm/cancellation-receipt?' + urlencode(query(body), doseq=True))
    build_get_routes(Services())['/api/swarm/cancellation-receipt'](handler, url, query(body))
    assert sent[-1] == sent[-2]


@pytest.fixture
def real_session_case(case):
    from harness.session import Session
    from harness.state import DurableState
    store, task, svc, body = case
    session = Session.__new__(Session)
    session.state_dir = str(store.root)
    first, second = session.state(), session.state()
    assert isinstance(first, DurableState) and isinstance(second, DurableState)
    assert first.store is second.store
    assert state_identity(first.store.root) == state_identity(second.store.root)
    svc.get_session = lambda: session
    return store, task, svc, body
