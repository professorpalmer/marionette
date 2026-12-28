"""Jobs-poll resilience regression: a transient SQLite 'database is locked'
(e.g. a lingering second backend during a relaunch) must not 500 the /api/jobs
poll and disconnect the UI. _jobs_snapshot retries briefly, then serves the last
known snapshot. Hermetic -- no server socket, no real store."""
from harness import server


class _State:
    def __init__(self, jobs=None, exc=None):
        self._jobs = jobs or []
        self._exc = exc

    def list_jobs(self):
        if self._exc is not None:
            raise self._exc
        return self._jobs


class _Session:
    def __init__(self, state):
        self._state = state

    def state(self):
        return self._state



def test_jobs_snapshot_other_error_also_degrades_gracefully(monkeypatch):
    monkeypatch.setattr(server, "_last_jobs_snapshot", [{"id": "prev"}])
    monkeypatch.setattr(
        server, "_session", _Session(_State(exc=RuntimeError("unexpected"))))
    assert server._jobs_snapshot() == [{"id": "prev"}]
