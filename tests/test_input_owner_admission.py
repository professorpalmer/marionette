"""A captured, replaced runner cannot admit new input into the shared live store."""
from types import SimpleNamespace
import threading

import pytest

from harness.api import session_control
from harness.input_receipts import InputReceiptError
from tests.test_input_receipts_integration import session  # noqa: F401



from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.pilot_replacement import LivePilotReplacement, prepare_replacement
from harness.input_receipts import session_input_store
from tests.test_input_receipts_integration import services



def owned_services(session):
    svc = services(session)
    box = SimpleNamespace(pilot=session)
    svc.get_pilot = lambda: box.pilot
    svc.get_runners = lambda: {session.harness_session_id: box.pilot}
    svc.get_sessions = lambda: SimpleNamespace(active=box.pilot.harness_session_id)
    svc.pilot_swap_lock = threading.RLock()
    return svc, box


@pytest.mark.parametrize('route', ['post_session_queue', 'post_session_steer'])
@pytest.mark.parametrize('text', ['', ' \n\t ', 123])
def test_empty_or_invalid_text_without_attachments_has_no_receipt(session, route, text):
    svc, _ = owned_services(session)
    status, _ = getattr(session_control, route)({'text': text}, svc)
    assert status == 400
    assert session.input_receipts() == []
    assert session.list_prompts() == []


@pytest.mark.parametrize('route', ['post_session_queue', 'post_session_steer'])
def test_real_replacement_refuses_validation_reservation(session, monkeypatch, route):
    svc, box = owned_services(session)
    entered, release = threading.Event(), threading.Event()
    validate = session_control._validate_upload_images
    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return validate(*args, **kwargs)
    monkeypatch.setattr(session_control, '_validate_upload_images', blocked)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(getattr(session_control, route), {'text': 'retained'}, svc)
        assert entered.wait(5)
        try:
            with svc.pilot_swap_lock, pytest.raises(RuntimeError, match='admission'):
                with LivePilotReplacement(session):
                    pytest.fail('replacement entered during input validation')
            assert session.input_receipts() == []
        finally:
            release.set()
        assert future.result(5)[0] == 200
    new = type(session)(session.config)
    with svc.pilot_swap_lock, LivePilotReplacement(session) as replacement:
        prepare_replacement(session, new, session.harness_session_id, session.state_dir,
                            session._history, actions_snapshot=replacement.actions_snapshot)
        box.pilot = new
        replacement.commit()
    rows = new.input_receipts()
    assert [r['original_text'] for r in rows] == ['retained']
    projections = new.list_prompts() if route.endswith('queue') else list(new._session_actions)
    assert len(projections) == 1
    assert (projections[0]['id'] if isinstance(projections[0], dict) else projections[0].id) == rows[0]['id']
    calls = []
    session.pilot = SimpleNamespace(chat=lambda *_a, **_k: calls.append('provider'))
    list(session.send('stale'))
    assert calls == []



@pytest.mark.parametrize('route,mode,kind', [
    ('queue', None, 'documents'), ('queue', 'interrupt', 'images'),
    ('steer', None, 'images'), ('steer', 'follow_up', 'documents'),
])
def test_attachment_only_real_http_handler(session, monkeypatch, owned_server, route, mode, kind):
    """Exercise HTTP parsing/auth/routing over a socketpair without binding a port."""
    import socket
    import json
    svc = services(session)
    monkeypatch.setattr(owned_server, '_session_control_services', lambda: svc)
    monkeypatch.setattr(owned_server, '_POST_JSON_ROUTES', None)
    monkeypatch.setattr('harness.vision.session_supports_native_images', lambda *_: True)
    path = Path(svc.upload_dir) / 'attachment.txt'
    content = b'exact HTTP attachment\n'
    path.write_bytes(content)
    body = {kind: [{'path': str(path)}] if kind == 'documents' else [str(path)]}
    if mode:
        body['delivery_mode'] = mode
    data = json.dumps(body).encode()
    client, server = socket.socketpair()
    client.settimeout(5)
    request = (f'POST /api/session/{route} HTTP/1.1\r\nHost: localhost\r\n'
               f'X-Harness-Token: {owned_server._TOKEN}\r\nContent-Type: application/json\r\n'
               f'Content-Length: {len(data)}\r\nConnection: close\r\n\r\n').encode() + data
    def serve():
        with server:
            owned_server.Handler(server, ('127.0.0.1', 1), SimpleNamespace(server_name='localhost', server_port=0))
    try:
        with ThreadPoolExecutor() as pool:
            future = pool.submit(serve)
            client.sendall(request)
            chunks = []
            while True:
                chunk = client.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            # Close our side like a real client, so the server linger close ends now.
            client.shutdown(socket.SHUT_WR)
            future.result(5)
    finally:
        client.close()
    headers, raw = b''.join(chunks).split(b'\r\n\r\n', 1)
    assert b' 200 ' in headers.split(b'\r\n', 1)[0], raw
    payload = json.loads(raw)
    assert payload['ok'], payload
    row, = session.input_receipts()
    assert row['original_text'] == ''
    assert session_input_store(session).attachment(row['attachments'][0]['ref']) == content
    ids = {r['id'] for r in session.list_prompts()} | {a.id for a in session._session_actions}
    assert row['id'] in ids



def test_stop_during_validation_cannot_create_late_receipt(session, monkeypatch):
    svc, _ = owned_services(session)
    entered, release = threading.Event(), threading.Event()
    original = session_control._validate_upload_images
    def validate(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(session_control, '_validate_upload_images', validate)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(session_control.post_session_steer, {'text': 'cancel this pending input'}, svc)
        assert entered.wait(5)
        try:
            pool.submit(session.interrupt).result(2)
        finally:
            release.set()
        code, result = future.result(5)
    assert code >= 400 and result['code'] == 'input_stopped'
    assert session.input_receipts() == []
    assert list(session._session_actions) == []



def test_late_stop_and_checkpoint_cannot_recreate_deleted_owner(session, monkeypatch, owned_server):
    from harness.api.sessions import handle_session_delete
    from harness.session_runners import SessionRunnerRegistry
    registry = SessionRunnerRegistry()
    sid = session.harness_session_id
    registry.get_or_create(sid, lambda: session)
    writes = []
    svc = SimpleNamespace(runners=registry, pilot_swap_lock=threading.RLock(),
        sessions=SimpleNamespace(active=sid, delete=lambda _: None),
        sessions_state_dir=lambda: session.state_dir, diag=lambda *_: None,
        clear_active_pilot=lambda: None)
    monkeypatch.setattr('harness.hooks.run_hooks', lambda *_: None)
    monkeypatch.setattr('harness.api.sessions.remove_session_transcript', lambda *_a, **_k: None)
    assert handle_session_delete(sid, svc)[0] == 200
    monkeypatch.setattr(owned_server, '_runners', registry)
    monkeypatch.setattr(owned_server, 'save_transcript', lambda *_a, **_k: writes.append(True))
    owned_server._persist_turn_transcript({'session_id': sid, 'pilot': session})
    with pytest.raises(InputReceiptError):
        session.retire_input_receipts_after_stop()
    assert not writes
    assert session.input_receipts() == []


def test_a_change_of_the_model_keeps_what_the_session_learned(session):
    kernel = object()
    learned = {
        '_first_objective': 'port it', '_session_findings': [{'headline': 'a fault'}],
        '_corrections': ['no, the other file'], '_turn_count': 3, '_total_tool_calls': 9,
        '_has_tool_failure': True, '_error_then_recovery_seen': True, '_distilled_findings_hwm': 1,
        '_distilled_tool_calls_hwm': 8, '_distilled_corrections_hwm': 1,
        '_pending_reviews': {'rev-1': {'id': 'rev-1', 'files': []}},
    }
    for name, value in learned.items():
        setattr(session, name, value)
    session._ipython_kernel = kernel
    new = type(session)(session.config)
    with LivePilotReplacement(session) as replacement:
        prepare_replacement(session, new, session.harness_session_id, session.state_dir,
                            session._history, actions_snapshot=replacement.actions_snapshot)
        replacement.commit()
    assert {name: getattr(new, name) for name in learned} == learned
    assert new._session_findings is not session._session_findings
    assert new._ipython_kernel is kernel
