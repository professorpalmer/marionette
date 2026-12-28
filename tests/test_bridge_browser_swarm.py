"""The bridge must opt a swarm worker into the CDP browser toolset for a
live-site / browser goal (setting payload['allow_browser'] and a browser-aware
instruction), while leaving ordinary read-only code-analysis goals untouched.
Regression guard for the browser-path wiring (agentic adapter honors
allow_browser via its own _browser_enabled gate)."""

import pytest

import pmharness.bridge as b



# Stop conditions (ARC-AGI operations-manual style) make a sub-agent stop
# looping and report back. Both briefs must carry them.
_STOP_CONDITIONS = (
    # (a) stop after 2-3 failed variations and report back to the caller.
    "2-3 variations",
    "report back",
    # (b) never restart/reset to "think more carefully" / "clean approach".
    "Never restart or reset",
    "think more carefully",
    "clean approach",
    "discards the progress",
    # (c) prefer a few well-evidenced findings over endless exploration.
    "well-evidenced findings",
    "never concludes",
)


@pytest.mark.parametrize(
    ("goal", "browser", "required", "forbidden"),
    [
        pytest.param(
            "audit auth", False,
            ("Analyze the REAL codebase", "READ-ONLY", "submit_findings"),
            ("browser_navigate",),
            id="code",
        ),
        pytest.param(
            "open https://x.com", True,
            ("browser_navigate", "browser_snapshot", "browser_auth_handoff",
             "READ-ONLY", "credentials", "submit_findings"),
            (),
            id="browser",
        ),
    ],
)
def test_analysis_instruction_contents(goal, browser, required, forbidden):
    inst = b._analysis_instruction(goal, "/repo", "explore", browser=browser)
    for sub in _STOP_CONDITIONS:
        assert sub in inst, f"missing stop-condition guidance: {sub!r}"
    for sub in required:
        assert sub in inst, f"missing: {sub!r}"
    for sub in forbidden:
        assert sub not in inst, f"unexpected: {sub!r}"
    assert inst.isascii(), "brief must stay plain ASCII (no emoji)"
