"""Command write barriers and real backend-process crash recovery."""
import base64
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from command_shell_helpers import python_shell_command

import pytest

from harness.command_batches import start_command_batch
from harness.command_jobs import launch_registered_command_job
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def session_at(path):
    return ConversationalSession(HarnessConfig(driver='stub-oracle-v2', state_dir=str(path), repo=str(path)))


EFFECT_CODE = "from pathlib import Path; Path('effect').open('a').write('x') # private-command-marker"


def command():
    return python_shell_command(EFFECT_CODE)



def test_terminal_write_failure_is_unknown_and_cannot_leak_into_next_write(tmp_path):
    session = session_at(tmp_path)
    cmd = command()
    session._register_command_job('local-cmd-fault', command=cmd, action_id='fault')
    session._checkpoint_command_job_launch('local-cmd-fault')
    subprocess.run(cmd, shell=True, cwd=tmp_path, check=True)
    with patch('harness.local_jobs_store.os.replace', side_effect=OSError('injected disk failure')):
        assert not session._finish_command_job('local-cmd-fault', status='completed', exit_code=0)
    row = session.get_local_job('local-cmd-fault')
    assert row['status'] == 'unknown'
    assert row['terminal_receipt'] is None
    session._persist_local_jobs()
    restarted = session_at(tmp_path)
    row = restarted.get_local_job('local-cmd-fault')
    assert row['status'] == 'unknown'
    assert row['terminal_receipt'] is None
    assert not launch_registered_command_job(restarted, row['id'], cmd, str(tmp_path))
    assert (tmp_path / 'effect').read_text() == 'x'


def test_command_evidence_survives_provider_history_cap(tmp_path):
    session = session_at(tmp_path)
    for index, state in enumerate(['registered', 'unknown', 'completed']):
        jid = 'local-cmd-' + state
        session._register_command_job(jid, command=command(), action_id=state)
        session._local_jobs[jid]['created_at'] = index
        if state == 'unknown':
            session._checkpoint_command_job_launch(jid)
        elif state == 'completed':
            session._finish_command_job(jid, status=state, exit_code=0)
    for index in range(205):
        session._local_jobs[str(index)] = {'id': str(index), 'role': 'implement', 'status': 'completed', 'created_at': 100 + index}
    session._persist_local_jobs()
    rows = json.loads(Path(session._local_jobs_path).read_text())['jobs']
    assert {r['id'] for r in rows if r.get('role') == 'command'} == {'local-cmd-registered', 'local-cmd-unknown', 'local-cmd-completed'}
    assert len([r for r in rows if r.get('role') == 'implement']) == 200
    assert 'private-command-marker' not in Path(session._local_jobs_path).read_text()
    assert base64.b64encode(EFFECT_CODE.encode()).decode() not in Path(session._local_jobs_path).read_text()


# The child dies in the real command worker; no provider is contacted.
CRASH_CHILD = '''
import sys
sys.path.insert(0, sys.argv[1])
import os, time
from pathlib import Path
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.command_batches import start_command_batch
root, boundary, cmd = sys.argv[2:]
s = ConversationalSession(HarnessConfig(driver='stub-oracle-v2', state_dir=root, repo=root))
checkpoint = s._checkpoint_command_job_launch
finish = s._finish_command_job
def checkpoint_crash(jid):
    result = checkpoint(jid)
    os._exit(71)
def finish_crash(*args, **kwargs):
    if boundary == 'terminal_write_failure':
        from unittest.mock import patch
        with patch('harness.local_jobs_store.os.replace', side_effect=OSError('disk fault')):
            assert finish(*args, **kwargs) is False
    if boundary == 'after_terminal':
        finish(*args, **kwargs)
    os._exit(71)
if boundary == 'before_launch':
    s._checkpoint_command_job_launch = checkpoint_crash
else:
    s._finish_command_job = finish_crash
start_command_batch(s, [cmd], 'crash-action')
time.sleep(15)
raise SystemExit(72)
'''



def test_batch_registration_failure_never_starts_supervisor(tmp_path):
    session = session_at(tmp_path)
    replace = os.replace
    def fail_parent(src, dst):
        if any(row.get('job_kind') == 'run_command_batch' for row in json.loads(Path(src).read_text())['jobs']):
            raise OSError('parent write failed')
        return replace(src, dst)
    with patch('harness.local_jobs_store.os.replace', side_effect=fail_parent):
        with pytest.raises(OSError, match='parent write failed'):
            start_command_batch(session, [command()], 'parent-fault')
    assert not (tmp_path / 'effect').exists()
    assert all(row['job_kind'] != 'run_command_batch' for row in session.live_local_jobs())
