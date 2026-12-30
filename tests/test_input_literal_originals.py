"""Exact draft and frozen terminal expansion at native/API boundaries."""
import copy
from types import SimpleNamespace

import pytest

from harness.api.session_control import post_session_queue
from harness.input_receipts import InputReceiptStore, InputReceiptError, session_input_store
from tests.test_input_receipts_integration import session, services  # noqa: F401

RAW = '  inspect @terminal:"zsh:1"\n\t'
DELIVERY = '  inspect ```terminal\nfrozen output\n```\n\t'


def test_retry_hash_and_cold_restore(tmp_path):
    store = InputReceiptStore(str(tmp_path / 'source'), 'A')
    row = store.admit(DELIVERY, original_text=RAW, retry_key='key')
    assert store.admit(DELIVERY, original_text=RAW, retry_key='key')['id'] == row['id']
    for text, original in [(DELIVERY + 'changed', RAW), (DELIVERY, RAW + 'changed')]:
        with pytest.raises(InputReceiptError, match='different payload'):
            store.admit(text, original_text=original, retry_key='key')
    bundle = store.snapshot()
    cold = InputReceiptStore(str(tmp_path / 'cold'), 'A')
    cold.restore(bundle)
    restored = cold.list()[0]
    assert restored['original_text'] == RAW and restored['delivery_text'] == DELIVERY
    assert restored['payload_digest'] == row['payload_digest'] and restored['held']
    for key in ('original_text', 'delivery_text'):
        corrupt = copy.deepcopy(bundle)
        corrupt['inputs'][0][key] += 'corrupt'
        with pytest.raises(InputReceiptError):
            cold.restore(corrupt)


@pytest.mark.parametrize('mode', ['chat', 'auto'])
@pytest.mark.parametrize('handoff', [False, True])
def test_actual_stream_dispatch_preserves_both(session, monkeypatch, mode, handoff):
    import io
    from harness.api.streams import StreamServices, stream_chat, stream_auto
    captured = []
    def send(text, *args, **kwargs):
        captured.append((text, kwargs))
        return iter(())
    monkeypatch.setattr(session, 'send', send)
    monkeypatch.setattr(session, 'run_auto', send)
    svc = StreamServices(cfg=session.config,
        sessions=SimpleNamespace(active=session.harness_session_id, set_title_if_default=lambda *_: None),
        get_pilot=lambda: session, get_session=lambda: session, ensure_pilot_matches_driver=lambda: None,
        maybe_refresh_codegraph=lambda *_: None, pilot_preflight=lambda: None,
        checkpoint_transcript=lambda *_: None, finalize_turn=lambda *_: None,
        upload_dir=services(session).upload_dir, auto_budget_from_env=lambda: None)
    class Handler:
        wfile = io.BytesIO()
        def _send(self, status, body): pytest.fail((status, body))
        def send_response(self, status): assert status == 200
        def send_header(self, *_): pass
        def _cors(self): pass
        def end_headers(self): pass
    args = {'original_text': RAW, 'session_id': session.harness_session_id}
    text = DELIVERY
    if handoff:
        item = session.enqueue_prompt(DELIVERY, original_text=RAW)
        args.update(input_id=item['id'], handoff_token=session.handoff_prompt(item['id'])['handoff_token'])
        text = 'client override'
        args['original_text'] = 'client original override'
    if mode == 'chat':
        stream_chat(Handler(), text, [], svc, **args)
    else:
        stream_auto(Handler(), text, svc, images=[], **args)
    assert captured[0][0] == DELIVERY
    row = session.input_receipts()[0]
    assert row['original_text'] == RAW and row['delivery_text'] == DELIVERY
    assert captured[0][1]['input_id'] == row['id']


def test_steer_row_keeps_the_frozen_terminal_text(session):
    from harness.api.session_control import post_session_steer
    code, reply = post_session_steer({'text': DELIVERY, 'original_text': RAW}, services(session))
    assert code == 200, reply
    waiting = session.waiting_steers()[0]['text']
    list(session._check_and_inject_steer())
    row = session._display_transcript[-1]
    assert row['steer'] is True and row['text'] == waiting == DELIVERY.strip()


def test_bundle_restores_both_texts_and_retained_attachments_without_replay(session):
    import base64
    from pathlib import Path
    from harness import chat_archive
    from tests.test_input_receipts_integration import seed_history
    svc = services(session)
    document = Path(svc.upload_dir) / 'notes.txt'
    image = Path(svc.upload_dir) / 'image.png'
    document.write_bytes(b'retained document bytes\x00\n')
    image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6nAAAAABJRU5ErkJggg=='))
    code, _ = post_session_queue({'text': DELIVERY, 'original_text': RAW,
        'images': [str(image)], 'documents': [str(document)]}, svc)
    assert code == 200
    seed_history(session)
    store = session_input_store(session)
    row = store.list()[0]
    expected = {a['ref']: store.attachment(a['ref']) for a in row['attachments']}
    catalog = [{'id': session.harness_session_id, 'archived': True}]
    assert chat_archive.ingest_all(session.state_dir, sessions=catalog)['ingested'] == 1
    assert chat_archive.prune_ingested_transcripts(session.state_dir, catalog)['pruned'] == 1
    # These paths belong only to this test's temporary directory.
    document.unlink(); image.unlink(); store.path.unlink()
    assert chat_archive.restore_pruned_transcript(session.state_dir, session.harness_session_id)
    cold = InputReceiptStore(session.state_dir, session.harness_session_id)
    restored = cold.list()[0]
    assert restored['original_text'] == RAW and restored['delivery_text'] == DELIVERY
    assert restored['held'] and restored['status'] == 'accepted'
    assert restored['payload_digest'] == row['payload_digest']
    assert {ref: cold.attachment(ref) for ref in expected} == expected
    text, paths = cold.delivery_content(row['id'])
    assert text.endswith(DELIVERY) and len(paths) == 1
    with pytest.raises(InputReceiptError):
        cold.prepare_delivery(row['id'])
