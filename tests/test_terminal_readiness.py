"""Local PTY evidence: transport acceptance never means agent completion."""
import os
import time
from types import SimpleNamespace

import pytest

from harness.api.terminals import TerminalServices
from harness.pty_manager import PtySession




@pytest.mark.skipif(os.name == 'nt', reason='Unix controlled PTY fixture')
def test_exit_is_seen_while_a_background_job_holds_the_terminal(monkeypatch, tmp_path):
    """Linux gives no end of file while a job that ignores SIGHUP has the PTY."""
    import signal
    script = tmp_path / 'job.sh'
    script.write_text('#!/bin/sh\ntrap "" HUP\nsleep 30 &\necho $! > job.pid\nprintf bye\n')
    script.chmod(0o700)
    monkeypatch.setenv('SHELL', str(script))
    sess = PtySession(cwd=str(tmp_path))
    try:
        deadline = time.monotonic() + 5
        while sess.alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not sess.alive()
        assert sess.read_since(0)[0] == b'bye'
    finally:
        sess.kill()
        os.kill(int((tmp_path / 'job.pid').read_text()), signal.SIGKILL)


def _conpty_child(monkeypatch, tmp_path, body):
    import sys
    from harness import pty_manager
    script = tmp_path / 'child.py'
    script.write_text(body)
    monkeypatch.setattr(pty_manager, '_windows_shell_command',
                        lambda shell: f'"{sys.executable}" -u "{script}"')


def _conpty_exited(sess):
    import ctypes
    from harness import pty_manager
    code = ctypes.c_ulong()
    pty_manager.kernel32.GetExitCodeProcess(sess._process_handle, ctypes.byref(code))
    return code.value != pty_manager.STILL_ACTIVE


@pytest.mark.skipif(os.name != 'nt', reason='ConPTY fixture')
def test_conpty_last_output_survives_an_exit_seen_before_the_read(monkeypatch, tmp_path):
    """alive() sees the exit of the shell while its last output is unread."""
    import threading
    _conpty_child(monkeypatch, tmp_path, (
        "import sys\nsys.stdout.write('ready\\n')\nsys.stdout.flush()\n"
        "line = sys.stdin.readline().strip()\n"
        "sys.stdout.write('last:' + line + '\\n')\nsys.stdout.flush()\n"))
    held, release = threading.Event(), threading.Event()
    append = PtySession._append_output
    seen = bytearray()

    def append_then_hold(self, data):
        append(self, data)
        seen.extend(data)
        if b'ready' in seen and not held.is_set():
            held.set()
            release.wait(20)

    monkeypatch.setattr(PtySession, '_append_output', append_then_hold)
    sess = PtySession(cwd=str(tmp_path))
    try:
        assert held.wait(10)
        assert sess.write('x\r') == 2
        limit = time.monotonic() + 10
        while not _conpty_exited(sess) and time.monotonic() < limit:
            time.sleep(0.01)
        assert _conpty_exited(sess)
        sess.alive()
        release.set()
        deadline = time.monotonic() + 10
        while sess.alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not sess.alive()
        assert b'last:x' in sess.read_since(0)[0]
    finally:
        release.set()
        sess.kill()


@pytest.mark.skipif(os.name != 'nt', reason='ConPTY fixture')
def test_conpty_reader_ends_after_the_shell_exits(monkeypatch, tmp_path):
    """ConPTY gives no end of file when the shell exits."""
    _conpty_child(monkeypatch, tmp_path, "import sys\nsys.stdout.write('bye\\n')\nsys.stdout.flush()\n")
    sess = PtySession(cwd=str(tmp_path))
    try:
        deadline = time.monotonic() + 10
        while sess.alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not sess.alive()
        sess._reader.join(5)
        assert not sess._reader.is_alive()
        assert b'bye' in sess.read_since(0)[0]
    finally:
        sess.kill()



@pytest.mark.parametrize('requested,reason', [(0, 'trimmed'), (9999999, 'cursor_ahead')])
def test_stream_gap_reconnect_recovers_exact_retained_bytes(requested, reason):
    import base64
    import io
    import json
    import threading
    from harness.api.terminals import stream_terminal
    from harness.pty_manager import _BUFFER_CAP
    sess = object.__new__(PtySession)
    sess._lock = threading.Lock()
    sess._output_ready = threading.Condition(sess._lock)
    sess._buffer = bytearray()
    sess._total_output = 0
    sess._alive = False
    sess._append_output(b'x' * (_BUFFER_CAP * 3) + b'end')
    def frames(cursor):
        handler = SimpleNamespace(wfile=io.BytesIO(), send_response=lambda *a: None,
                                  send_header=lambda *a: None, _cors=lambda: None,
                                  end_headers=lambda: None)
        stream_terminal(handler, 't', TerminalServices(None, SimpleNamespace(get=lambda sid: sess)), cursor)
        return [json.loads(chunk[6:]) for chunk in handler.wfile.getvalue().decode().split('\n\n') if chunk]
    events = frames(requested)
    assert [e['kind'] for e in events] == ['gap', 'data', 'exit']
    assert events[0]['reason'] == reason
    assert events[0]['offset'] == sess._total_output - _BUFFER_CAP
    assert base64.b64decode(events[1]['b64']) == b'x' * (_BUFFER_CAP - 3) + b'end'
    cursor = events[1]['offset']
    assert [e['kind'] for e in frames(cursor)] == ['exit']
    sess._append_output('€'.encode())
    replay = frames(cursor)
    assert [e['kind'] for e in replay] == ['data', 'exit']
    assert base64.b64decode(replay[0]['b64']) == '€'.encode()
