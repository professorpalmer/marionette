"""Session-partitioned store behind ``{state_dir}/swarm_local_jobs.json``.

The on-disk format is unchanged -- ``{"jobs": [row, ...]}`` in one file -- so
``internal_uri`` and every other reader of the legacy file keep working.

Ownership: a row belongs to the session named by its ``session_id`` (``""`` for
legacy rows without one). Each runner owns exactly one partition, its harness
session. ``write(session_id, rows)`` replaces only that partition and carries
every other partition over from this store, so a runner can never persist a
stale snapshot of another session's rows (no last-writer-wins across runners).

One store instance exists per file path per process, and its lock serializes
the read-merge-write. Before merging, the file signature (inode, mtime, size)
is compared with the one this store last wrote or read; any external write is
re-parsed first. A second backend process on the same state dir is still not
supported, but its writes are merged rather than blindly overwritten.

Cost model: the file is parsed once per external change. Each partition is
cached as serialized JSON, so a persist re-serializes only the writer's own
rows, and a new runner (cold session switch) parses only its own partition.
Other partitions are parsed lazily, once per change, for the all-scope
metadata index. Parsing a legacy file bounds oversized worker provenance
(``bound_live_dirty_provenance``) and marks the store dirty so the next write
shrinks the file.
"""
from __future__ import annotations

import json
import math
import os
import threading
from typing import Dict, List, Optional, Tuple

from . import seal
from .provenance_sanitize import artifact_worker_provenance, bound_live_dirty_provenance

_COMMAND_KINDS = ("run_command", "run_command_batch")
_COMMAND_ROLES = ("command", "command_batch")
_COMMAND_TERMINAL = frozenset({"completed", "failed", "cancelled", "timeout", "truncated"})
TERMINAL_STATUSES = _COMMAND_TERMINAL

# Bound provider history per session; command identities must survive action
# replay, so unresolved command rows are never pruned. Terminal command
# receipts (a batch with its children counts once) keep the newest N.
HISTORY_CAP = 200
COMMAND_RECEIPT_CAP = 500


def _parse(text: str) -> object:
    """NaN and Infinity are not JSON: one of them made the reply of the job panel unreadable."""
    def number(digits: str) -> Optional[float]:
        value = float(digits)  # 1e999 is infinity
        return value if math.isfinite(value) else None

    return json.loads(text, parse_constant=lambda _name: None, parse_float=number)


def _is_row(row: object) -> bool:
    return isinstance(row, dict) and isinstance(row.get("id"), str) and bool(row["id"])


def _is_command_row(row: dict) -> bool:
    return row.get("job_kind") in _COMMAND_KINDS or row.get("role") in _COMMAND_ROLES


def _row_time(row: dict) -> float:
    for key in ("updated_at", "created_at"):
        value = row.get(key)
        if type(value) in (int, float):
            return float(value)
    return 0.0


def cap_session_rows(rows: List[dict]) -> List[dict]:
    """Apply the provider-history and terminal-command caps to one session."""
    commands = [r for r in rows if _is_command_row(r)]
    history = [r for r in rows if not _is_command_row(r)]
    history.sort(key=lambda r: r.get("created_at") or 0.0)
    history = history[-HISTORY_CAP:]
    units: Dict[str, List[dict]] = {}
    for row in commands:
        key = str(row.get("batch_id") or row.get("id") or "")
        units.setdefault(key, []).append(row)
    terminal = [
        key for key, members in units.items()
        if all(str(m.get("status") or "") in _COMMAND_TERMINAL for m in members)
    ]
    if len(terminal) > COMMAND_RECEIPT_CAP:
        terminal.sort(key=lambda key: max(_row_time(m) for m in units[key]))
        dropped = set(terminal[:-COMMAND_RECEIPT_CAP])
        commands = [r for r in commands
                    if str(r.get("batch_id") or r.get("id") or "") not in dropped]
    return commands + history


_ROW_LISTS = {"tasks": dict, "artifacts": dict, "recovery_artifacts": dict, "actions": dict, "children": dict,
              "child_job_ids": str, "terminal_job_ids": str}


def _repair_shape(row: dict) -> bool:
    """Drop each value that the readers cannot use: one of them kept the backend from its start."""
    changed = False
    for field, kind in _ROW_LISTS.items():
        value = row.get(field)
        if value is None:
            continue
        kept = [item for item in value if isinstance(item, kind)] if isinstance(value, list) else []
        if kept != value:
            row[field] = kept
            changed = True
    for field in ("created_at", "updated_at"):
        if row.get(field) is not None and type(row[field]) not in (int, float):
            row[field] = None
            changed = True
    if row.get("session_id") is not None and not isinstance(row["session_id"], str):
        row["session_id"] = ""
        changed = True
    if row.get("canonical") is not None and not isinstance(row["canonical"], dict):
        row["canonical"] = None
        changed = True
    if not isinstance(row.get("status", ""), str):
        row["status"] = "unknown"
        changed = True
    return changed


def migrate_row(row: dict) -> bool:
    """Repair the shape and bound legacy worker provenance in place. Returns True if it changed."""
    changed = _repair_shape(row)
    prov = row.get("worker_provenance")
    if isinstance(prov, dict):
        bounded = bound_live_dirty_provenance(prov)
        if bounded != prov:
            row["worker_provenance"] = bounded
            changed = True
    for art in row.get("artifacts") or []:
        prov = art.get("worker_provenance")
        if isinstance(prov, dict):
            slim = artifact_worker_provenance(prov)
            if slim != prov:
                art["worker_provenance"] = slim
                changed = True
    return changed


_SEALED_FIELD = "sealed_partition"
_SEALED_PURPOSE = "local-jobs"


def _disk_text(session_id: str, text: str) -> str:
    """A sealed session's partition is written as one sealed wrapper row."""
    codec = seal.codec_for(session_id) if session_id else None
    if codec is None:
        return text
    return json.dumps({"id": "sealed:" + session_id, "session_id": session_id,
                       _SEALED_FIELD: codec.seal_text(_SEALED_PURPOSE, text)})


def _serialize(rows: List[dict]) -> str:
    # Rows joined without the surrounding brackets so partitions concatenate.
    return json.dumps(rows)[1:-1]


class _Partition:
    __slots__ = ("text", "rows", "shared", "version")

    def __init__(self, text: str, rows: Optional[List[dict]], version: int):
        self.text = text
        self.rows = rows  # Parsed cache; None once handed to an owner.
        self.shared = False  # Rows exposed to foreign readers stay read-only.
        self.version = version


class LocalJobsStore:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self._signature: Optional[Tuple[int, int, int]] = None
        self._parts: Dict[str, _Partition] = {}
        # Sealed partitions this process cannot open (locked): kept verbatim.
        self._locked: Dict[str, dict] = {}
        self._version = 0
        self._dirty = False
        self.status = "missing"  # missing | ok | corrupt
        self.malformed = False

    def _stat(self) -> Optional[Tuple[int, int, int]]:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _next_version(self) -> int:
        self._version += 1
        return self._version

    def _sync_locked(self) -> None:
        signature = self._stat()
        if signature is not None and signature == self._signature:
            return
        self._signature = signature
        self._parts = {}
        self._locked = {}
        self._dirty = False
        self.malformed = False
        if signature is None:
            self.status = "missing"
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = _parse(f.read())
        except Exception:
            self.status = "corrupt"
            return
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            self.status = "corrupt"
            return
        self.status = "ok"
        grouped: Dict[str, List[dict]] = {}
        for row in jobs:
            if isinstance(row, dict) and _SEALED_FIELD in row:
                sid = str(row.get("session_id") or "")
                try:
                    codec = seal.codec_for(sid)
                    if codec is None:
                        raise seal.SealError("sealed partition for a session with no seal")
                    opened = _parse("[" + codec.open_text(_SEALED_PURPOSE, row[_SEALED_FIELD]) + "]")
                except (seal.SealLocked, seal.SealError, ValueError):
                    self._locked[sid] = row
                    continue
                rows = [job for job in opened if _is_row(job)]
                if len(rows) != len(opened):
                    self.malformed = self._dirty = True
                opened = rows
                for job in opened:
                    if migrate_row(job):
                        self._dirty = True
                grouped.setdefault(sid, []).extend(opened)
                continue
            if not _is_row(row):
                self.malformed = True
                self._dirty = True
                continue
            if migrate_row(row):
                self._dirty = True
            grouped.setdefault(str(row.get("session_id") or ""), []).append(row)
        for sid, rows in grouped.items():
            self._parts[sid] = _Partition(_serialize(rows), rows, self._next_version())

    def load(self, session_id: str) -> Tuple[List[dict], str, bool]:
        """Rows owned by ``session_id`` (fresh objects the caller may mutate),
        plus the file status and whether malformed rows were dropped."""
        with self.lock:
            self._sync_locked()
            part = self._parts.get(session_id)
            if part is None:
                return [], self.status, self.malformed
            if part.rows is not None and not part.shared:
                rows, part.rows = part.rows, None
            else:
                rows = json.loads("[" + part.text + "]")
            return rows, self.status, self.malformed

    def foreign(self, session_id: str) -> Dict[str, Tuple[int, List[dict]]]:
        """``{session: (version, rows)}`` for every other partition.

        Rows are shared, read-only snapshots; callers must never mutate them.
        """
        with self.lock:
            self._sync_locked()
            out = {}
            for sid, part in self._parts.items():
                if sid == session_id:
                    continue
                if part.rows is None:
                    part.rows = json.loads("[" + part.text + "]")
                part.shared = True
                out[sid] = (part.version, part.rows)
            return out

    def write(self, session_id: str, rows: List[dict]) -> None:
        """Replace ``session_id``'s partition and atomically rewrite the file.

        Rows stamped with another session (which a runner should not hold) are
        upserted by id into their own partition rather than dropped. Skips the
        disk write when nothing changed. Raises on I/O failure.
        """
        own: List[dict] = []
        strays: Dict[str, List[dict]] = {}
        for row in rows:
            sid = str(row.get("session_id") or "")
            if sid == session_id:
                own.append(row)
            else:
                strays.setdefault(sid, []).append(row)
        own_text = _serialize(cap_session_rows(own))
        with self.lock:
            self._sync_locked()
            # Stage on a copy: the cache must never claim what the disk refused
            # (a failed terminal barrier would otherwise replay as completed).
            parts = dict(self._parts)
            # A missing file with nothing to hold stays missing.
            changed = self._dirty or self.status == "corrupt"
            current = parts.get(session_id)
            if (current.text if current is not None else "") != own_text:
                changed = True
                if own_text:
                    parts[session_id] = _Partition(own_text, None, self._next_version())
                else:
                    parts.pop(session_id, None)
            for sid, extra in strays.items():
                part = parts.get(sid)
                merged = list(part.rows if part is not None and part.rows is not None
                              else json.loads("[" + part.text + "]") if part is not None else [])
                ids = {str(r.get("id")) for r in extra}
                merged = [r for r in merged if str(r.get("id")) not in ids] + extra
                parts[sid] = _Partition(_serialize(cap_session_rows(merged)), None,
                                        self._next_version())
                changed = True
            if not changed:
                return
            self._commit_locked(parts)

    def drop_session(self, session_id: str) -> None:
        """Remove a deleted session's partition from the file and the cache."""
        with self.lock:
            self._sync_locked()
            if not self._has_session(session_id):
                return
            self._locked.pop(session_id, None)
            parts = dict(self._parts)
            parts.pop(session_id, None)
            self._commit_locked(parts)

    def _has_session(self, session_id: str) -> bool:
        return session_id in self._parts or session_id in self._locked

    def _commit_locked(self, parts: Dict[str, "_Partition"]) -> None:
        texts = [_disk_text(sid, p.text) for sid, p in parts.items() if p.text]
        texts += [json.dumps(row) for sid, row in self._locked.items() if sid not in parts]
        body = ", ".join(texts)
        tmp = self.path + ".tmp"
        # Only for the owner: the rows have the goals and the commands of the user.
        with open(tmp, "w", encoding="utf-8", newline="\n",
                  opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
            f.write('{"jobs": [' + body + "]}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self._parts = parts
        self._signature = self._stat()
        self._dirty = False
        self.status = "ok"
        self.malformed = False


_stores: Dict[str, LocalJobsStore] = {}
_stores_lock = threading.Lock()


def local_jobs_store(path: str) -> LocalJobsStore:
    """The process-wide store for ``path`` (shared by every session runner)."""
    key = os.path.normcase(os.path.realpath(path))
    with _stores_lock:
        store = _stores.get(key)
        if store is None:
            store = _stores[key] = LocalJobsStore(path)
        return store


def forget_local_jobs_store(path: str) -> None:
    """Drop the cached store for ``path`` (tests and state-dir teardown)."""
    key = os.path.normcase(os.path.realpath(path))
    with _stores_lock:
        _stores.pop(key, None)
