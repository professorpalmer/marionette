"""Confirmed faults of the schedules, round 1 (mn743)."""
from __future__ import annotations

import subprocess
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from harness import schedule_cli, scheduler
from harness.api import schedules as api
from harness.schedule_core import Schedule
from harness.schedule_store import ScheduleStore

OK = "pilot reports objective met (no further investigation)"
NOW = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    opened = ScheduleStore()
    yield opened
    opened.close()


def _interval(zone):
    return Schedule(id="s", name="s", objective="look", cron="", interval_seconds=3600,
                    timezone=zone, created_at=NOW - 60)


def test_an_interval_with_a_zone_previews_the_time_of_that_zone(monkeypatch):
    monkeypatch.setattr(api.time, "time", lambda: NOW)
    assert api._next_fire_previews(_interval("Asia/Kolkata")) == [
        "2027-01-15 14:29:00+05:30", "2027-01-15 15:29:00+05:30", "2027-01-15 16:29:00+05:30"]
    first = datetime.fromisoformat(api._next_fire_previews(_interval("America/New_York"))[0])
    assert first == datetime.fromtimestamp(NOW + 3540, tz=ZoneInfo("America/New_York"))


def test_an_interval_with_no_zone_keeps_the_host_time(monkeypatch):
    monkeypatch.setattr(api.time, "time", lambda: NOW)
    assert api._next_fire_previews(_interval(""))[0] == datetime.fromtimestamp(NOW + 3540).isoformat(sep=" ")


def test_an_interval_with_a_bad_zone_has_no_preview():
    assert api._next_fire_previews(_interval("No/Zone")) == []


def test_a_negative_limit_gives_no_runs(store, capsys):
    sched = store.add(_interval(""))
    store._conn.executemany(
        "INSERT INTO schedule_runs (id, schedule_id, started_at, status) VALUES (?, ?, ?, 'ok')",
        [("r%d" % i, sched.id, i) for i in range(3)])
    store._conn.commit()
    assert store.list_runs(sched.id, limit=-1) == []
    assert [r["id"] for r in store.list_runs(sched.id, limit=2)] == ["r2", "r1"]
    schedule_cli._cmd_history(SimpleNamespace(db=str(store.path), id=sched.id, limit=-1))
    assert capsys.readouterr().out.strip() == "no runs"


@pytest.mark.parametrize("answer", [
    "mnsl1: is the prefix of sealed text", "mnpl1:mnsl1:x", "mnpl1:x", "plain"])
def test_a_plain_answer_that_looks_sealed_stays_readable(store, tmp_path, answer):
    class Session:
        def run_auto(self, objective, budget=None):
            yield SimpleNamespace(kind="message", data={"role": "assistant", "text": answer})
            yield SimpleNamespace(kind="auto_halt", data={"reason": OK, "snapshot": {}})

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    sched = _interval("")
    sched.repo = str(repo)
    store.add(sched)
    run = scheduler.run_one_now(
        store, sched.id, session_factory=lambda s: Session(), budget_factory=lambda s: None)
    assert (run["status"], run["result_text"]) == ("ok", answer)
    assert store.list_runs(sched.id)[0]["result_text"] == answer
