"""Luna Max routing, http_status:400 fail-loud, and Home run_swarm guard."""
from __future__ import annotations

from types import SimpleNamespace

from pmharness.bridge import (
    BridgeResult,
)



def test_all_workers_http_400_badge_not_green(monkeypatch):
    monkeypatch.setattr("harness.edit_engines.workers_ready", lambda: True)
    """Sync swarm with only http_status:400 plumbing must not green-complete."""
    import tempfile
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from pmharness.drivers.openai_compat import DriverResponse

    def _bad_result(*_a, **_k):
        return BridgeResult(
            job_id="job_http400_abc",
            status="complete",
            mode="analysis",
            num_artifacts=2,
            artifact_types=["verification"],
            summary="completed without structured findings",
            artifacts=[
                {
                    "type": "verification",
                    "headline": "provider reject (HTTP 400): not supported when using Codex",
                    "body": "not supported when using Codex with a ChatGPT account",
                    "detail": "stderr: model gpt-5.6-luna-pro not supported when using Codex with a ChatGPT account",
                    "failure": "http_status:400",
                    "empty_headline": False,
                },
                {
                    "type": "verification",
                    "headline": "provider reject (HTTP 400): not supported when using Codex",
                    "body": "not supported when using Codex with a ChatGPT account",
                    "detail": "stderr: model gpt-5.6-luna-pro not supported when using Codex with a ChatGPT account",
                    "failure": "http_status:400",
                    "empty_headline": False,
                },
            ],
            adapter="agentic",
        )

    class _SwarmOncePilot:
        name = "swarm-once"

        def __init__(self):
            self.n = 0

        def complete(self, prompt, *, system=None, tools=None):
            self.n += 1
            if self.n == 1:
                return DriverResponse(
                    text=(
                        '{"say":"auditing",'
                        '"actions":[{"kind":"run_swarm","goal":"Audit the repo",'
                        '"roles":["explore","conflict-auditor"]}]}'
                    ),
                    tokens_out=8,
                    latency_ms=1.0,
                )
            return DriverResponse(
                text='{"say":"done.","actions":[]}',
                tokens_out=4,
                latency_ms=1.0,
            )

    monkeypatch.setattr(
        "harness.send_loop_phases.execute_intent",
        lambda intent, **kw: _bad_result(),
    )
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s.pilot = _SwarmOncePilot()
    events = list(s.send("please audit"))
    results = [e for e in events if e.kind == "swarm_result"]
    assert results
    badge = results[0].data["result"]
    assert badge["applied"] is False
    blob = f"{badge.get('summary') or ''}\n{badge.get('error') or ''}".lower()
    assert "400" in blob or "provider reject" in blob or "codex" in blob
    assert badge.get("error")



def test_home_run_swarm_refuses_before_dispatch(monkeypatch, tmp_path):
    from harness.pilot import PilotAction
    import harness.send_loop_dispatch as dispatch

    home = tmp_path / "state" / "home"
    home.mkdir(parents=True)
    # Make path look like pmharness home for the heuristic.
    pm_home = tmp_path / ".pmharness" / "state" / "home"
    pm_home.mkdir(parents=True)

    session = SimpleNamespace(
        config=SimpleNamespace(repo=str(pm_home)),
        _validate_target_repo=lambda p: (p, ""),
        _append_action_result=lambda *a, **k: None,
        _cancel=SimpleNamespace(is_set=lambda: False),
    )
    act = PilotAction(kind="run_swarm", goal="audit home", roles=["explore"])
    events = list(
        dispatch.dispatch_swarm_action(
            session, act, "a1", True, counters={"swarms": 0, "demo_swarms": 0}, turn_findings=[],
        )
    )
    assert events
    assert any(
        getattr(e, "kind", "") == "action_result"
        and "Home" in str((getattr(e, "data", {}) or {}).get("error") or "")
        for e in events
    )
