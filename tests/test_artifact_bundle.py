import hashlib
import json

import pytest

from puppetmaster.models import JobRef

from harness.artifact_bundle import BundleError, export_bundle, import_bundle


REF = JobRef(job_id='job-1', state_id='state-1')


def test_roundtrip_independent_digest(tmp_path):
    source = tmp_path / 'source'
    source.write_bytes(b'hello\x00world' * 100000)
    bundle = tmp_path / 'bundle'
    manifest = export_bundle(REF, {'nested/file.bin': source}, {'art-1': {'id': 'art-1'}}, bundle, session_id='session-1')
    assert manifest['snapshot']['status'] == 'partial'
    assert manifest['schema_version'] == 2
    for entry in manifest['entries']:
        data = (bundle / 'objects' / entry['sha256']).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry['sha256']
        assert len(data) == entry['size']
    output = tmp_path / 'output'
    import_bundle(bundle, output, REF, session_id='session-1')
    assert (output / 'files/nested/file.bin').read_bytes() == source.read_bytes()
    assert json.loads((output / 'artifacts/art-1.json').read_text()) == {'id': 'art-1'}


def test_corruption_never_publishes(tmp_path):
    source = tmp_path / 'source'
    source.write_bytes(b'original')
    bundle = tmp_path / 'bundle'
    manifest = export_bundle(REF, {'f': source}, {}, bundle, session_id='session-1')
    (bundle / 'objects' / manifest['entries'][0]['sha256']).write_bytes(b'corrupt!')
    with pytest.raises(BundleError):
        import_bundle(bundle, tmp_path / 'out', REF, session_id='session-1')
    assert not (tmp_path / 'out').exists()



def test_reject_manifest_traversal_symlink_and_existing_destination(tmp_path):
    source = tmp_path / 'source'
    source.write_text('safe')
    bundle = tmp_path / 'bundle'
    manifest = export_bundle(REF, {'f': source}, {}, bundle, session_id='session-1')
    output = tmp_path / 'output'
    output.mkdir()
    (output / 'unrelated').write_text('retain')
    with pytest.raises((BundleError, FileExistsError)):
        import_bundle(bundle, output, REF, session_id='session-1')
    assert (output / 'unrelated').read_text() == 'retain'
    manifest['entries'][0]['path'] = '../escape'
    (bundle / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(BundleError):
        import_bundle(bundle, tmp_path / 'out', REF, session_id='session-1')
    assert not (tmp_path / 'escape').exists()
    link = tmp_path / 'link'
    link.symlink_to(source)
    with pytest.raises(BundleError):
        export_bundle(REF, {'f': link}, {}, tmp_path / 'other', session_id='session-1')


def test_resume_rejects_corrupt_object_and_changed_source(tmp_path, monkeypatch):
    import harness.artifact_bundle as module
    source = tmp_path / 'source'
    source.write_bytes(b'original')
    bundle = tmp_path / 'bundle'
    monkeypatch.setattr(module, '_publish_manifest', lambda *a: (_ for _ in ()).throw(InterruptedError()))
    with pytest.raises(InterruptedError):
        export_bundle(REF, {'f': source}, {}, bundle, session_id='session-1')
    obj = next((bundle / 'objects').iterdir())
    obj.write_bytes(b'changed!')
    with pytest.raises(BundleError, match='corrupt resumed'):
        export_bundle(REF, {'f': source}, {}, bundle, resume=True, session_id='session-1')
    source.write_bytes(b'new source')
    with pytest.raises(BundleError, match='source changed'):
        export_bundle(REF, {'f': source}, {}, bundle, resume=True, session_id='session-1')
