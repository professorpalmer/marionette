from __future__ import annotations

"""Sessions: lightweight named chat sessions persisted to a JSON sidecar so the
UI can list/create/switch them (the Cursor/Hermes sidebar pattern). Each session
has its own ConversationalSession transcript in memory; this module persists the
LIST + which is active. Transcript bodies live with the live session objects.

Workspace scoping (``session_visible_for_workspace``):
- New rows store ``workspace_root`` (the open repo cwd) at creation.
- ``/api/sessions`` lists only rows visible for the active workspace.
- Legacy rows with no stored root: infer from the first transcript display entry
  that carries a ``cwd``; if none, show in every workspace (never hide silently).
"""

import atexit
import hashlib
import json
import os
import re
import signal
import tempfile
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, asdict
from typing import Optional, Any, List

from . import seal
from .job_scoping import cwd_under_repo, _norm_path
from .paths import same_workspace_path
from .secure_files import keep_unreadable
from .text_clean import without_non_finite

# Cap bytes read from a transcript when building list previews (OMP-style
# cheap listing — avoid hydrating multi-MB histories for the sidebar).
_PREVIEW_READ_BYTES = 8192
# Transcripts up to this size are parsed whole, so the preview is the last
# assistant answer. Larger ones fall back to a prefix scan for the first
# prompt. Results are cached per mtime, so each file parses once per change.
_PREVIEW_PARSE_BYTES = 2 * 1024 * 1024
_USER_CONTENT_RE = re.compile(
    r'"role"\s*:\s*"user"\s*,\s*"content"\s*:\s*"((?:\\.|[^"\\])*)"',
    re.DOTALL,
)

# Coalesce rapid SessionStore mutations into one atomic rewrite. Under pytest
# (_save checks PYTEST_CURRENT_TEST) writes stay synchronous so tests see
# durable state immediately.
_SAVE_DEBOUNCE_S = 0.15


def _path_under_live_pmharness(path: str) -> bool:
    """True when ``path`` resolves inside the real user ``~/.pmharness`` tree.

    Best-effort: any resolution error returns False so callers never crash.
    """
    try:
        live_root = os.path.normcase(
            os.path.realpath(os.path.expanduser("~/.pmharness"))
        )
        target = os.path.normcase(os.path.realpath(path))
        if not live_root or not target:
            return False
        if target == live_root:
            return True
        return os.path.commonpath([live_root, target]) == live_root
    except (ValueError, OSError, TypeError):
        return False


def _pytest_blocks_live_session_write(path: str) -> bool:
    """Defense-in-depth: under pytest, refuse writes into live ~/.pmharness.

    Temp pytest stores (tmp_path / forced HARNESS_STATE_DIR) must keep working;
    only the real user tree is blocked. Best-effort — never raises.
    """
    try:
        if "PYTEST_CURRENT_TEST" not in os.environ:
            return False
        return _path_under_live_pmharness(path)
    except Exception:
        return False


# Preview snippets keyed by (transcript_path, max_chars) -> (mtime, text).
# Invalidated when mtime changes (save_transcript / external rewrite).
_preview_cache_lock = threading.Lock()
_preview_cache: dict[tuple[str, int], tuple[float, str]] = {}

# Live stores flushed on process exit (weak so tests do not pin instances).
_live_session_stores: weakref.WeakSet = weakref.WeakSet()
_atexit_flush_registered = False
_signal_flush_registered = False
# Prior handlers restored after flush so SIGINT/SIGTERM still terminate.
_prior_signal_handlers: dict[int, Any] = {}


def _session_store_signal_handler(signum: int, frame: Any) -> None:
    """Flush dirty SessionStores, then continue default / prior termination."""
    try:
        _flush_all_session_stores()
    except Exception:
        pass
    previous = _prior_signal_handlers.get(signum, signal.SIG_DFL)
    if previous is signal.SIG_IGN:
        return
    if callable(previous):
        previous(signum, frame)
        return
    # Default disposition: do not swallow — exit so atexit still runs when possible.
    raise SystemExit(128 + int(signum))


def _register_session_store(store: "SessionStore") -> None:
    global _atexit_flush_registered, _signal_flush_registered
    _live_session_stores.add(store)
    if not _atexit_flush_registered:
        atexit.register(_flush_all_session_stores)
        _atexit_flush_registered = True
    if not _signal_flush_registered:
        _signal_flush_registered = True
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                _prior_signal_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _session_store_signal_handler)
            except ValueError:
                # Not on the main thread (e.g. some test runners) — atexit still covers exit.
                pass


def _flush_all_session_stores() -> None:
    for store in list(_live_session_stores):
        try:
            store.flush()
        except Exception:
            pass


def _invalidate_preview_cache(path: str) -> None:
    with _preview_cache_lock:
        doomed = [key for key in _preview_cache if key[0] == path]
        for key in doomed:
            del _preview_cache[key]



SEALED_TITLE = "Encrypted session"


def _seal_title(row: dict) -> None:
    """Keep ``title_sealed`` current for a sealed row. Plain rows are untouched."""
    if not row.get("sealed"):
        return
    codec = seal.codec_for(row["id"])
    if codec is None:
        raise seal.SealError("sealed row without a session seal")
    row["title_sealed"] = codec.seal_text("title", str(row.get("title") or ""))


def _open_title(row: dict) -> str:
    try:
        codec = seal.codec_for(row["id"])
        if codec is not None and row.get("title_sealed"):
            return codec.open_text("title", row["title_sealed"])
    except (seal.SealLocked, seal.SealError):
        pass
    return SEALED_TITLE


def _is_default_title(row: dict) -> bool:
    """True while a session still has a placeholder title.

    Open Folder names a new session after its folder. That name is a
    placeholder too, so the first prompt still names the session. A title
    the user typed is never a placeholder.
    """
    if row.get("title_user"):
        return False
    current = str(row.get("title") or "").strip()
    if not current or current == "New session":
        return True
    root = str(row.get("workspace_root") or row.get("repo") or "").strip()
    folder = os.path.basename(os.path.abspath(root)) if root else ""
    return current in (folder, "Workspace")


def _map_nest_text(row: dict, change: Any) -> dict:
    """``row`` with ``change`` on each text of a nested chat: its plan step and its report, and
    the reports that wait for this chat (``nest_inbox``)."""
    out = dict(row)
    nest = row.get("nest")
    if isinstance(nest, dict):
        out["nest"] = {**nest, **{k: change(nest[k]) for k in ("todo", "report") if nest.get(k)}}
    if isinstance(row.get("nest_inbox"), list):
        out["nest_inbox"] = [{**n, "report": change(n["report"])} if isinstance(n, dict) and n.get("report") else n
                             for n in row["nest_inbox"]]
    return out


def _disk_row(row: dict) -> dict:
    """The registry row as written: a sealed row keeps no text of its chat."""
    if not row.get("sealed"):
        return row

    def close(text: Any) -> Any:
        try:
            codec = seal.codec_for(row["id"])
        except Exception:
            codec = None
        if codec is None:  # locked, or the key file is gone
            return text if seal.holds_envelope(text) else ""
        try:
            codec.open_text("nest", text)
            return text  # read while locked
        except Exception:
            pass  # not sealed yet
        try:
            return codec.seal_text("nest", str(text))
        except Exception:
            return ""  # one bad row must not stop the save of the others

    return {**_map_nest_text(row, close), "title": SEALED_TITLE}


def _open_row(row: dict) -> None:
    """Show the title and the reports of a sealed row, where the key is here."""
    row["title"] = _open_title(row)

    def show(text: Any) -> Any:
        try:
            return seal.codec_for(row["id"]).open_text("nest", text) if seal.is_sealed_text(text) else text
        except (seal.SealLocked, seal.SealError):
            return text

    row.update(_map_nest_text(row, show))

@dataclass
class SessionMeta:
    id: str
    title: str
    created: float
    active: bool = False
    archived: bool = False
    repo: str = ""
    branch: str = ""
    workspace_root: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    estimated_cost_usd: float = 0.0


class SessionStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._sessions: list[dict] = []
        self._active: Optional[str] = None
        self._lock = threading.RLock()
        self._dirty = False
        self._save_timer: Optional[threading.Timer] = None
        self._load()
        _register_session_store(self)

    def _load(self) -> None:
        if os.path.exists(self.path):
            try:
                # The next save writes the whole file. A damaged one stays beside it as a copy.
                keep_unreadable(self.path)
                # One wrong byte in a title must not hide each session.
                with open(self.path, encoding="utf-8-sig", errors="replace") as f:
                    data = without_non_finite(json.load(f))
                self._sessions = [
                    row for row in data.get("sessions") or []
                    if isinstance(row, dict) and row.get("id") and isinstance(row["id"], str)
                ]
                active = data.get("active")
                self._active = active if isinstance(active, str) else None
            except Exception:
                self._sessions, self._active = [], None
            for row in self._sessions:
                for name in ("workspace_root", "repo"):
                    if not isinstance(row.get(name, ""), str):
                        row[name] = ""  # A damaged row must not stop the start of the app.
                if row.get("sealed"):
                    try:
                        seal.mark_sealed(row["id"])
                    except (KeyError, seal.SealError):
                        continue  # The same for an id that no session can have.
                    _open_row(row)
            self._prune_ephemeral_rows()

    def reopen_sealed_titles(self) -> None:
        """After unlock: show the real titles of sealed sessions."""
        with self._lock:
            for row in self._sessions:
                if row.get("sealed"):
                    _open_row(row)

    def _prune_ephemeral_rows(self) -> None:
        """Drop non-active sessions rooted in temp dirs (worker worktrees,
        pilot self-test opens). They pollute the store, and worse, ``delete``
        used to pick one as the next active session -- yanking the whole
        workspace to a random temp dir."""
        kept = [
            s for s in self._sessions
            if s.get("id") == self._active
            or not _is_ephemeral_root(session_stored_root(s))
        ]
        if len(kept) != len(self._sessions):
            self._sessions = kept
            try:
                self._save(immediate=True)
            except Exception:
                pass

    def _cancel_save_timer_unlocked(self) -> None:
        timer = self._save_timer
        self._save_timer = None
        if timer is not None:
            timer.cancel()

    def _schedule_save_unlocked(self) -> None:
        if self._save_timer is not None:
            return
        timer = threading.Timer(_SAVE_DEBOUNCE_S, self._debounced_flush)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    def _debounced_flush(self) -> None:
        with self._lock:
            self._save_timer = None
            self._flush_unlocked()

    def _flush_unlocked(self) -> None:
        """Atomic rewrite when dirty. Caller must hold ``_lock``."""
        if not self._dirty:
            return
        # Under pytest, never mutate the developer's live ~/.pmharness tree
        # (import-time SessionStore path binding / contaminated HARNESS_STATE_DIR).
        # Drop dirty so debounced/atexit retries do not keep aiming at live disk.
        if _pytest_blocks_live_session_write(self.path):
            self._dirty = False
            return
        # Atomic write (temp + os.replace) so a crash or concurrent reader never
        # sees a truncated session file -- matches memory_store/rule_store/keys.
        target_dir = os.path.dirname(self.path) or "."
        os.makedirs(target_dir, exist_ok=True)
        payload = {"sessions": [_disk_row(row) for row in self._sessions], "active": self._active}
        tmp_fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=".sessions_")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(payload, f)
            os.replace(tmp_path, self.path)
            self._dirty = False
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def flush(self) -> None:
        """Force any pending debounced write to disk (process-exit / durability)."""
        with self._lock:
            self._cancel_save_timer_unlocked()
            self._flush_unlocked()

    def _save(self, *, immediate: bool = False) -> None:
        """Mark the store dirty and schedule a coalesced atomic rewrite.

        Under ``PYTEST_CURRENT_TEST`` (or when ``immediate=True``) flush now so
        delete/promote and the test suite see durable state without waiting.
        """
        with self._lock:
            self._dirty = True
            if immediate or "PYTEST_CURRENT_TEST" in os.environ:
                self._cancel_save_timer_unlocked()
                self._flush_unlocked()
                return
            self._schedule_save_unlocked()

    def list(
        self,
        workspace_root: str = "",
        state_dir: str = "",
        *,
        include_preview: bool = True,
    ) -> list[dict]:
        # Snapshot mutable metadata and the active id together. Filtering and
        # transcript preview I/O intentionally stay outside the lock.
        with self._lock:
            sessions = [{k: v for k, v in s.items() if k != "settled"} for s in self._sessions]
            active = self._active
        rows = [{
            **s,
            "active": s["id"] == active,
            "archived": s.get("archived", False),
            "repo": s.get("repo", ""),
            "branch": s.get("branch", ""),
            "workspace_root": session_stored_root(s),
            "input_tokens": int(s.get("input_tokens", 0) or 0),
            "output_tokens": int(s.get("output_tokens", 0) or 0),
            "cache_read_tokens": int(s.get("cache_read_tokens", 0) or 0),
            "estimated_cost_usd": float(s.get("estimated_cost_usd", 0.0) or 0.0),
        } for s in sessions]
        if workspace_root:
            rows = [
                row for row in rows
                if session_visible_for_workspace(row, workspace_root, state_dir)
            ]
        if include_preview and state_dir:
            attach_session_previews(rows, state_dir)
        return rows

    def accumulate_meters(
        self,
        sid: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        nominal_cost_usd: Optional[float] = None,
        cache_savings_usd: Optional[float] = None,
        billing: str = "",
        value_complete: bool = False,
    ) -> None:
        """Persist cumulative token/cost meters on a chat session."""
        if not sid:
            return
        tin = int(input_tokens or 0)
        tout = int(output_tokens or 0)
        tcached = int(cache_read_tokens or 0)
        cost = float(estimated_cost_usd or 0.0)
        if not (tin or tout or tcached or cost or nominal_cost_usd or cache_savings_usd):
            return
        with self._lock:
            for s in self._sessions:
                if s["id"] != sid:
                    continue
                had_usage = any(s.get(k) for k in ("input_tokens", "output_tokens", "estimated_cost_usd"))
                s["list_price_complete"] = bool(
                    s.get("list_price_complete", not had_usage) and value_complete
                )
                s["nominal_cost_usd"] = round(
                    float(s.get("nominal_cost_usd", s.get("estimated_cost_usd", 0)) or 0)
                    + (cost if nominal_cost_usd is None else nominal_cost_usd), 6
                )
                s["cache_savings_usd"] = round(
                    float(s.get("cache_savings_usd", 0) or 0) + float(cache_savings_usd or 0), 6
                )
                if billing:
                    key = "plan_calls" if billing == "plan" else "api_calls"
                    s[key] = int(s.get(key, 0)) + 1
                s["input_tokens"] = int(s.get("input_tokens", 0) or 0) + tin
                s["output_tokens"] = int(s.get("output_tokens", 0) or 0) + tout
                s["cache_read_tokens"] = int(s.get("cache_read_tokens", 0) or 0) + tcached
                s["estimated_cost_usd"] = round(
                    float(s.get("estimated_cost_usd", 0.0) or 0.0) + cost, 6
                )
                self._save()
                break

    def create(
        self,
        title: Optional[str] = None,
        repo: str = "",
        branch: str = "",
        workspace_root: str = "",
        *,
        sealed: Optional[bool] = None,
    ) -> dict:
        """New session. ``sealed`` defaults to ``seal.seals_new_chats()``.

        A sealed create needs the master key and raises ``SealLocked`` before
        any row exists.
        """
        if sealed is None:
            sealed = seal.seals_new_chats()
        with self._lock:
            sid = uuid.uuid4().hex[:12]
            ws_root = (workspace_root or repo or "").strip()
            meta = asdict(SessionMeta(
                id=sid,
                title=title or "New session",
                created=time.time(),
                repo=repo,
                branch=branch,
                workspace_root=ws_root,
            ))
            if sealed:
                seal.create_session(sid)
                meta["sealed"] = True
                _seal_title(meta)
            self._sessions.append(meta)
            self._active = sid
            self._save()
            return {**meta, "active": True, "workspace_root": ws_root}

    def fork_preview(self, parent_id: str, state_dir: str) -> Optional[dict]:
        with self._lock:
            if not any(row.get("id") == parent_id for row in self._sessions):
                return None
            messages = rematerialize_driver_messages(load_transcript(state_dir, parent_id))
            return {"revision": _fork_revision(messages),
                    "boundaries": _fork_boundaries(messages)}

    def fork_at(
        self, parent_id: str, at_event_id: int, state_dir: str,
        *, revision: Optional[str] = None, request_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Copy a persisted, tool-complete history prefix; never access a runner."""
        if type(at_event_id) is not int or at_event_id < 1:
            raise ValueError("bad event_id")
        cutoff = at_event_id
        with self._lock:
            parent = next((r for r in self._sessions if r.get("id") == parent_id), None)
            if parent is None:
                return None
            if request_id:
                for row in self._sessions:
                    origin = row.get("forked_from", {})
                    if origin.get("parent_id") == parent_id and origin.get("request_id") == request_id:
                        if origin.get("at_event_id") != cutoff or origin.get("revision") != revision:
                            raise ForkConflict("request_id already used for a different fork")
                        return {**row, "active": row["id"] == self._active}
            raw = load_transcript(state_dir, parent_id)
            messages = rematerialize_driver_messages(raw)
            actual_revision = _fork_revision(messages)
            if revision is not None and revision != actual_revision:
                raise ForkConflict("Source history changed. Refresh fork boundaries and try again.")
            if cutoff not in {b["event_id"] for b in _fork_boundaries(messages)}:
                raise ValueError("bad event_id")
            child_id = uuid.uuid4().hex[:12]
            child = asdict(SessionMeta(
                id=child_id, title="Fork of " + (parent.get("title") or "New session"),
                created=time.time(), repo=parent.get("repo") or "",
                branch=parent.get("branch") or "", workspace_root=session_stored_root(parent),
            ))
            origin = {"parent_id": parent_id, "at_event_id": cutoff}
            if revision is not None:
                origin["revision"] = actual_revision
            if request_id:
                origin["request_id"] = request_id
            child["forked_from"] = origin
            if parent.get("sealed") or seal.is_sealed(parent_id):
                # Sealed text never flows into a plain session.
                seal.create_session(child_id, like=parent_id)
                child["sealed"] = True
                _seal_title(child)
            if parent.get("pilot_preferences"):
                child["pilot_preferences"] = dict(parent["pilot_preferences"])
            payload = {"history": messages[:cutoff]} if isinstance(raw, dict) else messages[:cutoff]
            save_transcript(state_dir, child_id, payload)
            # save_transcript is best-effort for live turns; a fork must be durable
            # before its row becomes selectable.
            if load_transcript(state_dir, child_id) != payload:
                raise OSError("Could not persist fork transcript")
            previous_link = parent.get("forked_to")
            parent["forked_to"] = {"child_id": child_id, "at_event_id": cutoff}
            self._sessions.append(child)
            try:
                self._save(immediate=True)
            except OSError:
                self._sessions.remove(child)
                if child.get("sealed"):
                    seal.erase_session(child_id)
                if previous_link is None:
                    parent.pop("forked_to", None)
                else:
                    parent["forked_to"] = previous_link
                raise
            return {**child, "active": False, "workspace_root": session_stored_root(child)}

    def switch(self, sid: str) -> dict:
        with self._lock:
            if not any(s["id"] == sid for s in self._sessions):
                return {"ok": False, "error": "unknown session"}
            self._active = sid
            self._save()
            return {"ok": True, "active": sid}

    def delete(self, sid: str) -> Optional[str]:
        with self._lock:
            # Durability: flush any coalesced mutations before promote/read.
            self._cancel_save_timer_unlocked()
            self._flush_unlocked()
            self._sessions = [s for s in self._sessions if s["id"] != sid]
            if self._active == sid:
                # Client opens a blank session; do not promote a sibling.
                self._active = None
            self._save(immediate=True)
            return self._active

    def clear_active(self) -> None:
        with self._lock:
            self._active = None
            self._save()

    def rows(self) -> list[dict]:
        """Snapshot of the raw session rows (copies; safe to inspect freely)."""
        with self._lock:
            return [dict(s) for s in self._sessions]

    def pilot_preferences(self, sid: str, *, seed_driver: Optional[str] = None,
                          updates: Optional[dict] = None) -> dict:
        """Read or durably update the desired pilot, independently of a live turn."""
        with self._lock:
            row = next((s for s in self._sessions if s["id"] == sid), None)
            if row is None:
                raise ValueError("unknown session")
            prefs = dict(row.get("pilot_preferences", {}))
            before = dict(prefs)
            if seed_driver and not prefs.get("driver"):
                prefs["driver"] = seed_driver
            if updates:
                prefs.update(updates)
            if prefs != before:
                row["pilot_preferences"] = prefs
                self._save(immediate=True)
            return prefs

    def remove_rows(self, sids: list) -> list[str]:
        """Delete several session rows in one pass (boot-migration path).

        If the active session is removed, promote a same-workspace sibling via
        ``_pick_next_active`` -- never a session from another workspace.
        Callers own transcript-file cleanup for the returned ids.
        """
        with self._lock:
            self._cancel_save_timer_unlocked()
            self._flush_unlocked()
            doomed = {sid for sid in sids if sid}
            removed = [s["id"] for s in self._sessions if s["id"] in doomed]
            if not removed:
                return []
            active_root = ""
            if self._active in doomed:
                for s in self._sessions:
                    if s["id"] == self._active:
                        active_root = session_stored_root(s)
                        break
            self._sessions = [s for s in self._sessions if s["id"] not in doomed]
            if self._active in doomed:
                self._active = self._pick_next_active(active_root)
            self._save(immediate=True)
            return removed

    def activate_newest_for_root(self, workspace_root: str) -> Optional[str]:
        """Point the active session at the newest one under ``workspace_root``.

        Boot same-workspace promotion: when the persisted active session would
        yank the workspace elsewhere (e.g. a stale app-checkout row), activate
        the newest session that actually belongs to the restored workspace --
        or nothing, never a session from a third workspace.
        """
        with self._lock:
            # Durability: promote reads the in-memory set after flushing pending
            # coalesced writes so boot never races a debounced rewrite.
            self._cancel_save_timer_unlocked()
            self._flush_unlocked()
            candidate = self._pick_next_active(workspace_root)
            if candidate != self._active:
                self._active = candidate
                self._save(immediate=True)
            return candidate

    def _pick_next_active(self, preferred_root: str) -> Optional[str]:
        """Most recent session in the same workspace as the one just deleted,
        or None. Never promotes a session from another workspace: doing so made
        the frontend auto-switch dirs (often to a leaked temp worktree), so
        closing the last session in a dir yanked the user somewhere else and
        the dir dropped out of the projects list. Staying put with no active
        session keeps the workspace and lets the user start fresh in place."""
        same_root = [
            s for s in self._sessions
            if _same_root(session_stored_root(s), preferred_root)
        ]
        if not same_root:
            return None
        return max(same_root, key=lambda s: s.get("created", 0))["id"]

    def clear_for_workspace(self, workspace_root: str, state_dir: str = "") -> tuple[list[str], Optional[str]]:
        """Drop session metadata rows for ``workspace_root`` only (not job store)."""
        with self._lock:
            deleted: list[str] = []
            kept: list[dict] = []
            for s in self._sessions:
                if session_belongs_to_workspace(s, workspace_root, state_dir):
                    deleted.append(s["id"])
                else:
                    kept.append(s)
            self._sessions = kept
            if self._active in deleted:
                # Everything visible in this workspace is gone; do not promote
                # a session from another workspace (see _pick_next_active).
                self._active = self._pick_next_active(workspace_root)
            self._save(immediate=True)
            return deleted, self._active

    def archive(self, sid: str, archived: bool = True) -> None:
        with self._lock:
            for s in self._sessions:
                if s["id"] == sid:
                    s["archived"] = archived
                    break
            self._save()

    def set_title_if_default(self, sid: str, title: str) -> None:
        cleaned = (title or "").strip()
        # Investigating / Explored / Diagnosing walls never become session.title.
        if not cleaned or is_activity_headline_text(cleaned):
            return
        with self._lock:
            for s in self._sessions:
                if s["id"] == sid:
                    if _is_default_title(s):
                        s["title"] = cleaned
                        _seal_title(s)
                        self._save()
                    break

    def rename(self, sid: str, title: str) -> bool:
        """Explicit user rename. Exempt from the activity-headline filter,
        which guards auto-titles: "Planning Q4 launch" is a real title."""
        cleaned = (title or "").strip()
        if not cleaned:
            return False
        with self._lock:
            for s in self._sessions:
                if s["id"] == sid:
                    previous = s.get("title")
                    s["title"] = cleaned
                    try:
                        _seal_title(s)
                    except seal.SealLocked:
                        s["title"] = previous
                        raise
                    s["title_user"] = True
                    self._save()
                    return True
            return False

    # -- Nested sessions (see harness/nested_sessions.py) --------------------

    def create_child(
        self,
        parent_id: str,
        *,
        title: str,
        nest: dict,
        workspace_root: str,
        pilot_preferences: Optional[dict] = None,
        history: Optional[list] = None,
        state_dir: str = "",
    ) -> dict:
        """Add a child session row. The active session does not change.

        The child takes the parent's pilot preferences, with
        ``pilot_preferences`` (its own model or effort) on top. With
        ``history`` (a fork start), the child transcript is written and read
        back before the row exists, as ``fork_at`` does.
        """
        with self._lock:
            parent = next((r for r in self._sessions if r.get("id") == parent_id), None)
            if parent is None:
                raise ValueError("unknown parent session")
            sealed = bool(parent.get("sealed") or seal.is_sealed(parent_id))
            if sealed and seal.is_strict(parent_id):
                raise ValueError("nested sessions are off in strict encrypted sessions")
            sid = uuid.uuid4().hex[:12]
            meta = asdict(SessionMeta(
                id=sid, title=title, created=time.time(),
                repo=workspace_root, workspace_root=workspace_root,
            ))
            meta["nest"] = {**nest, "parent_id": parent_id}
            prefs = {**(parent.get("pilot_preferences") or {}), **(pilot_preferences or {})}
            if prefs:
                meta["pilot_preferences"] = prefs
            if sealed:
                seal.create_session(sid, like=parent_id)
                meta["sealed"] = True
                _seal_title(meta)
            if history is not None:
                payload = {"history": history}
                save_transcript(state_dir, sid, payload)
                if load_transcript(state_dir, sid) != payload:
                    if sealed:
                        seal.erase_session(sid)
                    raise OSError("Could not save the forked transcript of the child")
            self._sessions.append(meta)
            try:
                self._save(immediate=True)
            except OSError:
                self._sessions.remove(meta)
                if sealed:
                    seal.erase_session(sid)
                raise
            return dict(meta)

    def nest_of(self, sid: str) -> Optional[dict]:
        with self._lock:
            row = next((r for r in self._sessions if r.get("id") == sid), None)
            nest = row.get("nest") if row else None
            return dict(nest) if isinstance(nest, dict) else None

    def update_nest(self, sid: str, **fields: Any) -> Optional[dict]:
        """Merge fields into a child's ``nest`` link. A ``repo``/``branch`` key
        also sets the row's repo and branch (the child works in its worktree)."""
        with self._lock:
            row = next((r for r in self._sessions if r.get("id") == sid), None)
            if row is None or not isinstance(row.get("nest"), dict):
                return None
            row["nest"] = {**row["nest"], **fields}
            if fields.get("worktree"):
                row["repo"] = fields["worktree"]
            if "branch" in fields:
                row["branch"] = fields["branch"] or ""
            self._save()
            return dict(row["nest"])

    def children_of(self, parent_id: str) -> List[dict]:
        with self._lock:
            return [
                dict(r) for r in self._sessions
                if isinstance(r.get("nest"), dict) and r["nest"].get("parent_id") == parent_id
            ]

    def nested_rows(self) -> List[dict]:
        """Every child row and every row with undelivered notes."""
        with self._lock:
            return [
                dict(r) for r in self._sessions
                if isinstance(r.get("nest"), dict) or r.get("nest_inbox")
            ]

    def push_nest_note(self, parent_id: str, note: dict) -> bool:
        with self._lock:
            row = next((r for r in self._sessions if r.get("id") == parent_id), None)
            if row is None:
                return False
            row.setdefault("nest_inbox", []).append(dict(note))
            self._save()
            return True

    def peek_nest_notes(self, parent_id: str) -> List[dict]:
        """The parent's undelivered notes. They stay until ``drop_nest_notes``."""
        with self._lock:
            row = next((r for r in self._sessions if r.get("id") == parent_id), None)
            return [dict(n) for n in (row or {}).get("nest_inbox") or []]

    def drop_nest_notes(self, parent_id: str, ids: List[str]) -> None:
        """Remove delivered notes by id (``nested_sessions.note_id``)."""
        from .nested_sessions import note_id
        doomed = set(ids)
        with self._lock:
            row = next((r for r in self._sessions if r.get("id") == parent_id), None)
            if row is None or not row.get("nest_inbox"):
                return
            kept = [n for n in row["nest_inbox"] if note_id(n) not in doomed]
            if kept:
                row["nest_inbox"] = kept
            else:
                row.pop("nest_inbox", None)
            self._save(immediate=True)

    def nest_parent_state(self, parent_id: str, **fields: Any) -> dict:
        """Read, or merge into, the parent-side counters (``nest_parent``)."""
        with self._lock:
            row = next((r for r in self._sessions if r.get("id") == parent_id), None)
            if row is None:
                return {}
            state = dict(row.get("nest_parent") or {})
            if fields:
                state.update(fields)
                row["nest_parent"] = state
                self._save()
            return state

    def stamp_session(self, sid: str, repo: str, branch: str) -> None:
        with self._lock:
            for s in self._sessions:
                if s["id"] == sid:
                    s["repo"] = repo
                    s["branch"] = branch
                    self._save()
                    break

    def relocate(
        self,
        sid: str,
        workspace_root: str,
        *,
        repo: str = "",
        branch: str = "",
        title: Optional[str] = None,
        make_active: bool = True,
    ) -> Optional[dict]:
        """Move a session into ``workspace_root`` without creating a new session.

        Preserves the same session id (and therefore the transcript file under
        ``state/transcripts/<sid>.json``). When ``make_active`` is True, the
        relocated session becomes the active view.
        """
        ws_root = (workspace_root or "").strip()
        if not sid or not ws_root:
            return None
        with self._lock:
            for s in self._sessions:
                if s["id"] != sid:
                    continue
                old_root = session_stored_root(s)
                s["workspace_root"] = ws_root
                s["repo"] = (repo or ws_root).strip()
                if old_root != ws_root:
                    try:
                        from .context_switch_guard import note_switch
                        note_switch("relocate", old_root, ws_root)
                    except Exception:
                        pass
                if branch:
                    s["branch"] = branch
                if title is not None and str(title).strip():
                    cleaned_title = str(title).strip()
                    if not is_activity_headline_text(cleaned_title):
                        s["title"] = cleaned_title
                if make_active:
                    self._active = sid
                self._save()
                return {
                    **s,
                    "active": s["id"] == self._active,
                    "workspace_root": session_stored_root(s),
                    "input_tokens": int(s.get("input_tokens", 0) or 0),
                    "output_tokens": int(s.get("output_tokens", 0) or 0),
                    "cache_read_tokens": int(s.get("cache_read_tokens", 0) or 0),
                    "estimated_cost_usd": float(s.get("estimated_cost_usd", 0.0) or 0.0),
                }
            return None

    def undo_relocate(self, before: dict) -> None:
        """Put the place and title of a session back. *before* is its old row."""
        with self._lock:
            for s in self._sessions:
                if s["id"] != before["id"]:
                    continue
                for key in ("workspace_root", "repo", "branch", "title"):
                    if key in before:
                        s[key] = before[key]
                    else:
                        s.pop(key, None)
                self._save(immediate=True)

    def list_bank(
        self,
        query: str = "",
        limit: int = 50,
        state_dir: str = "",
        archived_only: bool = False,
    ) -> list[dict]:
        """Chronological listing of ALL sessions (cross-workspace transcript bank).

        Optional ``query`` matches title, id, or workspace_root (case-insensitive).
        ``archived_only`` keeps archived sessions only. The filter runs before the
        row limit, so an old archived session is not cut by newer sessions.
        """
        rows = self.list(workspace_root="", state_dir=state_dir)
        if archived_only:
            rows = [row for row in rows if row.get("archived")]
        rows.sort(key=lambda s: float(s.get("created", 0) or 0), reverse=True)
        q = (query or "").strip().lower()
        if q:
            filtered = []
            for row in rows:
                hay = " ".join([
                    str(row.get("title") or ""),
                    str(row.get("id") or ""),
                    str(row.get("workspace_root") or ""),
                    str(row.get("repo") or ""),
                ]).lower()
                if q in hay:
                    filtered.append(row)
            rows = filtered
        cap = max(1, min(int(limit or 50), 500))
        # The limit keeps the sessions that were used last, not the newest ones.
        used = sorted(rows, key=lambda s: float(s.get("updated") or s.get("created") or 0), reverse=True)
        keep = {row["id"] for row in used[:cap]}
        return [row for row in rows if row["id"] in keep]

    def migrate_empty_roots(self, workspace_root: str) -> list[str]:
        """Bind rootless / empty-root sessions to ``workspace_root`` (boot hygiene).

        Does not change the active session. Returns relocated session ids.
        """
        ws_root = (workspace_root or "").strip()
        if not ws_root:
            return []
        moved: list[str] = []
        with self._lock:
            for s in self._sessions:
                if session_stored_root(s):
                    continue
                s["workspace_root"] = ws_root
                if not (s.get("repo") or "").strip():
                    s["repo"] = ws_root
                moved.append(s["id"])
            if moved:
                self._save()
        return moved

    @property
    def active(self) -> Optional[str]:
        return self._active


def session_stored_root(session: dict) -> str:
    """Persisted workspace root on a session row (``workspace_root`` or legacy ``repo``)."""
    return (session.get("workspace_root") or session.get("repo") or "").strip()


def _same_root(a: str, b: str) -> bool:
    """Path-normalized equality; two rootless sessions also count as peers."""
    if not a and not b:
        return True
    if not a or not b:
        return False
    return same_workspace_path(a, b)


def _is_ephemeral_root(root: str) -> bool:
    """True for roots under the OS temp dir (worker worktrees, test repos).

    Skipped under pytest so the suite's own tmp_path fixtures keep working.
    Compare against ``gettempdir()`` only (both sides realpath'd) -- a bare
    ``/var/folders/`` substring falsely flags every macOS pytest path when
    tests clear ``PYTEST_CURRENT_TEST`` to exercise this guard.
    """
    if not root or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    try:
        from .paths import path_within

        return path_within(root, tempfile.gettempdir(), allow_equal=True)
    except Exception:
        return False


def infer_legacy_session_root(session: dict, state_dir: str) -> str:
    """First ``cwd`` on the session transcript display stream, if any."""
    sid = session.get("id") or ""
    if not sid or not state_dir:
        return ""
    data = load_transcript(state_dir, sid)
    if not isinstance(data, dict):
        return ""
    for entry in data.get("display") or []:
        if not isinstance(entry, dict):
            continue
        cwd = (entry.get("cwd") or "").strip()
        if cwd:
            return cwd
    return ""


def session_visible_for_workspace(session: dict, workspace_root: str, state_dir: str = "") -> bool:
    """True when ``session`` belongs in the sidebar for the active workspace."""
    if not workspace_root:
        return True
    stored = session_stored_root(session)
    if stored:
        if same_workspace_path(stored, workspace_root):
            return True
        return cwd_under_repo(stored, workspace_root) or cwd_under_repo(workspace_root, stored)
    inferred = infer_legacy_session_root(session, state_dir)
    if inferred:
        if same_workspace_path(inferred, workspace_root):
            return True
        return cwd_under_repo(inferred, workspace_root)
    return True


def session_belongs_to_workspace(session: dict, workspace_root: str, state_dir: str = "") -> bool:
    """True when ``session`` is a session of this very folder.

    ``session_visible_for_workspace`` also takes a folder above or below, and a
    session with no known folder. To open or delete one of those is wrong: it can
    be a session of another project. With no folder open, the sessions with no
    folder match.
    """
    root = session_stored_root(session) or infer_legacy_session_root(session, state_dir)
    return _same_root(root, workspace_root)


_ACTIVITY_HEADLINE_RE = None


def is_activity_headline_text(text: str) -> bool:
    """True for Investigating / Explored / Diagnosing / Ran / Stopped walls.

    Those belong in the activity strip — never session.title or preferred list
    preview over a spoken finale.
    """
    import re

    global _ACTIVITY_HEADLINE_RE
    raw = (text or "").strip()
    if not raw:
        return False
    if re.match(r"^Stopped\.?$", raw, flags=re.IGNORECASE):
        return True
    if _ACTIVITY_HEADLINE_RE is None:
        _ACTIVITY_HEADLINE_RE = re.compile(
            r"^(Investigating|Explored|Diagnosing|Planning|Assessing|"
            r"Still working|Looking|Thinking|Thought|Worked for|"
            r"Ran\s+\d+\s+commands?)\b",
            re.IGNORECASE,
        )
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return False
    if len(lines) == 1:
        return bool(_ACTIVITY_HEADLINE_RE.match(lines[0]))
    hits = sum(1 for ln in lines if _ACTIVITY_HEADLINE_RE.match(ln))
    return hits >= 2 or (hits == 1 and hits == len(lines))


def derive_title(prompt: str) -> str:
    if not prompt:
        return "New session"
    if is_activity_headline_text(prompt):
        return "New session"
    import re
    lines = prompt.splitlines()
    first_line = ""
    for line in lines:
        cleaned = re.sub(r'```[a-zA-Z0-9_\-+]*', '', line)
        cleaned = re.sub(r'`', '', cleaned)
        # Markdown markers only: a heading, quote or list lead, and emphasis
        # at word edges. Marks inside a word stay (test_calc.py, re-run).
        cleaned = re.sub(r'^\s*(?:[#>]+|[-+*]|\d+[.)])\s+', '', cleaned)
        # So does a mark with no partner (~/.bashrc, _private, *.py), and a Python name (__init__.py).
        for _ in range(2):  # Two times for ***both***.
            cleaned = re.sub(r'(?<!\w)(?!__[a-z][a-z0-9_]*__(?!\w))(\*\*|~~|__|\*|_)(?=[^\s*_~])((?:(?!(?<!\w)\1).)*?)(?<=\S)\1(?!\w)',
                             r'\2', cleaned)
        cleaned = ' '.join(cleaned.split())
        if cleaned:
            first_line = cleaned
            break
    if not first_line:
        return "New session"
    if is_activity_headline_text(first_line):
        return "New session"
    words = first_line.split()
    truncated_words = []
    current_len = 0
    for w in words:
        if len(truncated_words) >= 8:
            break
        added_len = len(w) + (1 if truncated_words else 0)
        if current_len + added_len > 48:
            if not truncated_words:
                truncated_words.append(w[:48])
            break
        truncated_words.append(w)
        current_len += added_len
    title = ' '.join(truncated_words)
    title = title.rstrip('.,;:?!- ')
    if title:
        title = title[0].upper() + title[1:]
    if not title or is_activity_headline_text(title):
        return "New session"
    return title


class ForkConflict(ValueError):
    """The caller's persisted history revision or retry identity no longer matches."""


def _fork_revision(messages: list) -> str:
    return hashlib.sha256(json.dumps(messages, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _fork_boundaries(messages: list) -> list:
    pending: set[str] = set()
    boundaries = []
    for index, message in enumerate(messages, 1):
        role = message.get("role")
        if pending and role != "tool":
            return boundaries
        if role == "assistant":
            calls = message.get("tool_calls") or []
            for call in calls:
                if not isinstance(call, dict) or not isinstance(call.get("id"), str):
                    return boundaries
                pending.add(call["id"])
        elif role == "tool":
            call_id = message.get("tool_call_id")
            if call_id not in pending:
                return boundaries
            pending.remove(call_id)
        if not pending and role in ("user", "assistant") and message.get("phase") != "commentary":
            boundaries.append({"event_id": index, "label": _message_plain_text(message)[:120], "role": role})
    return boundaries


_DRIVER_ROLES = frozenset({"user", "assistant", "tool"})


def rematerialize_driver_messages(transcript: Any) -> list:
    """Driver-bound history from an existing ``load_transcript`` payload.

    Accepts a dict with a ``history`` list or a bare list. Drops ``system``
    turns; keeps user / assistant / tool pairs. Does not persist anything
    and does not invent a second store.
    """
    if isinstance(transcript, dict):
        history = transcript.get("history")
        if not isinstance(history, list):
            history = []
    elif isinstance(transcript, list):
        history = transcript
    else:
        return []
    out: list = []
    for msg in history:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role == "system":
            continue
        if role in _DRIVER_ROLES:
            out.append(msg)
    return out


def _write_transcript(state_dir: str, safe_sid: str, messages: Any) -> None:
    from .native_publication import native_publication
    from .session_files import write_json

    path = os.path.join(state_dir, "transcripts", f"{safe_sid}.json")
    with native_publication(state_dir):
        write_json(path, messages, safe_sid, "transcript")
        _invalidate_preview_cache(path)


# (state_dir, session) -> (content digest, file signature, indexed) of this
# process's last transcript write; lets an unchanged save skip disk and FTS.
_LAST_SAVED: dict = {}


def _file_signature(path: str) -> Optional[tuple]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def save_transcript(state_dir: str, session_id: str, messages: Any, *, index: bool = True) -> None:
    """Write the transcript; ``index=False`` skips the search-index rebuild
    (mid-turn checkpoints: the end-of-turn save indexes once)."""
    if not session_id:
        return
    # Sanitize session_id to prevent directory traversal
    safe_sid = "".join(c for c in session_id if c.isalnum() or c in ("-", "_"))
    if not safe_sid:
        return
    from .history_compaction_journal import (
        recover_compaction_commit,
    )
    from .native_publication import native_publication

    path = os.path.join(state_dir, "transcripts", f"{safe_sid}.json")
    key = (os.path.realpath(state_dir), safe_sid)
    try:
        digest = hashlib.sha1(json.dumps(messages, default=str).encode("utf-8")).hexdigest()
    except Exception:
        digest = None
    try:
        with native_publication(state_dir):
            recover_compaction_commit(state_dir, safe_sid)
            prev = _LAST_SAVED.get(key)
            # Unchanged since this process wrote it (same content, file not
            # touched by another writer): every session switch saves the
            # outgoing transcript, and rewriting plus re-indexing an idle long
            # session made switches slower as it grew.
            if digest and prev and prev[0] == digest and prev[1] == _file_signature(path):
                if prev[2] or not index:
                    return
                unchanged = True
            else:
                unchanged = False
                _write_transcript(state_dir, safe_sid, messages)
            _LAST_SAVED[key] = (digest, _file_signature(path), index or (unchanged and prev[2]))
    except Exception:
        return
    if not index:
        return
    # Best-effort FTS index update — never raise on the hot persist path.
    try:
        from .session_fts import index_session_transcript
        index_session_transcript(state_dir, safe_sid, messages)
    except Exception:
        pass


def persist_live_transcript(
    pilot: Any,
    state_dir: str,
    session_id: str,
    writer: Any = None,
) -> None:
    """Export and write the runner transcript under its single-writer lock.

    Mid-turn SSE checkpoints used to snapshot ``export_transcript_data()``
    without ``_busy_meta``. Compaction can replace ``_history`` and write the
    residual first; a stale full snapshot then overwrites native disk. The
    next steer or send fails ``input_publication_conflict`` ("history absent
    from this runner") because disk still has the pre-compact prefix.
    OpenCode Go turns hit this constantly: huge reasoning transcripts
    checkpoint every 2s and auto-compact at advisor ``now``.
    """
    from contextlib import nullcontext

    if not session_id or pilot is None:
        return
    lock = getattr(pilot, "_busy_meta", None)
    write = writer if callable(writer) else save_transcript
    with lock if lock is not None else nullcontext():
        export = getattr(pilot, "export_transcript_data", None)
        if not callable(export):
            return
        write(state_dir, session_id, export())


def load_runner_transcript(state_dir: str, session_id: str) -> Any:
    """Load the transcript a runner attaches with.

    An archived session keeps only a stub after its move into the vault. A
    runner built over the stub holds an empty history, and its next save
    replaces the stub, so the full native bundle is restored first.
    """
    try:
        from .chat_archive import restore_if_pruned
        restore_if_pruned(state_dir, session_id)
    except Exception:
        pass
    return load_transcript(state_dir, session_id)


def load_transcript(state_dir: str, session_id: str) -> Any:
    if not session_id:
        return []
    safe_sid = "".join(c for c in session_id if c.isalnum() or c in ("-", "_"))
    if not safe_sid:
        return []
    p = os.path.join(state_dir, "transcripts", f"{safe_sid}.json")
    from .history_compaction_journal import recover_compaction_commit

    recover_compaction_commit(state_dir, safe_sid)
    if not os.path.exists(p):
        return []
    from .seal import SealLocked
    from .session_files import read_json

    try:
        data = read_json(p, safe_sid, "transcript")
    except SealLocked:
        raise
    except Exception:
        return []
    if isinstance(data, dict) and data.get("pruned") is True:
        return []
    return data


def _unescape_json_string(raw: str) -> str:
    try:
        return json.loads('"' + raw + '"')
    except Exception:
        return raw.replace("\\n", " ").replace('\\"', '"')


def _message_plain_text(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                parts.append(block)
        content = " ".join(parts)
    return " ".join(str(content or "").split())


_MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_FENCE_RE = re.compile(r"```[A-Za-z0-9_+-]*")
_MD_HEADING_RE = re.compile(r"(^|\s)#{1,6}\s+")
_MD_EMPHASIS_RE = re.compile(
    r"(\*\*|~~|(?<![\w*])\*(?=\S)|(?<=\S)\*(?![\w*]))"
)


def _plain_preview(text: str) -> str:
    """One line of plain text: markdown marks out, words and code kept.

    The session list shows the preview as text, so ``**Bug:** `src/calc.py```
    read with its stars and backticks. ``__`` stays, because ``__init__`` is
    a name more often than emphasis.
    """
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MD_FENCE_RE.sub(" ", text)
    text = text.replace("`", "")
    text = _MD_HEADING_RE.sub(r"\1", text)
    text = _MD_EMPHASIS_RE.sub("", text)
    return " ".join(text.split())


def _preview_from_messages(messages: Any, max_chars: int) -> str:
    """Prefer the last spoken assistant finale; fall back to first user prompt.

    Never prefer Investigating / Explored / Diagnosing activity walls or a bare
    ``Stopped.`` status line as the Sessions/Home list snippet.
    """
    history: List[Any]
    if isinstance(messages, dict):
        history = list(messages.get("history") or [])
    elif isinstance(messages, list):
        history = messages
    else:
        return ""
    first_user = ""
    last_finale = ""
    for msg in history:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        text = _message_plain_text(msg)
        if not text:
            continue
        if role == "user" and not first_user:
            if not is_activity_headline_text(text):
                first_user = text
            continue
        if role == "assistant" and not is_activity_headline_text(text):
            last_finale = text
    chosen = _plain_preview(last_finale or first_user)
    return chosen[:max_chars] if chosen else ""


def transcript_preview(
    state_dir: str,
    session_id: str,
    *,
    max_chars: int = 120,
) -> str:
    """First user-turn snippet for session lists (capped disk read).

    Small transcripts are JSON-parsed; large files use a prefix regex so the
    sidebar never hydrates a multi-MB history just to show a one-line preview.
    Cached per path/mtime so ``list()`` does not re-read every transcript on
    every call; ``save_transcript`` (or mtime change) invalidates the entry.
    """
    if not state_dir or not session_id:
        return ""
    safe_sid = "".join(c for c in session_id if c.isalnum() or c in ("-", "_"))
    if not safe_sid:
        return ""
    path = os.path.join(state_dir, "transcripts", f"{safe_sid}.json")
    if not os.path.isfile(path):
        return ""
    try:
        size = os.path.getsize(path)
        mtime = os.path.getmtime(path)
    except OSError:
        return ""
    cap = max(1, int(max_chars or 120))
    cache_key = (path, cap)
    with _preview_cache_lock:
        hit = _preview_cache.get(cache_key)
        if hit is not None and hit[0] == mtime:
            return hit[1]
    try:
        from .session_files import is_sealed_file, read_json

        if is_sealed_file(path):
            # No prefix scan of ciphertext: open the whole file (cached by mtime).
            text = _preview_from_messages(read_json(path, safe_sid, "transcript"), cap)
        elif size <= _PREVIEW_PARSE_BYTES:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            text = _preview_from_messages(data, cap)
        else:
            with open(path, "r", encoding="utf-8") as f:
                head = f.read(_PREVIEW_READ_BYTES)
            match = _USER_CONTENT_RE.search(head)
            if not match:
                text = ""
            else:
                text = _plain_preview(_unescape_json_string(match.group(1)))[:cap]
    except Exception:
        return ""
    with _preview_cache_lock:
        _preview_cache[cache_key] = (mtime, text)
    return text


def attach_session_previews(
    rows: List[dict],
    state_dir: str,
    *,
    max_chars: int = 120,
) -> None:
    """Mutate session list rows with ``preview`` (empty string ok) and
    ``updated`` (transcript mtime in epoch seconds, else ``created``)."""
    if not state_dir or not rows:
        return
    for row in rows:
        sid = str(row.get("id") or "")
        row["updated"] = float(row.get("created") or 0.0)
        if not sid:
            row["preview"] = ""
            continue
        row["preview"] = transcript_preview(state_dir, sid, max_chars=max_chars)
        safe_sid = "".join(c for c in sid if c.isalnum() or c in ("-", "_"))
        try:
            row["updated"] = os.path.getmtime(
                os.path.join(state_dir, "transcripts", f"{safe_sid}.json")
            )
        except OSError:
            pass
