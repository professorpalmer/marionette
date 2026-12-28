"""Guards the fix for the packaged-app swarm failures.

run_parallel dispatches provider workers onto a ThreadPoolExecutor; each worker
lazily first-imports harness.worker -> edit_engines -> a large slice of
puppetmaster.*. In the frozen (PyInstaller) app, concurrent first-time imports
across that pool produced the paired failures "incorrect header check" and
"cannot import name 'WorkerResult'". _prewarm_worker_imports() warms the full
worker-reachable module graph single-threaded, so worker threads only ever hit
the sys.modules cache and never perform a first-import (nothing left to race).
"""
import sys




def test_prewarm_retries_when_essential_import_fails(monkeypatch):
    import importlib
    import harness.conversation as conv

    conv._WORKER_IMPORTS_WARMED = False
    real = importlib.import_module
    notes = []

    def boom(name, package=None):
        if name == "harness.worker":
            raise ImportError("simulated essential miss")
        return real(name, package)

    def capture(where, exc=None, msg=""):
        notes.append((where, repr(exc) if exc is not None else None, msg))

    monkeypatch.setattr(importlib, "import_module", boom)
    monkeypatch.setattr(conv, "_diag_note", capture)
    conv._prewarm_worker_imports()
    assert conv._WORKER_IMPORTS_WARMED is False
    assert any(where == "prewarm.essential_import" for where, _, _ in notes)
    assert any(where == "prewarm.essentials_incomplete" for where, _, _ in notes)

    monkeypatch.setattr(importlib, "import_module", real)
    conv._prewarm_worker_imports()
    assert conv._WORKER_IMPORTS_WARMED is True
    assert "harness.worker" in sys.modules
