"""A background result is queued before the job row has its findings. The reader waits for the row."""
from __future__ import annotations

import threading
from unittest.mock import patch


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.worker import WorkerResult


def _finished_worker():
    return WorkerResult(
        ok=True, summary=(
            "FINDING: The parser drops the last row of each file, because the loop at harness/a.py:12 "
            "ends one step early. Evidence: harness/a.py:12 reads range(len(rows) - 1)."
        ), patch="",
        files_changed=[], tokens_in=4, tokens_out=2, tokens_cached=0, engine="native", model="stub",
    )


def _read_while_the_row_is_written(tmp_path, worker):
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path)))
    session._register_local_job("local-findings", goal="audit the parser", role="explore", engine="native")
    finish = session._finish_local_job
    queued, go_on = threading.Event(), threading.Event()

    def slow_finish(*args, **kwargs):
        queued.set()
        go_on.wait(20)
        return finish(*args, **kwargs)

    with patch.object(session, "_run_edit_worker_bounded", **worker), \
            patch.object(session, "_finish_local_job", side_effect=slow_finish):
        run = threading.Thread(
            target=session._run_provider_worker_background,
            args=("local-findings", "audit the parser"), kwargs={"expects_diff": False}, daemon=True)
        run.start()
        assert queued.wait(20)
        events = []
        read = threading.Thread(target=lambda: events.extend(session.drain_swarm_results(emit_resume=False)), daemon=True)
        read.start()
        read.join(0.3)
        go_on.set()
        read.join(20)
        run.join(20)
    return session, [e for e in events if e.kind == "swarm_result"]


def test_a_read_during_the_end_of_a_worker_has_its_findings(tmp_path):
    session, results = _read_while_the_row_is_written(tmp_path, {"return_value": _finished_worker()})
    assert len(results) == 1
    text = results[0].data["message"]
    assert "(no headline)" not in text and "The parser drops the last row" in text
    ids = [row["id"] for row in session._local_jobs["local-findings"]["artifacts"]]
    assert len(ids) == 2
    assert [row["id"] for row in results[0].data["result"]["artifacts"]] == ids
