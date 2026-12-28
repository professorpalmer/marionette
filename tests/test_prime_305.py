"""v0.9.305: refine slash/history, SessionGoal budget pause, ipython depth, opt-in trace."""
from __future__ import annotations

import json
from pathlib import Path

from harness.harness_refine import HISTORY_FILENAME, get_refine_controller
from harness.session_goal import SessionGoal


class _Sess:
    def __init__(self, state_dir: str) -> None:
        self.state_dir = state_dir
        self._auto_mode = False
        self._frozen_system_prompt = "frozen"
        self.session_id = "s-test"
        self._history = []
        self._tokens_used = 0
        self._last_turn_tokens = 0


def test_refine_slash_proposes_on_existing_controller(tmp_path: Path) -> None:
    sess = _Sess(str(tmp_path))
    ctl = get_refine_controller(sess)
    listed = ctl.handle_slash("/refine")
    assert listed["ok"] is True
    assert listed["history"] == []
    proposed = ctl.handle_slash("/refine memory local latch the door")
    assert proposed["ok"] is True
    assert proposed["proposed"]["kind"] == "memory"
    assert proposed["proposed"]["scope"] == "local"
    assert "latch" in proposed["proposed"]["text"]
    assert (tmp_path / HISTORY_FILENAME).exists() is False
    accepted = ctl.accept(proposed["proposed"]["id"])
    assert accepted["ok"] is True
    path = tmp_path / HISTORY_FILENAME
    rec = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert rec["event"] == "accept"
    assert rec["text"] == "latch the door"



def test_token_budget_pauses_and_stops_continuation() -> None:
    goal = SessionGoal()
    goal.set("ship it", token_budget=10)
    goal.record_turn_usage(tokens=4)
    assert goal.status == "active"
    assert goal.budget_exceeded is False
    goal.record_turn_usage(tokens=10)
    assert goal.status == "paused"
    assert goal.budget_exceeded is True
    assert goal.token_count >= 10
    assert not goal.is_active()
    d = goal.to_dict()
    assert d["budget_exceeded"] is True
    restored = SessionGoal.from_dict(d)
    assert restored.budget_exceeded is True
    restored.set("new goal", token_budget=20)
    assert restored.budget_exceeded is False
    assert restored.status == "active"
