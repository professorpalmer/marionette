"""Focused unit tests for .cursor/rules/state-scoping.mdc invariants."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.api.jobs import make_job_services, get_artifacts, post_swarm_cancel
from harness.job_scoping import stamp_task_payload
from puppetmaster.models import Artifact, ArtifactType, Task
from puppetmaster.store_factory import create_store
from harness.api.sessions import handle_session_delete
from tests.test_scoped_job_cancel import store_dump
from harness.sessions import SessionStore, save_transcript


def _noop(*_a, **_k):
    return None


def _job_services(*, get_pilot, get_session, cfg_repo: str = "/repo"):
    return make_job_services(
        cfg=SimpleNamespace(repo=cfg_repo),
        sessions=SimpleNamespace(),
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
        self.harness_session_id = session_id
        self._session_job_ids = list(registered or [])
        self._local_jobs: dict = {}
        for jid in local_ids or []:
            self._local_jobs[jid] = {"id": jid, "session_id": session_id}
        for job in local_jobs or []:
            self._local_jobs[job["id"]] = dict(job)

    def get_local_job(self, job_id: str):
        job = self._local_jobs.get(job_id)
        return dict(job) if job else None

    def cancel_local_job(self, job_id: str) -> bool:
        return job_id in self._local_jobs


def _track_request_cancel(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "puppetmaster.cancellation.request_cancel",
        lambda job_id: calls.append(job_id),
    )
    return calls


# ---------------------------------------------------------------------------
# 1) Ephemeral / temp roots must not persist as boot-restorable state
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# 2) Active-session promotion stays same-workspace
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# 3) Job reads AND actions resolve the same dual store set
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _silence_request_cancel(monkeypatch):
    monkeypatch.setattr(
        "puppetmaster.cancellation.request_cancel",
        lambda _job_id: None,
    )



def test_known_unowned_job_artifacts_and_cancel_look_unknown(monkeypatch):
    tripped = _track_request_cancel(monkeypatch)
    harness = _FakeStore([{"id": "foreign-row", "goal": "unstamped leftover"}])
    reads = {"harness": 0}

    class _HarnessState(_FakeState):
        def job_artifacts(self, job_id: str):
            reads["harness"] += 1
            return [{"type": "finding", "headline": "should not leak"}]

    monkeypatch.setattr(
        "harness.cli_job_merge.open_cli_durable_state",
        lambda _repo="": None,
    )
    svc = _job_services(
        get_pilot=lambda: _FakePilot(),
        get_session=lambda: _FakeSession(_HarnessState(harness)),
    )
    cancel_code, cancel_body = post_swarm_cancel({"job_id": "foreign-row"}, svc)
    assert cancel_code == 409
    assert cancel_body["ok"] is False
    assert cancel_body["code"] == "job_cancel_unavailable"
    assert harness.cancelled == []
    assert tripped == []
    art_code, arts = get_artifacts("foreign-row", svc)
    assert art_code == 200
    assert arts == []
    assert reads["harness"] == 0


def test_known_unowned_cli_job_artifacts_and_cancel_look_unknown(monkeypatch):
    tripped = _track_request_cancel(monkeypatch)
    harness = _FakeStore([])
    cli_store = _FakeStore([{"id": "cli-foreign", "goal": "unstamped leftover"}])

    class _HarnessState(_FakeState):
        def job_artifacts(self, job_id: str):
            return [{"type": "finding", "headline": "should not leak"}]

    monkeypatch.setattr(
        "harness.cli_job_merge.open_cli_durable_state",
        lambda _repo="": SimpleNamespace(
            store=cli_store,
            job_artifacts=lambda _j: [{"type": "finding", "headline": "cli leak"}],
        ),
    )
    svc = _job_services(
        get_pilot=lambda: _FakePilot(),
        get_session=lambda: _FakeSession(_HarnessState(harness)),
    )
    cancel_code, cancel_body = post_swarm_cancel({"job_id": "cli-foreign"}, svc)
    assert cancel_code == 409
    assert cancel_body["ok"] is False
    assert cancel_body["code"] == "job_cancel_unavailable"
    assert cli_store.cancelled == []
    assert tripped == []
    art_code, arts = get_artifacts("cli-foreign", svc)
    assert art_code == 200
    assert arts == []



def _job_status(store, job_id: str) -> str:
    job = store.get_job(job_id)
    raw = getattr(job, "status", None)
    return str(getattr(raw, "value", raw) or "")


def _seed_sibling_store(tmp_path, *, owned: bool, with_artifact: bool = True):
    sibling = tmp_path / "sibling-state"
    store = create_store("sqlite", str(sibling))
    job = store.create_job("sibling job")
    payload = (
        stamp_task_payload({}, session_id="sess-x", origin="marionette")
        if owned
        else {"note": "unstamped leftover"}
    )
    task = Task(
        job_id=job.id,
        role="implement",
        instruction="do work",
        adapter="agentic",
        payload=payload,
    )
    store.save_task(task)
    store.update_job_status(job.id, "running")
    if with_artifact:
        store.save_artifact(Artifact(
            job_id=job.id,
            task_id=task.id,
            type=ArtifactType.FINDING,
            created_by="worker",
            payload={"claim": "sibling finding"},
            confidence=0.9,
            evidence=["test"],
        ))
    return store, sibling, job.id


def _sibling_action_svc(monkeypatch, sibling_dir, *, registered=None):
    monkeypatch.setenv("HARNESS_CLI_CROSS_PROJECT", "1")
    monkeypatch.setattr(
        "harness.cli_job_merge.open_cli_durable_state",
        lambda _repo="": None,
    )
    monkeypatch.setattr(
        "puppetmaster.state.list_project_state_dirs",
        lambda: [sibling_dir],
    )

    def _forbidden_dual(*_a, **_k):
        raise AssertionError("cancel_job_dual_store must not run after a primary miss")

    monkeypatch.setattr("harness.job_cancel.cancel_job_dual_store", _forbidden_dual)

    class _HarnessState(_FakeState):
        def job_artifacts(self, _job_id: str):
            return []

        def format_artifacts(self, raw):
            return list(raw)

    harness = _FakeStore([])
    pilot = _FakePilot()
    if registered is not None:
        pilot._session_job_ids = list(registered)
    return _job_services(
        get_pilot=lambda: pilot,
        get_session=lambda: _FakeSession(_HarnessState(harness)),
    ), harness



def test_owned_sibling_task_stamp_artifacts_returned(tmp_path, monkeypatch):
    _store, sibling_dir, job_id = _seed_sibling_store(tmp_path, owned=True)
    svc, _harness = _sibling_action_svc(monkeypatch, sibling_dir)
    art_code, arts = get_artifacts(job_id, svc)
    assert art_code == 200
    assert arts
    assert any(
        "sibling finding" in str(row.get("headline") or "")
        for row in arts
        if isinstance(row, dict)
    )


def test_foreign_sibling_cancel_refused_and_artifacts_hidden(tmp_path, monkeypatch):
    store, sibling_dir, job_id = _seed_sibling_store(tmp_path, owned=False)
    svc, _harness = _sibling_action_svc(monkeypatch, sibling_dir, registered=[job_id])
    tripped = _track_request_cancel(monkeypatch)
    before = _job_status(store, job_id)
    snapshot = store_dump(store)
    cancel_code, cancel_body = post_swarm_cancel({"job_id": job_id}, svc)
    assert store_dump(store) == snapshot
    assert cancel_code == 409
    assert cancel_body["ok"] is False
    assert cancel_body["code"] == "job_cancel_unavailable"
    assert tripped == []
    assert _job_status(store, job_id) == before
    art_code, arts = get_artifacts(job_id, svc)
    assert art_code == 200
    assert arts == []



# ---------------------------------------------------------------------------
# 4) stall/fail/error/cancel map to terminal (harness helper)
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# 5) Session delete removes metadata + transcript
# ---------------------------------------------------------------------------


def test_session_delete_removes_metadata_and_transcript(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    store = SessionStore(str(tmp_path / "harness_sessions.json"))
    meta = store.create("Doomed", repo=str(tmp_path), workspace_root=str(tmp_path))
    sid = meta["id"]
    save_transcript(str(state_dir), sid, {"display": [{"role": "user", "text": "hi"}]})
    from harness.compaction_archive import append_compaction_archive, compaction_archive_path

    append_compaction_archive(str(state_dir), sid, [{"role": "user", "content": "elided"}])
    transcript = state_dir / "transcripts" / f"{sid}.json"
    archive = state_dir / "transcripts" / f"{sid}.archive.json"
    assert transcript.is_file()
    assert archive.is_file()
    assert compaction_archive_path(str(state_dir), sid) == str(archive)

    from threading import RLock
    from harness.session_runners import SessionRunnerRegistry

    svc = SimpleNamespace(
        sessions=store,
        runners=SessionRunnerRegistry(),
        pilot_swap_lock=RLock(),
        sessions_state_dir=lambda: str(state_dir),
        get_pilot=lambda: SimpleNamespace(load_history=lambda _h: None),
        attach_view=lambda *_a, **_k: None,
        sync_pilot_session_id=lambda: None,
        clear_active_pilot=lambda: None,
        diag=lambda *_a, **_k: None,
    )
    code, body = handle_session_delete(sid, svc)
    assert code == 200
    assert body["ok"] is True
    assert sid not in {s["id"] for s in store.rows()}
    assert not transcript.exists()
    assert not archive.exists()



# ---------------------------------------------------------------------------
# 6) Test-session pollution: live ~/.pmharness must stay untouched under pytest
# ---------------------------------------------------------------------------



def test_session_store_skips_writes_into_live_pmharness_under_pytest(
    tmp_path, monkeypatch
):
    """When PYTEST_CURRENT_TEST is set, refuse writes into real ~/.pmharness."""
    fake_home = tmp_path / "userhome"
    live_state = fake_home / ".pmharness" / "state"
    live_state.mkdir(parents=True)
    durable = live_state / "harness_sessions.json"
    prior = {
        "sessions": [
            {
                "id": "keepme",
                "title": "Keep",
                "created": 1.0,
                "active": True,
                "workspace_root": str(tmp_path / "real-project"),
            }
        ],
        "active": "keepme",
    }
    durable.write_text(json.dumps(prior), encoding="utf-8")
    before = durable.read_bytes()

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv(
        "PYTEST_CURRENT_TEST",
        "test_state_scoping_invariants.py::test_session_store_skips_writes",
    )

    store = SessionStore(str(durable))
    store.create(title="Cold")
    assert durable.read_bytes() == before
    assert "Cold" not in durable.read_text(encoding="utf-8")



def _delete_svc(tmp_path, store):
    from threading import RLock
    from harness.session_runners import SessionRunnerRegistry

    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)
    return SimpleNamespace(
        sessions=store,
        runners=SessionRunnerRegistry(),
        pilot_swap_lock=RLock(),
        sessions_state_dir=lambda: str(state_dir),
        get_pilot=lambda: SimpleNamespace(load_history=lambda _h: None),
        attach_view=lambda *_a, **_k: None,
        sync_pilot_session_id=lambda: None,
        clear_active_pilot=lambda: None,
        diag=lambda *_a, **_k: None,
    )


class _TurnRunner:
    def __init__(self, busy):
        import threading

        self._busy = threading.Lock()
        if busy:
            self._busy.acquire()
        self.interrupts = 0

    def is_turn_busy(self):
        return self._busy.locked()

    def interrupt(self, **_k):
        self.interrupts += 1


@pytest.mark.parametrize("busy, expected", [(True, 1), (False, 0)])
def test_deleting_a_session_stops_its_running_turn(tmp_path, busy, expected):
    """Delete retires the runner, which only blocks the next turn; a turn in
    flight must be interrupted or it keeps spending with nothing to Stop it."""
    store = SessionStore(str(tmp_path / "harness_sessions.json"))
    sid = store.create("Busy", repo=str(tmp_path), workspace_root=str(tmp_path))["id"]
    svc = _delete_svc(tmp_path, store)
    runner = _TurnRunner(busy)
    svc.runners.get_or_create(sid, lambda: runner)
    code, _ = handle_session_delete(sid, svc)
    assert code == 200
    assert runner.interrupts == expected
    assert svc.runners.get(sid) is None
