"""Tests for the local wiki backend auto-provision/auto-start (harness.wiki_backend).

These avoid the network by faking an already-cloned checkout under a temp
MARIONETTE_WIKI_HOME and a dummy venv uvicorn, so we exercise the provisioning
side effects (backend/.env generation, owner-token registration) and the
OS-aware helpers without cloning or installing anything.
"""
from __future__ import annotations

import os
import subprocess
from unittest.mock import MagicMock

import pytest

from harness import wiki_backend
from harness import wiki_config


def _fake_backend(home: str, *, with_uvicorn: bool = True, env_body: str | None = None) -> str:
    backend = os.path.join(home, "backend")
    os.makedirs(os.path.join(backend, "app"), exist_ok=True)
    with open(os.path.join(backend, "app", "main.py"), "w") as f:
        f.write("app = object()\n")
    if with_uvicorn:
        venv_bin = os.path.dirname(wiki_backend._venv_bin(os.path.join(backend, ".venv"), "uvicorn"))
        os.makedirs(venv_bin, exist_ok=True)
        open(wiki_backend._venv_bin(os.path.join(backend, ".venv"), "uvicorn"), "w").close()
    # a bundled demo dir so WIKI_ROOT points somewhere real
    demo = os.path.join(home, "wiki-demo")
    os.makedirs(demo, exist_ok=True)
    if env_body is None:
        env_body = f"WIKI_ROOT={demo}\nOWNER_TOKEN=test-token\n"
    if env_body != "":
        with open(os.path.join(backend, ".env"), "w") as f:
            f.write(env_body)
    return backend


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    home = tmp_path / "wiki"
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("MARIONETTE_WIKI_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    monkeypatch.delenv("MARIONETTE_WIKI_DIR", raising=False)
    # Tracked by monkeypatch so set_wiki_config's direct os.environ writes are
    # restored on teardown and don't leak into other tests.
    monkeypatch.setenv("WIKI_API_BASE", "")
    monkeypatch.setenv("WIKI_OWNER_TOKEN", "")
    return home, state


def test_provision_generates_env_and_registers_owner_token(isolated_state, monkeypatch):
    home, _ = isolated_state
    _fake_backend(str(home), env_body="")  # cloned + venv, but no .env yet

    backend_dir = wiki_backend._provision_wiki(log=open(os.devnull, "ab"))

    assert backend_dir == os.path.join(str(home), "backend")
    env_file = os.path.join(backend_dir, ".env")
    assert os.path.isfile(env_file)
    token = wiki_backend._read_env_token(env_file)
    assert len(token) == 64  # secrets.token_hex(32)
    # The generated token is registered so the client authenticates as owner.
    cfg = wiki_config.get_wiki_config()
    assert cfg["has_token"] is True
    assert cfg["api_base"] == wiki_backend._DEFAULT_BASE
    assert os.environ.get("WIKI_OWNER_TOKEN") == token


def test_provision_does_not_clobber_remote_wiki_config(isolated_state, monkeypatch):
    home, _ = isolated_state
    _fake_backend(str(home), env_body="")
    remote = "https://api.portablellm.wiki/t/professorpalmer"
    wiki_config.set_wiki_config(api_base=remote, owner_token="keep-me")

    wiki_backend._provision_wiki(log=open(os.devnull, "ab"))

    cfg = wiki_config.get_wiki_config()
    assert cfg["api_base"] == remote
    assert cfg["has_token"] is True
    assert os.environ.get("WIKI_API_BASE") == remote



def test_backend_env_ready_requires_wiki_root(tmp_path):
    backend = tmp_path / "backend"
    backend.mkdir()
    assert wiki_backend._backend_env_ready(str(backend)) is False
    (backend / ".env").write_text("# empty\nOWNER_TOKEN=x\n", encoding="utf-8")
    assert wiki_backend._backend_env_ready(str(backend)) is False
    (backend / ".env").write_text("WIKI_ROOT=C:/wiki\nOWNER_TOKEN=x\n", encoding="utf-8")
    assert wiki_backend._backend_env_ready(str(backend)) is True



# --- interpreter validation (Windows Store alias stubs, dead pythons) ---



def test_python_failing_version_check_is_rejected(monkeypatch):
    monkeypatch.setattr(
        wiki_backend.subprocess, "run",
        lambda *args, **kwargs: MagicMock(returncode=9009))
    assert wiki_backend._python_is_usable("/usr/bin/python-stub") is False


def test_python_passing_version_check_is_accepted(monkeypatch):
    monkeypatch.setattr(
        wiki_backend.subprocess, "run",
        lambda *args, **kwargs: MagicMock(returncode=0))
    assert wiki_backend._python_is_usable("/usr/bin/python3") is True



# --- venv repair (missing/broken venv on an existing checkout) ---


def test_missing_venv_triggers_repair_at_most_once(isolated_state, monkeypatch):
    home, _ = isolated_state
    backend = _fake_backend(str(home), with_uvicorn=False)
    monkeypatch.setenv("MARIONETTE_WIKI_DIR", backend)
    monkeypatch.setenv("WIKI_API_BASE", "http://127.0.0.1:8000")
    monkeypatch.delenv("MARIONETTE_NO_WIKI", raising=False)
    monkeypatch.setattr(wiki_backend, "_healthz", lambda *args, **kwargs: False)
    monkeypatch.setattr(wiki_backend, "_uvicorn_importable", lambda: False)
    monkeypatch.setattr(wiki_backend.shutil, "which", lambda name: None)
    wiki_backend._venv_repair_attempted = False
    repairs = []
    monkeypatch.setattr(
        wiki_backend, "_ensure_backend_venv",
        lambda backend_dir, log: repairs.append(backend_dir))

    wiki_backend.ensure_wiki_backend_running(wait_secs=0.1)
    wiki_backend.ensure_wiki_backend_running(wait_secs=0.1)

    assert repairs == [backend]  # second call is throttled



def test_venv_repair_builds_with_validated_base_python(tmp_path, monkeypatch):
    backend = str(tmp_path / "backend")
    os.makedirs(backend)
    with open(os.path.join(backend, "requirements.txt"), "w") as f:
        f.write("fastapi\n")
    run_calls = []
    monkeypatch.setattr(
        wiki_backend, "_run",
        lambda cmd, cwd, log: run_calls.append(cmd) or True)
    monkeypatch.setattr(wiki_backend.shutil, "which", lambda name: None)  # no uv
    monkeypatch.setattr(wiki_backend, "_python_is_usable", lambda exe: True)

    wiki_backend._ensure_backend_venv(backend, log=open(os.devnull, "ab"))

    assert run_calls[0][:3] == [wiki_backend.sys.executable, "-m", "venv"]


# --- delayed background retry after a failed spawn/health-wait ---


def test_failed_startup_schedules_retry(isolated_state, monkeypatch):
    home, _ = isolated_state
    backend = _fake_backend(str(home), with_uvicorn=True)
    monkeypatch.setenv("MARIONETTE_WIKI_DIR", backend)
    monkeypatch.setenv("WIKI_API_BASE", "http://127.0.0.1:8000")
    monkeypatch.delenv("MARIONETTE_NO_WIKI", raising=False)
    monkeypatch.setattr(wiki_backend, "_healthz", lambda *args, **kwargs: False)
    monkeypatch.setattr(wiki_backend, "_venv_repair_attempted", True)
    dead_proc = MagicMock()
    dead_proc.poll.return_value = 1
    monkeypatch.setattr(wiki_backend, "_spawn", lambda *args, **kwargs: dead_proc)
    scheduled = []
    monkeypatch.setattr(wiki_backend, "_schedule_retry", lambda log: scheduled.append(1))

    result = wiki_backend.ensure_wiki_backend_running(wait_secs=1.0)

    assert result["reason"] == "backend exited during startup"
    assert scheduled == [1]


def test_retry_throttle_caps_attempts(monkeypatch):
    created_timers = []

    class FakeTimer:
        def __init__(self, interval, fn):
            self.interval = interval
            self.fn = fn
            self.daemon = False
            created_timers.append(self)

        def start(self):
            pass

        def is_alive(self):
            return False  # pretend each prior retry already fired

    monkeypatch.setattr(wiki_backend.threading, "Timer", FakeTimer)
    monkeypatch.setattr(wiki_backend, "_retry_count", 0)
    monkeypatch.setattr(wiki_backend, "_retry_timer", None)

    for _ in range(10):
        wiki_backend._schedule_retry(log=open(os.devnull, "ab"))

    assert len(created_timers) == wiki_backend._MAX_RETRIES
    assert all(t.daemon for t in created_timers)
    assert all(t.interval == 30.0 for t in created_timers)



def _hung_backend(isolated_state, monkeypatch):
    home, _ = isolated_state
    backend = _fake_backend(str(home), with_uvicorn=True)
    monkeypatch.setenv("MARIONETTE_WIKI_DIR", backend)
    monkeypatch.setenv("WIKI_API_BASE", "http://127.0.0.1:8000")
    monkeypatch.delenv("MARIONETTE_NO_WIKI", raising=False)
    monkeypatch.setattr(wiki_backend, "_healthz", lambda *args, **kwargs: False)
    monkeypatch.setattr(wiki_backend, "_venv_repair_attempted", True)
    monkeypatch.setattr(wiki_backend, "_schedule_retry", lambda log: None)
    monkeypatch.setattr(wiki_backend, "_uvicorn_cmd", lambda *a: [
        wiki_backend.sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(wiki_backend, "_started_proc", None)
    spawned = []
    real_spawn = wiki_backend._spawn
    monkeypatch.setattr(wiki_backend, "_spawn",
                        lambda *a: spawned.append(real_spawn(*a)) or spawned[-1])
    return spawned


def test_unhealthy_spawn_is_stopped_before_a_retry(isolated_state, monkeypatch):
    spawned = _hung_backend(isolated_state, monkeypatch)
    try:
        result = wiki_backend.ensure_wiki_backend_running(wait_secs=0.3)
        assert result["reason"] == "timeout waiting for /healthz"
        assert spawned[0].poll() is not None
        assert wiki_backend._started_proc is None
    finally:
        for proc in spawned:
            if proc.poll() is None:
                proc.kill()


def test_clean_exit_stops_the_spawned_backend(isolated_state, monkeypatch):
    spawned = _hung_backend(isolated_state, monkeypatch)
    monkeypatch.setattr(wiki_backend, "_healthz", lambda *a, **k: bool(spawned))
    try:
        wiki_backend._start_locked("http://127.0.0.1:8000", subprocess.DEVNULL, 0.3, False)
        assert spawned[0].poll() is None
        wiki_backend._stop_started_proc()
        assert spawned[0].poll() is not None
    finally:
        for proc in spawned:
            if proc.poll() is None:
                proc.kill()



@pytest.mark.parametrize("base", ["http://localhost", "http://127.0.0.1/", "http://localhost:abc"])
def test_a_local_address_with_no_port_starts_no_server(isolated_state, monkeypatch, base):
    monkeypatch.delenv("MARIONETTE_NO_WIKI", raising=False)
    monkeypatch.setenv("WIKI_API_BASE", base)
    monkeypatch.setattr(wiki_backend, "_healthz", lambda *_a, **_k: False)
    monkeypatch.setattr(wiki_backend, "_spawn", lambda *_a: pytest.fail("a server that nothing can find"))
    status = wiki_backend.ensure_wiki_backend_running(wait_secs=0.1)
    assert status["started"] is False and "no port" in status["reason"]
