"""Session lifecycle uses real durable queues without provider execution."""
from dataclasses import replace

import pytest

from harness.session_runners import SessionRunnerRegistry
from harness.sessions import SessionStore
from tests.test_session_queue_durability import factory  # noqa: F401


@pytest.fixture
def server(factory, tmp_path, monkeypatch):
    import harness.server as srv
    monkeypatch.setattr(srv, '_cfg', replace(factory().config, state_dir=str(tmp_path)))
    monkeypatch.setattr(srv, '_sessions', SessionStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(srv, '_runners', SessionRunnerRegistry(max_concurrent_sessions=2))
    monkeypatch.setattr(srv, '_pilot', None)
    monkeypatch.setattr(srv, '_build_conversational_pilot', lambda **kw: factory(''))
    monkeypatch.setattr(srv, '_save_workspace_driver', lambda *_: None)
    monkeypatch.setattr(srv, '_apply_model_context_window', lambda: None)
    monkeypatch.setattr('harness.hooks.run_hooks', lambda *_: None)
    return srv


def attach(srv, title):
    sid = srv._sessions.create(title)['id']
    pilot = srv._attach_view(sid, defer_cold_build=False)
    pilot.enqueue_prompt(title)
    return sid, pilot


@pytest.mark.parametrize('clear', [False, True])
def test_last_delete_clears_pilot_without_rebinding(server, clear):
    from harness.api.sessions import post_sessions_clear
    sid, old = attach(server, 'A')
    owner = old._prompt_queue_owner
    if clear:
        code, body = post_sessions_clear(server._session_services())
    else:
        code, body = server._handle_session_delete(sid)
    assert code == 200
    assert body['active'] is None
    assert server._pilot is None
    assert server._runners.active_view_id is None
    assert old._prompt_queue_owner == owner
    sid_b, new = attach(server, 'B')
    assert new is not old
    assert [p['text'] for p in new.list_prompts()] == ['B']



def test_failed_attach_restores_store_active(server):
    from harness.api.sessions import post_sessions_attach
    a, busy = attach(server, 'A')
    server._runners._max = 1
    b = server._sessions.create('B')['id']
    server._sessions.switch(a)
    busy._busy.acquire()
    try:
        code, body = post_sessions_attach({'id': b}, server._session_services())
        assert code == 409
        assert server._sessions.active == a
        assert server._runners.active_view_id == a
        assert server._pilot is busy
    finally:
        busy._busy.release()



def test_last_delete_state_poll_is_idle_without_rearming_resume(server):
    from harness.api.session_control import get_session_state
    sid, old = attach(server, 'A')
    assert server._handle_session_delete(sid)[0] == 200
    code, body = get_session_state({'rearm_resume': ['1'], 'session_id': [sid]}, server._session_control_services())
    assert code == 200
    assert body == {'state': 'idle', 'pending_swarms': False, 'resume_pending': False,
                    'runners': {}, 'active_view_id': None, 'goal': {}, 'todos': {}}
    assert old.harness_session_id == sid



@pytest.mark.parametrize('operation', ['swap', 'rebuild'])
def test_live_replacement_preserves_independent_transcript_and_receipts(server, operation):
    from copy import deepcopy
    from harness.input_receipts import session_input_store
    sid, old = attach(server, 'A')
    store = session_input_store(old)
    receipt = old.list_prompts()[0]
    old._history.append({'role': 'user', 'content': [{'type': 'text', 'text': 'native'}],
                         'input_id': receipt['id'], 'opaque': {'nested': [1]}})
    old._display_transcript = [{'type': 'tool', 'id': 'card', 'opaque': {'nested': [2]}}]
    old._session_job_ids = ['job-1']
    old._auto_distill = True
    old._stop_holds_idle = True
    old._cold_input_hold = True
    history, display = deepcopy(old._history), deepcopy(old._display_transcript)
    if operation == 'swap':
        server._perform_pilot_swap('offline-model')
    else:
        server._rebuild_pilot_and_session()
    new = server._pilot
    assert session_input_store(new) is store
    assert new._history == history and new._display_transcript == display
    assert new._session_job_ids == ['job-1']
    assert new._auto_distill and new._stop_holds_idle and new._cold_input_hold
    old._history[-1]['opaque']['nested'].append(3)
    old._display_transcript[0]['opaque']['nested'].append(4)
    old._session_job_ids.append('late-job')
    assert new._history == history and new._display_transcript == display
    assert new._session_job_ids == ['job-1']
    assert new.list_prompts()[0]['id'] == receipt['id']



@pytest.mark.parametrize('operation', ['swap', 'rebuild'])
@pytest.mark.parametrize('failure', ['construct', 'bind'])
def test_failed_replacement_keeps_old_runner_usable(server, monkeypatch, operation, failure):
    from harness.input_receipts import session_input_store
    sid, old = attach(server, 'A')
    store = session_input_store(old)
    driver = old.config.driver
    action = old.enqueue_steer('keep this admitted input on failure')
    folded, closed = [], []
    monkeypatch.setattr(server, '_freeze_pilot_meters_into_boot_carry', lambda p: folded.append(p))
    monkeypatch.setattr(old, 'release_warm_acp', lambda **k: closed.append(k))
    def fail(*a, **k):
        raise RuntimeError('injected failure')
    if failure == 'bind':
        monkeypatch.setattr(server, '_bind_pilot_services', fail)
    else:
        monkeypatch.setattr('harness.conversation.ConversationalSession.__init__', fail)
    server._cfg.driver = 'offline-model'
    with pytest.raises(RuntimeError, match='injected failure'):
        if operation == 'swap':
            server._perform_pilot_swap('offline-model')
        else:
            server._cfg.driver = 'offline-model'
            server._rebuild_pilot_and_session()
    assert server._pilot is old and server._runners.get(sid) is old
    assert server._cfg.driver == driver
    assert session_input_store(old) is store
    assert [p['text'] for p in old.list_prompts()] == ['A']
    assert folded == [] and closed == []
    assert [a.id for a in old._session_actions] == [action.id]
    assert store.get(action.id)['status'] == 'accepted'
    assert not old._session_actions.closed
    assert not old._busy.locked()
    assert not getattr(old, '_replacement_retired', False)


@pytest.mark.parametrize('operation', ['swap', 'rebuild'])
def test_live_attachment_ids_survive_but_cold_attach_holds(server, tmp_path, operation):
    from harness.input_receipts import session_input_store
    sid, old = attach(server, 'A')
    uploads = tmp_path / 'uploads'
    uploads.mkdir()
    image = uploads / 'image.png'
    document = uploads / 'document.txt'
    image.write_bytes(b'native pixels')
    document.write_text('native document')
    queued = old.enqueue_prompt('  exact input\n', images=[str(image)],
                                documents=[str(document)], upload_root=str(uploads))
    old_store = session_input_store(old)
    if operation == 'swap':
        server._perform_pilot_swap('offline-model')
    else:
        server._rebuild_pilot_and_session()
    new = server._pilot
    assert new.list_prompts()[-1] == queued
    assert session_input_store(new) is old_store
    receipt = old_store.get(queued['id'])
    assert receipt['original_text'] == '  exact input\n'
    assert {a['kind'] for a in receipt['attachments']} == {'image', 'document'}
    assert {a['ref'] for a in receipt['attachments']} == set(queued['images'] + queued['documents'])
    server._runners.drop(sid, notify=False)
    cold = server._attach_view(sid, defer_cold_build=False)
    assert session_input_store(cold) is not old_store
    assert session_input_store(cold).instance != old_store.instance
    assert cold.list_prompts() == []
    assert [p['id'] for p in cold.held_prompts()] == [p['id'] for p in new.list_prompts()]
    assert cold._pop_next_prompt() == {}



@pytest.mark.parametrize('operation', ['swap', 'rebuild'])
def test_repeated_replacement_folds_meters_once_at_old_rates(server, monkeypatch, operation):
    sid, old = attach(server, 'A')
    carry = dict(server._BOOT_METER_CARRY)
    cost = server._BOOT_CARRY_COST_USD
    model_rows = dict(server._BOOT_PILOT_BY_MODEL)
    try:
        server._BOOT_METER_CARRY.clear()
        server._BOOT_PILOT_BY_MODEL.clear()
        server._BOOT_CARRY_COST_USD = 0.0
        old._tokens_in = 1_000_000
        old._tokens_used = 1_000_000
        old._tokens_out = 0
        old._tokens_cached = 0
        monkeypatch.setattr(server, '_resolve_prices_for_runner',
                            lambda p: (5.0, 25.0) if p is old else (0.1, 0.3))
        closed = []
        monkeypatch.setattr(old, 'release_warm_acp', lambda **k: closed.append(k))
        expected = server._session_cost_split(old, 5.0, 25.0)
        for _ in range(3):
            if operation == 'swap':
                server._perform_pilot_swap('offline-model')
            else:
                server._cfg.driver = 'offline-model'
                server._rebuild_pilot_and_session()
            assert server._BOOT_CARRY_COST_USD == pytest.approx(expected)
            assert server._pilot._tokens_in == 0
            assert server._boot_usage_meters()['_tokens_in'] == 1_000_000
        assert len(closed) == 1
        assert old._tokens_in == 0
    finally:
        server._BOOT_METER_CARRY.clear()
        server._BOOT_METER_CARRY.update(carry)
        server._BOOT_PILOT_BY_MODEL.clear()
        server._BOOT_PILOT_BY_MODEL.update(model_rows)
        server._BOOT_CARRY_COST_USD = cost


@pytest.mark.parametrize('operation', ['swap', 'rebuild'])
def test_constructor_barrier_turn_admission_is_consistent(server, monkeypatch, operation):
    import threading
    from harness.conversation import ConvEvent, ConversationalSession
    from harness.input_receipts import session_input_store
    sid, old = attach(server, 'A')
    before = session_input_store(old).path.read_bytes()
    reached, finish = threading.Event(), threading.Event()
    construct = ConversationalSession.__init__
    errors, calls = [], []
    def paused_constructor(new, *a, **k):
        reached.set()
        assert finish.wait(5)
        construct(new, *a, **k)
    monkeypatch.setattr(ConversationalSession, '__init__', paused_constructor)
    def synthetic_send(*a, **k):
        calls.append(a)
        yield ConvEvent('notice', {'message': 'turn holds busy until closed'})
    monkeypatch.setattr(old, '_send_locked', synthetic_send)
    def replace():
        try:
            if operation == 'swap':
                server._perform_pilot_swap('offline-model')
            else:
                server._rebuild_pilot_and_session()
        except BaseException as e:
            errors.append(e)
    worker = threading.Thread(target=replace)
    worker.start()
    stream = None
    try:
        assert reached.wait(5)
        stream = old.send('construction race')
        first = next(stream)
        if operation == 'swap':
            assert first.kind == 'error' and calls == []
        else:
            assert first.kind == 'notice' and len(calls) == 1
            assert old._busy.locked()
        finish.set()
        worker.join(5)
        assert not worker.is_alive()
        if operation == 'swap':
            assert errors == [] and server._pilot is not old
        else:
            assert len(errors) == 1 and 'busy' in str(errors[0])
            assert server._pilot is old and server._runners.get(sid) is old
        assert session_input_store(old).path.read_bytes() == before
    finally:
        finish.set()
        worker.join(5)
        if stream is not None:
            stream.close()



@pytest.mark.parametrize('callback', ['_checkpoint_transcript', '_finalize_turn'])
def test_retired_stream_callback_cannot_overwrite_replacement_transcript(server, callback):
    from harness.sessions import load_transcript
    sid, old = attach(server, 'A')
    old._history.append({'role': 'user', 'content': 'before swap'})
    server._perform_pilot_swap('offline-model')
    new = server._pilot
    new._history.append({'role': 'assistant', 'content': 'after swap'})
    server._checkpoint_transcript({'session_id': sid, 'pilot': new})
    before = load_transcript(server._cfg.state_dir, sid)
    getattr(server, callback)({'session_id': sid, 'pilot': old})
    assert load_transcript(server._cfg.state_dir, sid) == before
