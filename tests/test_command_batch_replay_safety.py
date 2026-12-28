"""Real subprocess effects across logical-action replay and journal recovery."""
import time
from unittest.mock import patch

import pytest

from command_shell_helpers import python_shell_command

from test_command_batches import _Session, _wait_batch_terminal
from harness.command_batches import cancel_command_batch, start_command_batch
from harness.command_jobs import build_pending_receipt, launch_registered_command_job


def effect_command(exit_code=1, pause=False, distinct=False, startup_delay=0):
    code = "from pathlib import Path; p=Path('effect'); p.open('a').write('x'); raise SystemExit(%d)" % exit_code
    if startup_delay:
        code = code.replace(
            "from pathlib import Path",
            "import time; time.sleep(%s); from pathlib import Path" % startup_delay,
        )
    if distinct:
        code = code.replace("p=Path('effect')", "import os; p=Path('effect-%d' % os.getpid())")
    if pause:
        code = code.replace("raise SystemExit", "import time; time.sleep(2); raise SystemExit")
    return python_shell_command(code)



def test_nonzero_exit_receipt_and_explicit_new_action(tmp_path):
    sess = _Session(str(tmp_path), str(tmp_path))
    command = effect_command()
    first = start_command_batch(sess, [command], 'first')
    batch = _wait_batch_terminal(sess, first['batch_id'])
    assert batch['children'][0]['terminal_receipt']['exit_code'] == 1
    assert batch['children'][0]['status'] == 'failed'
    replay = start_command_batch(sess, [command], 'first')
    assert replay['children'][0]['terminal_receipt'] == batch['children'][0]['terminal_receipt']
    second = start_command_batch(sess, [command], 'intentional-retry')
    _wait_batch_terminal(sess, second['batch_id'])
    assert second['child_job_ids'] != first['child_job_ids']
    assert (tmp_path / 'effect').read_text() == 'xx'



@pytest.mark.parametrize('restart', [False, True])
def test_checkpoint_with_lost_receipt_is_unknown_and_never_repeated(tmp_path, restart):
    sess = _Session(str(tmp_path), str(tmp_path))
    command = effect_command(0)
    with patch('harness.command_batches._start_batch_supervisor'):
        first = start_command_batch(sess, [command], 'lost-receipt')
    cid = first['child_job_ids'][0]
    assert sess._checkpoint_command_job_launch(cid)
    # Fault boundary: process has an effect, but no running/terminal journal write.
    import subprocess
    subprocess.run(command, shell=True, cwd=tmp_path, check=True)
    if restart:
        sess = _Session(str(tmp_path), str(tmp_path))
        sess._load_local_jobs()
    with patch('harness.command_batches._start_batch_supervisor') as launch:
        replay = start_command_batch(sess, [command], 'lost-receipt')
        launch.assert_not_called()
    assert replay['status'] == 'unknown'
    assert replay['terminal_receipt'] is None
    assert replay['children'][0]['status'] == 'unknown'
    assert replay['children'][0].get('terminal_receipt') is None
    assert build_pending_receipt(sess.get_local_job(cid))['status'] == 'unknown'
    assert not launch_registered_command_job(sess, cid, command, str(tmp_path))
    assert (tmp_path / 'effect').read_text() == 'x'



def test_cancel_after_partial_effect_does_not_restart_siblings(tmp_path):
    sess = _Session(str(tmp_path), str(tmp_path))
    command = effect_command(pause=True)
    first = start_command_batch(sess, [command, effect_command(0)], 'cancel', max_concurrency=1)
    # The file is there before its text is.
    effect = tmp_path / 'effect'
    deadline = time.monotonic() + 10
    while not (effect.exists() and effect.read_text()) and time.monotonic() < deadline:
        time.sleep(.01)
    assert effect.read_text() == 'x'
    cancel_command_batch(sess, first['batch_id'])
    batch = _wait_batch_terminal(sess, first['batch_id'])
    replay = start_command_batch(sess, [command, effect_command(0)], 'cancel')
    assert replay['child_job_ids'] == first['child_job_ids']
    assert all(c['status'] == 'cancelled' for c in replay['children'])
    assert replay['terminal_receipt'] == batch['terminal_receipt']
    assert (tmp_path / 'effect').read_text() == 'x'



def test_checkpoint_before_process_start_exposes_uncertainty(tmp_path):
    sess = _Session(str(tmp_path), str(tmp_path))
    command = effect_command()
    with patch('harness.command_batches._start_batch_supervisor'):
        first = start_command_batch(sess, [command], 'pre-process')
    sess._checkpoint_command_job_launch(first['child_job_ids'][0])
    replay = start_command_batch(sess, [command], 'pre-process')
    assert replay['status'] == 'unknown'
    assert not (tmp_path / 'effect').exists()
