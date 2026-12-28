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


@pytest.mark.parametrize("msg", [
    "Go ahead and blast it with swarms, as many workers as you want, and smoke it all out",
    "swarm it up big",
    "start 16 workers",
    "use as many agents as you need",
])
def test_everyday_words_for_a_swarm_are_a_launch(msg):
    assert swarm_policy_for_message(msg) == "explicit"


@pytest.mark.parametrize("msg", [
    "okay, so i told the pilot to swarm it up big and it blew up my screen",
    "why did you run 16 workers?",
    "How do I start 16 workers?",
    "do not start 16 workers",
    "fix it with the swarm results",
    "the swarms look bad",
    "stop all workers",
])
def test_words_about_workers_are_no_launch(msg):
    assert swarm_policy_for_message(msg) != "explicit"
