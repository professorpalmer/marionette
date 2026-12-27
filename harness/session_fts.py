"""FTS5 session recall over durable state.

Indexes per-session transcript text, list previews, and durable artifact
headlines under ``{state_dir}/session_fts.sqlite`` so agents and the UI can
search across sessions without scanning every JSON file or SwarmStore row.
SwarmStore/DurableState remain source of truth; FTS rows are disposable
projections keyed by stable session/job/artifact ids.

Best-effort only: indexing failures never break transcript persist or store
reads. Never indexes full artifact bodies or secrets — only capped headlines
and normalized preview text.

Windows: every call opens, uses, and closes the connection so temp-dir
cleanup never hits a held handle (same pattern as spill_registry).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from typing import Any, Iterable, List, Optional, Tuple

from harness import seal
from harness.api.redaction import redact_api_secrets
from harness.secret_vault import mask_secret_values

DB_FILENAME = "session_fts.sqlite"
_SCHEMA_VERSION = "2"
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100
_MAX_CHUNK_CHARS = 8000
_MAX_PREVIEW_CHARS = 500
_MAX_HEADLINE_CHARS = 300

_SAFE_SID = re.compile(r"^[A-Za-z0-9_-]+$")
_SAFE_REF = re.compile(r"^[A-Za-z0-9_-]+$")
_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS session_chunks USING fts5(
    session_id UNINDEXED,
    chunk,
    tokenize = 'porter unicode61'
);
CREATE VIRTUAL TABLE IF NOT EXISTS session_previews USING fts5(
    session_id UNINDEXED,
    preview,
    tokenize = 'porter unicode61'
);
CREATE VIRTUAL TABLE IF NOT EXISTS artifact_headlines USING fts5(
    session_id UNINDEXED,
    job_id UNINDEXED,
    artifact_id UNINDEXED,
    headline,
    tokenize = 'porter unicode61'
);
CREATE TABLE IF NOT EXISTS fts_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _db_path(state_dir: str) -> str:
    return os.path.join(os.path.abspath(state_dir), DB_FILENAME)


def _safe_session_id(session_id: str) -> str:
    sid = (session_id or "").strip()
    if not sid or not _SAFE_SID.match(sid):
        return ""
    return sid


def _safe_ref(value: str) -> str:
    ref = (value or "").strip()
    if not ref or not _SAFE_REF.match(ref):
        return ""
    return ref


def _redact_index_text(text: str) -> str:
    """Bounded redaction before FTS indexing — not perfect secret detection."""
    if not text:
        return ""
    # A submitted secret is known letter by letter. The patterns for the other
    # secrets read the one form: a key in wide letters is a key.
    return str(redact_api_secrets(_nfkc(mask_secret_values(text))) or "")


def _nfkc(text: str) -> str:
    """One form for half and full width and for composed letters.

    The index gets its text in this form, and a query goes to the same form.
    """
    return unicodedata.normalize("NFKC", str(text or ""))


def _normalize_index_text(text: str, cap: int) -> str:
    cleaned = " ".join(_redact_index_text(str(text or "")).split())
    if not cleaned:
        return ""
    if len(cleaned) > cap:
        return cleaned[:cap]
    return cleaned


def _connect(state_dir: str) -> sqlite3.Connection:
    os.makedirs(os.path.abspath(state_dir), exist_ok=True)
    conn = sqlite3.connect(_db_path(state_dir), timeout=5.0)
    conn.executescript(_SCHEMA)
    conn.execute(
        "INSERT OR REPLACE INTO fts_meta(key, value) VALUES (?, ?)",
        ("schema_version", _SCHEMA_VERSION),
    )
    return conn


# Sealed sessions are never indexed on disk. Their rows live in one in-memory
# FTS database per state dir, filled from the sealed transcripts on the first
# search after unlock and dropped on lock.
_MEMORY: dict = {}
_MEMORY_FILLED: set = set()
_MEMORY_LOCK = threading.RLock()


def _drop_memory() -> None:
    with _MEMORY_LOCK:
        for conn in _MEMORY.values():
            conn.close()
        _MEMORY.clear()
        _MEMORY_FILLED.clear()


seal.on_lock(_drop_memory)


def _memory_conn(state_dir: str) -> sqlite3.Connection:
    key = _db_path(state_dir)
    conn = _MEMORY.get(key)
    if conn is None:
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.executescript(_SCHEMA)
        _MEMORY[key] = conn
    return conn


@contextmanager
def _index_conn(state_dir: str, sid: str):
    """The index a session's rows belong to: memory for sealed, disk otherwise.

    A sealed session with no key raises SealLocked, so nothing is indexed.
    """
    if sid and seal.is_sealed(sid):
        seal.codec_for(sid)
        with _MEMORY_LOCK:
            yield _memory_conn(state_dir)
        return
    conn = _connect(state_dir)
    try:
        yield conn
    finally:
        conn.close()


def _fill_memory(state_dir: str) -> None:
    """Index every sealed transcript once per unlock. Locked: nothing to add."""
    key = _db_path(state_dir)
    if not seal.unlocked() or key in _MEMORY_FILLED:
        return
    from .session_files import is_sealed_file, read_json

    trans_dir = os.path.join(os.path.abspath(state_dir), "transcripts")
    try:
        names = sorted(os.listdir(trans_dir))
    except OSError:
        names = []
    with _MEMORY_LOCK:
        _MEMORY_FILLED.add(key)
        for name in names:
            sid = name[:-5] if name.endswith(".json") else ""
            path = os.path.join(trans_dir, name)
            if not _safe_session_id(sid) or not is_sealed_file(path):
                continue
            try:
                index_session_transcript(state_dir, sid, read_json(path, sid, "transcript"))
            except Exception:
                continue


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view')"
            " AND name = ? LIMIT 1",
            (name,),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif isinstance(block.get("content"), str):
                    parts.append(block["content"])
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        if isinstance(content.get("text"), str):
            return content["text"]
        if isinstance(content.get("content"), str):
            return content["content"]
    return str(content)


def _message_text(msg: Any) -> str:
    if not isinstance(msg, dict):
        return ""
    for key in ("text", "content", "summary"):
        raw = msg.get(key)
        text = _redact_index_text(_content_to_text(raw)).strip()
        if text:
            role = (msg.get("role") or "").strip()
            return f"{role}: {text}" if role else text
    return ""


def _preview_from_messages(messages: Any, max_chars: int = _MAX_PREVIEW_CHARS) -> str:
    history: Iterable[Any]
    if isinstance(messages, dict):
        history = messages.get("history") or []
    elif isinstance(messages, list):
        history = messages
    else:
        return ""
    for msg in history:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            content = " ".join(parts)
        text = _normalize_index_text(str(content or ""), max_chars)
        if text:
            return text
    return ""


def _display_artifact_id(art: dict, ordinal: int) -> str:
    """Stable unique id: real artifact id when present, else type+ordinal+digest."""
    real_id = str(art.get("id") or "").strip()
    if real_id and _SAFE_REF.match(real_id):
        return real_id
    art_type = str(art.get("type") or "artifact").strip() or "artifact"
    headline = _normalize_index_text(str(art.get("headline") or ""), _MAX_HEADLINE_CHARS)
    digest = hashlib.sha256(
        f"{art_type}\0{ordinal}\0{headline}".encode("utf-8", errors="replace")
    ).hexdigest()[:16]
    return f"display-{art_type}-{ordinal}-{digest}"


def _extract_display_artifact_headlines(transcript_or_messages: Any) -> List[Tuple[str, str, str]]:
    """Return (artifact_id, type, headline) tuples from transcript display cards."""
    if not isinstance(transcript_or_messages, dict):
        return []
    display = transcript_or_messages.get("display") or []
    out: List[Tuple[str, str, str]] = []
    seen: set[str] = set()
    ordinal = 0
    for msg in display:
        if not isinstance(msg, dict) or msg.get("type") != "card":
            continue
        result = msg.get("result")
        if not isinstance(result, dict):
            continue
        for art in result.get("artifacts") or []:
            if not isinstance(art, dict):
                continue
            art_type = str(art.get("type") or "").strip()
            headline = _normalize_index_text(
                str(art.get("headline") or ""),
                _MAX_HEADLINE_CHARS,
            )
            if not art_type or not headline:
                continue
            artifact_id = _display_artifact_id(art, ordinal)
            ordinal += 1
            key = artifact_id
            if key in seen:
                continue
            seen.add(key)
            out.append((artifact_id, art_type, headline))
    return out


def extract_chunks(transcript_or_messages: Any) -> List[str]:
    """Pull searchable text chunks from a transcript payload or message list."""
    messages: Iterable[Any]
    if isinstance(transcript_or_messages, dict):
        history = transcript_or_messages.get("history") or []
        display = transcript_or_messages.get("display") or []
        messages = list(history) + list(display)
    elif isinstance(transcript_or_messages, list):
        messages = transcript_or_messages
    else:
        return []

    chunks: List[str] = []
    seen: set[str] = set()
    for msg in messages:
        # Reasoning rows stay out of search, as they did before display kept them.
        if isinstance(msg, dict) and msg.get("type") == "thinking":
            continue
        text = _message_text(msg)
        if not text:
            continue
        if len(text) > _MAX_CHUNK_CHARS:
            text = text[:_MAX_CHUNK_CHARS]
        if text in seen:
            continue
        seen.add(text)
        chunks.append(text)
    return chunks


def _replace_session_preview(conn: sqlite3.Connection, sid: str, preview: str) -> None:
    if not _table_exists(conn, "session_previews"):
        return
    conn.execute("DELETE FROM session_previews WHERE session_id = ?", (sid,))
    if preview:
        conn.execute(
            "INSERT INTO session_previews(session_id, preview) VALUES (?, ?)",
            (sid, preview),
        )


def _replace_session_display_artifacts(
    conn: sqlite3.Connection,
    sid: str,
    transcript_or_messages: Any,
) -> None:
    if not _table_exists(conn, "artifact_headlines"):
        return
    conn.execute(
        "DELETE FROM artifact_headlines WHERE session_id = ? AND job_id = ''",
        (sid,),
    )
    for artifact_id, art_type, headline in _extract_display_artifact_headlines(transcript_or_messages):
        conn.execute(
            "INSERT INTO artifact_headlines(session_id, job_id, artifact_id, headline)"
            " VALUES (?, ?, ?, ?)",
            (sid, "", artifact_id, f"{art_type}: {headline}"),
        )


def index_session_preview(
    state_dir: str,
    session_id: str,
    preview_or_messages: Any,
) -> bool:
    """Replace the FTS preview row for one session. Never raises."""
    if not state_dir:
        return False
    sid = _safe_session_id(session_id)
    if not sid:
        return False
    if isinstance(preview_or_messages, str):
        preview = _normalize_index_text(preview_or_messages, _MAX_PREVIEW_CHARS)
    else:
        preview = _preview_from_messages(preview_or_messages, _MAX_PREVIEW_CHARS)
    try:
        with _index_conn(state_dir, sid) as conn:
            _replace_session_preview(conn, sid, preview)
            conn.commit()
        return True
    except Exception:
        return False


def index_session_artifacts(
    state_dir: str,
    session_id: str,
    artifacts: Iterable[Any],
    *,
    job_id: str = "",
) -> bool:
    """Replace FTS artifact headline rows for one session/job. Never raises."""
    if not state_dir:
        return False
    sid = _safe_session_id(session_id)
    if not sid:
        return False
    jid = _safe_ref(job_id)
    rows: List[Tuple[str, str]] = []
    seen: set[str] = set()
    for art in artifacts or []:
        if isinstance(art, dict):
            aid = _safe_ref(str(art.get("id") or ""))
            headline = _normalize_index_text(
                str(art.get("headline") or ""),
                _MAX_HEADLINE_CHARS,
            )
        else:
            aid = _safe_ref(str(getattr(art, "id", "") or ""))
            payload = getattr(art, "payload", {}) or {}
            headline = _normalize_index_text(
                str(
                    payload.get("claim")
                    or payload.get("decision")
                    or payload.get("risk")
                    or payload.get("check")
                    or payload.get("summary")
                    or payload.get("change")
                    or ""
                ),
                _MAX_HEADLINE_CHARS,
            )
        if not aid or not headline:
            continue
        key = f"{aid}::{headline}"
        if key in seen:
            continue
        seen.add(key)
        rows.append((aid, headline))
    try:
        with _index_conn(state_dir, sid) as conn:
            if not _table_exists(conn, "artifact_headlines"):
                return False
            if jid:
                conn.execute(
                    "DELETE FROM artifact_headlines WHERE session_id = ? AND job_id = ?",
                    (sid, jid),
                )
            else:
                conn.execute(
                    "DELETE FROM artifact_headlines WHERE session_id = ? AND job_id = ''",
                    (sid,),
                )
            for aid, headline in rows:
                conn.execute(
                    "INSERT INTO artifact_headlines(session_id, job_id, artifact_id, headline)"
                    " VALUES (?, ?, ?, ?)",
                    (sid, jid, aid, headline),
                )
            conn.commit()
        return True
    except Exception:
        return False


def best_effort_index_job_artifacts(
    state_dir: str,
    job_id: str,
    *,
    session_id: str = "",
    artifacts: Optional[Iterable[Any]] = None,
    durable: Any = None,
) -> bool:
    """Read-only projection hook at the jobs/artifact merge boundary."""
    if not state_dir:
        return False
    jid = _safe_ref(job_id)
    if not jid:
        return False
    sid = _safe_session_id(session_id)
    arts = list(artifacts or [])
    if not arts:
        try:
            if durable is None:
                from .state import DurableState

                durable = DurableState(state_dir)
            raw = durable.store.list_artifacts(jid)
            arts = durable.format_artifacts(raw)
        except Exception:
            return False
    if not sid:
        try:
            from .job_scoping import parse_job_session_id

            job = durable.store.get_job(jid) if durable is not None else None
            label = getattr(job, "label", None) if job is not None else None
            tasks = durable.store.list_tasks(jid) if durable is not None else []
            sid = _safe_session_id(parse_job_session_id(label, tasks))
        except Exception:
            sid = ""
    if not sid:
        return False
    try:
        return index_session_artifacts(state_dir, sid, arts, job_id=jid)
    except Exception:
        return False


def index_session_transcript(
    state_dir: str,
    session_id: str,
    transcript_or_messages: Any,
) -> bool:
    """Replace FTS rows for one session. Never raises; returns False on failure."""
    if not state_dir:
        return False
    sid = _safe_session_id(session_id)
    if not sid:
        return False
    try:
        chunks = extract_chunks(transcript_or_messages)
        preview = _preview_from_messages(transcript_or_messages, _MAX_PREVIEW_CHARS)
        with _index_conn(state_dir, sid) as conn:
            conn.execute(
                "DELETE FROM session_chunks WHERE session_id = ?",
                (sid,),
            )
            for chunk in chunks:
                conn.execute(
                    "INSERT INTO session_chunks(session_id, chunk) VALUES (?, ?)",
                    (sid, chunk),
                )
            _replace_session_preview(conn, sid, preview)
            _replace_session_display_artifacts(conn, sid, transcript_or_messages)
            conn.commit()
        return True
    except Exception:
        return False


def _fold(text: str) -> str:
    """One form for the case and the width of *text*. As in the index, a letter stays one letter."""
    # The end of a word changes how ``lower`` writes a sigma.
    return _nfkc(_nfkc(text).lower()).replace("\u03c2", "\u03c3")


def _around(text: str, part: str) -> str:
    """The text around the first *part*, which is folded. A fold can change the length."""
    at = max(0, _fold(text).find(part))
    low, high = 0, len(text)
    while low < high:
        middle = (low + high) // 2
        if len(_fold(text[:middle])) < at:
            low = middle + 1
        else:
            high = middle
    start = max(0, low - 40)
    return text[start:start + 160]


def _words(query: str) -> List[str]:
    """The words of *query*. A vowel sign or a tone mark is part of its word."""
    kept = (c if c.isalnum() or c == "_" or unicodedata.category(c)[0] == "M" else " " for c in _nfkc(query))
    # A run with no letter and no digit is not in the index.
    return [word for word in "".join(kept).split() if any(map(str.isalnum, word))][:32]


# Scripts with case that have some letters with no case, by the start of the name.
_CASED_SCRIPTS = ("LATIN", "GREEK", "CYRILLIC", "ARMENIAN", "WARANG CITI", "MODIFIER")


def _needs_scan(word: str) -> bool:
    """Whether *word* has a letter of a script with no case, written left to right.

    Such scripts can put no space between words (Chinese, Japanese, Thai), join
    an ending to its word (Korean), or have vowel signs at which the index cuts
    a word (Hindi). The index then does not have the word, so it needs a text
    scan. Idea from DeepSeek harness (MIT).
    """
    return any(
        unicodedata.category(c) in ("Lo", "Lm") and unicodedata.bidirectional(c) == "L"
        and not unicodedata.name(c, "").startswith(_CASED_SCRIPTS)
        for c in _nfkc(word)
    )


def _scan_parts(query: str) -> List[str]:
    """The words of *query* that need a text scan, folded."""
    return [_fold(word) for word in _words(query) if _needs_scan(word)]


def _fts_match_query(query: str) -> str:
    """Build a safe FTS5 MATCH expression from the other words of *query*."""
    # Quote each word so FTS5 operators in user input cannot alter the plan.
    return " AND ".join('"' + word + '"' for word in _words(query) if not _needs_scan(word))


def _search_table(
    conn: sqlite3.Connection,
    table: str,
    text_col: str,
    match: str,
    parts: List[str],
    cap: int,
) -> List[Tuple[str, str, float, str]]:
    """The best row of up to *cap* sessions in *table*.

    A row satisfies *match* (words) and holds each of *parts* (folded text).
    """
    if not _table_exists(conn, table):
        return []
    column = {"session_chunks": "chunk", "session_previews": "preview"}.get(table, "headline")
    where = [f"{table} MATCH ?"] if match else []
    where += [f"instr(fold({column}), ?) > 0"] * len(parts)
    values: List[Any] = ([match] if match else []) + parts
    rank = f"bm25({table})" if match else "0.0"
    best: dict = {}
    try:
        conn.create_function("fold", 1, _fold)
        # One long chat can have more matching rows than any limit here.
        for rowid, sid, rank_value in conn.execute(
            f"SELECT rowid, session_id, {rank} AS score FROM {table}"
            f" WHERE {' AND '.join(where)} ORDER BY score",
            values,
        ):
            if sid and sid not in best:
                best[sid] = (rowid, float(rank_value or 0.0))
                if len(best) >= cap:
                    break
        out: List[Tuple[str, str, float, str]] = []
        for sid, (rowid, score) in best.items():
            if match:
                snip = conn.execute(
                    f"SELECT snippet({table}, -1, '', '', '...', 32) FROM {table}"
                    f" WHERE {table} MATCH ? AND rowid = ?", (match, rowid),
                ).fetchone()[0]
            else:
                text = conn.execute(f"SELECT {column} FROM {table} WHERE rowid = ?", (rowid,)).fetchone()[0]
                snip = _around(text, parts[0])
            out.append((str(sid), (snip or "").strip(), score, text_col))
        return out
    except Exception:
        return []


def search_sessions(
    state_dir: str,
    query: str,
    limit: int = _DEFAULT_LIMIT,
) -> List[dict]:
    """Search indexed session projections. Empty/whitespace query returns [].

    Each hit: ``{"session_id", "snippet", "rank", "match_kind"}``. Rank is bm25
    (lower is better). One best hit per session_id across transcript, preview,
    and artifact projections.
    """
    q = (query or "").strip()
    if not state_dir or not q:
        return []
    match, parts = _fts_match_query(q), _scan_parts(q)
    if not match and not parts:
        return []
    try:
        cap = max(1, min(int(limit or _DEFAULT_LIMIT), _MAX_LIMIT))
    except (TypeError, ValueError):
        cap = _DEFAULT_LIMIT

    def search(conn: sqlite3.Connection) -> List[Tuple[str, str, float, str]]:
        return (
            _search_table(conn, "session_chunks", "transcript", match, parts, cap)
            + _search_table(conn, "session_previews", "preview", match, parts, cap)
            + _search_table(conn, "artifact_headlines", "artifact", match, parts, cap)
        )

    merged_rows: List[Tuple[str, str, float, str]] = []
    if os.path.exists(_db_path(state_dir)):
        try:
            conn = _connect(state_dir)
            try:
                merged_rows.extend(search(conn))
            finally:
                conn.close()
        except Exception:
            return []
    try:
        _fill_memory(state_dir)
        with _MEMORY_LOCK:
            memory = _MEMORY.get(_db_path(state_dir))
            if memory is not None:
                merged_rows.extend(search(memory))
    except Exception:
        pass  # Plain hits stand on their own.

    merged_rows.sort(key=lambda row: row[2])
    best: dict[str, dict] = {}
    order: List[str] = []
    for sid, snip, rank_f, kind in merged_rows:
        hit = {
            "session_id": sid,
            "snippet": snip,
            "rank": rank_f,
            "match_kind": kind,
        }
        prev = best.get(sid)
        if prev is None:
            best[sid] = hit
            order.append(sid)
        elif rank_f < float(prev.get("rank", 0.0)):
            best[sid] = hit
    return [best[sid] for sid in order[:cap]]


def remove_session_from_index(state_dir: str, session_id: str) -> bool:
    """Drop FTS rows for a deleted session. Never raises."""
    if not state_dir:
        return False
    sid = _safe_session_id(session_id)
    if not sid:
        return False
    with _MEMORY_LOCK:
        memory = _MEMORY.get(_db_path(state_dir))
        if memory is not None:
            for table in ("session_chunks", "session_previews", "artifact_headlines"):
                memory.execute(f"DELETE FROM {table} WHERE session_id = ?", (sid,))
            memory.commit()
    if not os.path.exists(_db_path(state_dir)):
        return False
    try:
        conn = _connect(state_dir)
        try:
            # The freed pages get zeros, so the text does not stay in the file.
            conn.execute("PRAGMA secure_delete = ON")
            for table in ("session_chunks", "session_previews", "artifact_headlines"):
                if _table_exists(conn, table):
                    conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (sid,))
                    # A delete keeps the words in the index until a merge.
                    conn.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception:
        return False
