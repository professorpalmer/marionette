"""An error line between the head and the tail of a preview stays visible."""
from __future__ import annotations

import pytest

from harness.command_jobs import _bounded_preview
from harness.context_budget import generate_preview, hidden_error_lines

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


def test_output_with_no_error_line_has_the_same_preview():
    preview, _ = generate_preview(NOISE * 2, max_chars=1500, head_tail=True)
    assert "Error lines" not in preview
    assert len(preview) > 1400


def test_many_errors_give_the_first_and_the_last():
    text = "".join(f"error: number {i}\n" for i in range(5000))
    rows = hidden_error_lines(text, 0, len(text)).splitlines()[1:]
    assert rows == [f"{i + 1}: error: number {i}" for i in (0, 1, 2, 4998, 4999)]


def test_an_error_line_that_the_preview_already_has_is_not_repeated():
    text = "error: at the start\n" + NOISE + "error: at the end\n"
    preview, _ = generate_preview(text, max_chars=1500, head_tail=True)
    assert preview.count("error: at the") == 2
    assert "Error lines" not in preview
