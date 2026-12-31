"""A progress bar reaches the model as its last state, and other text stays."""
from __future__ import annotations

import sys

from harness.command_policy import run_cancellable
from harness.ipython_kernel import PersistentPythonKernel
from harness.progress_frames import collapse_progress

BAR = "import sys\nfor i in range(1, 401):\n    sys.stdout.write('\\rGet file: %3d%% (%d/400)' % (i // 4, i))\nprint('\\nwheel saved')\n"


def test_a_command_gives_the_last_state_of_a_progress_bar(tmp_path):
    script = tmp_path / "bar.py"
    script.write_text(BAR, encoding="utf-8")
    output, code, status = run_cancellable(f'"{sys.executable}" "{script}"', cwd=str(tmp_path), timeout=30)
    assert (code, status) == (0, "ok")
    assert output.splitlines() == [
        "[399 earlier states of this progress line left out]",
        "Get file: 100% (400/400)",
        "wheel saved",
    ]


def test_a_kernel_cell_gives_the_last_state_of_a_progress_bar(tmp_path):
    kernel = PersistentPythonKernel(cwd=str(tmp_path))
    try:
        result = kernel.execute(BAR)
    finally:
        kernel.close()
    assert "Get file: 100% (400/400)" in result.output and "wheel saved" in result.output
    assert len(result.output) < 200


def test_text_that_is_no_progress_line_stays():
    # The last state of a Git bar has one more word, so it is a line of its own.
    git = "\r".join("Counting objects: %d%% (%d/9)" % (i * 11, i) for i in range(1, 10)) + ", done.\nnext"
    assert collapse_progress(git).splitlines() == [
        "[7 earlier states of this progress line left out]",
        "Counting objects: 88% (8/9)", "Counting objects: 99% (9/9), done.", "next",
    ]
    # A file with old Mac line ends, also when it holds only numbers.
    assert collapse_progress("a = 1\rb = 2\rc = 3\rd = 4\re = 5") == "a = 1\nb = 2\nc = 3\nd = 4\ne = 5"
    assert collapse_progress("1,2\r3,4\r5,6\r7,8\r9,10") == "1,2\n3,4\n5,6\n7,8\n9,10"
    # Dates, sizes and fractions of a table are no counter.
    for rows in (["2026/01/0%d,5" % i for i in range(1, 6)], ["5 MB", "6 MB", "7 MB", "8 MB"], ["1/2", "3/4", "5/6", "7/8"]):
        assert collapse_progress("\r".join(rows)).splitlines() == rows
    assert len(collapse_progress("\r".join("%d.0MB/12.0MB" % i for i in range(1, 13))).splitlines()) == 2
    # An error between two states is a line of its own.
    mixed = "\r".join(["1% x", "2% x", "3% x", "4% x", "ERROR: disk full", "5% x"])
    assert "ERROR: disk full" in collapse_progress(mixed).splitlines()
