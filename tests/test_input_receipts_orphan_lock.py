"""Orphan .inputs.json.lock heal: bootstrap empty locks; reset R-marker when unrestorable."""


import pytest

from harness.input_receipts import InputReceiptError, InputReceiptStore



def test_r_marker_without_archive_resets_lock_and_raises_document_missing(tmp_path, monkeypatch):
    store = InputReceiptStore(str(tmp_path), 'session')
    lock = store.path.with_suffix(store.path.suffix + '.lock')
    lock.parent.mkdir(parents=True, exist_ok=True)
    # Non-empty R-marker claims a prior commit, but inputs.json and archive are gone.
    lock.write_bytes(b'R' + b'a' * 64)

    def no_archive(root, key):
        return None

    monkeypatch.setattr('harness.chat_archive._verified_raw', no_archive)

    with pytest.raises(InputReceiptError) as excinfo:
        store.list()
    assert excinfo.value.code == 'input_document_missing'
    # Lock healed to bootstrap-ready marker so a later admit is not stuck.
    assert lock.read_bytes() in (b'0', b'')
    assert not store.path.exists()
    # After heal, a fresh admit can proceed.
    receipt = store.admit('recovered path')
    assert receipt['original_text'] == 'recovered path'
