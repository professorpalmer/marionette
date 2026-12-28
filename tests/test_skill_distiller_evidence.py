from __future__ import annotations

"""A distilled skill must name its cue and cite evidence from the run.
A candidate without grounding is a guess, and a wrong skill is worse than none."""

import json

from harness.skill_distiller import distill_session
from harness.skill_store import SkillStore


class _Pilot:
    def __init__(self, text):
        self.text = text

    def complete(self, prompt, *, system=None):
        text = self.text

        class R:
            pass
        r = R()
        r.text = text
        return r


FINDINGS = [
    {"type": "finding", "headline": "pytest fails with ModuleNotFoundError: No module named 'harness'"},
    {"type": "decision", "headline": "run from repo root with .venv/bin/python -m pytest"},
]


def _envelope(**over):
    obj = {
        "name": "Run tests from repo root",
        "description": "when imports fail under pytest",
        "cue": "pytest cannot import the harness package",
        "evidence": ["ModuleNotFoundError: No module named 'harness'",
                     ".venv/bin/python -m pytest"],
        "body": "1. cd to the repo root\n2. run .venv/bin/python -m pytest",
    }
    obj.update(over)
    return json.dumps(obj)



def test_ungrounded_evidence_skipped(tmp_path):
    store = SkillStore(root=str(tmp_path))
    env = _envelope(evidence=["kubernetes pod crashloop in staging", "a"])
    r = distill_session(_Pilot(env), "fix tests", FINDINGS, store)
    assert r["status"] == "skipped"
    assert r["reason"] == "evidence not grounded in findings"
    assert store.list() == []
