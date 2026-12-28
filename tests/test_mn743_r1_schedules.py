"""Confirmed faults of the schedules, round 1 (mn743)."""
from __future__ import annotations

from datetime import datetime


from harness.api import schedules as api
from harness.schedule_core import Schedule

OK = "pilot reports objective met (no further investigation)"
NOW = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC



def _interval(zone):
    return Schedule(id="s", name="s", objective="look", cron="", interval_seconds=3600,
                    timezone=zone, created_at=NOW - 60)



def test_an_interval_with_no_zone_keeps_the_host_time(monkeypatch):
    monkeypatch.setattr(api.time, "time", lambda: NOW)
    assert api._next_fire_previews(_interval(""))[0] == datetime.fromtimestamp(NOW + 3540).isoformat(sep=" ")
