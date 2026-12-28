"""Session-partitioned local-jobs store: size bounds, scoping, no clobber, caps.

Synthetic fixtures only; never reads a real ~/.pmharness state dir.
"""
import json
import threading
from types import SimpleNamespace

from harness.local_jobs import LocalJobsMixin
from harness.local_jobs_store import COMMAND_RECEIPT_CAP

DIRTY = 22_900


class Runner(LocalJobsMixin):
    def __init__(self, path, session_id="A"):
        self.config = SimpleNamespace(repo=str(path), driver="stub")
        self.state_dir = str(path)
        self._local_jobs = {}
        self._local_jobs_lock = threading.Lock()
        self._local_job_cancels = {}
        self._local_jobs_path = str(path / "swarm_local_jobs.json")
        self._display_transcript = []
        self.harness_session_id = session_id
        self._load_local_jobs()



def command_row(i, session="A", status="completed"):
    return {
        "id": f"local-cmd-{i:04d}",
        "session_id": session,
        "role": "command",
        "job_kind": "run_command",
        "status": status,
        "created_at": float(i),
        "updated_at": float(i),
        "terminal_receipt": {"status": status, "exit_code": 0} if status == "completed" else None,
        "launch_checkpoint": None,
        "tasks": [],
        "artifacts": [],
        "actions": [],
    }


def write_legacy(path, rows):
    path.write_text(json.dumps({"jobs": rows}), encoding="utf-8")


def stored(path):
    return json.loads(path.read_text(encoding="utf-8"))["jobs"]



def test_runner_loads_only_its_session_and_mirrors_others_read_only(tmp_path):
    path = tmp_path / "swarm_local_jobs.json"
    write_legacy(path, [command_row(1, "A"), command_row(2, "B"),
                        dict(command_row(3, "B"), status="running", terminal_receipt=None)])
    runner = Runner(tmp_path, "A")
    assert set(runner._local_jobs) == {"local-cmd-0001"}
    # Another session's rows stay visible to all-scope metadata reads...
    index = runner.local_metadata_handle()
    assert {"local-cmd-0002", "local-cmd-0003"} <= set(index.rows)
    assert set(runner._foreign_local_jobs) == {"local-cmd-0002", "local-cmd-0003"}
    # ...but are not healed by a runner that does not own them.
    by_id = {j["id"]: j for j in stored(path)}
    assert by_id["local-cmd-0003"]["status"] == "running"



def test_concurrent_runners_never_clobber_each_other(tmp_path):
    a = Runner(tmp_path, "A")
    b = Runner(tmp_path, "B")
    a._register_local_job("local-a1", "a one", cwd=str(tmp_path), skip_routing_preview=True)
    b._register_local_job("local-b1", "b one", cwd=str(tmp_path), skip_routing_preview=True)
    a._register_local_job("local-a2", "a two", cwd=str(tmp_path), skip_routing_preview=True)
    # B's in-memory view never saw A's rows; its write must still keep them.
    b._finish_local_job("local-b1", ok=True, summary="done")
    ids = {j["id"] for j in stored(tmp_path / "swarm_local_jobs.json")}
    assert ids == {"local-a1", "local-a2", "local-b1"}
    assert set(a._local_jobs) == {"local-a1", "local-a2"}
    assert set(b._local_jobs) == {"local-b1"}

    # Parallel writers: every row from every session lands.
    def work(runner, prefix):
        for i in range(25):
            runner._register_local_job(f"{prefix}-{i}", "w", cwd=str(tmp_path), skip_routing_preview=True)
    threads = [threading.Thread(target=work, args=(r, p)) for r, p in ((a, "local-pa"), (b, "local-pb"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    ids = {j["id"] for j in stored(tmp_path / "swarm_local_jobs.json")}
    assert {f"local-pa-{i}" for i in range(25)} <= ids
    assert {f"local-pb-{i}" for i in range(25)} <= ids
    # A refreshes its all-scope mirror of B on its own persist.
    a._persist_local_jobs()
    assert "local-pb-24" in a._foreign_local_jobs
    assert "local-pb-24" in a.local_metadata_handle().rows



def test_terminal_command_receipts_are_capped_per_session(tmp_path):
    rows = [command_row(i, "A") for i in range(COMMAND_RECEIPT_CAP + 100)]
    rows += [dict(command_row(10_000 + i, "A"), status="running", terminal_receipt=None,
                  launch_checkpoint={"pid": 1}) for i in range(3)]
    rows += [command_row(20_000 + i, "B") for i in range(10)]
    write_legacy(tmp_path / "swarm_local_jobs.json", rows)
    runner = Runner(tmp_path, "A")
    runner._persist_local_jobs()
    jobs = stored(tmp_path / "swarm_local_jobs.json")
    mine = [j for j in jobs if j["session_id"] == "A"]
    terminal = [j for j in mine if j["status"] == "completed"]
    assert len(terminal) == COMMAND_RECEIPT_CAP
    # Newest receipts survive; unresolved rows are never pruned.
    assert min(j["updated_at"] for j in terminal) == 100.0
    assert sum(1 for j in mine if j["status"] == "unknown") == 3
    assert sum(1 for j in jobs if j["session_id"] == "B") == 10



def test_failed_disk_write_leaves_cache_on_last_durable_rows(tmp_path, monkeypatch):
    from harness.local_jobs_store import LocalJobsStore
    store = LocalJobsStore(str(tmp_path / "swarm_local_jobs.json"))
    store.write("s1", [{"id": "j1", "session_id": "s1", "status": "running"}])

    def refuse(*_a, **_k):
        raise OSError("injected disk fault")

    monkeypatch.setattr("harness.local_jobs_store.os.replace", refuse)
    try:
        store.write("s1", [{"id": "j1", "session_id": "s1", "status": "completed"}])
    except OSError:
        pass
    monkeypatch.undo()
    rows, _, _ = store.load("s1")
    assert [r["status"] for r in rows] == ["running"]
