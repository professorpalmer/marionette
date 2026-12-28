"""resolve_effective_repo: Marionette Home parent → single git child checkout."""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from harness.repo_resolve import clear_effective_repo_cache, resolve_effective_repo

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not available",
)


def _git_init(repo: str) -> None:
    subprocess.run(
        ["git", "init"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_effective_repo_cache()
    yield
    clear_effective_repo_cache()



def test_marionette_and_wiki_prefers_marionette_child(tmp_path):
    """Home with marionette + wiki git children resolves to marionette."""
    home = tmp_path / "home" / ".marionette"
    home.mkdir(parents=True)
    marionette = home / "marionette"
    wiki = home / "wiki"
    marionette.mkdir()
    wiki.mkdir()
    _git_init(str(marionette))
    _git_init(str(wiki))
    got = resolve_effective_repo(str(home))
    assert _norm(got) == _norm(str(marionette))



def _marionette_home_layout(tmp_path):
    """tmp/home/.marionette (non-git) + tmp/home/.marionette/marionette (git)."""
    home = tmp_path / "home" / ".marionette"
    home.mkdir(parents=True)
    (home / "notes.txt").write_text("not a repo", encoding="utf-8")
    child = home / "marionette"
    child.mkdir()
    _git_init(str(child))
    return home, child



def _brief_target_path(instruction: str) -> str:
    """Extract the path after 'Analyze the REAL codebase at ' (before trailing '.')."""
    marker = "Analyze the REAL codebase at "
    assert marker in instruction
    rest = instruction.split(marker, 1)[1]
    # Brief continues: "<path>. Emit evidenced..."
    return rest.split(". ", 1)[0].strip()



def _capturing_swarm_harness(monkeypatch, bridge_mod, tmp_path):
    """Shared WorkerSpec/Orchestrator fakes; returns (captured list, cleanup noop)."""
    from dataclasses import dataclass, field
    from typing import Any

    captured: list = []

    @dataclass
    class _CapturingWorkerSpec:
        role: str
        instruction: str
        adapter: str
        payload: dict = field(default_factory=dict)

        def __post_init__(self) -> None:
            captured.append(self)

    class _FakeJob:
        id = "job_test"
        status = "complete"

    class _FakeResult:
        job = _FakeJob()
        status = "complete"
        mode = "inline"
        artifacts: list = []
        summary = "ok"

    class _FakeOrchestrator:
        def __init__(self, store: Any) -> None:
            self.store = store

        def run(self, goal: str, specs=None, worker_mode=None, label=None, **_kwargs):
            return _FakeResult()

    monkeypatch.setenv("HARNESS_SWARM_ADAPTER", "agentic")
    monkeypatch.setattr("puppetmaster.workers.WorkerSpec", _CapturingWorkerSpec)
    monkeypatch.setattr("puppetmaster.orchestrator.Orchestrator", _FakeOrchestrator)
    monkeypatch.setattr(bridge_mod, "_warn_if_unindexed", lambda *_a, **_k: None)
    return captured


def test_execute_intent_resolves_cwd_for_swarm_brief(monkeypatch, tmp_path):
    """execute_intent belt-and-braces: unresolved parent cwd still pins brief + payload."""
    import pmharness.bridge as bridge
    from pmharness.intent import DriverIntent

    home, child = _marionette_home_layout(tmp_path)
    captured = _capturing_swarm_harness(monkeypatch, bridge, tmp_path)
    monkeypatch.delenv("HARNESS_REPO", raising=False)

    intent = DriverIntent(action="run_swarm", goal="audit auth", roles=["explore"])
    result = bridge.execute_intent(
        intent,
        state_dir=str(tmp_path / "state"),
        cwd=str(home),
    )
    assert result is not None
    assert captured
    child_resolved = resolve_effective_repo(str(home))
    assert _norm(child_resolved) == _norm(str(child))
    target = _brief_target_path(captured[0].instruction)
    assert _norm(target) == _norm(child_resolved)
    assert _norm(target) != _norm(str(home))
    assert _norm(captured[0].payload.get("cwd") or "") == _norm(child_resolved)
