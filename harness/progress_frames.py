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
# What a bar or a spinner has and a line of data usually does not: a percent
# sign, "--:--", a byte rate, a drawn bar, a braille or an ASCII spinner.
_MARK = re.compile(
    r"%|--:|\d\s?[kKMGT]?i?B/s\b|\[[#=>.\s-]{3,}\]|"
    r"[\u2500-\u259f\u2800-\u28ff]|(?:^|\s)[|/\\-]\s*$"
)
# A counter such as "3/9" or "1.2MB/8.0MB". Its total stays the same in each
# state; the numbers of a table do not. A date ("2026/01/05") is no counter.
_COUNTER = re.compile(
    r"(?<![\d/.])\d[\d.,]*\s?(?:[kKMGT]?i?B)?\s?/\s?(\d[\d.,]*)(?!\s?/)(?![\d.,])")


# The unit of a number changes while a bar runs: "900 kB/s", "1.2 MB/s", "59s", "1m02s".
_UNIT = re.compile(r"(?<=\d)\s?(?:[kKMGT]?i?[Bb](?:its?)?(?:ps|/s)?|[kKMGT]|it/s|s/it|ms|[hms])(?![A-Za-z])")


def _shape(state: str):
    """The letters and the total of a state, or None for text that is no progress.

    A bar changes its numbers and marks, not its words and not its total.
    """
    plain = _ANSI.sub("", state)
    counter = _COUNTER.search(plain)
    if counter is None and not _MARK.search(plain):
        return None
    return "".join(c for c in _UNIT.sub("", plain) if c.isalpha()), counter and counter.group(1)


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
        new = _shape(state)
        if new is None or new != shape:
            close()
            run = []
        run.append(state)
        shape = new
    close()
    return "\n".join(kept)
