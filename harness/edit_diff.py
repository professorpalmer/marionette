"""Line diff receipt for one agent file write (edit_file, write_file, hash_edit).

The transcript edit row shows the +/- counts and opens the patch. Text
files only, bounded so a large rewrite does not bloat the transcript.
Best effort: any failure gives ``None`` and the row shows no diff.
"""

from __future__ import annotations

import difflib
import os
from typing import Optional

# Files above this size get no diff (a read and a diff of the whole file
# runs on the tool hot path).
MAX_DIFF_SOURCE_BYTES = 1024 * 1024
# The stored patch keeps at most this many lines; counts stay exact.
MAX_PATCH_LINES = 400


def read_text_for_diff(path: str) -> Optional[str]:
    """Text of ``path`` before a write, with LF line ends. A missing file
    is "" (a create).

    ``None`` when the file is too large, binary, or unreadable.
    """
    try:
        if not os.path.exists(path):
            return ""
        if os.path.getsize(path) > MAX_DIFF_SOURCE_BYTES:
            return None
        with open(path, "rb") as f:
            raw = f.read()
        if b"\0" in raw:
            return None
        # The patch is for display, so CRLF files diff as LF lines. Raw
        # bytes kept "\r" on every line of a Windows file.
        return raw.decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return None


def _lines(text: str) -> list:
    """Lines as git counts them: split at \\n only. str.splitlines also
    splits at form feed, U+2028 and a lone CR."""
    parts = text.split("\n")
    out = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def edit_diff(before: Optional[str], path: str, display_path: str) -> Optional[dict]:
    """``{added, removed, patch, truncated}`` for the write that changed
    ``path`` from ``before``, or ``None`` when no text diff is possible."""
    if before is None:
        return None
    after = read_text_for_diff(path)
    if after is None:
        return None
    try:
        lines = list(difflib.unified_diff(
            _lines(before),
            _lines(after),
            fromfile=f"a/{display_path}" if before else "/dev/null",
            tofile=f"b/{display_path}",
            n=3,
        ))
    except Exception:
        return None
    # The first two lines are the file headers. A body line such as "+++i;"
    # is a real change, so count by position, not by prefix.
    body = lines[2:]
    added = sum(1 for ln in body if ln.startswith("+"))
    removed = sum(1 for ln in body if ln.startswith("-"))
    truncated = len(lines) > MAX_PATCH_LINES
    shown = lines[:MAX_PATCH_LINES]
    # As git does, mark a last line with no newline, or a change that only
    # adds or drops the final newline shows two identical lines.
    patch = "".join(
        ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n" for ln in shown
    )
    return {"added": added, "removed": removed, "patch": patch, "truncated": truncated}
