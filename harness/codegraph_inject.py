from __future__ import annotations

"""Shared CodeGraph auto-inject wrap for the chat turn.

Keyed off working context (user ask plus files already touched this turn),
not the raw user message alone. Softens Puppetmaster's "authoritative
starting points" line so a thin or stale slice cannot be treated as
verbatim on-disk text.
"""

import re
from typing import Any, Optional

_PM_AUTHORITATIVE = (
    "Use these symbols and files as authoritative starting points. "
    "Confirm with the live repo before relying on them, but do not "
    "re-scan the whole codebase if CodeGraph already located the "
    "relevant area."
)

_PM_SOURCE_GUIDANCE = (
    "> The code below is the **verbatim, current on-disk source** of these "
    "files — re-read from disk on this call and line-numbered, byte-for-byte "
    "identical to what the Read tool returns. It is NOT a summary, outline, "
    "or stale cache. Treat each block as a Read you have already performed: "
    "do not Read a file shown here."
)
_RANKED_GUIDANCE = (
    "Treat these as ranked starting points, not a verbatim on-disk guarantee."
)

_WRAP = (
    "CODEGRAPH HAS ALREADY BEEN QUERIED FOR THIS TASK. "
    "These are ranked starting points from the current working context "
    "(user ask plus files already touched this turn), not a verbatim "
    "on-disk guarantee. Confirm against the live tree. Prefer "
    "search_codegraph or a ranged read_file if a snippet looks stale.\n"
)


def working_query(session: Any, user_message: str) -> str:
    parts = [str(user_message or "").strip()]
    tx = getattr(session, "_task_tx", None)
    files = list(getattr(tx, "files", None) or [])[:12]
    if files:
        parts.append("Working files: " + " ".join(str(p) for p in files if str(p).strip()))
    return "\n".join(p for p in parts if p)


def _normalize_generated_guidance(text: str) -> str:
    parts = []
    prose = []
    fence = ""

    def flush_prose() -> None:
        parts.append("".join(prose).replace(
            _PM_SOURCE_GUIDANCE, _RANKED_GUIDANCE,
        ).replace(_PM_AUTHORITATIVE, _RANKED_GUIDANCE))
        prose.clear()

    for line in text.splitlines(keepends=True):
        if fence:
            parts.append(line)
            if re.fullmatch(
                r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*",
                line.rstrip("\r\n"),
            ):
                fence = ""
        else:
            opening = re.match(r" {0,3}(`{3,}|~{3,})", line)
            if opening:
                flush_prose()
                fence = opening.group(1)
                parts.append(line)
            else:
                prose.append(line)
    flush_prose()
    return "".join(parts)


def open_context(query: str, repo: str, state_dir: Optional[str] = None) -> str:
    """CodeGraph context for *query*, without the files that the user closed.

    Each way into a prompt uses this one. The index has every file, so its
    text names closed files and shows their source.
    """
    from puppetmaster.codegraph import MAX_CONTEXT_CHARS, codegraph_context

    from .privacy_paths import closed_check, drop_closed_codegraph

    text = codegraph_context(task=query, cwd=repo) or ""
    if len(text) >= MAX_CONTEXT_CHARS:
        # The cut can go through a path, and half of a path matches no closed file.
        text = text.rpartition("\n")[0]
    return drop_closed_codegraph(text, closed_check(repo, state_dir))


def wrap_slice(cg_slice: str) -> tuple[str, int]:
    text = str(cg_slice or "")
    if not text.strip():
        return "", 0
    symbols = text.count("- **") + text.count("#### ")
    text = _normalize_generated_guidance(text)
    try:
        from puppetmaster.codegraph import codegraph_prompt_section

        section = codegraph_prompt_section(text)
        # The formatter wraps the context in an outer fence. Normalize its
        # generated trailer separately so nested source fences stay opaque.
        before, context, after = section.partition(text.strip())
        if context:
            section = (
                before.replace(_PM_AUTHORITATIVE, _RANKED_GUIDANCE)
                + context
                + after.replace(_PM_AUTHORITATIVE, _RANKED_GUIDANCE)
            )
    except Exception:
        section = text
    return _WRAP + section, symbols


def index_scope_root(repo: str):
    """Nearest CodeGraph index root that belongs to this workspace, or None.

    CodeGraph resolves the nearest ``.codegraph/codegraph.db`` at or above the
    working directory. A workspace without its own index (or with a bare
    ``.codegraph/`` config dir, as ``$HOME`` has) then reads an ancestor index
    that spans sibling repos, and injects their symbols as if they were this
    project's. Only an index at the workspace or between it and its git
    toplevel counts; anything higher is someone else's tree.
    """
    import os

    from .paths import git_toplevel

    if not repo:
        return None
    try:
        start = os.path.realpath(repo)
        ceiling = os.path.realpath(git_toplevel(start) or start)
    except Exception:
        return None
    current = start
    while True:
        if os.path.isfile(os.path.join(current, ".codegraph", "codegraph.db")):
            return current
        if current == ceiling:
            return None
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def index_in_scope(repo: str) -> bool:
    return index_scope_root(repo) is not None
