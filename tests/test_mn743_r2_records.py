"""Records, review round 2: the doctor knows the cursor adapter."""
from __future__ import annotations

import pytest


@pytest.fixture
def doctor(tmp_path, monkeypatch, capsys):
    """Run the doctor with these env values and return its output."""
    from harness import edit_engines
    from harness.doctor import run_doctor

    repo = tmp_path / "repo"
    (repo / ".codegraph").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HARNESS_DRIVER", "stub-oracle-v2")
    monkeypatch.setenv("HARNESS_REPO", str(repo))
    for name in ("CURSOR_API_KEY", "HARNESS_WIKI_URL", "HARNESS_EDIT_ENGINE", "HARNESS_ALLOW_DEMO_SWARM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(edit_engines, "agentic_available", lambda: False)

    def run(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        assert run_doctor([]) == 0
        return capsys.readouterr().out

    return run


@pytest.mark.parametrize("name", ["cursor", "cursor-sdk"])
def test_doctor_names_the_adapter_that_runs_for_cursor(doctor, name):
    from harness.swarm_worker_route import resolve_product_worker_adapter

    out = doctor(HARNESS_SWARM_ADAPTER=name, OPENROUTER_API_KEY="openrouter-test-key")
    assert "demo is eval-only" not in out
    # The bridge takes its adapter from this function.
    runs = resolve_product_worker_adapter(name)
    assert f"[OK  ] swarm adapter  --  {runs} (cursor is accepted" in out
    assert "[OK  ] agentic credentials  --  swarm labor can bill via openrouter" in out
    assert "CURSOR_API_KEY" not in out


def test_doctor_warns_when_only_a_cursor_key_is_there(doctor, monkeypatch):
    from harness import registry_wizard

    monkeypatch.setattr(registry_wizard, "get_provider_key", lambda provider: None)
    out = doctor(HARNESS_SWARM_ADAPTER="cursor", CURSOR_API_KEY="cursor-test-key")
    assert "[WARN] agentic credentials" in out


def test_doctor_asks_for_a_project_for_cursor(doctor):
    out = doctor(HARNESS_SWARM_ADAPTER="cursor", HARNESS_REPO="")
    assert "[WARN] swarm adapter  --  cursor set but HARNESS_REPO empty" in out
    assert "demo is eval-only" not in out


def test_doctor_reports_the_cursor_edit_engine(doctor):
    out = doctor(CURSOR_API_KEY="cursor-test-key")
    assert "[OK  ] edit engine  --  cursor " in out


def test_doctor_still_warns_for_demo(doctor):
    out = doctor(HARNESS_SWARM_ADAPTER="demo", HARNESS_ALLOW_DEMO_SWARM="1")
    assert "[WARN] swarm adapter  --  demo is eval-only" in out
