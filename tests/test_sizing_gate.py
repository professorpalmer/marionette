"""Sizing reminder: once per turn, only for [parallel] plans, fails open."""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace

from harness import sizing_gate
from harness.todo import TodoItem, TodoPhase


def session(done: int, total: int, *, started_ago: float = 240.0, parallel: bool = True):
    prefix = "[parallel] " if parallel else ""
    tasks = [TodoItem(f"{prefix}region {i}", "completed" if i < done else "pending") for i in range(total)]
    return SimpleNamespace(
        _todo_phases=[TodoPhase("Build", tasks)],
        _busy_since=time.monotonic() - started_ago,
        _last_prompt_tokens=20_000,
        config=SimpleNamespace(no_delegation=False, max_context_tokens=400_000),
        pilot=SimpleNamespace(model="gpt-6.1-sol"),
    )



try:
    from puppetmaster import sizing as _pm_sizing  # noqa: F401
    HAVE_SIZING = True
except Exception:
    HAVE_SIZING = False


@unittest.skipUnless(HAVE_SIZING, "pinned Puppetmaster predates the sizing gate")
class RealGateTests(unittest.TestCase):
    def test_sixteen_regions_two_done_at_four_minutes_hands_off(self):
        reminder = sizing_gate.sizing_provider(session(2, 16))
        self.assertIsNotNone(reminder)
        self.assertIn("14 remaining independent units", reminder.text)


if __name__ == "__main__":
    unittest.main()
