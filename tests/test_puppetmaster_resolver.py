import os
import sys
import shutil
import tempfile
import threading
from unittest.mock import patch, MagicMock
import pytest

from harness._exec import (
    _puppetmaster_python,
    _puppetmaster_available,
    _puppetmaster_cmd,
    _clear_puppetmaster_cache,
)
import harness.api.codegraph_index as cgi
import harness.server as server


@pytest.fixture(autouse=True)
def reset_cache():
    _clear_puppetmaster_cache()
    # Reset indexer runtime state (owned by harness.api.codegraph_index).
    cgi.startup_index_fired = False
    cgi.codegraph_status = "unsupported"
    cgi.codegraph_status_reason = None
    yield
    _clear_puppetmaster_cache()
    cgi.startup_index_fired = False
    cgi.codegraph_status = "unsupported"
    cgi.codegraph_status_reason = None



def test_puppetmaster_cmd_console_script(monkeypatch):
    # Fallback: running interpreter CANNOT import puppetmaster -> use the console
    # script found on PATH.
    import importlib.util as _ilu
    monkeypatch.setattr(_ilu, "find_spec", lambda name: None)

    def mock_which(cmd):
        if cmd == "puppetmaster":
            return "/mocked/bin/puppetmaster"
        return None

    monkeypatch.setattr(shutil, "which", mock_which)

    cmd = _puppetmaster_cmd("codegraph", "status")
    assert cmd == ["/mocked/bin/puppetmaster", "codegraph", "status"]



def test_puppetmaster_python_dev_not_frozen(monkeypatch):
    monkeypatch.delenv("PMHARNESS_PYTHON", raising=False)
    # Ensuregetattr(sys, "frozen") is False and basename looks like python
    with patch("sys.frozen", False, create=True), \
         patch("sys.executable", "/usr/bin/python3"):
        python_bin = _puppetmaster_python()
        assert python_bin == "/usr/bin/python3"



def test_startup_auto_index_fires_when_dir_present_but_no_db(monkeypatch):
    # A .codegraph/ dir with config.json but no DB (init'd, never indexed) must
    # still trigger a background index -- the fresh-install bug that showed
    # "unsupported" because status hung on a DB-less checkout.
    temp_dir = tempfile.mkdtemp()
    cg_dir = os.path.join(temp_dir, ".codegraph")
    os.makedirs(cg_dir, exist_ok=True)
    with open(os.path.join(cg_dir, "config.json"), "w") as f:
        f.write("{}")

    try:
        monkeypatch.setattr(server._cfg, "repo", temp_dir)
        monkeypatch.setattr(server, "_puppetmaster_available", lambda: True)

        called = threading.Event()
        mock_index_bg = MagicMock(side_effect=lambda repo: called.set())
        monkeypatch.setattr(cgi, "index_codegraph_bg", mock_index_bg)

        server._maybe_auto_index_codegraph()
        assert called.wait(5)

        mock_index_bg.assert_called_once_with(temp_dir)

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)



def test_puppetmaster_cmd_frozen_no_external_python(monkeypatch):
    # Pure-DMG install: no external Python can import puppetmaster, so the frozen
    # binary re-enters itself via `pm-exec` (self-contained fallback).
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    fake_exe = "/mocked/frozen/pmharness"
    monkeypatch.setattr(sys, "executable", fake_exe)
    with patch("harness._exec._external_puppetmaster_python", return_value=""):
        cmd = _puppetmaster_cmd("codegraph", "init", "--index")
    assert cmd == [fake_exe, "pm-exec", "codegraph", "init", "--index"]



def test_external_puppetmaster_python_prefers_env_override(monkeypatch):
    monkeypatch.setenv("PMHARNESS_PYTHON", "/target/repo/.venv/bin/python")
    _clear_puppetmaster_cache()

    def fake_run(cmd, **kwargs):
        # Accept the env-override interpreter as puppetmaster-capable.
        return MagicMock(returncode=0 if cmd[0] == "/target/repo/.venv/bin/python" else 1)

    with patch("os.path.isabs", return_value=True), \
         patch("os.path.exists", return_value=True), \
         patch("subprocess.run", side_effect=fake_run):
        from harness._exec import _external_puppetmaster_python
        assert _external_puppetmaster_python() == "/target/repo/.venv/bin/python"



def test_puppetmaster_available_frozen_failure(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    _clear_puppetmaster_cache()
    with patch.dict(sys.modules, {"puppetmaster": None}):
        assert _puppetmaster_available() is False
