"""Persistent sticky session GOAL — distinct from Schedule.objective / Job.goal."""
from __future__ import annotations

from harness.session_goal import SessionGoal, SessionGoalStore



def test_session_goal_output_token_cap_roundtrip(tmp_path):
    state_dir = str(tmp_path)
    store = SessionGoalStore(state_dir)
    goal = SessionGoal()
    goal.set("Cap the child", output_token_cap=512)
    assert goal.output_token_cap == 512
    store.save(goal)
    reloaded = store.load()
    assert reloaded.output_token_cap == 512
    assert "Output token cap: 512" in reloaded.context_block()
    goal.set("No cap", output_token_cap=0)
    assert goal.output_token_cap is None
    goal.set("Clear me", output_token_cap=128)
    goal.clear()
    assert goal.output_token_cap is None



def boot_goal_migration(tmp_path, active):
    import json
    from harness.sessions import SessionStore
    path = tmp_path / 'harness_sessions.json'
    path.write_text(json.dumps({'active': active, 'sessions': [{'id': 'A'}, {'id': 'B'}]}))
    sessions = SessionStore(str(path))
    SessionGoalStore.migrate_legacy(str(tmp_path), sessions)


def test_boot_migrates_legacy_once_to_durable_active(tmp_path):
    import json
    legacy = SessionGoalStore(str(tmp_path))
    legacy.save(SessionGoal().set('legacy goal'))
    original = json.loads((tmp_path / 'session_goal.json').read_text())
    boot_goal_migration(tmp_path, 'A')
    assert SessionGoalStore(str(tmp_path), session_id='A').load().text == 'legacy goal'
    boot_goal_migration(tmp_path, 'B')
    assert SessionGoalStore(str(tmp_path), session_id='B').load().text == ''
    assert SessionGoalStore(str(tmp_path), session_id='A').load().text == 'legacy goal'
    stamped = json.loads((tmp_path / 'session_goal.json').read_text())
    assert stamped.pop('session_id') == 'A'
    assert stamped == original
