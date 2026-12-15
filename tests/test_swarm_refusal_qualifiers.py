"""A refusal names the workers with any model word; a count is still a limit."""
from __future__ import annotations

import pytest

from harness.pilot_guards import swarm_policy_for_message


@pytest.mark.parametrize("msg", [
    "Do not use claude workers",
    "never use a glm swarm",
    "Fix the parser. Do not use opus 5.5 workers",
])
def test_refusal_with_a_model_word_is_solo(msg):
    assert swarm_policy_for_message(msg) == "solo"


@pytest.mark.parametrize("msg,policy", [
    ("Use a swarm to audit auth. Do not run more than three workers", "explicit"),
    ("Use a swarm to audit auth. Never use over 4 workers", "explicit"),
    ("Run a swarm over auth, do not use the old swarm results", "explicit"),
    ("Launch a swarm. Don't start until the swarm finishes", "explicit"),
])
def test_limits_and_other_nouns_keep_the_swarm(msg, policy):
    assert swarm_policy_for_message(msg) == policy
