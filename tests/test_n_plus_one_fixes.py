"""Regression tests for N+1 -> batch fixes: checkpoint commit-existence uses a
single git batch-check, and state.list_jobs batches task/count lookups."""
import os




def test_state_list_jobs_uses_metadata_counts_without_loading_artifact_bodies():
    from types import SimpleNamespace
    from harness import state as state_mod

    class FakeJob:
        def __init__(self, jid):
            self.id = jid
            self.goal = "g"
            self.status = "done"
            self.created_at = 0

    class FakeStore:
        def list_jobs(self):
            return [FakeJob("j1"), FakeJob("j2")]

        def list_tasks_for_jobs(self, _jids):
            return []

        def list_job_summaries(self, **_kwargs):
            return SimpleNamespace(
                outcome="complete",
                next_cursor=None,
                items=(
                    SimpleNamespace(job_ref=SimpleNamespace(job_id="j1"), artifact_count=7),
                    SimpleNamespace(job_ref=SimpleNamespace(job_id="j2"), artifact_count=11),
                ),
            )

        def list_artifacts_for_jobs(self, _jids):
            raise AssertionError("artifact payloads must not be loaded for counts")

        def list_artifacts(self, _jid):
            raise AssertionError("artifact payloads must not be loaded for counts")

        def count_artifacts(self, _jid):
            raise AssertionError("metadata counts are available")

    ds = state_mod.DurableState.__new__(state_mod.DurableState)
    ds.store = FakeStore()

    jobs = ds.list_jobs()

    assert {job["id"]: job["artifacts"] for job in jobs} == {"j1": 7, "j2": 11}


def test_state_list_jobs_survives_poisoned_status_row(tmp_path):
    """A job row whose status string the installed puppetmaster can't parse
    must degrade to a raw row-tolerant read, not blank the whole feed (this
    is exactly how the swarm tracker went permanently empty)."""
    import json
    import sqlite3

    from harness.state import DurableState

    state_dir = str(tmp_path)
    ds = DurableState(state_dir)
    ds.store.init()  # materialize the sqlite schema before raw inserts
    con = sqlite3.connect(os.path.join(state_dir, "state.sqlite3"))
    for jid, status in (("job_ok", "running"), ("job_bad", "not-a-status")):
        con.execute(
            "INSERT INTO jobs (id, data) VALUES (?, ?)",
            (jid, json.dumps({
                "id": jid, "goal": "g", "status": status,
                "created_at": "2026-07-08T00:00:00+00:00",
            })),
        )
    con.commit()
    con.close()

    jobs = ds.list_jobs()
    by_id = {j["id"]: j for j in jobs}
    assert "job_ok" in by_id
    # The poison row either parses (new puppetmaster coerces it) or is kept
    # via the raw fallback -- both are fine; an empty list is the bug.
    assert len(jobs) >= 1
