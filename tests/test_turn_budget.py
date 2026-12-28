"""Tests for per-turn output token budget directive (+Nk / +Nk!)."""
from __future__ import annotations

import json
import shutil
import tempfile


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession



class _BudgetPilot:
    name = "budget-pilot"

    def __init__(self, turns, tokens_out=60):
        self.turns = turns
        self.tokens_out = tokens_out
        self.step = 0
        self.system_prompts: list[str] = []
        self.user_contents: list[str] = []

    def chat(self, messages, tools=None, system=None):
        from pmharness.drivers.openai_compat import DriverResponse

        self.system_prompts.append(system or "")
        for m in messages or []:
            if isinstance(m, dict) and m.get("role") == "user":
                self.user_contents.append(str(m.get("content") or ""))
        txt = self.turns[min(self.step, len(self.turns) - 1)]
        self.step += 1
        return DriverResponse(
            text=txt,
            tokens_out=self.tokens_out,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        )

    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse

        self.system_prompts.append(system or "")
        txt = self.turns[min(self.step, len(self.turns) - 1)]
        self.step += 1
        return DriverResponse(
            text=txt,
            tokens_out=self.tokens_out,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        )


def test_hard_turn_budget_stops_loop_early():
    temp_dir = tempfile.mkdtemp()
    try:
        cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=temp_dir)
        cfg.repo = temp_dir
        session = ConversationalSession(cfg)
        turns = [
            json.dumps({"say": "step 1", "actions": [{"kind": "run_command", "command": "echo 1"}]}),
            json.dumps({"say": "step 2", "actions": [{"kind": "run_command", "command": "echo 2"}]}),
            json.dumps({"say": "done", "actions": []}),
        ]
        session.pilot = _BudgetPilot(turns, tokens_out=60)
        events = list(session.send("Work on this +100!"))
        done = next(e for e in events if e.kind == "assistant_done")
        assert done.data.get("turn_budget_exhausted") is True
        assert done.data.get("stop_cause") == "turn_budget"
        assert done.data["turns"] == 2
        usage = session.get_context_usage()
        assert usage.get("turn_budget_exhausted") is True
        assert usage.get("turn_budget_total") == 100
        assert usage.get("turn_output_tokens") == 120
    finally:
        shutil.rmtree(temp_dir)
