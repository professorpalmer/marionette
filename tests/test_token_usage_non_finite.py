"""A non-finite usage number reads as unknown, not as an exception or infinity.

Python json.loads accepts Infinity, and int(float("inf")) raises
OverflowError, which stopped usage parsing for the whole response. An
infinite cost went into the session total. Idea from OpenClaw (MIT).
"""
from __future__ import annotations

import json

from pmharness.drivers.token_usage import coerce_token_usage_record


def test_an_infinite_token_count_is_zero():
    usage = json.loads('{"prompt_tokens": Infinity, "completion_tokens": 7,'
                       ' "prompt_tokens_details": {"cached_tokens": -Infinity}}')
    rec = coerce_token_usage_record(usage)
    assert rec.tokens_in == 0
    assert rec.tokens_out == 7


def test_an_infinite_cost_is_unknown():
    rec = coerce_token_usage_record({"prompt_tokens": 5, "completion_tokens": 7, "cost": float("inf")})
    assert rec.cost is None
