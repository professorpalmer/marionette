"""AutoBudget governor: every ceiling must provably HALT. These tests are the
safety proof -- they run BEFORE any autonomy depends on the governor."""
import time
from harness.autobudget import AutoBudget



def test_time_ceiling_halts():
    b = AutoBudget(max_seconds=0).start()
    time.sleep(0.01)
    assert "time ceiling" in (b.check() or "")


def test_killswitch_halts(tmp_path):
    ks = tmp_path / "STOP"
    b = AutoBudget(max_tokens=10**9, killswitch_path=str(ks)).start()
    assert b.check() is None       # not yet
    ks.write_text("stop")
    assert "killswitch" in (b.check() or "")



def test_from_env(monkeypatch):
    monkeypatch.setenv("HARNESS_AUTO_MAX_TOKENS", "5000")
    monkeypatch.setenv("HARNESS_AUTO_MAX_SWARMS", "7")
    b = AutoBudget.from_env()
    assert b.max_tokens == 5000 and b.max_swarms == 7



def test_from_env_defaults_match_dataclass(monkeypatch):
    monkeypatch.delenv("HARNESS_AUTO_MAX_TOKENS", raising=False)
    monkeypatch.delenv("HARNESS_AUTO_MAX_SWARMS", raising=False)
    monkeypatch.delenv("HARNESS_AUTO_MAX_SECONDS", raising=False)
    b = AutoBudget.from_env()
    assert b.max_tokens == 500_000
    assert b.max_swarms == 20
    assert b.max_seconds == 3600
