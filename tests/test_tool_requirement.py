"""Hermetic tests for SoftToolRequirement and MICRO/STANDARD schema compaction."""
from __future__ import annotations

from harness.task_profile import DEEP, MICRO
from harness.tool_requirement import SoftToolRequirement



def test_should_remind_false_when_ran_command_or_no_edits():
    assert SoftToolRequirement.should_remind_verify(MICRO, 1, True, 0) is False
    assert SoftToolRequirement.should_remind_verify(MICRO, 0, False, 0) is False


def test_should_remind_false_for_deep_or_none_or_exhausted():
    assert SoftToolRequirement.should_remind_verify(DEEP, 1, False, 0) is False
    assert SoftToolRequirement.should_remind_verify(None, 1, False, 0) is False
    assert SoftToolRequirement.should_remind_verify(MICRO, 1, False, 3) is False
    assert SoftToolRequirement.should_remind_verify(MICRO, 1, False, 4) is False



def test_should_escalate_false_when_command_run_or_no_edits_or_under_budget():
    assert SoftToolRequirement.should_escalate_unverified(MICRO, 1, True, 3) is False
    assert SoftToolRequirement.should_escalate_unverified(MICRO, 0, False, 3) is False
    assert SoftToolRequirement.should_escalate_unverified(MICRO, 1, False, 0) is False
