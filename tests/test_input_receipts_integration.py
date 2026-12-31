"""Production API, native publication, and disposable archive evidence."""
import base64
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.api.session_control import SessionControlServices, post_session_queue, post_session_steer
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.input_receipts import InputReceiptStore, InputReceiptError, session_input_store
from harness.sessions import save_transcript, load_transcript


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.conversation.prov.build_pilot', lambda *_: SimpleNamespace())
    for name in ('SkillStore', 'RuleStore'):
        monkeypatch.setattr('harness.conversation.' + name, lambda *_a, **_k: SimpleNamespace(list=lambda *_: []))
    monkeypatch.setattr('harness.conversation.MemoryStore', lambda *_a, **_k: SimpleNamespace(render_block=lambda *_a, **_k: ''))
    monkeypatch.setattr('harness.conversation.WikiClient', lambda *_a, **_k: SimpleNamespace(configured=False))
    monkeypatch.setattr('harness.plugin_registry.list_enabled_plugin_skills', lambda *_a, **_k: [])
    monkeypatch.setattr('harness.browser_auth.ensure_shared_browser_env', lambda: {})
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), repo='', swarm_adapter='demo', driver='test-model'))
    s.harness_session_id = 'receipts-test'
    s.bind_prompt_queue(str(tmp_path), s.harness_session_id)
    return s


def services(session):
    upload_dir = Path(session.state_dir) / 'uploads'
    upload_dir.mkdir(exist_ok=True)
    return SessionControlServices(cfg=session.config, get_pilot=lambda: session,
        get_runners=lambda: {session.harness_session_id: session}, gate_active_pilot_ready=lambda: None,
        stash_put=lambda *_: '', save_active_transcript=lambda: None,
        upload_dir=str(upload_dir), diag=lambda *_a, **_k: None)


def seed_history(session):
    # Complete tool pair and opaque data must survive strict receipt publication.
    session._history.extend([
        {'role': 'user', 'content': 'earlier input'},
        {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'tool-1', 'type': 'function',
            'function': {'name': 'read_file', 'arguments': '{}'}, 'thought_signature': 'opaque'}],
         'reasoning_content': 'opaque reasoning'},
        {'role': 'tool', 'tool_call_id': 'tool-1', 'content': 'tool result'},
    ])
    raw = session.export_transcript_data()
    save_transcript(session.state_dir, session.harness_session_id, raw)
    return copy.deepcopy(raw['history'])


def test_api_preserves_original_and_distinct_equal_input_ids(session):
    svc = services(session)
    original = '  Duplicate exact text\n'
    responses = [post_session_steer({'text': original}, svc) for _ in range(2)]
    assert all(code == 200 for code, _ in responses)
    receipts = session.input_receipts()
    assert [r['original_text'] for r in receipts] == [original, original]
    assert len({r['id'] for r in receipts}) == 2
    assert [a.id for a in session._session_actions] == [r['id'] for r in receipts]
    before = seed_history(session)
    events = list(session._check_and_inject_steer())
    assert len(events) == 2
    assert all(r['status'] == 'injected' for r in session.input_receipts())
    disk = load_transcript(session.state_dir, session.harness_session_id)
    assert disk['history'][:len(before)] == before
    assert [r['input_id'] for r in disk['history'][len(before):]] == [r['id'] for r in receipts]


def test_retry_key_deduplicates_projection_and_conflict_rejects(session):
    svc = services(session)
    body = {'text': ' exact \n', 'retry_key': 'same'}
    first = post_session_queue(body, svc)
    second = post_session_queue(body, svc)
    assert first[0] == second[0] == 200
    assert first[1]['item']['id'] == second[1]['item']['id']
    assert len(session.list_prompts()) == 1
    code, error = post_session_queue({**body, 'text': 'different'}, svc)
    assert code >= 400 and error['code'] == 'input_retry_conflict'
    assert len(session.input_receipts()) == 1



def test_new_admission_blocks_stale_archive_prune(session):
    from harness import chat_archive
    seed_history(session)
    session.enqueue_prompt('before')
    catalog = [{'id': session.harness_session_id, 'archived': True}]
    chat_archive.ingest_all(session.state_dir, sessions=catalog)
    session.enqueue_prompt('after')
    assert chat_archive.prune_ingested_transcripts(session.state_dir, catalog)['pruned'] == 0


def test_retained_mention_cannot_read_unowned_path(session):
    svc = services(session)
    uploaded = Path(svc.upload_dir) / 'note.txt'
    uploaded.write_bytes(b'exact upload')
    outside = Path(session.state_dir) / 'private.txt'
    outside.write_bytes(b'not an upload')
    original = '@"' + str(uploaded) + '" @"' + str(outside) + '"'
    code, result = post_session_queue({'text': original}, svc)
    assert code == 200, result
    row = session.input_receipts()[0]
    assert len(row['attachments']) == 1
    assert session_input_store(session).attachment(row['attachments'][0]['ref']) == b'exact upload'


def test_native_revision_conflict_does_not_overwrite_new_history(session):
    store = session_input_store(session)
    row = store.admit('new user')
    store.prepare_delivery(row['id'])
    competing = {'history': [{'role': 'assistant', 'content': 'newer writer'}]}
    save_transcript(session.state_dir, session.harness_session_id, competing)
    with pytest.raises(InputReceiptError):
        store.publish_injected([row['id']], {'history': [{'role': 'user', 'content': 'new user', 'input_id': row['id']}]})
    assert load_transcript(session.state_dir, session.harness_session_id) == competing



def test_handoff_token_is_one_use(session):
    svc = services(session)
    code, result = post_session_queue({'text': 'handoff'}, svc)
    assert code == 200
    input_id = result['item']['id']
    code, result = post_session_queue({'handoff': input_id}, svc)
    assert code == 200
    store = session_input_store(session)
    token = result['item']['handoff_token']
    store.prepare_delivery(input_id, handoff_token=token)
    with pytest.raises(InputReceiptError):
        store.prepare_delivery(input_id, handoff_token=token)
    assert session.list_prompts() == []



def test_drain_stop_barrier(session, monkeypatch):
    svc = services(session)
    post_session_steer({'text': 'drain race'}, svc)
    drained, release = threading.Event(), threading.Event()
    original = session._publish_input_actions
    def pause(actions, contents, **kwargs):
        drained.set()
        assert release.wait(3)
        return original(actions, contents, **kwargs)
    monkeypatch.setattr(session, '_publish_input_actions', pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        injecting = pool.submit(lambda: list(session._check_and_inject_steer()))
        assert drained.wait(3)
        session.interrupt()
        release.set()
        assert injecting.result(timeout=3) == []
    assert session.input_receipts()[0]['status'] == 'dropped'
    assert session.export_history() == []



def test_compaction_admission_barrier_preserves_both_documents(session, monkeypatch):
    from harness.history_compaction_journal import commit_compacted_transcript
    from harness.compaction_archive import load_compaction_archive_page
    original_history = seed_history(session)
    source = load_transcript(session.state_dir, session.harness_session_id)
    target = {**source, 'history': [{'role': 'user', 'content': 'compacted context'}]}
    store = session_input_store(session)
    entered, release, compact_started = threading.Event(), threading.Event(), threading.Event()
    original_write = store._write
    def pause(data):
        entered.set()
        assert release.wait(30)
        original_write(data)
    monkeypatch.setattr(store, '_write', pause)
    def compact():
        compact_started.set()
        commit_compacted_transcript(session.state_dir, session.harness_session_id, source, target, original_history)
    with ThreadPoolExecutor(max_workers=2) as pool:
        admission = pool.submit(session.enqueue_prompt, 'during compaction')
        assert entered.wait(30)
        compaction = pool.submit(compact)
        assert compact_started.wait(30)
        assert not compaction.done()
        release.set()
        assert admission.result(timeout=30)['id']
        compaction.result(timeout=30)
    assert session.input_receipts()[0]['original_text'] == 'during compaction'
    assert load_transcript(session.state_dir, session.harness_session_id) == target
    archived, _ = load_compaction_archive_page(session.state_dir, session.harness_session_id, limit=100)
    assert archived == original_history



@pytest.mark.parametrize("mode", ["chat", "auto"])
def test_stream_ack_and_synthetic_provider_see_strict_receipt(session, monkeypatch, mode):
    import io
    from harness.api.streams import StreamServices, stream_chat, stream_auto
    svc_control = services(session)
    image = Path(svc_control.upload_dir) / 'native.png'
    pixels = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6nAAAAABJRU5ErkJggg==')
    image.write_bytes(pixels)
    document = Path(svc_control.upload_dir) / 'native.txt'
    document.write_text('exact document body')
    original = '  direct original\n'
    calls = []
    class SyntheticPilot:
        name = 'synthetic'
        def chat(self, messages, tools=None, system=None):
            rows = session.input_receipts()
            assert len(rows) == 1 and rows[0]['status'] == 'injected'
            assert rows[0]['original_text'] == original
            disk = load_transcript(session.state_dir, session.harness_session_id)
            assert rows[0]['id'] in disk['history'][-1]['input_ids']
            assert all('input_id' not in row and 'input_ids' not in row for row in messages)
            encoded = json.dumps(messages)
            assert base64.b64encode(pixels).decode() in encoded
            assert 'exact document body' in encoded
            calls.append(True)
            return SimpleNamespace(text='{"say":"synthetic complete","actions":[]}', error=None,
                                   tokens_out=0, tokens_in=0, meta={})
    session.pilot = SyntheticPilot()
    monkeypatch.setattr('harness.vision.pilot_supports_native_images', lambda *_a, **_k: True)
    class Handler:
        wfile = io.BytesIO()
        statuses = []
        def send_response(self, status):
            self.statuses.append(status)
            rows = session.input_receipts()
            assert rows[0]['original_text'] == original
            assert rows[0]['status'] == 'accepted'
        def send_header(self, *_args): pass
        def _cors(self): pass
        def end_headers(self): pass
        def _send(self, status, body):
            raise AssertionError((status, body))
    handler = Handler()
    svc = StreamServices(cfg=session.config, sessions=SimpleNamespace(active='', set_title_if_default=lambda *_: None),
        get_pilot=lambda: session, get_session=lambda: session, ensure_pilot_matches_driver=lambda: None,
        maybe_refresh_codegraph=lambda *_: None, pilot_preflight=lambda: None,
        checkpoint_transcript=lambda *_: None, finalize_turn=lambda *_: None,
        upload_dir=svc_control.upload_dir, auto_budget_from_env=lambda: None)
    if mode == 'chat':
        stream_chat(handler, original, [str(image)], svc, documents=[{'path': str(document)}])
    else:
        stream_auto(handler, original, svc, images=[str(image)], documents=[{'path': str(document)}])
    assert handler.statuses == [200]
    assert calls, handler.wfile.getvalue().decode()
    assert session.input_receipts()[0]['status'] == 'injected'



def test_an_interrupt_keeps_the_queue_and_a_stop_holds_it(session):
    svc = services(session)
    session._busy.acquire()
    first = post_session_queue({'text': 'abandoned queued original'}, svc)[1]
    code, next_request = post_session_steer({'text': 'new interrupt original', 'delivery_mode': 'interrupt'}, svc)
    assert code == 200, next_request
    rows = {r['id']: r for r in session.input_receipts()}
    assert rows[first['input_id']]['status'] == 'accepted'
    assert rows[next_request['input_id']]['status'] == 'accepted'
    both = [next_request['input_id'], first['input_id']]
    assert [item['input_id'] for item in session.list_prompts()] == both
    session.interrupt()
    assert session.list_prompts() == []
    assert [item['input_id'] for item in session.held_prompts()] == both
    assert all(row['status'] == 'dropped' for row in session.input_receipts())


def test_stop_storage_failure_still_fences_abandoned_queue(session, monkeypatch):
    from harness.api.session_control import post_session_interrupt
    svc = services(session)
    session.enqueue_prompt('retained despite failed Stop write')
    store = session_input_store(session)
    original = store._write
    def fail(_document):
        raise InputReceiptError('input_commit_uncertain', 'injected Stop failure')
    with monkeypatch.context() as patcher:
        patcher.setattr(store, '_write', fail)
        code, result = post_session_interrupt({}, session.harness_session_id, svc)
    assert code == 503 and result['stopped'] is True
    assert session.list_prompts() == []
    assert session.input_receipts()[0]['held'] is True
    assert session.input_receipts()[0]['original_text'] == 'retained despite failed Stop write'



def test_archive_moves_session_into_vault_and_unarchive_restores_it(session):
    from harness.api import sessions as api
    from harness.history_compaction_journal import commit_compacted_transcript
    from harness.compaction_archive import load_compaction_archive_page
    state, sid = session.state_dir, session.harness_session_id
    original_history = seed_history(session)
    session.enqueue_prompt('archived input')
    source = load_transcript(state, sid)
    target = {**source, 'history': [{'role': 'user', 'content': 'compacted context'}]}
    commit_compacted_transcript(state, sid, source, target, original_history)
    transcript = load_transcript(state, sid)
    pages = load_compaction_archive_page(state, sid, limit=100)
    inputs = InputReceiptStore(state, sid).snapshot()
    assert pages[1] and inputs is not None
    changes = []
    svc = SimpleNamespace(parse_bool=bool, sessions_state_dir=lambda: state,
                          sessions=SimpleNamespace(archive=lambda _sid, flag: changes.append(flag),
                                                   rows=lambda: [{'id': sid, 'title': 'Archived'}]))
    assert api.post_sessions_archive({'id': sid, 'archived': True}, svc)[0] == 200
    hot = Path(state) / 'transcripts' / (sid + '.json')
    assert json.loads(hot.read_text()) == {'pruned': True, 'chat_id': 'marionette:' + sid}
    # Only disposable fixture sidecars are removed to prove recovery from the vault.
    for path in (Path(state) / 'transcripts').glob(sid + '.archive.json*'):
        if path.is_dir():
            for child in path.iterdir():
                child.unlink()
            path.rmdir()
        else:
            path.unlink()
    assert api.post_sessions_archive({'id': sid, 'archived': False}, svc)[0] == 200
    assert changes == [True, False]
    assert load_transcript(state, sid) == transcript
    assert load_compaction_archive_page(state, sid, limit=100) == pages
    assert InputReceiptStore(state, sid).snapshot() == inputs
