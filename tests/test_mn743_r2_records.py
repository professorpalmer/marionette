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



def test_doctor_reports_the_cursor_edit_engine(doctor):
    out = doctor(CURSOR_API_KEY="cursor-test-key")
    assert "[OK  ] edit engine  --  cursor " in out


def test_doctor_still_warns_for_demo(doctor):
    out = doctor(HARNESS_SWARM_ADAPTER="demo", HARNESS_ALLOW_DEMO_SWARM="1")
    assert "[WARN] swarm adapter  --  demo is eval-only" in out
