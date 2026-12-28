"""ScheduleStore proofs: CRUD, claims, WAL fencing, state path, run log."""
import sqlite3
import tempfile
import threading
import time
from pathlib import Path


from harness.schedule_core import Schedule
from harness.schedule_store import (
    DEFAULT_LEASE_SECONDS,
    DEFAULT_RUN_HISTORY_KEEP,
    REMOVE_CANCEL_REQUESTED,
    ScheduleStore,
    claim_lease_seconds,
    default_db_path,
    run_history_keep,
)


def _mk(name="n", cron="* * * * *", enabled=True, repo=""):
    return Schedule(
        id="", name=name, objective="obj", cron=cron, enabled=enabled, repo=repo,
    )



def test_update_last_run(tmp_path):
    store = ScheduleStore(str(tmp_path / "s.sqlite"))
    a = store.add(_mk())
    ts = time.time()
    assert store.update_last_run(a.id, "ok", ts) is True
    got = store.get(a.id)
    assert got.last_status == "ok"
    assert abs(got.last_run_at - ts) < 1.0



def test_active_remove_defers_and_preserves_history(tmp_path):
    store = ScheduleStore(str(tmp_path / "s.sqlite"))
    a = store.add(_mk())
    claim = store.try_claim(a.id, fire_at=10.0, owner="live", lease_seconds=600)
    assert claim is not None
    store.record_run(a.id, 1.0, 2.0, "ok", halt_reason="prior")
    outcome = store.remove(a.id)
    assert outcome == REMOVE_CANCEL_REQUESTED
    got = store.get(a.id)
    assert got is not None
    assert got.enabled is False
    assert got.cancel_requested is True
    assert got.claim_owner == "live"
    assert got.claim_run_id == claim["run_id"]
    # Prior history + active running row preserved.
    runs = store.list_runs(a.id)
    assert len(runs) >= 2
    assert any(r["status"] == "ok" for r in runs)
    assert any(r["id"] == claim["run_id"] for r in runs)



def test_complete_claim_fenced_against_stale_owner(tmp_path):
    store = ScheduleStore(str(tmp_path / "s.sqlite"))
    s = store.add(_mk())
    t0 = 2_000_000.0
    old = store.try_claim(
        s.id, fire_at=100.0, owner="old", lease_seconds=10, now=t0,
    )
    assert old is not None
    old_run = old["run_id"]
    # Expiry -> successor claim.
    nxt = store.try_claim(
        s.id, fire_at=200.0, owner="new", lease_seconds=60, now=t0 + 11,
    )
    assert nxt is not None
    assert nxt["run_id"] != old_run
    before = store.get(s.id)
    assert before.claim_run_id == nxt["run_id"]
    assert before.claim_owner == "new"
    successor_lease = before.claim_lease_until
    # Late completion by the old owner must be a no-op.
    assert store.complete_claim(
        s.id, old_run,
        status="ok", halt_reason="stale late win",
        cycles=99, tokens_used=99, swarms_used=9,
        ended_at=t0 + 20, fire_at=100.0,
    ) is False
    after = store.get(s.id)
    assert after.claim_run_id == nxt["run_id"]
    assert after.claim_owner == "new"
    assert after.claim_lease_until == successor_lease
    assert after.last_status == "running"
    assert after.last_fire_at == 0.0
    old_row = [r for r in store.list_runs(s.id) if r["id"] == old_run][0]
    assert old_row["status"] == "interrupted"
    assert old_row["cycles"] == 0
    live = [r for r in store.list_runs(s.id) if r["id"] == nxt["run_id"]][0]
    assert live["status"] == "running"


def test_short_max_seconds_lease_remains_fenced(tmp_path):
    store = ScheduleStore(str(tmp_path / "s.sqlite"))
    s = store.add(Schedule(
        id="", name="short", objective="o", cron="* * * * *", max_seconds=5,
    ))
    lease = claim_lease_seconds(5)
    assert lease >= DEFAULT_LEASE_SECONDS
    assert lease > 5
    t0 = 3_000_000.0
    claim = store.try_claim(
        s.id, fire_at=50.0, owner="short-run",
        lease_seconds=lease, now=t0,
    )
    assert claim is not None
    assert claim["lease_until"] >= t0 + DEFAULT_LEASE_SECONDS
    # Still fenced well after a bare max_seconds=5 window.
    assert store.try_claim(
        s.id, fire_at=60.0, owner="intruder",
        lease_seconds=lease, now=t0 + 30,
    ) is None
    assert store.renew_claim(s.id, claim["run_id"], lease, now=t0 + 40)
    got = store.get(s.id)
    assert got.claim_lease_until >= t0 + 40 + DEFAULT_LEASE_SECONDS
    assert store.renew_claim(s.id, "not-the-owner", lease, now=t0 + 50) is False



def test_concurrent_two_store_claim_one_winner(tmp_path):
    path = str(tmp_path / "s.sqlite")
    store_a = ScheduleStore(path)
    s = store_a.add(_mk())
    store_a.close()

    results = []
    barrier = threading.Barrier(2)

    def worker(owner):
        st = ScheduleStore(path)
        barrier.wait()
        claim = st.try_claim(s.id, fire_at=1000.0, owner=owner, lease_seconds=60)
        results.append((owner, claim))
        st.close()

    t1 = threading.Thread(target=worker, args=("owner-a",))
    t2 = threading.Thread(target=worker, args=("owner-b",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    winners = [c for _, c in results if c is not None]
    losers = [c for _, c in results if c is None]
    assert len(winners) == 1
    assert len(losers) == 1



def test_run_history_keep_default_and_env(monkeypatch):
    assert run_history_keep() == DEFAULT_RUN_HISTORY_KEEP
    assert run_history_keep(5) == 5
    assert run_history_keep(0) == 1  # floor
    monkeypatch.setenv("HARNESS_SCHEDULE_RUN_HISTORY_KEEP", "7")
    assert run_history_keep() == 7
    monkeypatch.setenv("HARNESS_SCHEDULE_RUN_HISTORY_KEEP", "nope")
    assert run_history_keep() == DEFAULT_RUN_HISTORY_KEEP



def test_prune_never_deletes_active_running_row(tmp_path):
    store = ScheduleStore(str(tmp_path / "s.sqlite"))
    s = store.add(_mk())
    for i in range(8):
        store.record_run(
            s.id, started_at=float(i), ended_at=float(i) + 0.1, status="ok",
        )
    live = store.try_claim(s.id, fire_at=50.0, owner="live", lease_seconds=600)
    assert live is not None
    deleted = store.prune_runs(s.id, keep=3)
    assert deleted >= 1
    runs = store.list_runs(s.id, limit=100)
    running = [r for r in runs if r["id"] == live["run_id"]]
    assert running and running[0]["status"] == "running"
    # Terminal rows capped; running retained beyond the keep budget.
    terminal = [r for r in runs if r["status"] != "running"]
    assert len(terminal) == 3
    assert store.get(s.id).claim_run_id == live["run_id"]



def test_default_db_path_pytest_uses_temp_not_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("HARNESS_STATE_DIR", raising=False)
    monkeypatch.setenv(
        "PYTEST_CURRENT_TEST",
        "tests/test_schedule_store.py::test_default_db_path_pytest_uses_temp_not_home (call)",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    path = default_db_path()
    assert path.is_absolute()
    assert str(tempfile.gettempdir()) in str(path)
    assert "pmharness-schedule-tests" in str(path)
    assert home not in path.parents and path != home / ".pmharness" / "state" / "schedules.sqlite"
    assert not str(path).startswith(str(home))
    # Phase suffix normalized: setup vs call share the same digest path.
    monkeypatch.setenv(
        "PYTEST_CURRENT_TEST",
        "tests/test_schedule_store.py::test_default_db_path_pytest_uses_temp_not_home (setup)",
    )
    assert default_db_path() == path



def test_legacy_wal_row_migrated_via_backup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    legacy_dir = home / ".harness"
    legacy_dir.mkdir(parents=True)
    legacy_db = legacy_dir / "schedules.sqlite"

    conn = sqlite3.connect(str(legacy_db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE schedules (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            objective TEXT NOT NULL,
            cron TEXT NOT NULL,
            repo TEXT NOT NULL DEFAULT '',
            swarm_adapter TEXT NOT NULL DEFAULT 'agentic',
            driver TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            max_tokens INTEGER NOT NULL DEFAULT 0,
            max_seconds INTEGER NOT NULL DEFAULT 0,
            max_swarms INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL DEFAULT 0,
            enabled_at REAL NOT NULL DEFAULT 0,
            last_run_at REAL NOT NULL DEFAULT 0,
            last_fire_at REAL NOT NULL DEFAULT 0,
            last_status TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        INSERT INTO schedules
            (id, name, objective, cron, created_at, enabled_at, enabled)
        VALUES ('walrow01', 'wal-legacy', 'obj', '* * * * *', 1, 1, 1)
        """
    )
    conn.commit()
    # Keep the writer open so the WAL sidecar remains; backup must include it.
    assert (legacy_dir / "schedules.sqlite-wal").exists()

    monkeypatch.delenv("HARNESS_STATE_DIR", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    new_path = default_db_path()
    conn.close()
    assert new_path.is_file()
    # Legacy source untouched (never deleted/mutated by migration).
    assert legacy_db.is_file()
    store = ScheduleStore(str(new_path))
    names = {s.name for s in store.list()}
    assert "wal-legacy" in names
    store.close()



def test_migrate_old_sqlite_adds_missed_policy_and_pending_wakes(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(str(path))
    conn.execute(
        """
        CREATE TABLE schedules (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            objective TEXT NOT NULL,
            cron TEXT NOT NULL,
            repo TEXT NOT NULL DEFAULT '',
            swarm_adapter TEXT NOT NULL DEFAULT 'agentic',
            driver TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            max_tokens INTEGER NOT NULL DEFAULT 0,
            max_seconds INTEGER NOT NULL DEFAULT 0,
            max_swarms INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL DEFAULT 0,
            enabled_at REAL NOT NULL DEFAULT 0,
            last_run_at REAL NOT NULL DEFAULT 0,
            last_fire_at REAL NOT NULL DEFAULT 0,
            last_status TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE schedule_runs (
            id TEXT PRIMARY KEY,
            schedule_id TEXT NOT NULL,
            started_at REAL NOT NULL,
            ended_at REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO schedules
            (id, name, objective, cron, created_at, enabled_at, enabled)
        VALUES ('old01', 'legacy', 'obj', '* * * * *', 1, 1, 1)
        """
    )
    conn.commit()
    conn.close()

    store = ScheduleStore(str(path))
    sched_cols = {
        row[1] for row in store._conn.execute("PRAGMA table_info(schedules)")
    }
    run_cols = {
        row[1] for row in store._conn.execute("PRAGMA table_info(schedule_runs)")
    }
    tables = {
        row[0] for row in store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert "missed_policy" in sched_cols
    assert "continuity_digest" in sched_cols
    assert "notepad" in sched_cols
    assert "monitor_mode" in sched_cols
    assert "failure_deliver" in sched_cols
    assert "missed_outcome" in run_cols
    assert "missed_slots" in run_cols
    assert "pending_wakes" in tables
    got = store.get("old01")
    assert got is not None
    assert got.missed_policy == "once"
    assert got.continuity_digest == ""
    assert got.notepad == ""
    assert got.monitor_mode is False
    assert got.failure_deliver == "route"
    store.close()
