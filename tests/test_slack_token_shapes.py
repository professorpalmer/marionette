"""Every Slack token form is masked at the three places that mask tokens."""
from __future__ import annotations

import pytest

from harness.api.redaction import redact_secret_text
from harness.egress_redact import redact_egress_text
from harness.send_loop_dispatch import _MEMORY_SECRET_RE

# Built from parts: a whole token literal trips secret scanners on push.
_BODY = "1234567890-" + "abcdef0123" * 3
TOKENS = [
    "xox" + kind + "-" + _BODY for kind in ("b", "p", "a", "r", "s", "c")
] + [
    "xox" + "e-1-" + _BODY,
    "xox" + "e.xox" + "p-1-" + _BODY,
    "xox" + "d-" + "AbC%2Fd3f%2BGh1" + "jK9%3D",
    "xapp" + "-1-" + _BODY,
]


@pytest.mark.parametrize("token", TOKENS)
@pytest.mark.parametrize("text", ["found %s in the log", "SLACK_TOKEN=%s", "Cookie: d=%s; b=1"])
def test_no_part_of_a_slack_token_stays(token, text):
    for redact in (redact_secret_text, redact_egress_text):
        out = redact(text % token)
        leaked = [token[i:i + 8] for i in range(len(token) - 7) if token[i:i + 8] in out]
        assert leaked == [], (redact.__name__, out)
    assert _MEMORY_SECRET_RE.search(token)


def test_ordinary_words_stay():
    text = "xoxo-hugs-and-kisses, xapp-store, a box-office-record"
    assert redact_egress_text("see xapp-store") == "see xapp-store"
    assert "box-office-record" in redact_secret_text(text)
