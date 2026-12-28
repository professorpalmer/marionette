"""Diff review parsing and reconstruction utilities."""

from __future__ import annotations

import os
import re
from typing import Any, Mapping, MutableMapping


def _unquote(name: str) -> str:
    """A name as git prints it: in quotes, with C escapes, when it has odd bytes."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name
    data = re.sub(
        rb"\\([0-7]{3}|.)",
        lambda m: bytes([int(m[1], 8) & 255]) if len(m[1]) == 3 else _C_ESCAPES.get(m[1], m[1]),
        name[1:-1].encode("utf-8", "replace"), flags=re.DOTALL,
    )
    return data.decode("utf-8", "replace")


_C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}


def extract_path(line: str, prefix: str) -> str:
    # A tab ends the name: git writes one after a name with a space.
    p = _unquote(line[len(prefix):].rstrip("\r\n").split("\t")[0])
    return p[2:] if p.startswith(("a/", "b/")) else p


def _header_path(line: str) -> str:
    """The path in ``diff --git a/NAME b/NAME``. A binary file has no other line with it."""
    names = line[len("diff --git "):].rstrip("\r\n")
    if names.endswith('"'):
        quoted = re.search(r'"(?:\\.|[^"\\])*"$', names)
        return extract_path(quoted[0], "") if quoted else ""
    # Only the new name of a rename can stand after a quoted old name.
    old = re.match(r'"(?:\\.|[^"\\])*" b/', names)
    if old:
        return names[old.end():]
    half = names[len(names) // 2 + 1:]
    if names != f"a/{half[2:]} {half}":
        return names.rpartition(" b/")[2] if " b/" in names else ""  # a rename
    return half[2:]


def hunk_content_fingerprint(path: str, header: str, lines: Any) -> str:
    """Deterministic content fingerprint shared with the webapp fallback.

    Built from path + header + body lines only — never from array position —
    so reordering unrelated hunks cannot change an existing key.
    """
    parts = [str(path or ""), str(header or "")]
    for line in lines or ():
        parts.append(str(line).rstrip("\n"))
    blob = "\n".join(parts).encode("utf-8", errors="replace")
    # FNV-1a 64-bit (same algorithm as webapp/src/lib/reviewDecisions.ts).
    h = 14695981039346656037
    for b in blob:
        h ^= b
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def assign_decision_ids(files: list) -> list:
    """Stamp a stable per-hunk ``decision_id`` derived from content.

    Exact duplicate-content hunks get distinct keys via a per-fingerprint
    ordinal (``fp#0``, ``fp#1``, …). Existing ``decision_id`` values are kept.
    """
    seen: dict[str, int] = {}
    for f in files or []:
        if not isinstance(f, Mapping):
            continue
        path = str(f.get("path") or "")
        for hunk in f.get("hunks") or []:
            if not isinstance(hunk, MutableMapping):
                continue
            existing = str(hunk.get("decision_id") or "").strip()
            if existing:
                # Reserve the ordinal so a later identical fingerprint cannot
                # collide with a server-assigned id that used the same scheme.
                if "#" in existing:
                    base, _, suffix = existing.rpartition("#")
                    if base and suffix.isdigit():
                        seen[base] = max(seen.get(base, 0), int(suffix) + 1)
                continue
            fp = hunk_content_fingerprint(path, hunk.get("header") or "", hunk.get("lines") or [])
            n = seen.get(fp, 0)
            seen[fp] = n + 1
            hunk["decision_id"] = f"{fp}#{n}"
    return files


def resolve_hunk_decision_id(
    hunk: Mapping[str, Any],
    path: str,
    fingerprint_counts: dict[str, int],
) -> str:
    """Resolve the apply/UI decision key for one hunk.

    Prefer the server-assigned ``decision_id``. Legacy reviews without it fall
    back to a deterministic content fingerprint + same-fingerprint ordinal.
    """
    existing = str(hunk.get("decision_id") or "").strip()
    if existing:
        return existing
    fp = hunk_content_fingerprint(path, hunk.get("header") or "", hunk.get("lines") or [])
    n = fingerprint_counts.get(fp, 0)
    fingerprint_counts[fp] = n + 1
    return f"{fp}#{n}"


def decision_for_hunk(decisions: dict, hunk: Mapping[str, Any], path: str = "", fingerprint_counts: dict[str, int] | None = None) -> str:
    """Resolve accept/reject for one hunk via stable decision identity.

    Prefer ``decision_id`` (or the legacy content-fingerprint fallback). Fall
    back to plain ``id`` for payloads built before decision keys existed.
    """
    counts = fingerprint_counts if fingerprint_counts is not None else {}
    did = resolve_hunk_decision_id(hunk, path, counts)
    if did in decisions:
        return decisions.get(did) or "reject"
    hunk_id = str(hunk.get("id") or "")
    if hunk_id and hunk_id in decisions:
        return decisions.get(hunk_id) or "reject"
    return "reject"


def parse_unified_diff(diff_text: str) -> list:
    files = []
    current_file = None
    current_hunk = None

    # Only a newline ends a line: a form feed or U+2028 is text of the line.
    lines = re.findall(r"[^\n]*\n|[^\n]+", diff_text)

    file_index = -1
    hunk_index = -1

    i = 0
    while i < len(lines):
        line = lines[i]

        if line.startswith("diff --git "):
            file_index += 1
            hunk_index = -1

            path = _header_path(line)

            current_file = {
                "path": path,
                "headers": [line],
                "hunks": []
            }
            files.append(current_file)
            current_hunk = None
            i += 1
            continue

        if current_file is not None and current_hunk is None:
            if line.startswith("@@ "):
                hunk_index += 1
                current_hunk = {
                    "id": f"{file_index}:{hunk_index}",
                    "header": line,
                    "lines": [],
                    "status": "pending"
                }
                current_file["hunks"].append(current_hunk)
            else:
                if line.startswith("+++ b/") or line.startswith("+++ \"b/"):
                    p = extract_path(line, "+++ ")
                    if p != "/dev/null":
                        current_file["path"] = p
                elif line.startswith("--- a/") or line.startswith("--- \"a/"):
                    p = extract_path(line, "--- ")
                    if p != "/dev/null" and not current_file["path"]:
                        current_file["path"] = p
                current_file["headers"].append(line)
            i += 1
            continue

        if current_file is not None and current_hunk is not None:
            if line.startswith("@@ "):
                hunk_index += 1
                current_hunk = {
                    "id": f"{file_index}:{hunk_index}",
                    "header": line,
                    "lines": [],
                    "status": "pending"
                }
                current_file["hunks"].append(current_hunk)
            elif line.startswith("diff --git "):
                current_hunk = None
                continue
            else:
                current_hunk["lines"].append(line)
            i += 1
            continue

        i += 1

    return assign_decision_ids(files)


def reconstruct_diff(files: list, decisions: dict, *, without_hunks: bool = False) -> str:
    """The patch of the accepted hunks.

    ``without_hunks``: also the files that have none: a binary file, a rename, a new mode.
    """
    out_lines = []
    fingerprint_counts: dict[str, int] = {}
    for f in files:
        path = str(f.get("path") or "")
        accepted_hunks = []
        for h in f["hunks"]:
            dec = decision_for_hunk(decisions, h, path, fingerprint_counts)
            if dec == "accept":
                accepted_hunks.append(h)
        if not accepted_hunks and (f["hunks"] or not without_hunks):
            continue

        for h_line in f["headers"]:
            if not h_line.endswith("\n"):
                h_line += "\n"
            out_lines.append(h_line)

        for hunk in accepted_hunks:
            h_header = hunk["header"]
            if not h_header.endswith("\n"):
                h_header += "\n"
            out_lines.append(h_header)
            for hunk_line in hunk["lines"]:
                if not hunk_line.endswith("\n"):
                    hunk_line += "\n"
                out_lines.append(hunk_line)

    return "".join(out_lines)


def _header_value(file: Mapping[str, Any], name: str) -> str:
    line = next((line for line in file["headers"] if line.startswith(name)), "")
    return line[len(name):].rstrip("\r\n")


def changed_paths(diff_text: str) -> list[str]:
    """Each path that the patch writes or deletes. A rename has two."""
    paths: list[str] = []
    for file in parse_unified_diff(diff_text):
        # These lines have no a/ or b/ before the name.
        old, new, copy = (_unquote(_header_value(file, name)) for name in ("rename from ", "rename to ", "copy to "))
        paths += [old, new] if old and new else [copy or file["path"]]
    return list(dict.fromkeys(path for path in paths if path))


def path_sources(diff_text: str) -> dict[str, str]:
    """The old path of each file that the patch renames or copies, by its new path."""
    found: dict[str, str] = {}
    for file in parse_unified_diff(diff_text):
        for verb in ("rename", "copy"):
            old, new = (_unquote(_header_value(file, f"{verb} {way} ")) for way in ("from", "to"))
            if old and new:
                found[new] = old
    return found


def new_empty_files(diff_text: str) -> list[str]:
    """Each file that the patch makes with no text in it."""
    return [path for file in parse_unified_diff(diff_text)
            if _header_value(file, "new file mode ") and not file["hunks"]
            and not any(line.startswith(("GIT binary patch", "Binary files ")) for line in file["headers"])
            for path in changed_paths("".join(file["headers"]))]


def open_mode_changes(diff_text: str, root: str) -> dict[str, int]:
    """Each file in *root* that the patch makes executable, or not, and that is not so yet, with its new mode."""
    found: dict[str, int] = {}
    if os.name == "nt":
        return found  # A file has no such mode there.
    for file in parse_unified_diff(diff_text):
        wanted = _header_value(file, "new mode ") or _header_value(file, "new file mode ")
        if wanted not in ("100644", "100755"):
            continue  # A link or a submodule.
        path = os.path.join(root, changed_paths("".join(file["headers"]))[-1])
        if os.path.isfile(path) and not os.path.islink(path):
            mode = os.stat(path).st_mode & 0o777
            if bool(mode & 0o100) != (wanted == "100755"):
                # As chmod +x: who can read the file can run it.
                found[path] = mode | (mode & 0o444) >> 2 if wanted == "100755" else mode & ~0o111
    return found
