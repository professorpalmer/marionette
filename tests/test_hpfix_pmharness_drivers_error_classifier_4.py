"""A Gemini quotaId glues the window word to the next word; per-minute is still a rate limit."""

from __future__ import annotations

from pmharness.drivers.error_classifier import ErrorClass, classify, is_quota_message

PER_MINUTE = (
    "Quota exceeded for quota metric 'Generate Content API requests' and limit "
    "'GenerateRequestsPerMinutePerProjectPerModel'"
)
PER_DAY = (
    "Quota exceeded for quota metric 'Generate Content API requests' and limit "
    "'GenerateRequestsPerDayPerProjectPerModel'"
)


def test_gemini_per_minute_quota_id_is_rate_limit():
    assert is_quota_message(PER_MINUTE) is False
    assert classify(429, PER_MINUTE) is ErrorClass.RATE_LIMIT


def test_gemini_per_second_quota_id_is_rate_limit():
    body = PER_MINUTE.replace("PerMinute", "PerSecond")
    assert classify(429, body) is ErrorClass.RATE_LIMIT


def test_gemini_per_day_quota_id_stays_quota():
    assert classify(429, PER_DAY) is ErrorClass.QUOTA


def test_word_after_min_that_is_not_per_stays_quota():
    assert classify(429, "Quota exceeded: limit PerMinimumSpendPerProject") is ErrorClass.QUOTA
