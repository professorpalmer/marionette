"""Job event include modes on DurableState.events_since."""
from __future__ import annotations

from harness.state import DurableState


def _heartbeat_mix():
    return [
        {"id": 1, "event": "host.started", "payload": {"reason": "first"}},
        {"id": 2, "event": "run.heartbeat", "payload": {"n": 1}},
        {"id": 3, "event": "task.lease_renewed", "payload": {"task_id": "t1"}},
        {"id": 4, "event": "job.stalled", "payload": {"reason": "dead"}},
        {"id": 5, "event": "worker.gate_failed", "payload": {"reason": "no diff"}},
    ]


class _CursorStore:
    def __init__(self, events):
        self._events = list(events)
        self.lifecycle_calls = []

    def read_events_since(self, job_id, since=0):
        return [e for e in self._events if int(e.get("id") or 0) > int(since or 0)]

    def event_cursor(self, job_id):
        return max((int(e.get("id") or 0) for e in self._events), default=0)



def test_events_since_default_drops_heartbeat():
    ds = DurableState.__new__(DurableState)
    ds.store = _CursorStore(_heartbeat_mix())
    payload = ds.events_since("job_1")
    names = [e.get("event") for e in payload["events"]]
    assert "run.heartbeat" not in names
    assert "task.lease_renewed" not in names
    assert "host.started" in names
    assert "job.stalled" in names
    assert payload["cursor"] == 5



def test_get_job_events_http_passes_include():
    from harness.api.jobs import get_job_events, make_job_services

    seen = {}

    class _Durable:
        def events_since(self, job_id, cursor=0, include="lifecycle"):
            seen["job_id"] = job_id
            seen["cursor"] = cursor
            seen["include"] = include
            return {"events": [{"event": "host.started"}], "cursor": 4}

    class _Sess:
        def state(self):
            return _Durable()

    svc = make_job_services(
        get_session=lambda: _Sess(),
        scoped_jobs_with_stores=lambda **_k: ([{"id": "job_1"}], None, None),
    )

    def _owned(job_id, _svc):
        return True

    import harness.api.jobs as jobs_mod
    orig = jobs_mod._job_access_owned
    jobs_mod._job_access_owned = _owned
    try:
        code, payload = get_job_events(
            {"job_id": ["job_1"], "include": ["all"], "since": ["2"]},
            svc,
        )
    finally:
        jobs_mod._job_access_owned = orig
    assert code == 200
    assert seen == {"job_id": "job_1", "cursor": 2, "include": "all"}
    assert payload["events"][0]["event"] == "host.started"
