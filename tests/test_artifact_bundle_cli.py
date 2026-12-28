from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from harness.artifact_bundle_cli import main


@pytest.fixture
def stored(tmp_path):
    from puppetmaster.store_factory import create_store
    from puppetmaster.models import Artifact, ArtifactType, Task
    state = tmp_path / 'state'
    store = create_store('sqlite', state, mode='ensure')
    job = store.create_job('bundle fixture', label=json.dumps({'origin': 'marionette', 'session_id': 'local-session'}))
    task = Task(job_id=job.id, role='test', instruction='local fixture')
    store.save_task(task)
    artifact = Artifact(job_id=job.id, task_id=task.id, type=ArtifactType.FINDING,
                        created_by='fixture', payload={'claim': 'local fixture'},
                        confidence=1.0, evidence=['temporary file'])
    store.save_artifact(artifact)
    return state, store, job, artifact


def test_real_cli_export_import_no_store_mutation(stored, tmp_path):
    state, store, job, artifact = stored
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'selected.txt').write_bytes(b'portable local bytes')
    bundle = tmp_path / 'bundle'
    common = ['--state-dir', str(state), '--job', job.id, '--session', 'local-session', '--bundle', str(bundle)]
    before = asdict(store.get_artifacts_by_ids(job.id, [artifact.id])[artifact.id])
    command = [sys.executable, '-I', '-c',
               'import sys; sys.path.insert(0, sys.argv.pop(1)); from harness.cli import main; raise SystemExit(main())',
               str(Path(__file__).resolve().parents[1]), 'artifact-bundle']
    result = subprocess.run(command + ['export'] + common + ['--artifact', artifact.id, '--root', str(source), '--file', 'selected.txt'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['entries'] == 2
    output = tmp_path / 'restored'
    result = subprocess.run(command + ['import'] + common + ['--destination', str(output)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    restored = json.loads((output / 'artifacts' / (artifact.id + '.json')).read_text())
    assert restored == before
    assert (output / 'files/selected.txt').read_bytes() == b'portable local bytes'
    assert asdict(store.get_artifacts_by_ids(job.id, [artifact.id])[artifact.id]) == before
    manifest = json.loads((output / 'manifest.json').read_text())
    for entry in manifest['entries']:
        assert hashlib.sha256((output / entry['path']).read_bytes()).hexdigest() == entry['sha256']


def test_foreign_session_and_missing_artifact_rejected(stored, tmp_path):
    state, store, job, artifact = stored
    common = ['--state-dir', str(state), '--job', job.id, '--bundle', str(tmp_path / 'bundle')]
    assert main(['export'] + common + ['--session', 'foreign', '--artifact', artifact.id]) == 1
    assert main(['export'] + common + ['--session', 'local-session', '--artifact', 'missing']) == 1
    assert not (tmp_path / 'bundle').exists()
