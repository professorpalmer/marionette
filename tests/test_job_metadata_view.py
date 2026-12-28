"""Real registry/Session lifetimes and public PM stores; no provider work."""
import threading

import pytest

from harness.job_metadata_capability import bounded_metadata_available

if not bounded_metadata_available():
    pytest.skip("public PM lacks bounded metadata APIs", allow_module_level=True)

from harness.config import HarnessConfig
from harness.session import Session
from harness.session_runners import SessionRunnerRegistry
from harness.job_readmodel import ReadContext
from harness.job_metadata_view import refresh_view


@pytest.fixture(autouse=True)
def isolate_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv('PUPPETMASTER_STATE_DIR', str(tmp_path / 'absent-cli'))
    monkeypatch.setenv('HARNESS_CLI_CROSS_PROJECT', '0')


def runner(tmp_path, sid='A'):
    root = tmp_path / sid
    root.mkdir(exist_ok=True)
    return Session(HarnessConfig(driver='stub-oracle-v2', repo=str(tmp_path),
                                 state_dir=str(root), swarm_adapter='demo'))


def seeded(tmp_path):
    reg = SessionRunnerRegistry()
    a = runner(tmp_path)
    # Session.state() really constructs a new DurableState on each invocation.
    state = a.state()
    assert state is not a.state()
    job = state.store.create_job('owned', origin='marionette', session_id='A')
    reg.get_or_create('A', lambda: a)
    reg.set_active_view('A')
    view = reg.metadata_view
    assert view.describe()['availability'] == 'unavailable'
    assert refresh_view({'view_generation': view.capture().generation}, view)[0] == 200
    ctx = view.capture()
    read = ReadContext(ctx.session_id, ctx.repo, ctx.generation, 'session')
    selection = next(s.selection for s in view.reader().sources.stores if s.selection.source == 'harness')
    return reg, a, read, selection, job



class _Handle:
    def describe(self):
        return dict(available=False, incarnation=None)


def test_same_root_replace_swaps_handle_without_rotating(tmp_path):
    reg, a, _, _, _ = seeded(tmp_path)
    view = reg.metadata_view
    before = view.capture().generation
    sources = view.reader().sources
    real = runner(tmp_path)
    real._local_metadata = _Handle()
    # Deferred cold attach: placeholder -> real runner for the same session.
    reg.replace('A', real)
    assert view.capture().generation == before
    assert view.reader().local_handle is real._local_metadata
    assert view.reader().sources is sources
    # The refresh the UI issues right after the switch must not 409.
    assert refresh_view({'view_generation': before}, view)[0] == 200



def test_held_discovery_cannot_publish_after_switch(tmp_path, monkeypatch):
    reg, a, _, _, _ = seeded(tmp_path)
    view = reg.metadata_view
    entered, release = threading.Event(), threading.Event()
    from harness.job_metadata_view import discover_sources
    def held(*args):
        entered.set()
        assert release.wait(5)
        return discover_sources(*args)
    monkeypatch.setattr('harness.job_metadata_view.discover_sources', held)
    result = []
    t = threading.Thread(target=lambda: result.append(refresh_view(
        {'view_generation': view.capture().generation}, view)))
    t.start()
    assert entered.wait(5)
    reg.set_active_view('B', repo=str(tmp_path / 'B'))
    new = view.capture()
    assert view.refresh(new.generation)[0] == 409
    release.set()
    t.join(5)
    assert not t.is_alive()
    assert result == [(409, {'code': 'view_changed'})]
    assert view.capture() == new
    assert view.describe()['availability'] == 'unavailable'
    assert view._discovery is None



def test_real_host_attach_rebuild_swap_relocate_workspace_and_clear(owned_server, tmp_path, monkeypatch):
    from harness.api.sessions import handle_session_relocate, post_sessions_clear, post_sessions_switch
    from harness.api.workspace import post_workspace_forget, post_workspace_open
    srv = owned_server
    # Attach copies the session's stored driver into srv._cfg, and rebuild and
    # swap load it. Pin both to the offline stub, so a driver that an earlier
    # test left on the module config cannot need a provider key.
    monkeypatch.setattr(srv._cfg, 'driver', 'stub-oracle-v2')
    srv._sessions.pilot_preferences(srv._sessions.active, updates={'driver': 'stub-oracle-v2'})
    monkeypatch.setenv('HARNESS_DEFER_COLD_ATTACH', '0')
    monkeypatch.setattr(srv, '_puppetmaster_available', lambda: False)
    monkeypatch.setattr(srv, '_index_codegraph_bg', lambda *a: None)
    monkeypatch.setattr(srv, '_maybe_refresh_codegraph', lambda *a: None)
    a, b = tmp_path / 'repo-a', tmp_path / 'repo-b'
    a.mkdir(); b.mkdir()
    srv._cfg.repo = str(a)
    sid = srv._sessions.active
    srv._sessions.relocate(sid, str(a), repo=str(a), make_active=True)
    srv._attach_view(sid)
    view = srv._runners.metadata_view
    assert view.capture().session_id == sid and view.capture().repo == str(a)
    original = view.capture()
    # Rebuild and model swap keep session, repo, and state dir: the reader
    # moves to the new runner's handle without a new epoch (no 409 refresh).
    srv._rebuild_pilot_and_session()
    assert view.capture().generation == original.generation
    assert view.reader().local_handle is srv._pilot._local_metadata
    srv._perform_pilot_swap(srv._cfg.driver)
    assert view.capture().generation == original.generation
    assert view.reader().local_handle is srv._pilot._local_metadata
    original = view.capture()
    assert handle_session_relocate({'session_id': sid, 'path': str(b)}, srv._session_services())[0] == 200
    assert view.capture().repo == str(b) and view.capture().session_id == sid
    assert view.capture().generation != original.generation
    original = view.capture()
    assert post_workspace_open({'path': str(a)}, srv._workspace_services())[0] == 200
    assert view.capture().repo == str(a) and view.capture().generation != original.generation
    original = view.capture()
    assert post_sessions_switch({'id': sid}, srv._session_services())[0] == 200
    assert view.capture().repo == str(b) and view.capture().session_id == sid
    assert view.capture().generation != original.generation
    original = view.capture()
    assert post_workspace_forget({'path': str(b)}, srv._workspace_services())[0] == 200
    assert view.capture().session_id == '' and view.capture().generation != original.generation
    srv._cfg.repo = str(b)
    srv._attach_view(sid)
    original = view.capture()
    assert post_sessions_clear(srv._session_services())[0] == 200
    assert view.capture().generation != original.generation
    assert view.capture().session_id != sid
