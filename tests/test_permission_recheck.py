from __future__ import annotations

from harness.permission_recheck import recheck_rewritten_input



def test_danger_rewrite_needs_approval():
    result = recheck_rewritten_input("echo hi", "rm -rf /")
    assert result.allowed is False
    assert result.rewritten is True
    assert result.reason == "rewritten_needs_approval"
