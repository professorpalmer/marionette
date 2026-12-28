"""Native input originals: scale, integrity, publication and cold restoration."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from harness.input_receipts import InputReceiptError, InputReceiptStore

# Rerun the size/poll regression against the captured dirty baseline.
if os.environ.get('INPUT_STORAGE_BASELINE'):
    spec = importlib.util.spec_from_file_location('harness._input_baseline', os.environ['INPUT_STORAGE_BASELINE'])
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    InputReceiptStore = baseline.InputReceiptStore


def upload(tmp_path, raw=b'original\x00bytes\n'):
    directory = tmp_path / 'uploads'; directory.mkdir(exist_ok=True)
    path = directory / 'original.bin'; path.write_bytes(raw)
    return path


def admit(store, path, text=' exact text\n', **kwargs):
    return store.admit(text, documents=[str(path)], upload_root=str(path.parent), **kwargs)



def test_identity_legacy_import_and_renaming(tmp_path):
    from harness.compaction_archive import _atomic_write_json
    store = InputReceiptStore(str(tmp_path), 'scale'); path = upload(tmp_path)
    row = admit(store, path, retry_key='retry')
    snapshot = store.snapshot()
    legacy = {'version': 1, 'session_id': 'scale', 'inputs': snapshot['inputs']}
    for r in legacy['inputs']:
        r.pop('metadata_digest')
        for item in r['attachments']:
            item['base64'] = snapshot['blobs'][item['sha256']]
    _atomic_write_json(str(store.path), legacy)
    assert store.get(row['id'])['payload_digest'] == row['payload_digest']
    assert json.loads(store.path.read_text())['version'] == 2
    assert admit(store, path, retry_key='retry')['id'] == row['id']
    assert admit(store, path)['id'] != row['id']
    renamed = store.admit(row['original_text'], documents=[{'ref': row['attachments'][0]['ref'], 'name': 'new.bin'}])
    assert renamed['payload_digest'] != row['payload_digest']
    assert len(list(store.blob_dir.iterdir())) == 1
    with pytest.raises(InputReceiptError):
        store.admit(row['original_text'], documents=[{'ref': row['attachments'][0]['ref'], 'name': 'new.bin'}], retry_key='retry')


@pytest.mark.parametrize('fault', ['blob_before', 'blob_after', 'manifest_before', 'manifest_after'])
def test_publication_faults_preserve_prior_receipts(tmp_path, monkeypatch, fault):
    store = InputReceiptStore(str(tmp_path), 'scale'); old = store.admit('old')
    path = upload(tmp_path)
    original = os.replace
    def replace(source, target):
        target = Path(target)
        selected = target == store.path if fault.startswith('manifest') else target.parent == store.blob_dir
        if selected:
            if fault.endswith('after'):
                original(source, target)
            raise OSError('injected publication fault')
        return original(source, target)
    monkeypatch.setattr(os, 'replace', replace)
    with pytest.raises(InputReceiptError):
        admit(store, path)
    rows = store.list()
    assert rows[0]['id'] == old['id']
    assert all(r['status'] == 'accepted' for r in rows)
    assert not any('.queue' in p.name for p in store.path.parent.iterdir())
    if fault != 'manifest_after':
        assert len(rows) == 1
    else:
        assert len(rows) == 2
        assert InputReceiptStore(str(tmp_path), 'scale').list()[1]['held']


def test_limits_and_outside_refs_preserve_state(tmp_path, monkeypatch):
    import harness.input_receipts as module
    store = InputReceiptStore(str(tmp_path), 'scale'); store.admit('old')
    before = store.path.read_bytes(); path = upload(tmp_path)
    outside = tmp_path / 'secret'; outside.write_bytes(b'secret')
    link = path.parent / 'link'; link.symlink_to(outside)
    for args in [dict(images=[str(path)]*9), dict(documents=[str(path)]*33),
                 dict(documents=[str(outside)]), dict(documents=[str(link)]),
                 dict(documents=['input:other:'+'a'*64])]:
        with pytest.raises(InputReceiptError):
            store.admit('draft', upload_root=str(path.parent), **args)
    monkeypatch.setattr(module, '_MAX_INPUT_BYTES', 3)
    with pytest.raises(InputReceiptError):
        admit(store, path)
    monkeypatch.setattr(module, '_MAX_FILE_BYTES', 3)
    with pytest.raises(InputReceiptError):
        admit(store, path)
    assert store.path.read_bytes() == before



def test_two_independent_process_writers(tmp_path):
    path = upload(tmp_path)
    script = """import sys; sys.path.insert(0, sys.argv[1]); from harness.input_receipts import InputReceiptStore
store = InputReceiptStore(sys.argv[2], 'scale')
for i in range(10): store.admit(sys.argv[4]+str(i), documents=[sys.argv[3]], upload_root=str(__import__('pathlib').Path(sys.argv[3]).parent))
"""
    args = [sys.executable, '-I', '-c', script, str(Path(__file__).resolve().parents[1]), str(tmp_path), str(path)]
    processes = [subprocess.Popen(args+[str(i)], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(2)]
    for process in processes:
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err.decode()
    store = InputReceiptStore(str(tmp_path), 'scale')
    assert len(store.list()) == 20
    assert len(list(store.blob_dir.iterdir())) == 1
