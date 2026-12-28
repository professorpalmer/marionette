"""Two long names with the same start are two skills, and two rules."""
from __future__ import annotations

from harness.rule_store import Rule, RuleStore
from harness.skill_store import SLUG_MAX, Skill, SkillStore, _slug

START = "Investigate a failed release build on the macOS runner "
ONE, TWO = START + "when signing breaks", START + "when notarization breaks"
OLD_CUT = "investigate-a-failed-release-build-on-the-macos"


def _skill(name, body="body", **kw):
    return Skill(name=name, description="d", body=body, state=kw.pop("state", "active"), **kw)



def test_the_second_long_rule_does_not_replace_the_first(tmp_path):
    store = RuleStore(path=str(tmp_path / "rules.json"))
    store.add(Rule(text=ONE))
    store.add(Rule(text=TWO))
    assert [r.text for r in store.list()] == [ONE, TWO]



def test_a_file_with_the_old_cut_name_is_found_and_moved(tmp_path):
    store = SkillStore(root=tmp_path)
    assert len(OLD_CUT) <= SLUG_MAX and _slug(ONE) != OLD_CUT
    old = tmp_path / "active" / (OLD_CUT + ".md")
    old.write_text(_skill(ONE, "old", version=2).to_markdown(), encoding="utf-8")
    history = tmp_path / "versions" / OLD_CUT
    history.mkdir(parents=True)
    (history / "v1.md").write_text(_skill(ONE, "older").to_markdown(), encoding="utf-8")
    patch = _skill(ONE, "patched", state="pending", supersedes=OLD_CUT)
    store.save(patch)

    store.mark_used(_slug(ONE))
    assert not old.exists()
    assert store.list_versions(_slug(ONE)) == [1]
    store.set_state(patch.slug, "active")
    assert store.get(_slug(ONE)).body.strip() == "patched"
    assert len(store.list()) == 1
