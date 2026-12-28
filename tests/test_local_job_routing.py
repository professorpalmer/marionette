"""Local-job ROUTING artifacts must carry the same basis labels as store jobs."""
from __future__ import annotations

from types import SimpleNamespace

from harness.local_job_routing import _routing_artifact, preview_agentic_route


def test_routing_artifact_stamps_policy_for_reload_labels():
    art = _routing_artifact(
        "cheap-model",
        0.01,
        role="implement",
        reason="balanced pick",
        rejected=[],
        policy="balanced",
        adapter="agentic",
        baseline_cost_usd=0.05,
        baseline_model_id="frontier-model",
    )
    assert art["type"] == "ROUTING"
    assert art["policy"] == "balanced"
    assert art["adapter"] == "agentic"
    assert art["baseline_cost_usd"] == 0.05
    assert art["baseline_model_id"] == "frontier-model"
    assert art["model"] == "cheap-model"


def test_preview_pin_uses_explicit_pin_policy(monkeypatch):
    monkeypatch.setenv("HARNESS_IMPLEMENT_PROVIDER", "openrouter")
    monkeypatch.setenv("HARNESS_IMPLEMENT_MODEL", "pinned-model")
    out = preview_agentic_route("do a thing", role="implement")
    assert out["artifact"]["policy"] == "explicit_pin"
    assert out["routing_savings_basis"] == "estimated"
    assert out["model_id"] == "pinned-model"


def test_preview_stamps_settings_allowlist_and_rejects_mimo(monkeypatch):
    """Tracker forecast used the unconstrained catalog; MIMO won on price."""
    captured = {}

    class FakeModel:
        id = "agentic/deepseek-v4-flash"

    decision = SimpleNamespace(
        model=FakeModel(),
        estimated_cost_usd=0.0028,
        estimated_tokens_in=1000,
        estimated_tokens_out=200,
        reason="allowlist pick",
        rejected=[],
        baseline_cost_usd=0.01,
        baseline_model_id="agentic/google/gemini-3.8-flash",
        policy="balanced",
    )

    def fake_route(task, specs, policy="balanced"):
        captured["allowed"] = set(getattr(task, "allowed_model_ids", None) or [])
        captured["policy"] = policy
        return decision

    monkeypatch.delenv("HARNESS_IMPLEMENT_PROVIDER", raising=False)
    monkeypatch.delenv("HARNESS_IMPLEMENT_MODEL", raising=False)
    monkeypatch.setattr(
        "harness.swarm_worker_allowlist.resolve_swarm_worker_allowlist",
        lambda: {
            "allowed_model_ids": [
                "agentic/deepseek-v4-flash",
                "agentic/google/gemini-3.8-flash",
            ],
        },
    )
    monkeypatch.setattr(
        "puppetmaster.model_registry.default_registry_path",
        lambda: "/tmp/unused-registry",
    )
    monkeypatch.setattr(
        "harness.registry_wizard.get_models_file_path",
        lambda: "/tmp/unused-registry",
        raising=False,
    )
    monkeypatch.setattr(
        "puppetmaster.model_registry.load_registry",
        lambda _p: [
            SimpleNamespace(id="agentic/mimo-v2-5-pro"),
            SimpleNamespace(id="agentic/deepseek-v4-flash"),
        ],
    )
    monkeypatch.setattr(
        "puppetmaster.platform_lock.active_allowlist",
        lambda: None,
    )
    monkeypatch.setattr("puppetmaster.router.route_task", fake_route)
    monkeypatch.setattr(
        "pmharness.bridge._router_supports_max_capability",
        lambda: True,
        raising=False,
    )

    out = preview_agentic_route("assess operational readiness", role="explore")
    assert captured["allowed"]
    assert not any("mimo" in item.lower() for item in captured["allowed"])
    assert "agentic/deepseek-v4-flash" in captured["allowed"]
    assert out["model_id"] == "agentic/deepseek-v4-flash"
    assert "mimo" not in str(out.get("artifact") or {}).lower()



def test_finish_preserves_routing_preflight_est_cost(monkeypatch, tmp_path):
    """ROUTING.est_cost_usd stays preflight; realized spend lands on the job row."""
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    monkeypatch.setattr(
        "harness.local_job_routing.preview_agentic_route",
        lambda goal, role="implement": {
            "model_id": "cheap-model",
            "est_cost_usd": 0.01,
            "routing_saved_usd": 0.04,
            "routing_savings_basis": "estimated",
            "artifact": {
                "type": "ROUTING",
                "headline": "Routed to cheap-model",
                "created_by": "router",
                "model": "cheap-model",
                "policy": "balanced",
                "est_cost_usd": 0.01,
                "baseline_cost_usd": 0.05,
                "baseline_model_id": "frontier",
            },
        },
    )
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    s = ConversationalSession(cfg)
    s._register_local_job(
        "local-fin", "edit", role="implement", engine="agentic", model="",
    )
    s._finish_local_job(
        "local-fin", ok=True, summary="done", files=["a.py"],
        tokens=100, engine="agentic", model="cheap-model",
        est_cost_usd=0.05,
    )
    job = s._local_jobs["local-fin"]
    routing = next(a for a in job["artifacts"] if a["type"] == "ROUTING")
    patch = next(a for a in job["artifacts"] if a["type"] == "patch")
    assert abs(routing["est_cost_usd"] - 0.01) < 1e-9
    assert abs(job["est_cost_usd"] - 0.05) < 1e-9
    assert abs(patch["est_cost_usd"] - 0.05) < 1e-9
    assert job["routing_savings_basis"] == "estimated"
    assert abs(job["routing_saved_usd"] - 0.04) < 1e-9



def test_finish_reconciles_flash_preview_when_pro_is_realized(monkeypatch, tmp_path):
    """Finish-time deepseek-v4-pro must leave rejected[] and detail consistent."""
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.model_identity import model_ids_equal

    monkeypatch.setattr(
        "harness.local_job_routing.preview_agentic_route",
        lambda goal, role="implement": {
            "model_id": "agentic/deepseek/deepseek-v4-flash",
            "est_cost_usd": 0.01,
            "artifact": {
                "type": "ROUTING",
                "headline": "Routed to agentic/deepseek/deepseek-v4-flash",
                "created_by": "router",
                "model": "agentic/deepseek/deepseek-v4-flash",
                "policy": "balanced",
                "detail": (
                    "chose flash because pro is more expensive than "
                    "deepseek-v4-flash"
                ),
                "rejected": [
                    {
                        "model": "agentic/deepseek/deepseek-v4-pro",
                        "reason": "more expensive than flash",
                    },
                    {
                        "model": "agentic/z-ai/glm-5.2",
                        "reason": "over budget",
                    },
                ],
            },
        },
    )
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    s = ConversationalSession(cfg)
    s._register_local_job(
        "local-reconcile", "edit", role="implement", engine="agentic", model="",
    )
    s._finish_local_job(
        "local-reconcile",
        ok=True,
        summary="done",
        files=["a.py"],
        tokens=100,
        engine="agentic",
        # Double-prefixed input must collapse, not persist.
        model="agentic/agentic/deepseek/deepseek-v4-pro",
        est_cost_usd=0.05,
    )
    job = s._local_jobs["local-reconcile"]
    assert job["model"] == "agentic/deepseek/deepseek-v4-pro"
    routing = next(a for a in job["artifacts"] if a["type"] == "ROUTING")
    assert routing["model"] == "agentic/deepseek/deepseek-v4-pro"
    assert routing["headline"] == "Routed to agentic/deepseek/deepseek-v4-pro"
    assert routing["detail"] == ""
    rejected_ids = [r["model"] for r in (routing.get("rejected") or [])]
    assert not any(
        model_ids_equal(mid, "agentic/deepseek/deepseek-v4-pro")
        for mid in rejected_ids
    )
    assert any(
        model_ids_equal(mid, "agentic/z-ai/glm-5.2") for mid in rejected_ids
    )
