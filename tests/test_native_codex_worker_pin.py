from types import SimpleNamespace

import pytest

from harness import swarm_model_pin as pins



def test_codex_platform_and_cli_required(monkeypatch):
    from harness.swarm_worker_allowlist import native_codex_available
    monkeypatch.setattr('shutil.which', lambda command: '/bin/codex')
    monkeypatch.setattr('puppetmaster.platform_lock.is_adapter_enabled', lambda adapter: False)
    assert not native_codex_available()
    monkeypatch.setattr('puppetmaster.platform_lock.is_adapter_enabled', lambda adapter: True)
    monkeypatch.setattr('shutil.which', lambda command: None)
    assert not native_codex_available()



def test_native_swarm_low_dispatch(monkeypatch, tmp_path):
    from test_bridge_agentic_swarm_routing import _CapturingWorkerSpec, _FakeOrchestrator
    from pmharness import bridge
    from pmharness.intent import DriverIntent
    monkeypatch.setattr('harness.swarm_worker_allowlist.native_codex_available', lambda: True)
    monkeypatch.setattr('puppetmaster.workers.WorkerSpec', _CapturingWorkerSpec)
    monkeypatch.setattr('puppetmaster.orchestrator.Orchestrator', _FakeOrchestrator)
    monkeypatch.setattr(bridge, '_warn_if_unindexed', lambda *_, **_k: None)
    _CapturingWorkerSpec._last_captured = []
    result = bridge.execute_intent(DriverIntent(
        action='run_swarm', goal='Inspect routing', roles=['explore'],
        model='codex/gpt-6-astra', reasoning_effort='low',
    ), cwd=str(tmp_path), state_dir=str(tmp_path / 'state'))
    assert result.adapter == 'codex'
    spec = _CapturingWorkerSpec._last_captured[0]
    assert spec.adapter == 'codex'
    assert spec.payload['model'] == 'gpt-6-astra'
    assert spec.payload['sandbox'] == 'read-only'
    assert spec.payload['approval_policy'] == 'never'
    assert spec.payload['extra_args'] == ['-c', 'model_reasoning_effort=low']
    assert spec.payload['allowed_adapters'] == ['codex']
    assert spec.payload['auto_route'] is False


def test_no_diff_terminal_diagnostics_survive_cleanup(monkeypatch):
    from test_edit_engines import _install_agentic_mocks, _cfg
    from harness.edit_engines import run_agentic_edit
    from harness.conversation_jobs import _enrich_worker_provenance
    artifact = SimpleNamespace(type='verification', payload={
        'stop_reason': 'submitted', 'turns': 9, 'total_tool_calls': 12,
        'last_tool_names': ['read_file', 'submit_report'],
        'mutating_tool_attempts': 1, 'mutating_tool_successes': 0,
        'progress_governor_fired': True,
        'tokens_in': 321, 'tokens_out': 45, 'failure': 'no_diff_produced',
    })
    pm_result = SimpleNamespace(job=SimpleNamespace(id='job1'), artifacts=[])
    _install_agentic_mocks(monkeypatch, orchestrator_result=pm_result)
    class Store:
        cleaned = False
        def list_tasks(self, job):
            assert not self.cleaned
            return []
        def list_artifacts(self, job):
            assert not self.cleaned
            return [artifact]
        def read_events(self, job):
            return []
    store = Store()
    monkeypatch.setattr('puppetmaster.store_factory.create_store', lambda *a, **kw: store)
    from harness import edit_engines
    cleanup = edit_engines._cleanup_store_dir
    def clean(path, errors):
        store.cleaned = True
        cleanup(path, errors)
    monkeypatch.setattr(edit_engines, '_cleanup_store_dir', clean)
    monkeypatch.setattr(edit_engines, 'finalize_worktree_patch', lambda path: ('', []))
    result = run_agentic_edit(_cfg('/unused'), 'Change code')
    assert store.cleaned and not result.ok
    assert (result.tokens_in, result.tokens_out) == (321, 45)
    assert result.terminal_diagnostics['stop_reason'] == 'submitted'
    assert result.terminal_diagnostics['turns'] == 9
    assert result.terminal_diagnostics['total_tool_calls'] == 12
    assert result.terminal_diagnostics['last_tool_names'] == ['read_file', 'submit_report']
    assert result.terminal_diagnostics['progress_governor_fired'] is True
    provenance = _enrich_worker_provenance({}, result)
    assert provenance['terminal_diagnostics'] == result.terminal_diagnostics


def test_native_swarm_unavailable_does_not_dispatch(monkeypatch, tmp_path):
    from pmharness import bridge
    from pmharness.intent import DriverIntent
    monkeypatch.setattr('harness.swarm_worker_allowlist.native_codex_available', lambda: False)
    monkeypatch.setattr(bridge, '_warn_if_unindexed', lambda *_, **_k: None)
    def forbidden(*args, **kwargs):
        pytest.fail('unavailable native pin dispatched')
    monkeypatch.setattr('puppetmaster.orchestrator.Orchestrator.run', forbidden)
    with pytest.raises(ValueError, match='Native Codex pin'):
        bridge.execute_intent(DriverIntent(
            action='run_swarm', goal='Inspect routing', roles=['explore'],
            model='codex/gpt-6-astra', reasoning_effort='low',
        ), cwd=str(tmp_path), state_dir=str(tmp_path / 'state'))



def test_native_reported_substitution_fails(monkeypatch):
    from test_edit_engines import _install_agentic_mocks, _cfg
    from harness.edit_engines import run_implement, AGENTIC_ROUTE_FAILED
    artifact = SimpleNamespace(type='verification', payload={'model': 'gpt-5.6-luna'})
    result = SimpleNamespace(job=SimpleNamespace(id='job1'), artifacts=[artifact])
    _install_agentic_mocks(monkeypatch, orchestrator_result=result)
    monkeypatch.setattr('harness.swarm_worker_allowlist.native_codex_available', lambda: True)
    store = SimpleNamespace(
        list_tasks=lambda job: [], list_artifacts=lambda job: [artifact],
        read_events=lambda job: [],
    )
    monkeypatch.setattr('puppetmaster.store_factory.create_store', lambda *args, **kwargs: store)
    monkeypatch.setattr('harness.edit_engines.finalize_worktree_patch', lambda path, base: ('patch', ['a.py']))
    pin, _ = pins.resolve_worker_model_pin('codex/gpt-6-astra', 'low')
    result = run_implement(_cfg('/unused'), 'Change code', agentic_pin=pin)
    assert not result.ok
    assert result.error == AGENTIC_ROUTE_FAILED
    assert result.model == 'gpt-5.6-luna'
    assert result.requested_model == 'codex/gpt-6-astra'
