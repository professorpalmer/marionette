"""Progress bars in command output.

A progress bar draws over its own line with a carriage return. A terminal shows
only the last state. A pipe gives each state, and a download can give thousands
of them. Then they push the useful lines out of the part that the model reads.
"""
from __future__ import annotations

import re

# A shorter run stays as it is: it costs nothing, and it can be real text.
MIN_RUN = 4
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
# What a bar, a counter or a spinner has and a line of data usually does not:
# a percent sign, "3/9", "--:--", a byte rate, a drawn bar, a braille or an ASCII spinner.
_MARK = re.compile(
    r"%|\d\s?/\s?\d|--:|\d\s?[kKMGT]?i?B(?:/s)?\b|\[[#=>.\s-]{3,}\]|"
    r"[\u2500-\u259f\u2800-\u28ff]|(?:^|\s)[|/\\-]\s*$"
)


def _shape(state: str) -> str:
    """The letters of a state: a bar changes its numbers and marks, not its words."""
    return "".join(c for c in _ANSI.sub("", state) if c.isalpha())


def collapse_progress(text: str) -> str:
    """*text* in which each run of states of one progress line is its last state.

    A note stands for the states that are gone. Each other carriage return ends
    a line, so a file with old Mac line ends keeps its text.
    """
    if "\r" not in text:
        return text
    return "\n".join(
        _collapse_line(line) if "\r" in line else line
        for line in text.replace("\r\n", "\n").split("\n")
    )


def _collapse_line(line: str) -> str:
    kept: list = []
    run: list = []
    shape = None

    def close() -> None:
        if len(run) < MIN_RUN:
            kept.extend(run)
        else:
            kept.append(f"[{len(run) - 1} earlier states of this progress line left out]")
            kept.append(run[-1])

    for state in line.split("\r"):
        if not _ANSI.sub("", state).strip():
            continue
        new = _shape(state) if _MARK.search(state) else None
        if new is None or new != shape:
            close()
            run = []
        run.append(state)
        shape = new
    close()
    return "\n".join(kept)
