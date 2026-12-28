import threading

import pytest


@pytest.fixture
def isolated_server_state(monkeypatch, tmp_path, _isolate_provider_state):
    """Keep the HTTP integration tests' store, view and pilot in one lifetime."""
    from dataclasses import replace
    import harness.server as srv
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.session import Session
    from harness.session_runners import SessionRunnerRegistry
    from harness.sessions import SessionStore

    # Workspace opens use the real synchronous attach path; deferred attach
    # races have their own tests and must not outlive these temporary stores.
    monkeypatch.setenv("HARNESS_DEFER_COLD_ATTACH", "0")
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    sessions = SessionStore(str(tmp_path / "harness_sessions.json"))
    monkeypatch.setattr(srv, "_cfg", cfg)
    monkeypatch.setattr(srv, "_sessions", sessions)
    monkeypatch.setattr(srv, "_session", Session(cfg))
    monkeypatch.setattr(srv, "_runners", SessionRunnerRegistry())
    monkeypatch.setattr(srv, "_pilot_swap_lock", threading.Lock())
    monkeypatch.setattr(srv, "_pilot", ConversationalSession(replace(cfg)))
    srv._bind_pilot_services(srv._pilot)
    srv._boot_usage_reset_for_tests()
    yield srv
    sessions.flush()
    srv._usage_cache_clear_for_tests()


pytestmark = pytest.mark.usefixtures("isolated_server_state")
