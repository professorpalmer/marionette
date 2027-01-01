"""The view of a job names each worker, also of a swarm of hundreds."""
from __future__ import annotations

import json

import pytest

from harness.job_metadata_capability import bounded_metadata_available

if not bounded_metadata_available():
    pytest.skip("public PM lacks bounded metadata APIs", allow_module_level=True)

from puppetmaster.models import Artifact, ArtifactType, Task, TaskStatus
from puppetmaster.store_factory import create_store

from harness import job_expert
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



def test_a_view_that_is_too_large_keeps_the_newest_record_of_each_worker():
    artifacts = [dict(id=f"{t}-{n}", task_id=f"t{t}", type="routing" if n == 0 else "finding", text="x" * 100)
                 for n in range(4) for t in range(10)]
    projected = dict(tasks=[dict(id=f"t{t}") for t in range(10)], artifacts=list(artifacts),
                     coverage=dict(tasks="complete", artifacts="complete"), kind="available", reason=None,
                     quality="ok", economics=dict(tasks={"t1": dict(source_artifact_id="1-1")}))
    size = lambda value: len(json.dumps(value))
    job_expert.fit(projected, 0, size)
    assert projected["artifacts"] == artifacts and projected["kind"] == "available"
    # The models that a route refused go first, then run records, then what a worker found.
    route = dict(id="r", task_id="t1", type="routing", text="", rejected=["x" * 100] * 9)
    claims = [dict(id=str(n), task_id="t1", type=kind, text="") for n, kind in enumerate(["finding", "verification", "risk", "verification"])]
    large = dict(projected, artifacts=[route, *claims], quality="degraded")
    job_expert.fit(large, -900, size)
    assert large["artifacts"] == [dict(route, rejected=[]), *claims]
    job_expert.fit(large, -1, size)
    assert [a["id"] for a in large["artifacts"]] == ["r", "0", "2", "3"]
    assert large["quality"] == "degraded"
    job_expert.fit(projected, -20 * size(artifacts[0]), size)
    left = {a["id"] for a in projected["artifacts"]}
    assert {f"{t}-{n}" for t in range(10) for n in (0, 3)} <= left < {a["id"] for a in artifacts}
    assert len(projected["tasks"]) == 10 and projected["coverage"]["tasks"] == "complete"
    assert projected["kind"] == "partial" and projected["quality"] == "unverified"
    assert projected["economics"]["tasks"]["t1"]["source_artifact_id"] is None
