"""Standalone replay through the product action dispatcher and real processes."""
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

from command_shell_helpers import python_shell_command

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction
from harness.send_loop_phases import dispatch_local_action


def session_at(root):
    s = ConversationalSession(HarnessConfig(driver='stub-oracle-v2', state_dir=str(root), repo=str(root)))
    s.harness_session_id = 'standalone-session'
    return s


def command(exit_code=0):
    return python_shell_command("from pathlib import Path; Path('effect').open('a').write('x'); raise SystemExit(%d)" % exit_code)


def dispatch(s, cmd, background, aid='same-action'):
    act = PilotAction(kind='run_command', command=cmd, background=background)
    events = list(dispatch_local_action(s, act, aid, False, []))
    return [e.data for e in events if e.kind == 'action_result'][-1]


def settle(s, result):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        row = s.get_local_job(result['job_id'])
        if row['status'] not in ('registered', 'running'):
            return row
        time.sleep(.01)
    raise AssertionError(row)


@pytest.mark.parametrize('background', [False, True])
def test_replay_and_distinct_action(tmp_path, background):
    s = session_at(tmp_path)
    first = dispatch(s, command(), background)
    assert settle(s, first)['status'] == 'completed'
    for cold in (False, True, True):
        if cold:
            s = session_at(tmp_path)
        replay = dispatch(s, command(), background)
        assert replay['job_id'] == first['job_id']
        assert replay['status'] == 'completed'
    assert (tmp_path / 'effect').read_text() == 'x'
    second = dispatch(s, command(), background, 'intentional-repeat')
    assert settle(s, second)['status'] == 'completed'
    assert second['job_id'] != first['job_id']
    assert (tmp_path / 'effect').read_text() == 'xx'



@pytest.mark.parametrize('background', [False, True])
def test_registration_failure_never_executes(tmp_path, background):
    s = session_at(tmp_path)
    with patch.object(s, '_persist_local_jobs_locked', side_effect=OSError('disk failure')):
        result = dispatch(s, command(), background)
    assert result.get('error')
    assert not (tmp_path / 'effect').exists()


CRASH_CHILD = r'''
import sys
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[1] + '/tests')
import os, time
from test_standalone_command_replay import session_at, dispatch
root, boundary, background, cmd = sys.argv[2:]
s = session_at(root)
checkpoint, finish = s._checkpoint_command_job_launch, s._finish_command_job
def checkpoint_crash(jid):
    checkpoint(jid)
    os._exit(71)
def finish_crash(*args, **kwargs):
    if boundary == 'after_terminal':
        assert finish(*args, **kwargs)
    os._exit(71)
if boundary == 'before_launch':
    s._checkpoint_command_job_launch = checkpoint_crash
else:
    s._finish_command_job = finish_crash
dispatch(s, cmd, background == 'True')
time.sleep(10)
os._exit(72)
'''



@pytest.mark.parametrize('background', [False])
def test_native_send_receives_unknown_on_two_cold_replays(tmp_path, background):
    from pmharness.drivers.base import DriverResponse
    from harness.sessions import load_transcript
    result = subprocess.run([sys.executable, '-I', '-c', CRASH_CHILD, str(Path.cwd()), str(tmp_path), 'after_effect', str(background), command()], capture_output=True, text=True, timeout=15)
    assert result.returncode == 71, result.stderr

    class Pilot:
        model = 'stub-oracle-v2'
        supports_streaming = False
        def __init__(self):
            self.calls = 0
            self.receipts = []
        def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return DriverResponse(text='', meta={'tool_calls': [{'id': 'same-action', 'type': 'function', 'function': {'name': 'run_command', 'arguments': json.dumps({'command': command(), 'background': background})}}]}, tokens_in=1, tokens_out=1, latency_ms=1)
            results = [m for m in messages if m.get('role') == 'tool']
            self.receipts.append(json.JSONDecoder().raw_decode(results[-1]['content'])[0])
            return DriverResponse(text='Observed unknown outcome.', tokens_in=1, tokens_out=1, latency_ms=1)
        def complete(self, prompt, **kwargs):
            raise AssertionError('Expected native chat')

    for _ in range(2):
        s = session_at(tmp_path)
        s.load_history(load_transcript(str(tmp_path), s.harness_session_id))
        pilot = Pilot()
        s.pilot = pilot
        s._build_visible_tools_schema = lambda: [{'type': 'function', 'function': {'name': 'run_command', 'parameters': {'type': 'object'}}}]
        s._maybe_compact_history = lambda *a, **k: iter(())
        s._submit_housekeeping = lambda *a, **k: None
        events = list(s.send('Observe same command action.'))
        results = [e.data for e in events if e.kind == 'action_result' and e.data.get('kind') == 'run_command']
        assert results, [(e.kind, e.data) for e in events]
        assert results[-1]['status'] == 'unknown'
        assert pilot.receipts[-1]['status'] == 'unknown'
        assert pilot.receipts[-1]['terminal_receipt'] is None
        assert 'exit_code' not in pilot.receipts[-1]
    assert (tmp_path / 'effect').read_text() == 'x'



@pytest.mark.parametrize('background', [False, True])
def test_positional_call_id_from_another_session_does_not_conflict(tmp_path, background):
    """Kimi-style ids (run_command:2) recur in every session and after compaction."""
    from harness.command_jobs import standalone_command_job_id
    s = session_at(tmp_path)
    s.harness_session_id = 'other-session'
    hold = python_shell_command("import time; time.sleep(8)")
    jid = standalone_command_job_id('run_command:2', hold)
    s._register_command_job(jid, command=hold, action_id='run_command:2', cwd=str(tmp_path))
    s._checkpoint_command_job_launch(jid)
    s._mark_command_job_running(jid)
    s.harness_session_id = 'standalone-session'
    result = dispatch(s, command(), background, aid='run_command:2')
    assert not result.get('error'), result
    assert settle(s, result)['status'] == 'completed'
    assert (tmp_path / 'effect').read_text() == 'x'
