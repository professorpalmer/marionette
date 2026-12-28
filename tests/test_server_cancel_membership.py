"""Dual-store cancel membership for /api/swarm/cancel.

Production cancel (``harness.api.jobs.post_swarm_cancel``) resolves jobs from
BOTH the harness session store and the per-project CLI durable store. A
single-store membership check used to 404 CLI-only jobs as "unkillable".
These tests call the production path with fakes — not a resurrected helper.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.api.jobs import make_job_services, post_swarm_cancel


def _noop(*_a, **_k):
    return None


def _job_services(*, get_pilot, get_session, cfg_repo: str = "/repo", session_id: str = ""):
    return make_job_services(
        cfg=SimpleNamespace(repo=cfg_repo),
        sessions=SimpleNamespace(active=session_id),
        get_pilot=get_pilot,
        get_session=get_session,
        diag=_noop,
    )



class _FakeStore:
    def __init__(self, jobs, *, cancelable: bool = True):
        self._jobs = list(jobs)
        self.cancelled: list[str] = []
        self._cancelable = cancelable

    def list_jobs(self):
        return list(self._jobs)

    def list_tasks(self, job_id: str):
        return []

    def cancel_job(self, job_id: str):
        if not self._cancelable:
            raise RuntimeError("cancel_job unavailable")
        self.cancelled.append(job_id)


class _FakeState:
    def __init__(self, store: _FakeStore):
        self.store = store

    def list_jobs(self):
        return self.store.list_jobs()


class _FakeSession:
    def __init__(self, state: _FakeState):
        self._state = state

    def state(self):
        return self._state


class _FakePilot:
    def __init__(self, local_ids=None, *, session_id="", local_jobs=None, registered=None):
        self._local_metadata = SimpleNamespace(incarnation="local-fixture-incarnation")
        self.harness_session_id = session_id
        self._session_job_ids = list(registered or [])
        self.cancelled_local: list[str] = []
        self._local_jobs: dict = {}
        for jid in local_ids or []:
            self._local_jobs[jid] = {"id": jid, "session_id": session_id, "cwd": "/repo"}
        for job in local_jobs or []:
            self._local_jobs[job["id"]] = dict(job)

    def get_local_job(self, job_id: str):
        job = self._local_jobs.get(job_id)
        return dict(job) if job else None

    def live_local_jobs(self):
        return [dict(job) for job in self._local_jobs.values()]

    def cancel_local_job(self, job_id: str, *, incarnation: str) -> bool:
        if incarnation == self._local_metadata.incarnation and job_id in self._local_jobs:
            self.cancelled_local.append(job_id)
            return True
        return False


def _track_request_cancel(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "puppetmaster.cancellation.request_cancel",
        lambda job_id: calls.append(job_id),
    )
    return calls


@pytest.fixture(autouse=True)
def _silence_request_cancel(monkeypatch):
    monkeypatch.setattr(
        "puppetmaster.cancellation.request_cancel",
        lambda _job_id: None,
    )



def test_local_pilot_cancel_short_circuits_before_stores(monkeypatch):
    harness = _FakeStore([{"id": "local-1"}])
    calls = {"cli": 0}
    tripped = _track_request_cancel(monkeypatch)

    def _open_cli(_repo=""):
        calls["cli"] += 1
        return None

    monkeypatch.setattr("harness.cli_job_merge.open_cli_durable_state", _open_cli)
    pilot = _FakePilot(local_ids={"local-1"}, session_id="sess-x")
    svc = _job_services(
        get_pilot=lambda: pilot,
        get_session=lambda: _FakeSession(_FakeState(harness)),
        session_id="sess-x",
    )
    code, body = post_swarm_cancel({"selection": {"version": 1, "source": "local",
        "repo": "/repo", "session_id": "sess-x",
        "local_incarnation": pilot._local_metadata.incarnation,
        "job_ref": {"job_id": "local-1", "state_id": None}}}, svc)
    assert code == 200
    assert body["ok"] is True
    assert body["job_id"] == "local-1"
    assert body["cancellation"] == "local_event"
    assert pilot.cancelled_local == ["local-1"]
    assert harness.cancelled == []
    assert calls["cli"] == 0
    assert tripped == []
