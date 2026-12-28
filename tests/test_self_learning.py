"""Self-learning: skill store CRUD + distiller (fake pilot, deterministic)."""
from harness.skill_store import SkillStore
from harness.skill_distiller import distill_session



class _Pilot:
    def __init__(self, responses):
        self.responses = responses if isinstance(responses, list) else [responses]
        self.call_count = 0

    def complete(self, prompt, *, system=None):
        class R:
            def __init__(self, text):
                self.text = text
        text = self.responses[self.call_count % len(self.responses)]
        self.call_count += 1
        return R(text)


def test_distill_proposes_pending(tmp_path):
    s = SkillStore(root=str(tmp_path))
    pilot = _Pilot('{"name":"Trace SSE bug","description":"when SSE hangs","cue":"SSE stream hangs",'
                   '"evidence":["SSE needs flush"],"body":"1. check headers\n2. flush"}')
    findings = [{"type": "finding", "headline": "SSE needs flush"},
                {"type": "decision", "headline": "use text/event-stream"}]
    r = distill_session(pilot, "fix sse", findings, s)
    assert r["status"] == "proposed"
    cand = s.get(r["slug"])
    assert cand.state == "pending" and "flush" in cand.body



def test_skillstore_path_traversal_blocked(tmp_path):
    """A malicious slug must not escape the skills root for read OR write."""
    from harness.skill_store import SkillStore
    s = SkillStore(root=str(tmp_path / "skills"))
    outside = tmp_path / "evil.md"
    # attempt to write outside via set_state on a traversal slug -> must not create it
    s.set_state("../../evil", "active")
    assert not outside.exists(), "traversal slug escaped the skills dir"
    # get with a traversal slug must not read an arbitrary file
    (tmp_path / "secret.md").write_text("---\nname: secret\n---\nsensitive")
    got = s.get("../secret")
    # sanitized slug becomes 'secret' under the skills root, which does not exist
    assert got is None
