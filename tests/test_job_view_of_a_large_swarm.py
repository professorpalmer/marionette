"""The view of a job names each worker, also of a swarm of hundreds."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from harness.job_metadata_capability import bounded_metadata_available

if not bounded_metadata_available():
    pytest.skip("public PM lacks bounded metadata APIs", allow_module_level=True)

from puppetmaster.models import Artifact, ArtifactType, Task, TaskStatus
from puppetmaster.store_factory import create_store

from harness import job_expert, job_pages
from harness.job_readmodel import (
    ActiveContext, KnownSources, MetadataReader, PMSelection, ReadContext,
)

WORKERS = 250


@pytest.fixture(scope="module")
def swarm(tmp_path_factory):
    root = tmp_path_factory.mktemp("swarm")
    store = create_store("sqlite", root / "store", mode="ensure")
    store.init()
    job = store.create_job("compare the models", origin="marionette", session_id="S")
    store.update_job_status(job.id, "running")
    tasks = [Task(job.id, f"task-{n + 1}", "Research one model. " * 200, adapter="agentic",
                  status=TaskStatus.COMPLETE, payload={"session_id": "S", "cwd": str(root)})
             for n in range(WORKERS)]
    store.save_tasks(tasks)
    for task in tasks:
        for kind, payload in (
            (ArtifactType.ROUTING, {"model_id": "deepseek-v4-flash", "adapter": "agentic", "policy": "balanced",
                                    "role": task.role}),
            (ArtifactType.FINDING, {"claim": f"{task.role} found it", "detail": "x" * 3000}),
        ):
            store.save_artifact(Artifact(job.id, task.id, kind, "router", payload, 1.0, ["src"]))
    store.update_job_status(job.id, "complete")
    sources = KnownSources.from_roots([("harness", store.root, "sqlite", False)])
    ctx = ReadContext("S", str(root), "generation-1", "session")
    reader = MetadataReader(lambda: ActiveContext("S", str(root), "generation-1"), sources)
    return store, job, reader, PMSelection(ctx, sources.stores[0].selection, store.job_ref(job.id))


def test_the_detail_names_each_worker_with_its_newest_finding(swarm):
    store, job, reader, selection = swarm
    started = time.monotonic()
    detail = reader.read_selected_metadata(selection)
    took = time.monotonic() - started
    assert detail["task_count"] == len(detail["tasks"]["rows"]) == WORKERS
    assert detail["tasks"]["page"]["outcome"] == "complete"
    assert all(row["binding"] for row in detail["tasks"]["rows"]), "a stop needs the binding of each worker"
    expert = detail["expert"]
    assert expert["kind"] == "available", expert["reason"]
    assert [t["role"] for t in expert["tasks"]] == [f"task-{n + 1}" for n in range(WORKERS)]
    found = {a["task_id"] for a in expert["artifacts"] if a["type"] == "finding"}
    assert found == {t["id"] for t in expert["tasks"]}
    assert len(json.dumps(detail)) < 6000 * WORKERS
    assert took < 10, took


def test_the_row_of_the_job_counts_each_worker(swarm):
    _store, _job, reader, selection = swarm
    pinned = reader.read_pins(selection.context, [selection])["results"][0]["result"]
    assert pinned["row"]["header"]["completed_workers"] == WORKERS
    assert pinned["row"]["header"]["selected_workers"] == WORKERS


def test_a_slow_computer_still_shows_the_count(swarm, monkeypatch):
    _store, _job, reader, selection = swarm
    now, real = [time.monotonic()], reader._header
    monkeypatch.setattr("harness.job_readmodel.time", SimpleNamespace(monotonic=lambda: now[0], sleep=time.sleep))

    def slow(*args):
        header = real(*args)
        now[0] += 5
        return header

    monkeypatch.setattr(reader, "_header", slow)
    pins = reader.read_pins(selection.context, [selection, selection])["results"]
    assert pins[0]["result"]["row"]["header"]["completed_workers"] == WORKERS
    assert "header" not in pins[1]["result"]["row"], "no second long read starts after the time limit"


def test_a_job_that_is_read_only_at_the_second_try_does_not_break_the_others(swarm, monkeypatch):
    _store, _job, reader, selection = swarm
    real, calls = reader._selected, []

    def selected(*args, **more):
        calls.append(1)
        return (None, None, "store_unavailable") if len(calls) == 1 else real(*args, **more)

    monkeypatch.setattr(reader, "_selected", selected)
    first, second = reader.read_pins(selection.context, [selection, selection])["results"]
    assert first["result"] == {"kind": "unavailable", "reason": "store_unavailable"}
    assert second["result"]["kind"] == "present"


def test_a_view_that_is_too_large_keeps_the_newest_record_of_each_worker():
    artifacts = [dict(id=f"{t}-{n}", task_id=f"t{t}", type="routing" if n == 0 else "finding", text="x" * 100)
                 for n in range(4) for t in range(10)]
    projected = dict(tasks=[dict(id=f"t{t}") for t in range(10)], artifacts=list(artifacts),
                     coverage=dict(tasks="complete", artifacts="complete"), kind="available", reason=None,
                     quality="ok", economics=dict(tasks={"t1": dict(source_artifact_id="1-1")}))
    size = lambda value: len(json.dumps(value))
    job_expert.fit(projected, 0, size)
    assert projected["artifacts"] == artifacts and projected["kind"] == "available"
    job_expert.fit(projected, -20 * size(artifacts[0]), size)
    left = {a["id"] for a in projected["artifacts"]}
    assert {f"{t}-{n}" for t in range(10) for n in (0, 3)} <= left < {a["id"] for a in artifacts}
    assert len(projected["tasks"]) == 10 and projected["coverage"]["tasks"] == "complete"
    assert projected["kind"] == "partial" and projected["quality"] == "unverified"
    assert projected["economics"]["tasks"]["t1"]["source_artifact_id"] is None


def test_a_lane_that_breaks_in_the_middle_keeps_its_cursor(swarm):
    store, job, _reader, _selection = swarm
    from types import SimpleNamespace

    calls = []

    def flaky(ref, *, cursor, **budget):
        calls.append(cursor)
        if len(calls) == 3:
            return SimpleNamespace(outcome="cursor_expired", reason=None, revision=0, items=())
        return store.list_task_refs(ref, cursor=cursor, **budget)

    lane = job_pages.read_lane(flaky, store.job_ref(job.id))
    assert lane.outcome == "partial" and lane.next_cursor == calls[2]
    assert 0 < len(lane.items) < WORKERS
    most = job_pages.read_lane(store.list_artifact_refs, store.job_ref(job.id), most=60)
    assert most.outcome == "partial" and 60 <= len(most.items) < 2 * WORKERS
