"""Faults of the schedules and of /loop that the port found (mn743)."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from harness import scheduler, seal
from harness.api import schedules as api
from harness.schedule_core import (
    Schedule,
    due_fire_plan,
    fire_at_timestamp,
    validate_timezone,
)
from harness.schedule_store import ScheduleStore
from harness.session_loop import SessionLoop, SessionLoopError

OK = "pilot reports objective met (no further investigation)"
T0 = datetime(2024, 1, 1, 12, 0).timestamp()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("HARNESS_SWARM_ADAPTER", raising=False)
    return tmp_path


@pytest.fixture
def store(home):
    opened = ScheduleStore()
    yield opened
    opened.close()


@pytest.fixture
def repo(home):
    root = home / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    return str(root)


def _add(store, repo, name="s", cron="* * * * *", **kw):
    kw.setdefault("created_at", T0)
    return store.add(Schedule(id="", name=name, objective="look", cron=cron, repo=repo, **kw))


def _damage(store, sid, column, value):
    """Another program writes the row."""
    con = sqlite3.connect(str(store.path))
    with con:
        con.execute(f"UPDATE schedules SET {column} = ? WHERE id = ?", (value, sid))
    con.close()


class _Session:
    """The events of run_auto, with the names that the real session sends."""

    def __init__(self, *texts):
        self.texts = texts

    def run_auto(self, objective, budget=None):
        for text in self.texts:
            yield SimpleNamespace(kind="message", data={"role": "assistant", "text": text})
        yield SimpleNamespace(kind="auto_halt", data={"reason": OK, "snapshot": {}})


def _run_due(store, now=None, texts=("done",)):
    return scheduler.run_due(
        store, now or datetime.fromtimestamp(T0),
        session_factory=lambda s: _Session(*texts), budget_factory=lambda s: None)


def _run_now(store, sid, *texts):
    return scheduler.run_one_now(
        store, sid, session_factory=lambda s: _Session(*texts), budget_factory=lambda s: None)


# --- the answer of a run ---------------------------------------------------

def test_a_real_session_run_keeps_its_answer_usage_and_transcript(store, repo, home):
    from pmharness.drivers.openai_compat import DriverResponse

    class Pilot:
        name = "recording-pilot"
        base_url = "http://localhost:11434/v1"

        def complete(self, prompt, *, system=None):
            return DriverResponse(
                text=json.dumps({"say": "THE ANSWER", "actions": []}),
                tokens_in=11, tokens_out=5, latency_ms=1.0)

    def factory(schedule):
        session = scheduler._default_session_factory(schedule)
        session.pilot = Pilot()
        return session

    sched = _add(store, repo)
    run = scheduler.run_one_now(store, sched.id, session_factory=factory)
    assert run["status"] == "ok", run
    row = store.list_runs(sched.id)[0]
    assert row["result_text"] == "THE ANSWER"
    assert row["usage_receipt"]["source"] != "unknown"
    assert row["usage_receipt"]["tokens_out"] > 0
    assert "THE ANSWER" in store.get(sched.id).continuity_digest
    path = home / "state" / "transcripts" / f"{row['session_id']}.json"
    history = json.loads(path.read_text(encoding="utf-8"))["history"]
    assert any(m["role"] == "assistant" and "THE ANSWER" in str(m["content"]) for m in history)


def test_usage_receipt_has_the_cost_of_the_provider_and_no_guess():
    billed = SimpleNamespace(
        _tokens_in=100, _tokens_out=10, _provider_billed_tokens_in=100,
        _provider_billed_tokens_out=10, _provider_cost_usd=0.25,
        config=SimpleNamespace(driver="no-such-model"))
    assert scheduler._session_usage_receipt(billed) == {
        "source": "provider", "cost_usd": 0.25, "tokens_in": 100, "tokens_out": 10}
    unpriced = SimpleNamespace(
        _tokens_in=100, _tokens_out=10, config=SimpleNamespace(driver="no-such-model"))
    assert scheduler._session_usage_receipt(unpriced)["cost_usd"] is None


def test_the_last_message_is_the_answer_also_with_half_of_an_emoji(store, repo):
    sched = _add(store, repo)
    run = _run_now(store, sched.id, "first", "last \ud83d")
    assert run["status"] == "ok"
    assert store.list_runs(sched.id)[0]["result_text"] == "last ?"


@pytest.fixture
def sealed(home):
    seal.lock()
    seal._sealed_ids.clear()
    master = secrets.token_bytes(32)
    os.makedirs(seal.seal_dir(), exist_ok=True)
    with open(seal.config_path(), "w", encoding="utf-8") as fh:
        json.dump({"v": 1, "enabled": True, "key_id": seal.key_id(master).hex()}, fh)
    seal.unlock(master)
    yield
    seal.lock()
    seal._sealed_ids.clear()


def test_the_answer_of_a_sealed_run_is_not_plain_in_the_database(store, repo, sealed):
    sched = _add(store, repo)
    assert _run_now(store, sched.id, "CANARYanswer")["result_text"] == "CANARYanswer"
    stored = store._conn.execute("SELECT result_text FROM schedule_runs").fetchone()[0]
    assert seal.is_sealed_text(stored)
    assert store.list_runs(sched.id)[0]["result_text"] == "CANARYanswer"
    seal.lock()
    locked = store.list_runs(sched.id)[0]["result_text"]
    assert "locked" in locked and "CANARY" not in locked


def test_a_lock_in_a_good_run_does_not_leave_it_running(store, repo, sealed):
    class LockedAtTheEnd(_Session):
        def run_auto(self, objective, budget=None):
            yield from super().run_auto(objective, budget)
            seal.lock()

    sched = _add(store, repo)
    scheduler.run_one_now(store, sched.id, session_factory=lambda s: LockedAtTheEnd("CANARY"),
                          budget_factory=lambda s: None)
    row = store.list_runs(sched.id)[0]
    assert (row["status"], row["result_text"]) == ("ok", "")
    after = store.get(sched.id)
    assert (after.claim_owner, after.continuity_digest) == ("", "")


# --- lost slots and dead runs ----------------------------------------------

def test_run_now_does_not_lose_a_missed_slot_at_the_next_open(store, repo):
    sched = _add(store, repo, cron="0 13 * * *")
    assert _run_now(store, sched.id, "by hand")["status"] == "ok"
    again = ScheduleStore()
    try:
        assert again.get(sched.id).last_fire_at == 0
        runs = _run_due(again, datetime(2024, 1, 1, 13, 5))
    finally:
        again.close()
    assert [r["fire_at"] for r in runs] == [datetime(2024, 1, 1, 13, 0).timestamp()]


def test_all_keeps_the_first_slot_when_another_run_has_the_schedule(store, repo, monkeypatch):
    sched = _add(store, repo, missed_policy="all")
    real, calls = store.try_claim, []

    def claim(sid, fire_at, owner, **kw):
        calls.append(fire_at)
        return None if len(calls) == 1 else real(sid, fire_at, owner, **kw)

    monkeypatch.setattr(store, "try_claim", claim)
    now = datetime(2024, 1, 1, 12, 2)
    assert [r["status"] for r in _run_due(store, now)] == ["blocked"]
    _run_due(store, now)
    fired = sorted(r["fire_at"] for r in store.list_runs(sched.id))
    assert fired == [T0, T0 + 60, T0 + 120]


def test_a_stop_of_the_daemon_ends_the_run_row(store, repo):
    sched = _add(store, repo)
    fire = fire_at_timestamp(datetime.fromtimestamp(T0))
    claim = store.try_claim(sched.id, fire, "dead")
    daemon = scheduler.SchedulerDaemon(store)
    daemon._active.update(schedule_id=sched.id, run_id=claim["run_id"])
    daemon.stop()

    again = ScheduleStore()
    try:
        assert again.get(sched.id).last_status == "interrupted"
        old = again.list_runs(sched.id)[0]
        assert old["status"] == "interrupted" and old["ended_at"] > 0
        assert not again.complete_claim(sched.id, claim["run_id"], status="ok")
        scheduler.SchedulerDaemon(
            again, session_factory=lambda s: _Session("x"), budget_factory=lambda s: None,
        ).tick(datetime.fromtimestamp(T0))
        assert sorted(r["status"] for r in again.list_runs(sched.id)) == ["interrupted", "ok"]
    finally:
        again.close()


# --- damaged rows ----------------------------------------------------------

@pytest.mark.parametrize("column,value", [
    ("max_tokens", "many"),
    ("max_seconds", float("inf")),
    ("last_run_at", float("inf")),
    ("revision", "x"),
])
def test_one_bad_number_does_not_hide_the_schedules(store, repo, column, value):
    bad, good = _add(store, repo, "bad"), _add(store, repo, "good")
    _damage(store, bad.id, column, value)
    status, body = api.get_schedules()
    assert status == 200
    assert {r["id"] for r in body["schedules"]} == {bad.id, good.id}
    assert next(r for r in body["schedules"] if r["id"] == bad.id)[column] == 0


def test_an_interval_with_a_time_in_no_year_has_no_next_run(store, repo):
    sched = _add(store, repo, cron="", interval_seconds=60)
    _damage(store, sched.id, "last_fire_at", 1e15)
    status, body = api.get_schedules()
    assert status == 200 and body["schedules"][0]["next_fires"] == []


def test_a_receipt_that_is_no_json_does_not_hide_the_history(store, repo):
    sched = _add(store, repo)
    _run_now(store, sched.id, "x")
    store._conn.execute("UPDATE schedule_runs SET usage_receipt = '{'")
    store._conn.commit()
    status, body = api.get_schedules_history(sched.id)
    assert status == 200 and body["runs"][0]["usage_receipt"] is None


def test_a_row_that_cannot_be_planned_does_not_stop_the_others(store, repo):
    bad = _add(store, repo, "bad")
    good = _add(store, repo, "good", created_at=T0 + 1)
    _damage(store, bad.id, "last_fire_at", 1e15)
    runs = _run_due(store, datetime.fromtimestamp(T0 + 120))
    assert [(r["schedule_id"], r["status"]) for r in runs] == [(good.id, "ok")]


def test_a_damaged_wake_does_not_stop_the_other_wakes_or_the_due_runs(store, repo):
    due = _add(store, repo)
    waiting = _add(store, repo, "waiting", cron="0 0 29 2 *")
    store._conn.executemany(
        "INSERT INTO pending_wakes (schedule_id, fire_at, created_at) VALUES (?, ?, ?)",
        [(due.id, "x", 1), (waiting.id, T0, 2)])
    store._conn.commit()
    runs = scheduler.SchedulerDaemon(
        store, session_factory=lambda s: _Session("x"), budget_factory=lambda s: None,
    ).tick(datetime.fromtimestamp(T0))
    assert [(r["schedule_id"], r["status"]) for r in runs] == [(due.id, "ok")]
    assert [r["status"] for r in store.list_runs(waiting.id)] == ["ok"]


def test_a_last_fire_that_is_text_runs_one_time_and_is_repaired(store, repo):
    sched = _add(store, repo)
    _damage(store, sched.id, "last_fire_at", "many")
    assert len(_run_due(store)) == 1
    assert _run_due(store) == []
    assert store.get(sched.id).last_fire_at == T0


@pytest.mark.parametrize("seconds,cron", [(30, ""), (60, "* * * * *")])
def test_an_interval_that_is_not_good_does_not_run(store, repo, seconds, cron):
    sched = _add(store, repo)
    _damage(store, sched.id, "interval_seconds", seconds)
    _damage(store, sched.id, "cron", cron)
    row = store.get(sched.id)
    assert row.display_status() == "invalid_cron"
    assert due_fire_plan(row, datetime.fromtimestamp(T0 + 600))[0] == []
    assert api._schedule_payload(row)["next_fires"] == []


# --- fields ----------------------------------------------------------------

@pytest.mark.parametrize("zone", ["America", "x" * 5000], ids=["folder", "long"])
def test_a_zone_that_is_no_file_is_a_400(home, repo, zone):
    with pytest.raises(ValueError, match="Unknown IANA timezone"):
        validate_timezone(zone)
    status, body = api.post_schedules_add({
        "name": "n", "objective": "o", "cron": "* * * * *", "repo": repo, "timezone": zone})
    assert status == 400 and "Unknown IANA timezone" in body["error"]


@pytest.mark.parametrize("before", [None, "agentic"])
@pytest.mark.parametrize("name", ["openai", "OpenAI"])
def test_the_adapter_of_a_schedule_stays_in_its_run(home, repo, monkeypatch, before, name):
    if before:
        monkeypatch.setenv("HARNESS_SWARM_ADAPTER", before)
    session = scheduler._default_session_factory(Schedule(
        id="a", name="n", objective="o", cron="* * * * *", repo=repo, swarm_adapter=name))
    assert session.config.swarm_adapter == "openai"
    assert os.environ.get("HARNESS_SWARM_ADAPTER") == before


def test_the_put_back_keeps_an_adapter_that_another_thread_published(home, repo, monkeypatch):
    def build(cfg):
        os.environ["HARNESS_SWARM_ADAPTER"] = "cursor"
        return SimpleNamespace(config=cfg)

    monkeypatch.setenv("HARNESS_SWARM_ADAPTER", "agentic")
    monkeypatch.setattr("harness.conversation.ConversationalSession", build)
    scheduler._default_session_factory(Schedule(
        id="a", name="n", objective="o", cron="* * * * *", repo=repo, swarm_adapter="openai"))
    assert os.environ["HARNESS_SWARM_ADAPTER"] == "cursor"


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_a_loop_refuses_a_number_that_json_cannot_have(value):
    loop = SessionLoop()
    with pytest.raises(SessionLoopError):
        loop.start("interval", "x", interval_seconds=value, now=time.time())
    with pytest.raises(SessionLoopError):
        loop.start("self_paced", "x", until=value, now=time.time())
    assert loop.enabled is False
