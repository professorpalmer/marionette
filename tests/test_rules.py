"""Rules store + rules distiller (deterministic, fake pilot)."""
from harness.rule_store import RuleStore
from harness.skill_distiller import distill_rules



# --- slug-change regression tests ---------------------------------


class _Pilot:
    def __init__(self, text): self._t = text
    def complete(self, prompt, *, system=None):
        class R: text = self._t
        return R()


def test_distill_rules_proposes(tmp_path):
    s = RuleStore(path=str(tmp_path / "rules.json"))
    pilot = _Pilot('{"rules":[{"text":"Never commit secrets","scope":"global"},{"text":"Always use the venv python","scope":"global"}]}')
    findings = [{"type": "finding", "headline": "leaked a key once"}]
    r = distill_rules(pilot, "obj", findings, s)
    assert r["status"] == "proposed"
    assert len(r["proposed"]) == 2
    assert all(rule.state == "pending" for rule in s.list())
