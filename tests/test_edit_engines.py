"""Hermetic unit tests for harness.edit_engines — engine selection, payload
construction, error paths, and pure helpers. No real Puppetmaster workers or
network calls."""
from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import subprocess
import tempfile
from unittest.mock import MagicMock

import pytest

from harness.config import HarnessConfig
from harness.edit_engines import (
    AGENTIC_ERROR,
    AGENTIC_NO_DIFF,
    AGENTIC_ORCHESTRATOR_FAILED,
    AGENTIC_ROUTE_FAILED,
    AGENTIC_UNAVAILABLE,
    PATCH_CAPTURE_FAILED,
    WORKER_CLEANUP_FAILED,
    WORKTREE_CREATE_FAILED,
    agentic_available,
    agentic_events_from_store,
    finalize_worktree_patch,
    managed_worktree,
    pilot_keys_ready,
    workers_ready,
    run_agentic_edit,
    run_edit_worker,
    run_native_edit,
    select_edit_engine,
    _agentic_store_failure_snapshot,
    _format_agentic_engine_error,
    _summarize_agentic_result,
    classify_agentic_exception,
    failure_is_retryable,
)
from harness.worker import ProviderWorker, WorkerResult
from pmharness.bridge import _router_supports_max_capability

ROUTER_HAS_CEILING = _router_supports_max_capability()
EXPECTED_CAP_KEY = "max_capability" if ROUTER_HAS_CEILING else "min_capability"


_TEMPLATE_REPO: list[str] = []


def _template_git_repo() -> str:
    if not _TEMPLATE_REPO:
        root = tempfile.mkdtemp()
        atexit.register(shutil.rmtree, root, True)
        repo_dir = os.path.join(root, "repo")
        os.mkdir(repo_dir)
        subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, capture_output=True)
        # Each test copies this repo. Background auto-maintenance after the
        # commit created and removed .git/objects/maintenance.lock during a
        # copy, and copytree failed (macOS CI, test_native_implement_worker_spec).
        subprocess.run(["git", "config", "maintenance.auto", "false"], cwd=repo_dir, capture_output=True)
        subprocess.run(["git", "config", "gc.auto", "0"], cwd=repo_dir, capture_output=True)
        with open(os.path.join(repo_dir, "test.txt"), "w", encoding="utf-8") as f:
            f.write("hello\n")
        subprocess.run(["git", "add", "test.txt"], cwd=repo_dir, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial commit"], cwd=repo_dir, capture_output=True)
        _TEMPLATE_REPO.append(repo_dir)
    return _TEMPLATE_REPO[0]


def create_temp_git_repo():
    # Unique parent so xdist workers do not share /tmp/.pmharness-worktrees.
    root = tempfile.mkdtemp()
    repo_dir = os.path.join(root, "repo")
    shutil.copytree(_template_git_repo(), repo_dir, symlinks=True)
    return repo_dir


def _cfg(repo_dir: str) -> HarnessConfig:
    cfg = HarnessConfig()
    cfg.repo = repo_dir
    return cfg


def _fake_artifact(**payload):
    art = MagicMock()
    art.payload = payload
    return art


def _fake_pm_result(artifacts=None):
    result = MagicMock()
    result.artifacts = artifacts or []
    return result


@contextlib.contextmanager
def _fake_managed_worktree(*_args, **_kwargs):
    wt = create_temp_git_repo()
    try:
        yield wt
    finally:
        shutil.rmtree(wt, ignore_errors=True)


def _install_agentic_mocks(
    monkeypatch, *, orchestrator_result=None, capture_payload=None,
    capture_specs=None, capture_run=None,
):
    """Patch Puppetmaster + worktree so run_agentic_edit stays hermetic."""
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
    monkeypatch.setattr("harness.edit_engines.managed_worktree", _fake_managed_worktree)
    monkeypatch.setattr("harness.edit_engines.managed_worktree_for_goal", _fake_managed_worktree)

    storage: list[dict] = capture_payload if capture_payload is not None else []
    specs_out: list[dict] = capture_specs if capture_specs is not None else []
    runs_out: list[dict] = capture_run if capture_run is not None else []

    class _CapturingWorkerSpec:
        def __init__(self, role, instruction, adapter, payload):
            storage.append(payload)
            specs_out.append({
                "role": role,
                "instruction": instruction,
                "adapter": adapter,
                "payload": payload,
            })
            self.role = role
            self.instruction = instruction
            self.adapter = adapter
            self.payload = payload

    class _FakeOrchestrator:
        def __init__(self, store):
            self.store = store

        def run(self, goal, specs=None, worker_mode="inline", **kwargs):
            runs_out.append({"goal": goal, "worker_mode": worker_mode, **kwargs})
            if isinstance(orchestrator_result, Exception):
                raise orchestrator_result
            return orchestrator_result or _fake_pm_result()

    monkeypatch.setattr("puppetmaster.workers.WorkerSpec", _CapturingWorkerSpec)
    monkeypatch.setattr("puppetmaster.orchestrator.Orchestrator", _FakeOrchestrator)
    monkeypatch.setattr("puppetmaster.store_factory.create_store", lambda *a, **k: MagicMock())

    return storage


# --- pure helpers: agentic fail-closed snapshot ---


def test_agentic_store_failure_snapshot_prefers_gate_reason():
    class _Store:
        def list_jobs(self):
            return [type("J", (), {"id": "job_1"})()]

        def list_tasks(self, job_id):
            assert job_id == "job_1"
            return [type("T", (), {"id": "t1", "role": "implement", "status": "failed"})()]

        def read_events(self, job_id):
            return [
                {"event": "worker.failed_task", "payload": {"error": "adapter boom"}},
                {
                    "event": "worker.gate_failed",
                    "payload": {"reason": "require_diff: no PATCH artifact"},
                },
            ]

        def list_artifacts(self, job_id):
            art = type("A", (), {})()
            art.payload = {
                "tokens_in": 40,
                "tokens_out": 12,
                "failure": "no_diff_produced",
                "stop_reason": "submitted",
                "turns": 9,
                "provider": "openai-codex",
                "model": "gpt-5.6-luna",
                "submit_forced_budget": True,
                "has_work": False,
                "stdout": "Validated the current implementation but changed no files.",
            }
            return [art]

    snap = _agentic_store_failure_snapshot(_Store())
    assert snap["job_id"] == "job_1"
    assert snap["reason"] == "require_diff: no PATCH artifact"
    assert snap["task_statuses"] == ["implement=failed"]
    assert snap["tokens_in"] == 40
    assert snap["tokens_out"] == 12
    assert snap["usage_known"] is True
    assert snap["task_ids"] == ["t1"]
    assert snap["worker_failure"] == "no_diff_produced"
    assert snap["stop_reason"] == "submitted"
    assert snap["turns"] == 9
    assert snap["provider"] == "openai-codex"
    assert snap["model"] == "gpt-5.6-luna"
    assert snap["submit_forced_budget"] is True
    assert snap["has_work"] is False
    assert snap["final_response_excerpt"] == (
        "Validated the current implementation but changed no files."
    )
    assert classify_agentic_exception(
        RuntimeError("swarm exited with incomplete tasks"),
        snap,
    ) == AGENTIC_NO_DIFF
    summary = _format_agentic_engine_error(
        RuntimeError("swarm exited with incomplete tasks"),
        snap,
        ["src/lib/scoring/report.ts"],
    )
    assert "incomplete tasks" in summary
    assert "require_diff: no PATCH artifact" in summary
    assert "tasks: implement=failed" in summary
    assert "worker: no_diff_produced; stop=submitted; turns=9" in summary
    assert "route=openai-codex/gpt-5.6-luna" in summary
    assert "final response: Validated the current implementation" in summary
    assert "unapplied worktree files: src/lib/scoring/report.ts" in summary



def test_agentic_store_failure_snapshot_surfaces_go_tool_choice_body():
    """Verification artifacts store the Go 400; the task row is only http_status:400."""
    go_body = (
        '{"error":{"param":null,"type":"invalid_request_error",'
        '"code":"invalid_request_error","message":"Error from provider '
        "(Console Go): Upstream request failed: [invalid_request_error] "
        'Thinking mode does not support this tool_choice"}}'
    )

    class _Store:
        def list_jobs(self):
            return [type("J", (), {"id": "job_77181745385a"})()]

        def list_tasks(self, job_id):
            return [type("T", (), {"id": "t1", "role": "explore", "status": "failed"})()]

        def read_events(self, job_id):
            return []

        def list_artifacts(self, job_id):
            art = type("A", (), {})()
            art.payload = {
                "adapter": "agentic",
                "failure": "http_status:400",
                "http_status": 400,
                "provider": "opencode-go",
                "model": "deepseek-flash",
                "provider_body": go_body,
            }
            return [art]

    snap = _agentic_store_failure_snapshot(_Store())
    assert snap["worker_failure"] == "http_status:400"
    assert "Thinking mode does not support this tool_choice" in snap["provider_body"]
    summary = _format_agentic_engine_error(
        RuntimeError("swarm exited with incomplete tasks"),
        snap,
    )
    assert "incomplete tasks" in summary
    assert "Thinking mode does not support this tool_choice" in summary



def test_agentic_store_failure_snapshot_captures_events_when_reason_empty():
    class _Store:
        def list_jobs(self):
            return [type("J", (), {"id": "job_1", "status": "failed"})()]

        def list_tasks(self, job_id):
            return [type("T", (), {
                "id": "t1",
                "role": "implement",
                "status": "failed",
                "error": "",
                "failure": "task attr boom",
            })()]

        def read_events(self, job_id):
            return [
                {"event": "worker.started", "payload": {}},
                {"event": "worker.progress", "payload": {}},
                {"event": "worker.tool_error", "payload": {"error": "adapter 500"}},
            ]

        def list_artifacts(self, job_id):
            art = type("A", (), {})()
            art.payload = {"tokens_in": 3}
            art.type = "PATCH"
            return [art]

    snap = _agentic_store_failure_snapshot(_Store())
    assert snap["reason"] == "adapter 500"
    assert snap["event_names"][-1] == "worker.tool_error"
    assert "worker.started" in snap["event_names"]
    assert snap["job_status"] == "failed"
    assert "PATCH" in snap["artifact_types"]
    assert snap["task_ids"] == ["t1"]
    summary = _format_agentic_engine_error(
        RuntimeError("swarm exited with incomplete tasks"),
        snap,
    )
    assert "incomplete tasks" in summary
    assert "adapter 500" in summary
    assert summary.strip() != "Agentic engine error: swarm exited with incomplete tasks"



def test_failure_is_retryable_only_timeout_or_429():
    assert failure_is_retryable("agentic_timeout") is True
    assert failure_is_retryable("agentic_provider_rate_limited") is True
    assert failure_is_retryable("agentic_error", 429) is True
    assert failure_is_retryable("agentic_error") is False
    assert failure_is_retryable("agentic_orchestrator_failed", 500) is False


# --- pure helpers: _summarize_agentic_result ---


def test_summarize_agentic_result_sums_tokens_and_picks_failure():
    result = _fake_pm_result([
        _fake_artifact(tokens_out=100, tokens_in=40),
        _fake_artifact(tokens_out=50, tokens_in=10, failure="route_failed", stdout="routing failed"),
    ])
    out, inn, failure, text = _summarize_agentic_result(result)
    assert out == 150
    assert inn == 50
    assert failure == "route_failed"
    assert text == "routing failed"



# --- pure helpers: select_edit_engine / agentic_available ---



def test_select_edit_engine_env_override(monkeypatch):
    cfg = HarnessConfig()
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
    monkeypatch.setenv("HARNESS_EDIT_ENGINE", "native")
    assert select_edit_engine(cfg) == "native"
    monkeypatch.setenv("HARNESS_EDIT_ENGINE", "agentic")
    assert select_edit_engine(cfg) == "agentic"

    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: False)
    monkeypatch.setenv("HARNESS_EDIT_ENGINE", "agentic")
    assert select_edit_engine(cfg) == "native"



def test_agentic_available_falls_back_to_env_on_import_error(monkeypatch):
    def _boom():
        raise RuntimeError("no puppetmaster")

    monkeypatch.setattr("puppetmaster.providers.available_providers", _boom)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert agentic_available() is True


def test_pilot_keys_ready_with_opencode_go_when_openrouter_disconnected(monkeypatch, tmp_path):
    """Keyed OpenCode Go dismisses the keyless banner even when OpenRouter is off.

    Must NOT pretend OpenCode Go can back Puppetmaster agentic workers
    (agentic_available stays False when the PM registry is empty).
    """
    from harness import keys as hkeys

    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "sk-go-test-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("puppetmaster.providers.available_providers", lambda: [])

    import importlib
    importlib.reload(hkeys)
    hkeys.mark_disconnected("openrouter")
    try:
        assert pilot_keys_ready() is True
        assert agentic_available() is False
    finally:
        hkeys.unmark_disconnected("openrouter")


_PROVIDER_KEY_ENV = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY", "OPENCODE_GO_API_KEY", "OPENAI_CODEX_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
)


@pytest.fixture
def keyless_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    for k in _PROVIDER_KEY_ENV:
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _stored_key(monkeypatch, name, value):
    monkeypatch.setattr(
        "harness.registry_wizard.get_provider_key",
        lambda provider: value if provider.name == name else None,
    )
    monkeypatch.setattr(
        "harness.keys.get_api_key_status",
        lambda n: {"has_key": n == name, "masked": "****"},
    )
    monkeypatch.setattr("harness.keys.get_disconnected", lambda: set())


def test_pilot_keys_ready_stored_opencode_go_and_codex_oauth(monkeypatch, keyless_env, tmp_path):
    """Exact production state: OpenRouter disconnected, state keys for OpenCode Go
    + ChatGPT Codex OAuth — ProviderKeyBanner must stay hidden.

    Stored keys (keys.json) must count the same as ``/api/providers`` has_key,
    even when the matching env vars are unset.
    """
    import json
    from harness import keys as hkeys

    monkeypatch.setattr("puppetmaster.providers.available_providers", lambda: [])

    import importlib
    importlib.reload(hkeys)
    # Write keys.json directly -- avoid set_api_key which mutates os.environ and
    # can leak into later tests via monkeypatch delenv undo.
    keys_path = tmp_path / "keys.json"
    keys_path.write_text(json.dumps({
        "opencode-go": "sk-go-stored-key",
        "openai-codex": "codex-oauth-stored-token-abcdef",
    }), encoding="utf-8")
    hkeys.mark_disconnected("openrouter")
    try:
        from harness.api.providers import get_providers
        _code, rows = get_providers()
        by_name = {r["name"]: r for r in rows}
        assert by_name["opencode-go"]["has_key"] is True
        assert by_name["openai-codex"]["has_key"] is True
        assert by_name["openrouter"]["has_key"] is False
        assert by_name["openrouter"]["disconnected"] is True
        # Banner stays hidden when agentic_ready is true (gate for ProviderKeyBanner
        # is `agentic_ready === false`).
        assert pilot_keys_ready() is True
    finally:
        hkeys.unmark_disconnected("openrouter")



def test_workers_ready_true_for_stored_openrouter(monkeypatch, keyless_env):
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    _stored_key(monkeypatch, "openrouter", "sk-or-stored")
    monkeypatch.setattr(
        "harness.edit_engines.cursor_platform_available", lambda: False
    )
    assert workers_ready() is True
    assert pilot_keys_ready() is True


# --- worktree helpers (real git, no network) ---



def test_finalize_worktree_patch_stages_changes_and_strips_artifacts():
    repo_dir = create_temp_git_repo()
    try:
        with managed_worktree(repo_dir) as wt_path:
            src = os.path.join(wt_path, "test.txt")
            with open(src, "w", encoding="utf-8") as f:
                f.write("hello\nworld\n")
            cache_dir = os.path.join(wt_path, "__pycache__")
            os.makedirs(cache_dir)
            with open(os.path.join(cache_dir, "junk.pyc"), "w", encoding="utf-8") as f:
                f.write("artifact")

            patch, files = finalize_worktree_patch(wt_path)
            assert "test.txt" in files
            assert "__pycache__" not in patch
            assert "+world" in patch
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_finalize_worktree_patch_name_only_failure_does_not_return_empty(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        with managed_worktree(repo_dir) as wt_path:
            with open(os.path.join(wt_path, "x.txt"), "w", encoding="utf-8") as fh:
                fh.write("x\n")
            real_run = subprocess.run

            def fake_run(cmd, *a, **k):
                if isinstance(cmd, (list, tuple)) and "--name-only" in cmd:
                    return type(
                        "P", (),
                        {"returncode": 1, "stdout": b"", "stderr": b"name-only boom"},
                    )()
                return real_run(cmd, *a, **k)

            monkeypatch.setattr(subprocess, "run", fake_run)
            with pytest.raises(RuntimeError) as caught:
                finalize_worktree_patch(wt_path)
            text = str(caught.value)
            assert "failed (exit 1)" in text
            assert "--name-only" in text
            assert "name-only boom" in text
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)


# --- run_native_edit (ProviderWorker mocked) ---



# --- run_agentic_edit payload construction ---



def test_native_edit_stamps_engine_and_driver(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        cfg.driver = "stub-oracle-v2"
        sentinel = WorkerResult(ok=True, patch="p", summary="done")

        monkeypatch.setattr(ProviderWorker, "run", lambda self: sentinel)
        result = run_native_edit(cfg, "edit foo")
        assert result is sentinel
        assert result.engine == "native"
        assert result.model == "stub-oracle-v2"
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)




def test_agentic_payload_fails_closed_on_routed_model_mismatch(monkeypatch):
    from harness.swarm_model_pin import AgenticModelPin

    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        routed = _fake_artifact(model="other/model", stdout="wrong model")
        routed.type = ""
        _install_agentic_mocks(
            monkeypatch,
            orchestrator_result=_fake_pm_result([routed]),
        )
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("patch", ["a.txt"]),
        )
        pin = AgenticModelPin(
            requested="openrouter/stealth/ox-alpha",
            provider="openrouter",
            model="stealth/ox-alpha",
            router_model_id="agentic/openrouter/stealth/ox-alpha",
        )

        result = run_agentic_edit(cfg, "goal", agentic_pin=pin)

        assert result.ok is False
        assert result.error == AGENTIC_ROUTE_FAILED
        assert "model mismatch" in result.summary.lower()
        assert result.requested_model == pin.requested
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)


def test_agentic_analysis_uses_analyze_payload_not_implement(monkeypatch):
    """expects_diff=False must not stamp mode=implement (avoids 900s edit loop)."""
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        captured: list[dict] = []
        specs: list[dict] = []
        finding = _fake_artifact(
            stdout=(
                "FINDING: harness/edit_engines.py:330 analysis must use "
                "read-only analyze mode."
            ),
            tokens_out=10,
            tokens_in=5,
        )
        finding.type = "finding"
        _install_agentic_mocks(
            monkeypatch,
            orchestrator_result=_fake_pm_result([finding]),
            capture_payload=captured,
            capture_specs=specs,
        )
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("", []),
        )
        result = run_agentic_edit(cfg, "audit seed baseline", expects_diff=False)
        assert result.ok is True
        assert len(captured) == 1
        payload = captured[0]
        assert payload.get("mode") != "implement"
        assert "mode" not in payload or payload.get("mode") != "implement"
        assert payload.get("read_only") is True
        assert payload.get("no_edit") is True
        assert payload.get("max_turns", 0) >= 16
        assert specs[0]["role"] == "explore"
        assert "submit_findings" in (specs[0]["instruction"] or "")
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_agentic_analysis_unlabeled_prose_fails_structured_gate(monkeypatch):
    """expects_diff=False must not green on thin unlabeled non-reasoning prose."""
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        _install_agentic_mocks(
            monkeypatch,
            orchestrator_result=_fake_pm_result([
                _fake_artifact(
                    stdout="The auth module looks fine overall after a careful pass.",
                    tokens_out=3,
                    tokens_in=2,
                    failure="empty_or_unstructured_agentic_result",
                ),
            ]),
        )
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("", []),
        )
        result = run_agentic_edit(cfg, "audit auth", expects_diff=False)
        assert result.ok is False
        assert "missing FINDING/RISK/DECISION" in (
            result.error or result.summary or ""
        )
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_agentic_analysis_promotes_verification_parked_prose(monkeypatch):
    """empty_or_unstructured verification prose that bridge promotes must green.

    Prose lives in claim (not stdout) so final_text is empty and
    coerce_unlabeled_analysis_prose cannot rescue — only
    rescue_analysis_compact / _promote_degraded_prose can.
    """
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        prose = (
            "harness/edit_engines.py:506 analysis empty-diff path must promote "
            "verification-parked empty_or_unstructured prose so agentic edit "
            "agrees with swarm/bridge when the worker never labeled FINDING."
        )
        parked = _fake_artifact(
            claim=prose,
            tokens_out=3,
            tokens_in=2,
            failure="empty_or_unstructured_agentic_result",
        )
        parked.type = "verification"
        _install_agentic_mocks(
            monkeypatch,
            orchestrator_result=_fake_pm_result([parked]),
        )
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("", []),
        )
        # Prove coerce alone cannot green this fixture (no final_text).
        from harness.worker import coerce_unlabeled_analysis_prose
        assert coerce_unlabeled_analysis_prose("") == ""

        result = run_agentic_edit(cfg, "audit promote path", expects_diff=False)
        assert result.ok is True
        assert "FINDING:" in (result.summary or "")
        assert "harness/edit_engines.py:506" in (result.summary or "")
        assert any(
            isinstance(r, dict) and r.get("type") == "finding"
            for r in (result.findings or [])
        )
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



# --- run_agentic_edit error paths ---


def test_agentic_edit_unavailable_without_key(monkeypatch):
    cfg = HarnessConfig()
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: False)
    result = run_agentic_edit(cfg, "goal")
    assert result.ok is False
    assert result.error == AGENTIC_UNAVAILABLE


def test_agentic_edit_unavailable_on_import_failure(monkeypatch):
    cfg = HarnessConfig()
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)

    import builtins
    real_import = builtins.__import__

    def _guard_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "puppetmaster.orchestrator":
            raise ImportError("missing puppetmaster")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _guard_import)
    result = run_agentic_edit(cfg, "goal")
    assert result.ok is False
    assert result.error == AGENTIC_UNAVAILABLE



def test_agentic_edit_empty_diff_route_failure(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        _install_agentic_mocks(monkeypatch, orchestrator_result=_fake_pm_result([
            _fake_artifact(failure="no_model", stdout="could not route"),
        ]))
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("", []),
        )

        result = run_agentic_edit(cfg, "goal")
        assert result.ok is False
        assert result.error == AGENTIC_ROUTE_FAILED
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)


def test_agentic_edit_worktree_create_failed(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)

        @contextlib.contextmanager
        def _boom_worktree(*_args, **_kwargs):
            raise RuntimeError(
                "fatal: could not create worktree api_key=sk-abcdefghijklmnopqrstuvwxyz"
            )
            yield ""  # pragma: no cover

        monkeypatch.setattr(
            "harness.edit_engines.managed_worktree_for_goal", _boom_worktree,
        )
        result = run_agentic_edit(cfg, "goal")
        assert result.ok is False
        assert result.error == WORKTREE_CREATE_FAILED
        assert result.requested_mode == "implement"
        assert result.managed_worktree_mode == "none"
        assert result.patch_capture_status == "skipped"
        assert "fatal" in result.summary
        assert "sk-abcdefghijklmnopqrstuvwxyz" not in result.summary
        assert "sk-abcdefghijklmnopqrstuvwxyz" not in result.failure_stderr
        assert result.failure_command
        assert result.engine == "agentic"
        assert result.adapter == "agentic"
        assert result.worktree_diff_empty is None
        assert "unavailable" not in (result.summary or "").lower()
        assert "mode=unknown" not in (result.summary or "")
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_agentic_events_from_store_maps_tool_shaped_only():
    class _Store:
        def read_events(self, job_id):
            assert job_id == "job-1"
            return [
                {"event": "task.saved", "payload": {"task_id": "t1", "role": "implement"}},
                {"event": "artifact.saved", "payload": {
                    "stdout": "SECRET_LOG", "files": ["a.py"],
                }},
                {"event": "tool.started", "payload": {
                    "id": "tc1", "tool_name": "read_file", "path": "a.py",
                    "command": "should-not-leak",
                }},
                {"event": "tool.finished", "payload": {
                    "id": "tc1", "tool_name": "read_file", "path": "a.py",
                    "duration_ms": 12, "stdout": "FILE_BODY",
                }},
            ]

    events = agentic_events_from_store(_Store(), "job-1")
    assert [e.kind for e in events] == ["action_start", "action_result"]
    assert events[0].data["id"] == "tc1"
    assert events[0].data["kind"] == "read_file"
    assert events[0].data["goal"] == "a.py"
    assert "command" not in events[0].data
    assert events[1].data["status"] == "complete"
    assert "stdout" not in events[1].data
    assert "SECRET_LOG" not in str(events)
    assert "FILE_BODY" not in str(events)



# --- run_edit_worker dispatch and fallback ---



def test_cursor_edit_marks_scratch_and_stamps_host_dispatch(monkeypatch):
    import json

    from harness.edit_engines import run_cursor_edit

    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        marked = []
        runs = []
        from harness.cli_job_merge import mark_marionette_host_scratch as real_mark

        def _spy_mark(path):
            marked.append(path)
            real_mark(path)

        monkeypatch.setattr(
            "harness.cli_job_merge.mark_marionette_host_scratch", _spy_mark,
        )
        monkeypatch.setattr("harness.edit_engines.cursor_platform_available", lambda: True)
        _install_agentic_mocks(monkeypatch, capture_run=runs)
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("diff --git a/x b/x\n+line", ["x.py"]),
        )
        result = run_cursor_edit(
            cfg, "goal", session_id="sess-c", job_id="local-cur-1",
        )
        assert result.ok is True
        assert marked
        assert os.path.basename(marked[0]).startswith("pmh-cursor-edit-")
        label = json.loads(runs[0]["label"])
        assert label["session_id"] == "sess-c"
        assert label["dispatch_id"] == "local-cur-1"

        # An edit job that changed nothing is no success.
        monkeypatch.setattr("harness.edit_engines.finalize_worktree_patch", lambda _wt, _base: ("", []))
        assert run_cursor_edit(cfg, "goal", session_id="sess-c", job_id="local-cur-2").ok is False
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)


def test_a_cursor_edit_with_no_worktree_leaves_the_job_to_the_native_engine(monkeypatch, tmp_path):
    from harness.edit_engines import run_cursor_edit

    monkeypatch.setattr("harness.edit_engines.cursor_platform_available", lambda: True)
    refused = run_cursor_edit(_cfg(str(tmp_path)), "goal", job_id="local-cur-3")
    assert (refused.ok, refused.error) == (False, "worktree_create_failed")



def test_run_edit_worker_explicit_agentic_unavailable_fails_closed(monkeypatch):
    cfg = HarnessConfig()
    monkeypatch.setattr(
        "harness.edit_engines.agentic_platform_enabled", lambda: True,
    )
    monkeypatch.setattr(
        "harness.edit_engines.agentic_available", lambda: False,
    )
    fallback_calls = []
    monkeypatch.setattr(
        "harness.edit_engines.run_native_edit",
        lambda *args, **kwargs: fallback_calls.append("native"),
    )

    result = run_edit_worker(
        cfg,
        "goal",
        requested_adapter="agentic",
    )

    assert result.ok is False
    assert result.error == AGENTIC_UNAVAILABLE
    assert result.engine == "agentic"
    assert fallback_calls == []



def test_run_edit_worker_falls_back_on_route_and_runtime_errors(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        monkeypatch.setattr("harness.edit_engines.select_edit_engine", lambda *a, **k: "agentic")
        monkeypatch.setattr("harness.edit_engines.cursor_platform_available", lambda: False)
        native_sentinel = WorkerResult(ok=True, summary="native")

        for err in (AGENTIC_ROUTE_FAILED, WORKTREE_CREATE_FAILED):
            monkeypatch.setattr(
                "harness.edit_engines.run_agentic_edit",
                lambda *a, err=err, **k: WorkerResult(ok=False, error=err),
            )
            monkeypatch.setattr("harness.edit_engines.run_native_edit", lambda *a, **k: native_sentinel)
            assert run_edit_worker(cfg, "goal") is native_sentinel

        native_called = []
        monkeypatch.setattr(
            "harness.edit_engines.run_native_edit",
            lambda *a, **k: native_called.append(True) or WorkerResult(ok=False),
        )
        for err in (
            AGENTIC_ORCHESTRATOR_FAILED, PATCH_CAPTURE_FAILED, AGENTIC_ERROR,
            WORKER_CLEANUP_FAILED,
        ):
            monkeypatch.setattr(
                "harness.edit_engines.run_agentic_edit",
                lambda *a, err=err, **k: WorkerResult(ok=False, error=err, patch=""),
            )
            result = run_edit_worker(cfg, "goal")
            assert result.error == err
            assert native_called == []
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_agentic_edit_ignores_parent_dirty_file(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        parent_file = os.path.join(repo_dir, "test.txt")
        with open(parent_file, "a", encoding="utf-8") as fh:
            fh.write("parent-dirty\n")
        cfg = _cfg(repo_dir)
        monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)

        class _Orch:
            def __init__(self, store):
                self.store = store

            def run(self, goal, specs=None, **kwargs):
                payload = ((specs[0].payload if specs else {}) or {})
                cwd = payload.get("cwd") or ""
                with open(os.path.join(cwd, "new_from_worker.txt"), "w", encoding="utf-8") as out:
                    out.write("only-in-wt\n")
                return _fake_pm_result([
                    _fake_artifact(tokens_out=1, tokens_in=1, stdout="ok"),
                ])

        monkeypatch.setattr("puppetmaster.orchestrator.Orchestrator", _Orch)
        result = run_agentic_edit(cfg, "add worker_only.txt")
        assert result.ok is True
        assert "new_from_worker.txt" in (result.files_changed or [])
        assert "test.txt" not in (result.files_changed or [])
        with open(parent_file, encoding="utf-8") as fh:
            assert "parent-dirty" in fh.read()
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)


def test_agentic_edit_patch_capture_failed(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        _install_agentic_mocks(monkeypatch, orchestrator_result=_fake_pm_result([
            _fake_artifact(tokens_out=2, tokens_in=1, stdout="ok"),
        ]))

        def boom_finalize(_wt, _base):
            raise RuntimeError(
                "git -C /tmp/wt diff --cached --name-only failed (exit 1): boom"
            )

        monkeypatch.setattr("harness.edit_engines.finalize_worktree_patch", boom_finalize)
        result = run_agentic_edit(cfg, "goal")
        assert result.ok is False
        assert result.error == PATCH_CAPTURE_FAILED
        assert result.patch == ""
        assert result.worktree_diff_empty is None
        assert result.patch_capture_status == "failed"
        assert result.requested_mode == "implement"
        assert result.managed_worktree_mode == "managed"
        assert result.worktree_diff_empty is not True
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_agentic_edit_worktree_remove_failure_keeps_patch(monkeypatch):
    from harness.worktrees import list_worktrees
    from harness.worktrees import remove_worktree as real_remove

    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)

        class _OkOrch:
            def __init__(self, store):
                self.store = store

            def run(self, goal, specs=None, **kwargs):
                return _fake_pm_result([
                    _fake_artifact(tokens_out=1, tokens_in=1, stdout="ok"),
                ])

        monkeypatch.setattr("puppetmaster.orchestrator.Orchestrator", _OkOrch)
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("diff --git a/x b/x\n+line", ["x.py"]),
        )

        def boom_remove(*_a, **_k):
            raise RuntimeError("worktree remove denied")

        monkeypatch.setattr("harness.worktrees.remove_worktree", boom_remove)
        result = run_agentic_edit(cfg, "goal")
        assert result.ok is True and not result.error
        assert result.patch.startswith("diff --git")
        assert result.cleanup_status == "failed"
        assert "worktree_remove" in (result.cleanup_stage or "").split(",")
        assert "was not removed" in (result.summary or "")
    finally:
        for wt in list_worktrees(repo_dir):
            path = (wt.get("path") or "").strip()
            if path and os.path.realpath(path) != os.path.realpath(repo_dir):
                with contextlib.suppress(Exception):
                    real_remove(repo_dir, path, force=True)
        shutil.rmtree(repo_dir, ignore_errors=True)



def test_a_failed_analysis_worker_names_its_cause():
    from harness.edit_engines import _failed_worker_label as label

    gate = "no structured findings"
    assert label(gate, "", "", "") == gate
    assert label(gate, "empty_or_unstructured_agentic_result", "openrouter", "") == gate
    refused = label(gate, "not_authenticated", "anthropic", "")
    assert refused == (
        "anthropic refused the worker: no working API key (not_authenticated); "
        "no structured findings"
    )
    assert label(gate, "http_status:401", "openrouter", "User not found.") == (
        "openrouter refused the worker: no working API key (http_status:401): "
        "User not found.; no structured findings"
    )
    assert label(gate, "http_status:500", "openrouter", "").startswith(
        "the worker failed: http_status:500; ")
    for tag in ("timeout", "insufficient_credits", "model_not_found", "provider_error"):
        assert label(gate, tag, "openrouter", "") == f"the worker failed: {tag}; {gate}"
    assert "refused the worker" in label(gate, "auth_failed", "openrouter", "")



def test_an_analysis_that_raises_reports_no_edits(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        _install_agentic_mocks(
            monkeypatch, orchestrator_result=RuntimeError("the store went away"))
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("diff --git a/seed.txt b/seed.txt\n", ["seed.txt"]))
        analysis = run_agentic_edit(_cfg(repo_dir), "audit auth", expects_diff=False)
        assert (analysis.ok, analysis.files_changed, analysis.patch) == (False, [], "")
        assert "seed.txt" not in (analysis.summary or "")
        edit = run_agentic_edit(_cfg(repo_dir), "fix auth")
        assert edit.files_changed == ["seed.txt"]
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)


def test_agentic_analysis_coerces_substantive_unlabeled_prose(monkeypatch):
    """Substantive unlabeled path-citing prose soft-coerces before fail-closed."""
    repo_dir = create_temp_git_repo()
    try:
        cfg = _cfg(repo_dir)
        prose = (
            "harness/edit_engines.py:505 analysis empty-diff path must coerce "
            "substantive unlabeled prose that cites a concrete path:line locus."
        )
        _install_agentic_mocks(
            monkeypatch,
            orchestrator_result=_fake_pm_result([
                _fake_artifact(
                    stdout=prose,
                    tokens_out=3,
                    tokens_in=2,
                    failure="empty_or_unstructured_agentic_result",
                ),
            ]),
        )
        monkeypatch.setattr(
            "harness.edit_engines.finalize_worktree_patch",
            lambda _wt, _base: ("", []),
        )
        result = run_agentic_edit(cfg, "audit auth", expects_diff=False)
        assert result.ok is True
        assert "FINDING:" in (result.summary or "")
        assert any(
            isinstance(r, dict) and r.get("type") == "finding"
            for r in (result.findings or [])
        )
    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)
