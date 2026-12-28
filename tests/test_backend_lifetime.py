import json

import pytest

from harness import backend_lifetime as lifetime



def test_source_digest_detects_same_dirty_state_content_change(tmp_path):
    import subprocess
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    (tmp_path / 'harness').mkdir()
    source = tmp_path / 'harness' / 'x.py'
    source.write_text('a=1')
    first = lifetime.source_snapshot(tmp_path)
    source.write_text('a=2')
    second = lifetime.source_snapshot(tmp_path)
    assert first['dirty'] == second['dirty'] == True
    assert first['source_digest'] != second['source_digest']

from test_endpoint_identity import endpoint, request  # noqa: F401


def test_real_handler_checks_auth_boot_and_drift(endpoint, tmp_path, monkeypatch):
    env = {'source_sha': 'test', 'dirty': True, 'source_digest': 'first'}
    monkeypatch.setattr(lifetime, 'environment_descriptor', lambda root: dict(env))
    host = lifetime.BackendLifetime(tmp_path, tmp_path / 'receipt')
    identity = endpoint._endpoint_identity().describe()
    host.publish(12345, identity, tmp_path / 'token')
    monkeypatch.setattr(lifetime, '_active', host)
    headers = {'X-Harness-Protocol':'1', 'X-Harness-Endpoint':identity['endpoint_id'], 'X-Harness-Boot':identity['boot_id']}
    assert request(endpoint, '/api/backend/lifetime', headers)[0] == 200
    assert request(endpoint, '/api/backend/lifetime', {**headers, 'X-Harness-Token':'wrong'})[0] == 403
    assert request(endpoint, '/api/backend/lifetime', {**headers, 'X-Harness-Boot':'old'})[0] == 409
    env['source_digest'] = 'second'
    status, body = request(endpoint, '/api/backend/lifetime', headers)
    assert status == 409
    assert body['code'] == 'backend_source_drift'



def test_real_serve_publishes_bound_identity_and_cleans_its_receipt(endpoint, tmp_path, monkeypatch):
    monkeypatch.setattr(lifetime, '_active', None)
    import atexit
    import signal
    from types import SimpleNamespace
    from harness import auto_registry
    monkeypatch.setenv('HARNESS_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(lifetime, 'environment_descriptor', lambda root: {'source_sha':'test'})
    monkeypatch.setattr(endpoint, '_mcp', SimpleNamespace(stop_all=lambda: None))
    monkeypatch.setattr(endpoint, '_maybe_auto_index_codegraph', lambda: None)
    monkeypatch.setattr(auto_registry, 'ensure_keyed_provider_registry_health', lambda: None)
    monkeypatch.setattr(auto_registry, 'start_registry_auto_refresh', lambda: None)
    monkeypatch.setattr(
        endpoint.threading,
        'Thread',
        lambda **kw: SimpleNamespace(
            start=lambda: None,
            join=lambda timeout=None: None,
            is_alive=lambda: False,
        ),
    )
    monkeypatch.setattr(atexit, 'register', lambda *args: None)
    monkeypatch.setattr(signal, 'signal', lambda *args: None)
    receipt = tmp_path / 'receipt'
    seen = []
    class Server:
        def __init__(self, address, handler, max_requests):
            assert handler is endpoint.Handler and max_requests >= 64
            self.server_address = ('127.0.0.1', 23456)
        def serve_forever(self):
            seen.append(json.loads(receipt.read_text()))
        def server_close(self):
            seen.append('closed')
    monkeypatch.setattr(endpoint, 'BoundedServer', Server)
    endpoint.serve(port=0, lifetime_receipt=str(receipt))
    assert seen[0]['port'] == 23456
    assert seen[0]['boot_id'] == endpoint._endpoint_identity().boot_id
    assert seen[1] == 'closed'
    assert not receipt.exists()


@pytest.mark.parametrize('receipt_mode', [True, False])
def test_two_cli_launches_hold_state_before_server_import(tmp_path, receipt_mode):
    import os
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor
    script = r'''
import builtins, json, os, sys
from pathlib import Path
from types import SimpleNamespace
from harness import cli
state = Path(os.environ['HARNESS_STATE_DIR'])
original = builtins.__import__
def intercept(name, *args, **kwargs):
    if name == 'server':
        # Stand in for server.py's import-time credential write, without providers.
        (state / 'token').write_text(str(os.getpid()))
        def serve(**kw):
            (state / 'backend.json').write_text(str(os.getpid()))
            (state / 'receipt').write_text(str(os.getpid()))
            print('OWNED', flush=True)
            sys.stdin.readline()
        return SimpleNamespace(serve=serve)
    return original(name, *args, **kwargs)
builtins.__import__ = intercept
print('READY', flush=True)
sys.stdin.readline()
cli._run_gui(['--lifetime-receipt', str(state / 'receipt')] if os.environ['RECEIPT_MODE'] == '1' else [])
'''
    (tmp_path / 'token').write_text('before')
    procs = [subprocess.Popen([sys.executable, '-c', script], env={**os.environ, 'HARNESS_STATE_DIR':str(tmp_path), 'RECEIPT_MODE':str(int(receipt_mode))},
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    try:
        assert [p.stdout.readline().strip() for p in procs] == ['READY', 'READY']
        for p in procs:
            p.stdin.write('go\n'); p.stdin.flush()
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda p: p.stdout.readline().strip(), procs))
        assert sorted(replies) == ['', 'OWNED']
        winner = procs[replies.index('OWNED')]
        loser = procs[replies.index('')]
        assert loser.wait(timeout=10) == 2
        assert 'owned by another launcher' in loser.stderr.read()
        expected = str(winner.pid).encode()
        assert all((tmp_path / name).read_bytes() == expected for name in ['token','backend.json','receipt'])
        winner.stdin.write('exit\n'); winner.stdin.flush()
        assert winner.wait(timeout=10) == 0
        # Kernel release permits acquisition, but stale evidence still fails closed.
        with pytest.raises(RuntimeError, match='already exists'):
            with lifetime.exclusive_startup(tmp_path, tmp_path / 'receipt'):
                pytest.fail('stale evidence accepted')
    finally:
        for p in procs:
            if p.poll() is None:
                p.stdin.write('exit\n'); p.stdin.flush()
            p.wait(timeout=10)



@pytest.mark.parametrize('left', [b'', b'{"port": 12345, "pi', b'\x00' * 64, b'\xff\xfe'])
def test_a_marker_that_was_not_written_to_its_end_does_not_hold_the_next_start(tmp_path, left):
    (tmp_path / 'backend.json').write_bytes(left)
    with lifetime.exclusive_startup(tmp_path):
        with pytest.raises(RuntimeError, match='owned by another launcher'):
            with lifetime.exclusive_startup(tmp_path):
                pytest.fail('two backends in one state')



def test_a_killed_backend_does_not_hold_the_next_start(tmp_path):
    """A forced stop leaves the marker. Windows never accepted it as stale."""
    import socket
    import subprocess
    import sys
    from puppetmaster.proc_identity import process_identity
    with socket.socket() as closed:
        closed.bind(('127.0.0.1', 0))
        port = closed.getsockname()[1]
    owner = subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE)
    try:
        marker = {'pid': owner.pid, 'port': port, 'process_identity': process_identity(owner.pid)}
        (tmp_path / 'backend.json').write_text(json.dumps(marker))
        with pytest.raises(RuntimeError, match='State retained'):
            with lifetime.exclusive_startup(tmp_path):
                pytest.fail('a live owner lost its state')
        # The pid belongs to a later process now.
        (tmp_path / 'backend.json').write_text(json.dumps({**marker, 'process_identity': 'other'}))
        with lifetime.exclusive_startup(tmp_path):
            pass
        (tmp_path / 'backend.json').write_text(json.dumps(marker))
    finally:
        owner.kill()
        owner.communicate()
    with lifetime.exclusive_startup(tmp_path):
        pass


@pytest.mark.parametrize('configured', [False, True])
@pytest.mark.parametrize('durable_exists', [False, True])
@pytest.mark.parametrize('explicit', [False, True])
@pytest.mark.parametrize('live_owner', [False, True])
def test_gui_leases_server_state_before_import(
    tmp_path, monkeypatch, configured, durable_exists, explicit, live_owner,
):
    import builtins
    import os
    from types import SimpleNamespace
    from harness import cli

    home = tmp_path / 'home'
    root = home / '.pmharness'
    root.mkdir(parents=True)
    durable = root / 'state'
    if durable_exists:
        durable.mkdir()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'state_dir': str(tmp_path / 'custom')} if configured else {}))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setenv('HARNESS_CONFIG', str(config))
    monkeypatch.delenv('HARNESS_STATE_DIR', raising=False)
    state = durable if durable_exists or not configured else root
    if explicit:
        state = tmp_path / 'explicit'
        monkeypatch.setenv('HARNESS_STATE_DIR', str(state))
    # Seed only evidence for existing owners; an empty default must be anchored.
    if live_owner:
        state.mkdir(parents=True, exist_ok=True)
        (state / 'backend.json').write_text(json.dumps({'pid': os.getpid(), 'port': 12345}))
        (state / 'token').write_text('original token')
    (root / 'workspace.json').write_text('legacy workspace sentinel')
    before = {p: p.read_bytes() for p in (root / 'workspace.json', state / 'token', state / 'backend.json') if p.exists()}
    imports = []
    original_import = builtins.__import__

    def intercept(name, *args, **kwargs):
        if name == 'server':
            imports.append(name)
            assert not live_owner, 'live owner must be refused before token initialization'
            assert state.is_dir()
            # Import-time token initialization and serve both require ownership.
            def assert_held(**kwargs):
                with pytest.raises(RuntimeError, match='owned by another launcher'):
                    with lifetime.exclusive_startup(state):
                        pytest.fail('actual server state was not leased')
            assert_held()
            return SimpleNamespace(serve=assert_held)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', intercept)
    if live_owner:
        with pytest.raises(SystemExit) as exc:
            cli._run_gui([])
        assert exc.value.code == 2
        assert imports == []
    else:
        assert cli._run_gui([]) == 0
        assert imports == ['server']
    assert all(path.read_bytes() == contents for path, contents in before.items())
    if not durable_exists and (explicit or configured):
        assert not durable.exists()
    assert not (tmp_path / 'custom').exists()
