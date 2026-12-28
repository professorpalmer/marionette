from harness.skill_store import SkillStore, Skill
from harness.rule_store import RuleStore
from harness.skill_distiller import distill_session, distill_rules


class FakePilot:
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



def test_duplicate_with_new_info_proposes_patch(tmp_path):
    store = SkillStore(root=str(tmp_path / "skills"))
    
    # Save active skill
    existing = Skill(
        name="SSE Fix",
        description="Fixes SSE issues",
        body="1. check flush",
        state="active"
    )
    store.save(existing)
    
    # 1. Candidate is Jaccard similar to existing skill
    # 2. Pilot classifies it as an "update" with a merged body
    pilot = FakePilot([
        # Response for distill_session's original complete call
        '{"name":"SSE Fix","description":"Fixes SSE issues","cue":"SSE stream stalls",'
        '"evidence":["content-type must be set"],"body":"1. check flush\\n2. check content-type"}',
        # Response for _classify_candidate complete call
        '{"verdict":"update","slug":"sse-fix","merged_body":"1. check flush\\n2. check content-type"}'
    ])
    
    findings = [
        {"type": "finding", "headline": "SSE needs flush"},
        {"type": "finding", "headline": "content-type must be set"}
    ]
    
    r = distill_session(pilot, "sse task", findings, store)
    assert r["status"] == "patch_proposed"
    assert r["supersedes"] == "sse-fix"
    assert r["slug"] == "sse-fix-patch"
    
    # Ensure the patch skill was stored in PENDING
    patch_skill = store.get("sse-fix-patch")
    assert patch_skill is not None
    assert patch_skill.state == "pending"
    assert "check content-type" in patch_skill.body
    
    # Approve the patch skill and ensure it updates the active skill and unlinks the patch skill
    approved = store.set_state("sse-fix-patch", "active")
    assert approved is not None
    assert approved.slug == "sse-fix"
    assert approved.state == "active"
    assert "check content-type" in approved.body
    
    # Original active skill is updated, patch skill is deleted
    assert store.get("sse-fix-patch") is None
    assert store.get("sse-fix").body == "1. check flush\n2. check content-type"



def test_human_gate_holds_all(tmp_path):
    # Propose skill/rule and confirm they are pending
    skill_store = SkillStore(root=str(tmp_path / "skills"))
    rule_store = RuleStore(path=str(tmp_path / "rules.json"))
    
    pilot = FakePilot([
        '{"name":"New Procedure","description":"New description","cue":"new task",'
        '"evidence":["step one done"],"body":"New body"}',
        '{"rules": [{"text": "never edit without verifying", "scope": "global"}]}'
    ])
    
    findings = [
        {"type": "finding", "headline": "step one done"},
        {"type": "finding", "headline": "step two done"}
    ]
    
    skill_res = distill_session(pilot, "task", findings, skill_store)
    rule_res = distill_rules(pilot, "task", findings, rule_store)
    
    assert skill_res["status"] == "proposed"
    assert rule_res["status"] == "proposed"
    
    skill = skill_store.get(skill_res["slug"])
    assert skill.state == "pending"
    
    rules = rule_store.list()
    rule = next((r for r in rules if r.slug == rule_res["proposed"][0]), None)
    assert rule is not None
    assert rule.state == "pending"
