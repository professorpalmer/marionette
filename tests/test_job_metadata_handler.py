"""Actual authenticated Handler dispatch, with optional real loopback transport.

PM_METADATA_REQUIRE_HTTP=1 requires sockets (parent replay); default executes the
same raw HTTP bytes through BaseHTTPRequestHandler with an in-memory socket.
"""
import http.client
import io
import json
import os
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from harness.job_metadata_capability import bounded_metadata_available

if not bounded_metadata_available():
    pytest.skip("public PM lacks bounded metadata APIs", allow_module_level=True)

from harness.config import HarnessConfig
from harness.session import Session
from harness.session_runners import SessionRunnerRegistry
from puppetmaster.models import Task, Artifact, ArtifactType


class MemorySocket:
    def __init__(self, request):
        self.input = io.BytesIO(request)
        self.output = bytearray()

    def makefile(self, *args):
        return self.input

    def sendall(self, data):
        self.output.extend(data)


@pytest.fixture
def host(tmp_path, monkeypatch):
    import harness.server as server
    monkeypatch.setenv('PUPPETMASTER_STATE_DIR', str(tmp_path / 'absent-cli'))
    monkeypatch.setenv('HARNESS_CLI_CROSS_PROJECT', '0')
    reg = SessionRunnerRegistry()
    session = Session(HarnessConfig(driver='stub-oracle-v2', repo=str(tmp_path),
                                   state_dir=str(tmp_path / 'store'), swarm_adapter='demo'))
    store = session.state().store
    jobs = [store.create_job('fixture', origin='marionette', session_id='A') for _ in range(55)]
    expected = dict(tasks=set(), artifacts=set())
    for i in range(55):
        task = Task(jobs[0].id, 'fixture', 'body')
        store.save_task(task)
        artifact = Artifact(jobs[0].id, task.id, ArtifactType.FINDING, 'fixture', {'claim': 'body'}, 1.0, ['fixture'])
        store.save_artifact(artifact)
        expected['tasks'].add(task.id)
        expected['artifacts'].add(artifact.id)
    reg.get_or_create('A', lambda: session)
    reg.set_active_view('A')
    monkeypatch.setattr(server, '_runners', reg)
    monkeypatch.setattr(server, '_session', session)
    monkeypatch.setattr(server, '_GET_ROUTES', None)
    monkeypatch.setattr(server, '_POST_JSON_ROUTES', None)
    httpd = None
    if os.environ.get('PM_METADATA_REQUIRE_HTTP') == '1':
        # conftest permits loopback sockets. Binding can still be sandbox-denied.
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

    def request(method, path, body=None, *, token=True, host='127.0.0.1', headers=None):
        encoded = b'' if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        fields = [('Host', host), ('Content-Length', str(len(encoded)))]
        if token:
            fields.append(('X-Harness-Token', server._TOKEN))
        fields.extend(headers or [])
        if httpd:
            conn = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=5)
            conn.putrequest(method, path, skip_host=True)
            for key, value in fields:
                conn.putheader(key, value)
            conn.endheaders(encoded)
            response = conn.getresponse()
            status, data = response.status, response.read()
            conn.close()
        else:
            raw = f'{method} {path} HTTP/1.0\r\n' + ''.join(f'{k}: {v}\r\n' for k, v in fields) + '\r\n'
            sock = MemorySocket(raw.encode() + encoded)
            server.Handler(sock, ('127.0.0.1', 12345), SimpleNamespace(server_name='localhost', server_port=80))
            head, data = bytes(sock.output).split(b'\r\n\r\n', 1)
            status = int(head.split(b' ')[1])
        return status, json.loads(data), len(data)

    yield SimpleNamespace(server=server, reg=reg, session=session, store=store, jobs=jobs, expected=expected, request=request)
    if httpd:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def context(host):
    status, payload, _ = host.request('GET', '/api/jobs/metadata/view')
    assert status == 200
    status, payload, _ = host.request('POST', '/api/jobs/metadata/view/refresh',
                                    {'view_generation': payload['context']['view_generation']})
    assert status == 200
    selection = next(s for s in payload['sources'] if s['source'] == 'harness')
    return dict(payload['context'], scope='session', source=selection['source'], state_id=selection['state_id'])



def path(ctx, suffix='', **kw):
    return '/api/jobs/metadata' + suffix + '?' + urlencode(dict(ctx, **kw))



def test_actual_held_read_and_discovery_cross_switch(host, monkeypatch):
    ctx = context(host)
    store = host.reg.metadata_view.reader().sources.stores[0].handle
    original = store.list_job_summaries
    entered, release = threading.Event(), threading.Event()
    def held(**kw):
        entered.set()
        assert release.wait(5)
        return original(**kw)
    monkeypatch.setattr(store, 'list_job_summaries', held)
    result = []
    t = threading.Thread(target=lambda: result.append(host.request('GET', path(ctx, mode='snapshot'))))
    t.start()
    assert entered.wait(5)
    host.reg.set_active_view('B', repo=ctx['repo'])
    host.reg.set_active_view('A')
    release.set()
    t.join(5)
    assert not t.is_alive() and result[0][0] == 409
    from harness.job_metadata_view import discover_sources
    entered.clear(); release.clear(); result.clear()
    def discover(*a):
        entered.set()
        assert release.wait(5)
        return discover_sources(*a)
    monkeypatch.setattr('harness.job_metadata_view.discover_sources', discover)
    generation = host.reg.metadata_view.capture().generation
    t = threading.Thread(target=lambda: result.append(host.request('POST', '/api/jobs/metadata/view/refresh',
                                                                  {'view_generation': generation})))
    t.start()
    assert entered.wait(5)
    host.reg.detach_view('A')
    release.set()
    t.join(5)
    assert not t.is_alive() and result[0][0] == 409
    current = host.request('GET', '/api/jobs/metadata/view')[1]
    assert current['availability'] == 'unavailable' and current['sources'] == []
