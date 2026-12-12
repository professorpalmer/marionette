"""A final rate-limit or quota notice names when to try again.

The notice said "Wait a moment and retry" also when the provider stated the
wait ("try again in 37 minutes", a Retry-After header, "resets at ...").
It now names an absolute UTC time from that stated wait.
"""

from __future__ import annotations

import datetime
import re
import tempfile
import time

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from pmharness.drivers import error_classifier as ec

NOW = datetime.datetime(2026, 12, 11, 9, 0, 0, tzinfo=datetime.timezone.utc).timestamp()


@pytest.mark.parametrize("message,expected", [
    ("HTTP 429: Rate limit reached. Please try again in 37m12s.", "2026-12-11 09:37:12"),
    ("HTTP 429: slow down [retry-after header: 90.000 s]", "2026-12-11 09:01:30"),
    ("HTTP 429: retry-after: 500ms", "2026-12-11 09:00:01"),
    ("HTTP 429: usage limit reached, resets at 2026-12-11T14:00:00Z", "2026-12-11 14:00:00"),
    # A reset sooner than a minute is not stretched to the pool minimum.
    ("HTTP 429: quota resets in 20 seconds", "2026-12-11 09:00:20"),
])
def test_the_stated_wait_gives_an_absolute_time(message, expected):
    assert ec.retry_at_text(message, now=NOW) == " Try again at %s UTC." % expected


@pytest.mark.parametrize("message", [
    "HTTP 429: Too many requests",
    "HTTP 429: retry after 30 days",
    "HTTP 429: usage limit reached, resets at 2026-12-10T08:00:00Z",
])
def test_no_time_without_a_believable_wait(message):
    assert ec.retry_at_text(message, now=NOW) == ""


def test_the_pool_clamp_is_unchanged():
    assert ec.quota_reset_seconds("quota resets in 20 seconds", now=NOW) == ec.QUOTA_RESET_MIN_SECONDS


@pytest.mark.parametrize("raw", [
    "HTTP 429: Rate limit reached for gpt-6 in organization org-x. Please try again in 30s.",
    "HTTP 402: insufficient_quota: credit exhausted, resets in 2 hours",
])
def test_the_notice_names_the_time(raw):
    session = ConversationalSession(HarnessConfig(state_dir=tempfile.mkdtemp()))
    before = time.time()
    text = session._humanize_pilot_error(raw)
    match = re.search(r"Try again at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC\.", text)
    assert match, text
    when = datetime.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=datetime.timezone.utc).timestamp()
    wait = 30 if "30s" in raw else 7200
    assert before + wait - 1 <= when <= time.time() + wait + 1
