"""Cron engine + Schedule record proofs -- pure, hermetic, no harness imports.

These lock down the fiddly cron edge cases (steps, ranges, DOM/DOW OR-rule,
Sunday-as-0-or-7, rollovers) so the daemon can trust the time math.
"""
from datetime import datetime

import pytest

from harness.schedule_core import (
    FAILURE_DELIVER_SUPPRESS,
    MISSED_POLICY_ALL,
    STAMPEDE_CAP,
    CronExpr,
    Schedule,
    due_fire_at,
    due_fire_slots,
    fire_continuity_digest,
    schedule_fire_prompt,
    should_deliver_notice,
    should_prepend_continuity,
    status_from_halt_reason,
)


def _dt(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi)


@pytest.mark.parametrize(
    ("expr", "hits", "misses"),
    [
        pytest.param(
            "* * * * *",
            [_dt(2024, 1, 1, 0, 0), _dt(2024, 6, 15, 13, 37)],
            [],
            id="all_wildcards",
        ),
        pytest.param(
            "30 9 * * *",
            [_dt(2024, 3, 4, 9, 30)],
            [_dt(2024, 3, 4, 9, 31), _dt(2024, 3, 4, 10, 30)],
            id="exact_minute_hour",
        ),
        pytest.param(
            "0,30 * * * *",
            [_dt(2024, 1, 1, 5, 0), _dt(2024, 1, 1, 5, 30)],
            [_dt(2024, 1, 1, 5, 15)],
            id="comma_list",
        ),
        pytest.param(
            "0 9-17 * * *",
            [_dt(2024, 1, 1, 9, 0), _dt(2024, 1, 1, 17, 0)],
            [_dt(2024, 1, 1, 8, 0), _dt(2024, 1, 1, 18, 0)],
            id="range",
        ),
        pytest.param(
            "*/15 * * * *",
            [_dt(2024, 1, 1, 0, m) for m in (0, 15, 30, 45)],
            [_dt(2024, 1, 1, 0, 10)],
            id="step_on_wildcard",
        ),
        pytest.param(
            "0-30/10 * * * *",
            [_dt(2024, 1, 1, 0, m) for m in (0, 10, 20, 30)],
            [_dt(2024, 1, 1, 0, 40)],
            id="step_on_range",
        ),
        # 2024-01-07 is a Sunday. Monday 2024-01-08 must not match a Sunday schedule.
        pytest.param(
            "0 12 * * 0",
            [_dt(2024, 1, 7, 12, 0)],
            [_dt(2024, 1, 8, 12, 0)],
            id="sunday_zero",
        ),
        pytest.param("0 12 * * 7", [_dt(2024, 1, 7, 12, 0)], [], id="sunday_seven"),
        # Both DOM and DOW restricted: match if EITHER (day 15 OR Monday).
        # Hits: Mon 15th, Mon 8th (DOW), Thu Feb 15th (DOM). Miss: Tue 9th.
        pytest.param(
            "0 0 15 * 1",
            [_dt(2024, 1, 15, 0, 0), _dt(2024, 1, 8, 0, 0), _dt(2024, 2, 15, 0, 0)],
            [_dt(2024, 1, 9, 0, 0)],
            id="dom_dow_or",
        ),
        pytest.param(
            "0 0 1 * *",
            [_dt(2024, 5, 1, 0, 0)],
            [_dt(2024, 5, 2, 0, 0)],
            id="dom_only",
        ),
    ],
)
def test_cron_matches(expr, hits, misses):
    c = CronExpr.parse(expr)
    for when in hits:
        assert c.matches(when), when
    for when in misses:
        assert not c.matches(when), when


@pytest.mark.parametrize("bad", [
    "",
    "* * * *",            # 4 fields
    "* * * * * *",        # 6 fields
    "60 * * * *",         # minute out of range
    "* 24 * * *",         # hour out of range
    "* * 0 * *",          # dom below range
    "* * * 13 *",         # month out of range
    "* * * * 8",          # dow out of range
    "5-1 * * * *",        # inverted range
    "*/0 * * * *",        # zero step
    "*/x * * * *",        # bad step
    "a * * * *",          # bad value
    "1,,2 * * * *",       # empty term
])
def test_malformed_raises(bad):
    with pytest.raises(ValueError):
        CronExpr.parse(bad)



def test_next_after_year_rollover():
    c = CronExpr.parse("0 0 1 1 *")
    assert c.next_after(_dt(2024, 6, 1, 0, 0)) == _dt(2025, 1, 1, 0, 0)



def test_due_fire_catchup_first_missed_window():
    # Created before a hourly fire; now is past that fire; never run.
    created = _dt(2024, 1, 1, 9, 15).timestamp()
    s = Schedule(
        id="a", name="n", objective="o", cron="0 * * * *",
        created_at=created, enabled_at=created,
    )
    now = _dt(2024, 1, 1, 10, 30)
    fire = due_fire_at(s, now)
    assert fire == _dt(2024, 1, 1, 10, 0)


def test_due_fire_multi_gap_coalesces_to_one():
    created = _dt(2024, 1, 1, 0, 0).timestamp()
    s = Schedule(
        id="a", name="n", objective="o", cron="0 * * * *",
        created_at=created, enabled_at=created,
        last_fire_at=_dt(2024, 1, 1, 1, 0).timestamp(),
    )
    # Missed 02:00, 03:00, 04:00 — one coalesced fire at latest.
    now = _dt(2024, 1, 1, 4, 15)
    fire = due_fire_at(s, now)
    assert fire == _dt(2024, 1, 1, 4, 0)



@pytest.mark.parametrize("reason", [
    "objective met",
    " falsely claimed objective met and verified",
    "objective NOT verified after 2 retries (verify_cmd still failing)",
    "failed: objective met was a hallucination",
    "did not find that the objective met",
])
def test_status_from_halt_reason_rejects_objective_met_substring(reason):
    # Bare / negative phrases that merely contain "objective met" are never ok.
    assert status_from_halt_reason(reason) != "ok"
    assert status_from_halt_reason(reason) == "failed"




def test_all_caps_at_stampede_cap():
    created = _dt(2024, 1, 1, 0, 0).timestamp()
    s = Schedule(
        id="a", name="n", objective="o", cron="* * * * *",
        created_at=created, enabled_at=created,
        last_fire_at=_dt(2024, 1, 1, 0, 0).timestamp(),
        missed_policy=MISSED_POLICY_ALL,
    )
    now = _dt(2024, 1, 1, 3, 0)  # 180 missed minutes
    slots = due_fire_slots(s, now)
    assert len(slots) == STAMPEDE_CAP
    assert slots[0] == _dt(2024, 1, 1, 0, 1)
    assert slots[-1] == _dt(2024, 1, 1, 1, 40)



def test_continuity_prompt_and_notice_policy():
    bare = Schedule(id="a", name="n", objective="check the build", cron="* * * * *")
    assert should_prepend_continuity(bare) is False
    assert schedule_fire_prompt(bare) == "check the build"
    assert should_deliver_notice(bare, {"status": "error"}) is True

    digest = fire_continuity_digest("pilot reports objective met")
    assert digest.split(" ", 1)[0]
    assert "pilot reports" in digest

    armed = Schedule(
        id="b", name="n", objective="check the build", cron="* * * * *",
        continuity_digest=digest, notepad="watch flake rate",
        monitor_mode=True, failure_deliver=FAILURE_DELIVER_SUPPRESS,
    )
    prompt = schedule_fire_prompt(armed)
    assert prompt.startswith("[schedule continuity]")
    assert digest in prompt
    assert "watch flake rate" in prompt
    assert prompt.endswith("check the build")
    assert should_deliver_notice(armed, {"status": "ok"}) is True
    assert should_deliver_notice(armed, {"status": "error"}) is False
    assert should_deliver_notice(armed, {"status": "failed"}) is False


def test_schedule_continuity_fields_roundtrip():
    s = Schedule(
        id="abc123", name="nightly", objective="audit repo",
        cron="0 2 * * *", continuity_digest="deadbeef snippet",
        notepad="keep this", monitor_mode=True,
        failure_deliver=FAILURE_DELIVER_SUPPRESS,
    )
    row = s.to_row()
    assert row["monitor_mode"] == 1
    assert row["failure_deliver"] == FAILURE_DELIVER_SUPPRESS
    back = Schedule.from_row(row)
    assert back == s
