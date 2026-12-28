"""An error line between the head and the tail of a preview stays visible."""
from __future__ import annotations

import pytest

from harness.command_jobs import _bounded_preview
from harness.context_budget import generate_preview

NOISE = "compile step ok, 0 errors so far\n" * 2000


@pytest.mark.parametrize("line", [
    "src/a.c:12:5: error: 'x' undeclared",
    "C:\\src\\a.c(12): fatal error C1083: no file",
    "src/a.ts(3,4): error TS2304: Cannot find name 'q'.",
    "error[E0425]: cannot find value `q`",
    "E       assert 1 == 2",
    "ValueError: bad value",
    "FAILED tests/test_a.py::test_b",
])
def test_error_line_is_shown_with_its_line_number(line):
    text = NOISE + line + "\n" + NOISE
    preview, more = generate_preview(text, max_chars=1500, head_tail=True)
    assert more and f"2001: {line}" in preview
    assert len(preview) < 1650
    assert f"2001: {line}" in _bounded_preview(text)
