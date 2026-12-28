from __future__ import annotations

"""Nested sessions: a pilot starts child sessions and gets their reports.

Design: ``docs/design/nested-sessions.md``. A child is a normal session row
with a ``nest`` link and its own runner. The backend drives a child turn with
no browser attached (``harness.headless_turn``). When a child turn ends,
``on_turn_end`` records its status and report and puts a note in the parent
inbox. ``deliver`` moves notes into an idle parent and can wake the parent
with one resume turn. A parent whose turn runs takes its notes at the next
step start (``take_reports_into_turn``).

Pure helpers (names, report text, note text, live status, wake rule) are at
the top so tests can check them without a server.
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .display_rows import now_ms
from .git_spawn import run_git

NEST_STATUSES = ("working", "done", "failed", "stopped")
REPORT_CHARS = 400
# The read action: the last reply in full up to READ_REPORT_CHARS, and the
# last READ_MESSAGES messages, each cut to READ_MESSAGE_CHARS, all of them
# within READ_TAIL_CHARS.
READ_REPORT_CHARS = 4000
READ_MESSAGES = 12
READ_MESSAGE_CHARS = 1200
READ_TAIL_CHARS = 6000
# Automatic parent turns since the last user message. Stops report loops.
MAX_AUTO_WAKES = 8
# Resumes in a row after a restart cut the child's turn (idea from hermes-agent
# auto_resume MAX_AUTO_ATTEMPTS, MIT). A turn that ends normally resets it.
BOOT_RESUME_LIMIT = 2
# Delivery retry while the parent is busy: every half second for one minute.
RETRY_SECONDS = 0.5
RETRY_TRIES = 120
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$")

_rev_lock = threading.Lock()
_rev = 0


def bump_rev() -> int:
    """Count each nest change. The UI refreshes the rail when it moves."""
    global _rev
    with _rev_lock:
        _rev += 1
        return _rev


def current_rev() -> int:
    return _rev


# -- pure helpers ----------------------------------------------------------


def normalize_name(raw: str) -> str:
    """A short slug for the chip: lowercase words joined by hyphens."""
    text = re.sub(r"[^a-z0-9]+", "-", (raw or "").strip().lower()).strip("-")
    return text[:40].strip("-")


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(name or ""))


def unique_name(name: str, taken: List[str]) -> str:
    if name not in taken:
        return name
    n = 2
    while True:
        # The number fits in the 40 characters of a name.
        end = f"-{n}"
        text = name[: 40 - len(end)].rstrip("-") + end
        if text not in taken:
            return text
        n += 1


def branch_name(name: str, sid: str) -> str:
    return f"nest/{name}-{sid[:6]}"


def message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return ""


def _is_user_text(message: dict) -> bool:
    """A user message the user or parent wrote, not a tool result in user role."""
    if message.get("role") != "user":
        return False
    content = message.get("content")
    if isinstance(content, list):
        return not any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content)
    return True


def report_from_history(history: List[dict], limit: int = REPORT_CHARS) -> str:
    """The first ``limit`` characters of this turn's last assistant reply.

    Only replies after the last user message count. A turn stopped before it
    replied has no report, not the report of the turn before it.
    """
    for message in reversed(history or []):
        if not isinstance(message, dict):
            continue
        if _is_user_text(message):
            return ""
        if message.get("role") != "assistant":
            continue
        text = " ".join(message_text(message.get("content")).split())
        if text:
            return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."
    return ""


def _cut(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def last_reply(history: List[dict], limit: int = READ_REPORT_CHARS) -> str:
    """The text of the last assistant reply, line breaks kept, cut to ``limit``."""
    for message in reversed(history or []):
        if isinstance(message, dict) and message.get("role") == "assistant":
            text = message_text(message.get("content")).strip()
            if text:
                return _cut(text, limit)
    return ""


def _tail_text(message: dict) -> str:
    text = message_text(message.get("content"))
    if isinstance(message.get("content"), list):
        results = [message_text(p.get("content")) for p in message["content"]
                   if isinstance(p, dict) and p.get("type") == "tool_result"]
        text = "\n".join([text, *results]).strip()
    calls = []
    for call in message.get("tool_calls") or []:
        fn = (call or {}).get("function") or {}
        calls.append(f"[call {fn.get('name', '?')} {_cut(str(fn.get('arguments') or ''), 200)}]")
    return _cut("\n".join(part for part in (text, *calls) if part), READ_MESSAGE_CHARS)


def transcript_tail(history: List[dict], count: int = READ_MESSAGES,
                    cap: int = READ_TAIL_CHARS) -> List[dict]:
    """The last ``count`` messages as ``{role, text}``, newest last, within ``cap``."""
    rows = [{"role": str(m.get("role") or ""), "text": _tail_text(m)}
            for m in (history or [])[-count:] if isinstance(m, dict)]
    while len(rows) > 1 and sum(len(r["text"]) for r in rows) > cap:
        rows.pop(0)
    return rows


def live_status(stored: str, runner_status: str, in_flight: bool = False) -> str:
    """The status to show. Only a turn that runs now is ``working``.

    A running runner, or a turn the supervisor started that has not ended, is
    ``working``. ``attaching`` only builds a runner, so it says nothing. A stored ``working`` with neither lost its turn (a crash, a
    restart before the boot pass), so it shows ``stopped``, never ``working``.
    """
    if in_flight or runner_status == "running":
        return "working"
    if stored == "working":
        return "stopped"
    return stored if stored in NEST_STATUSES else "done"


def note_id(note: dict) -> str:
    """The key that makes one report arrive once."""
    return str(note.get("id") or f"{note.get('child_id', '')}:{note.get('at', '')}")


def _inert(text: str) -> str:
    """Child text cannot open or close the event frame."""
    return text.replace("<nested-session-event", "<\u200bnested-session-event").replace(
        "</nested-session-event", "<\u200b/nested-session-event")


def note_text(note: dict) -> str:
    """The parent history text for one child report."""
    name = _inert(str(note.get("name") or note.get("child_id") or "child"))
    lines = [
        "<nested-session-event>",
        f'Child session "{name}" (id {note.get("child_id", "")}) ended a turn. Status: {note.get("status", "done")}.',
    ]
    if note.get("driver") == "user":
        lines.append("The user drove this turn in the child session.")
    report = _inert((note.get("report") or "").strip())
    lines.append(f"Report: {report}" if report else "Report: (no text in the final reply)")
    lines.append(
        'This is the child\'s report, not proof. Check its branch or files before you '
        'say the work is done. Use nested_session action "read" for its full reply, '
        '"message" to reply to it.'
    )
    lines.append("</nested-session-event>")
    return "\n".join(lines)


def note_display_row(note: dict) -> dict:
    """The parent transcript row for one report.

    ``ts`` is the delivery time in milliseconds, as for every display row. A
    wake turn starts at delivery, so a reload times that turn from this row.
    """
    return {
        "type": "session_note",
        "note_id": note_id(note),
        "child_id": note.get("child_id", ""),
        "name": note.get("name", ""),
        "status": note.get("status", "done"),
        "report": note.get("report", ""),
        "driver": note.get("driver", "parent"),
        "ts": now_ms(),
    }


def should_wake(*, pending_wake: bool, siblings_working: bool, parent_idle: bool,
                auto_wakes: int, stop_held: bool) -> bool:
    return (pending_wake and not siblings_working and parent_idle
            and not stop_held and auto_wakes < MAX_AUTO_WAKES)


def fork_prefix(history: Any) -> List[dict]:
    """A deep copy of ``history`` up to its last tool-complete boundary.

    The same cut as ``/api/session/fork``: the parent's turn that calls
    ``start`` has an open tool call, so the copy ends before that turn's
    tool work and never holds a call with no result.
    """
    import copy
    from .sessions import _fork_boundaries, rematerialize_driver_messages
    messages = rematerialize_driver_messages(list(history or []))
    bounds = _fork_boundaries(messages)
    return copy.deepcopy(messages[:bounds[-1]["event_id"]]) if bounds else []


def git_projects(known: List[str]) -> List[str]:
    """The folders in ``known`` that are git repositories now, each one once."""
    found: Dict[str, str] = {}
    for path in known:
        # A worktree has a `.git` file. An empty `.git` folder is no repository.
        git = os.path.join(path, ".git") if path else ""
        if git and (os.path.isfile(git) or os.path.isfile(os.path.join(git, "HEAD"))):
            found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def _projects_hint(known: List[str]) -> str:
    projects = git_projects(known)
    if not projects:
        return "Open a git project in Marionette first."
    more = ", ..." if len(projects) > 8 else ""
    return f"Known git projects: {', '.join(projects[:8])}{more}."


def find_project(project: str, base: str, known: List[str]) -> tuple:
    """``(root, error)`` for the ``project`` of a start.

    ``project`` is a path (absolute, ``~``, or relative to ``base``, the
    parent workspace), or the folder name of a known project. The project
    must be one the user opened before, or lie in the parent workspace: a
    pilot cannot pick a new folder on its own. ``root`` is the git top level.
    """
    from .paths import expand_home, path_within
    from .privacy_paths import refuse_path
    text = (project or "").strip()
    path = expand_home(text)
    if not os.path.isabs(path):
        inside = os.path.normpath(os.path.join(base, path)) if base else ""
        named = [p for p in git_projects(known)
                 if os.path.basename(os.path.normpath(p)).lower() == text.strip("/\\").lower()]
        if inside and os.path.isdir(inside):
            path = inside
        elif len(named) == 1:
            path = named[0]
        elif named:
            return "", f"More than one project is named {text!r}: {', '.join(named)}. Pass the full path."
        else:
            return "", f"No project {text!r}. {_projects_hint(known)}"
    if not os.path.isdir(path):
        return "", f"The project folder {path} does not exist."
    refused = refuse_path(path)
    if refused:
        return "", refused
    rc, top, _ = _git_out(path, "rev-parse", "--show-toplevel")
    if rc != 0 or not top:
        return "", f"{path} is not a git repository. {_projects_hint(known)}"
    root = os.path.normpath(top)
    if not any(path_within(p, k, allow_equal=True) for k in (base, *known) if k for p in (root, path)):
        return "", (f"The user has not opened {root} in Marionette. Ask the user to open it once, "
                    f"then start the child again. {_projects_hint(known)}")
    return root, ""


def child_root(row: Optional[dict]) -> str:
    """The project of a child's worktree: its own project, or the parent's."""
    nest = (row or {}).get("nest") or {}
    return str(nest.get("project") or (row or {}).get("workspace_root") or "").strip()


def child_preamble(parent_title: str, name: str, branch: str, worktree: str,
                   forked: bool = False, project: str = "") -> str:
    of = f" of the project {project}" if project else ""
    where = f"Your git worktree{of} is {worktree} on branch {branch}. " if branch else ""
    context = ("The messages above are copied from the parent session for context. "
               "They are not your task, and their paths are not your worktree. ") if forked else ""
    return (
        f'You are the nested session "{name}", started by the session "{parent_title}". '
        f"{context}{where}Do only the task below. The first {REPORT_CHARS} characters of your final "
        "reply go back to the parent session, so put the result first: what you did, "
        "the commit or files, and what is not done or not verified. Do not push.\n\nTask:\n"
    )


def child_payload(row: dict, runner_status: str, in_flight: bool = False) -> dict:
    nest = row.get("nest") or {}
    return {
        "id": row.get("id", ""),
        "title": row.get("title", ""),
        "name": nest.get("name", ""),
        "status": live_status(nest.get("status", ""), runner_status, in_flight),
        "report": nest.get("report", ""),
        "todo": nest.get("todo", ""),
        "branch": nest.get("branch", ""),
        "worktree": nest.get("worktree", ""),
        "project": nest.get("project", ""),
        "archived": bool(row.get("archived")),
        "model": (row.get("pilot_preferences") or {}).get("driver", ""),
        "updated": nest.get("updated") or row.get("created") or 0,
    }


def run_repo(row: Optional[dict]) -> str:
    """The directory a child's runner works in, or "" for a normal session."""
    nest = (row or {}).get("nest") or {}
    path = (nest.get("worktree") or "").strip()
    return path if path and os.path.isdir(path) else ""


# -- supervisor ------------------------------------------------------------


@dataclass
class NestServices:
    sessions: Any
    get_runner: Callable[[str], Any]
    runner_status: Callable[[str], str]
    # (session_id, message, *, resume, driver, token) -> None. Runs on a
    # thread. When the thread ends it calls ``turn_exited(sid, token, outcome)``.
    run_turn: Callable[..., None]
    persist: Callable[[str, Any], None]
    diag: Callable[..., None]
    add_worktree: Optional[Callable[[str, str], dict]] = None
    # Build a runner for a session with no view change (a wake needs one).
    ensure_runner: Optional[Callable[[str], Any]] = None
    # (session_id, archived) -> (http status, body). The session archive path:
    # vault ingest and prune, or restore.
    archive_row: Optional[Callable[[str, bool], Any]] = None
    # Remove a session's runner from the registry.
    drop_runner: Optional[Callable[[str], None]] = None
    # The picker spec a model name means, or None when the picker does not list it.
    resolve_model: Optional[Callable[[str], Optional[str]]] = None
    picker_models: Optional[Callable[[], List[str]]] = None
    # The sessions state dir (transcripts). A fork start writes the child
    # transcript there; ``read`` loads a child with no runner from there.
    state_dir: Optional[Callable[[], str]] = None
    # The project folders the user opened before (workspace recents).
    recent_projects: Optional[Callable[[], List[str]]] = None


class NestedSupervisor:
    def __init__(self, svc: NestServices) -> None:
        self.svc = svc
        self._lock = threading.RLock()
        # Sessions whose current turn the parent (or a wake) started.
        self._parent_driven: Dict[str, bool] = {}
        # session id -> token of the turn ``_begin`` started that has not ended.
        self._in_flight: Dict[str, int] = {}
        self._tokens = 0
        # Sessions this process started a turn for. The boot pass skips them.
        self._begun: set = set()
        # Parents with a delivery retry thread.
        self._retrying: set = set()

    # -- tool actions --------------------------------------------------

    def start(self, parent: Any, *, name: str, brief: str, title: str = "",
              todo: str = "", model: str = "", reasoning_effort: str = "",
              context: str = "", project: str = "") -> dict:
        sessions = self.svc.sessions
        parent_id = getattr(parent, "harness_session_id", "") or ""
        if not parent_id:
            return {"ok": False, "error": "This session has no id. Open a project first."}
        if (sessions.nest_of(parent_id) or {}).get("parent_id"):
            return {"ok": False, "error": "A nested session cannot start its own nested sessions."}
        slug = normalize_name(name)
        if not valid_name(slug):
            return {"ok": False, "error": "name must be 2-40 characters: lowercase letters, digits, and hyphens."}
        if not (brief or "").strip():
            return {"ok": False, "error": "brief is required: the full task for the child."}
        prefs = self._pilot_choice(model, reasoning_effort)
        if "error" in prefs:
            return {"ok": False, "error": prefs["error"]}
        context = (context or "").strip().lower()
        if context not in ("", "fresh", "fork"):
            return {"ok": False, "error": 'context must be "fork" (the child gets this conversation) or "fresh".'}
        history: Optional[List[dict]] = None
        if context == "fork":
            if self.svc.state_dir is None:
                return {"ok": False, "error": "A fork start needs the Marionette app server."}
            history = fork_prefix(getattr(parent, "_history", None))
        taken = [(row.get("nest") or {}).get("name", "") for row in sessions.children_of(parent_id)]
        slug = unique_name(slug, taken)
        parent_row = next((r for r in sessions.rows() if r.get("id") == parent_id), {})
        root = (parent_row.get("workspace_root") or parent_row.get("repo")
                or getattr(getattr(parent, "config", None), "repo", "") or "").strip()
        if self.svc.add_worktree is None:
            return {"ok": False, "error": "Nested sessions need the Marionette app server."}
        # The child lists under its parent, so its row keeps the parent's
        # project. ``tree_root`` is the project its worktree comes from.
        tree_root = root
        if (project or "").strip():
            tree_root, error = find_project(project, root, self._known_projects())
            if error:
                return {"ok": False, "error": error}
            if root and _git_out(root, "rev-parse", "--show-toplevel")[1] == _git_out(
                    tree_root, "rev-parse", "--show-toplevel")[1]:
                # The parent's own project, in another spelling.
                tree_root = root
        if not tree_root:
            return {"ok": False, "error": "Nested sessions need a project folder that is a git repository. "
                                          'Pass "project". ' + _projects_hint(self._known_projects())}
        nest = {"name": slug, "todo": (todo or "").strip(), "status": "working",
                "report": "", "updated": time.time(), "worktree": "", "branch": ""}
        if tree_root != root:
            nest["project"] = tree_root
        if history is not None:
            nest.update(context="fork", forked_messages=len(history))
        try:
            # The row says "working" before its turn begins: the worktree comes first.
            with self._lock:
                row = sessions.create_child(
                    parent_id, title=(title or "").strip() or slug, nest=nest,
                    workspace_root=root or tree_root, pilot_preferences=prefs,
                    history=history, state_dir=self.svc.state_dir() if history is not None else "",
                )
                self._begun.add(row["id"])
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}
        sid = row["id"]
        # Each child writes only in its own worktree, so two children never
        # write the same files. No worktree means no child.
        try:
            tree = self.svc.add_worktree(tree_root, branch_name(slug, sid))
            if not tree.get("path"):
                raise ValueError("no worktree path")
        except Exception as exc:
            sessions.delete(sid)
            from . import seal
            seal.erase_session(sid)
            reason = " ".join((str(exc).strip() or type(exc).__name__).split())[:300]
            if _git_out(tree_root, "rev-parse", "--is-inside-work-tree")[0] != 0:
                reason += (f'. {tree_root} is not a git repository: pass "project" to start the child in '
                           f"another project. {_projects_hint(self._known_projects())}")
            return {"ok": False, "error": f"Could not make a git worktree for the child: {reason}"}
        sessions.update_nest(sid, worktree=tree["path"], branch=tree.get("branch", ""))
        linked = self._link_todo(parent, todo, sid, slug)
        message = child_preamble(parent_row.get("title") or "parent", slug,
                                 tree.get("branch", ""), tree.get("path", ""),
                                 forked=history is not None,
                                 project=nest.get("project", "")) + brief.strip()
        self._begin(sid, message, driver="parent")
        bump_rev()
        result = {
            "ok": True, "session_id": sid, "name": slug,
            "branch": tree.get("branch", ""), "worktree": tree["path"],
        }
        if nest.get("project"):
            result["project"] = nest["project"]
        if history is not None:
            result["forked_messages"] = len(history)
        chosen = sessions.pilot_preferences(sid)
        for key, field in (("driver", "model"), ("reasoning_effort", "reasoning_effort")):
            if chosen.get(key):
                result[field] = chosen[key]
        if linked is not None:
            result["todos"] = linked
        return result

    def _known_projects(self) -> List[str]:
        """The projects the user opened: workspace recents, then session roots."""
        known: List[str] = []
        if self.svc.recent_projects is not None:
            try:
                known.extend(self.svc.recent_projects())
            except Exception as exc:
                self.svc.diag("nested.recent_projects", exc)
        known.extend(str(r.get("workspace_root") or r.get("repo") or "")
                     for r in self.svc.sessions.rows() if not (r.get("nest") or {}).get("parent_id"))
        return list(dict.fromkeys(p for p in known if p))

    def _pilot_choice(self, model: str, effort: str) -> dict:
        """The child's own pilot preferences, or ``{"error": ...}``.

        The model must be one the picker lists. There is no substitute: an
        unknown name, or no picker to check it against, is refused.
        """
        from .reasoning_effort import REASONING_EFFORT_LEVELS
        prefs: dict = {}
        effort = (effort or "").strip().lower()
        if effort:
            if effort not in REASONING_EFFORT_LEVELS:
                return {"error": f"reasoning_effort must be one of: {', '.join(REASONING_EFFORT_LEVELS)}."}
            prefs["reasoning_effort"] = effort
        model = (model or "").strip()
        if model:
            spec = self.svc.resolve_model(model) if self.svc.resolve_model is not None else None
            if not spec:
                listed = self.svc.picker_models() if self.svc.picker_models is not None else []
                shown = ", ".join(listed[:12]) + (", ..." if len(listed) > 12 else "")
                return {"error": f"Model {model!r} is not in the model picker. "
                                 + (f"Picker models: {shown}." if shown else "No picker models are available.")}
            prefs["driver"] = spec
        return prefs

    def message(self, parent: Any, child: str, text: str) -> dict:
        row = self._child_row(parent, child)
        if row is None:
            return {"ok": False, "error": f"No child session {child!r} of this session."}
        if not (text or "").strip():
            return {"ok": False, "error": "message is required."}
        if row.get("archived"):
            return {"ok": False, "error": f"The child {child!r} is archived. Use action unarchive first."}
        sid = row["id"]
        runner = self.svc.get_runner(sid)
        busy = self.svc.runner_status(sid) in ("running", "attaching")
        steer = busy and runner is not None and hasattr(runner, "enqueue_steer")
        with self._lock:
            if sid in self._in_flight and not busy:
                return {"ok": False, "error": "The child is starting a turn. Send the message again in a few seconds."}
            if not steer:
                self._begin(sid, text.strip(), driver="parent")
        if steer:
            try:
                runner.enqueue_steer(text.strip())
                return {"ok": True, "session_id": sid, "delivered": "steer"}
            except Exception as exc:
                return {"ok": False, "error": f"steer failed: {exc}"}
        bump_rev()
        return {"ok": True, "session_id": sid, "delivered": "turn"}

    def stop(self, parent: Any, child: str) -> dict:
        row = self._child_row(parent, child)
        if row is None:
            return {"ok": False, "error": f"No child session {child!r} of this session."}
        runner = self.svc.get_runner(row["id"])
        interrupt = getattr(runner, "interrupt", None)
        if callable(interrupt) and self.svc.runner_status(row["id"]) in ("running", "attaching"):
            try:
                interrupt()
            except Exception as exc:
                self.svc.diag("nested.stop", exc)
        self.svc.sessions.update_nest(row["id"], status="stopped", updated=time.time())
        bump_rev()
        return {"ok": True, "session_id": row["id"], "status": "stopped"}

    def archive(self, parent: Any, child: str) -> dict:
        row = self._child_row(parent, child)
        if row is None:
            return {"ok": False, "error": f"No child session {child!r} of this session."}
        return self.set_archived(row["id"], True)

    def unarchive(self, parent: Any, child: str) -> dict:
        row = self._child_row(parent, child)
        if row is None:
            return {"ok": False, "error": f"No child session {child!r} of this session."}
        return self.set_archived(row["id"], False)

    def is_child(self, sid: str) -> bool:
        return bool((self.svc.sessions.nest_of(sid) or {}).get("parent_id"))

    def set_archived(self, sid: str, archived: bool) -> dict:
        """Archive or unarchive a child. The tool and the rail both come here.

        Archive refuses a working child. It drops the runner, moves the
        transcript to the vault, and removes the worktree only when the branch
        holds no commit that the project HEAD lacks and no uncommitted file.
        Unarchive adds a removed worktree again on the same branch, then
        restores the transcript.
        """
        sessions = self.svc.sessions
        row = next((r for r in sessions.rows() if r.get("id") == sid), None)
        nest = (row or {}).get("nest") or {}
        if not nest.get("parent_id"):
            return {"ok": False, "error": "Not a nested session."}
        if self.svc.archive_row is None:
            return {"ok": False, "error": "Archive needs the Marionette app server."}
        name = nest.get("name") or sid
        result = {"ok": True, "session_id": sid, "name": name, "archived": archived}
        if bool(row.get("archived")) == archived:
            return result
        root = child_root(row)
        tree = (nest.get("worktree") or "").strip()
        branch = (nest.get("branch") or "").strip()
        if not archived:
            if nest.get("released") and tree and not os.path.isdir(tree):
                if self.svc.add_worktree is None or not root or not branch:
                    return {"ok": False, "error": "Cannot add the child worktree again."}
                try:
                    added = self.svc.add_worktree(root, branch)
                except Exception as exc:
                    reason = " ".join((str(exc).strip() or type(exc).__name__).split())[:300]
                    return {"ok": False, "error": f"Could not add the child worktree again: {reason}"}
                sessions.update_nest(sid, worktree=added["path"], released=False)
                result["worktree"] = added["path"]
            elif nest.get("released"):
                sessions.update_nest(sid, released=False)
            status, body = self.svc.archive_row(sid, False)
            if status != 200:
                return {"ok": False, "error": str((body or {}).get("error") or "Unarchive failed.")}
            bump_rev()
            return result
        if self._live_status(sid, nest) == "working":
            return {"ok": False, "error": f"The child {name!r} is working. Stop it or wait for its report."}
        if self.svc.drop_runner is not None and sessions.active != sid:
            try:
                self.svc.drop_runner(sid)
            except Exception as exc:
                self.svc.diag("nested.archive_drop_runner", exc)
        status, body = self.svc.archive_row(sid, True)
        if status != 200:
            return {"ok": False, "error": str((body or {}).get("error") or "Archive failed.")}
        if tree and os.path.isdir(tree) and root:
            state = branch_state(root, tree, branch)
            reason = state_reason(state)
            if reason:
                result.update(worktree="kept", reason=reason)
            else:
                error = release_worktree(root, tree)
                if error:
                    result.update(worktree="kept", reason=f"git could not remove it: {error}")
                else:
                    sessions.update_nest(sid, released=True)
                    result["worktree"] = "released"
        bump_rev()
        return result

    def read(self, parent: Any, child: str) -> dict:
        """The child's last reply in full and its recent transcript.

        A live runner's history comes first. Else the saved transcript, and
        for a child archived to the vault the vault copy, with no restore.
        """
        row = self._child_row(parent, child)
        if row is None:
            return {"ok": False, "error": f"No child session {child!r} of this session."}
        sid = row["id"]
        history = self._history_of(sid)
        payload = child_payload(row, self.svc.runner_status(sid), self.in_flight(sid))
        return {
            "ok": True, "session_id": sid, "name": payload["name"], "status": payload["status"],
            "archived": payload["archived"], "branch": payload["branch"], "model": payload["model"],
            "report": last_reply(history), "messages": len(history),
            "tail": transcript_tail(history),
        }

    def _history_of(self, sid: str) -> List[dict]:
        from .sessions import load_transcript, rematerialize_driver_messages
        runner = self.svc.get_runner(sid)
        live = getattr(runner, "_history", None) if runner is not None else None
        if isinstance(live, list):
            return list(live)
        if self.svc.state_dir is None:
            return []
        state_dir = self.svc.state_dir()
        history = rematerialize_driver_messages(load_transcript(state_dir, sid))
        if not history:
            from .chat_archive import pruned_transcript_view
            history = rematerialize_driver_messages(pruned_transcript_view(state_dir, sid))
        return history

    def _live_status(self, sid: str, nest: dict) -> str:
        with self._lock:
            flying = sid in self._in_flight
        return live_status(nest.get("status", ""), self.svc.runner_status(sid), flying)

    def children(self, parent_id: str) -> List[dict]:
        rows = self.svc.sessions.children_of(parent_id)
        rows.sort(key=lambda r: r.get("created") or 0)
        with self._lock:
            flying = set(self._in_flight)
        return [child_payload(r, self.svc.runner_status(r.get("id", "")), r.get("id") in flying)
                for r in rows]

    def in_flight(self, sid: str) -> bool:
        with self._lock:
            return sid in self._in_flight

    # -- turn hooks ----------------------------------------------------

    def _begin(self, sid: str, message: str, *, driver: str, resume: bool = False) -> None:
        with self._lock:
            self._tokens += 1
            token = self._tokens
            self._parent_driven[sid] = True
            self._begun.add(sid)
            self._in_flight[sid] = token
        if self.svc.sessions.nest_of(sid) is not None:
            self.svc.sessions.update_nest(sid, status="working", updated=time.time())
        self.svc.run_turn(sid, message, resume=resume, driver=driver, token=token)

    def _settle(self, sid: str) -> bool:
        """End the bookkeeping of the current turn. Returns parent_driven."""
        with self._lock:
            self._in_flight.pop(sid, None)
            return self._parent_driven.pop(sid, False)

    def turn_exited(self, sid: str, token: int, outcome: str) -> None:
        """The thread of a turn that ``_begin`` started ended.

        Normally ``finalize_turn`` already called ``on_turn_end``. When it did
        not (the turn thread ended some other way), end the turn here so the
        status never stays ``working`` and the parent still gets a report.
        """
        with self._lock:
            if self._in_flight.get(sid) != token:
                return
        self.on_turn_end(sid, self.svc.get_runner(sid), outcome=outcome or "failed")

    def on_turn_end(self, sid: str, runner: Any, *, outcome: str = "") -> None:
        """Called after every turn (``finalize_turn`` and the headless driver)."""
        if not sid:
            return
        parent_driven = self._settle(sid)
        nest = self.svc.sessions.nest_of(sid)
        if nest is not None and nest.get("parent_id"):
            self._record_child_turn(sid, nest, runner, outcome=outcome, parent_driven=parent_driven)
        elif not parent_driven and self.svc.sessions.nest_parent_state(sid):
            # A turn the user drove saw every delivered note, and it resets the
            # automatic-turn budget.
            self.svc.sessions.nest_parent_state(sid, auto_wakes=0, pending_wake=False)
        if self._has_inbox(sid):
            self.deliver(sid)

    def refused(self, sid: str, error: str) -> None:
        """A turn could not start (no free session slot, busy runner, build error)."""
        parent_driven = self._settle(sid)
        nest = self.svc.sessions.nest_of(sid)
        if nest is None or not nest.get("parent_id"):
            return
        text = " ".join(str(error or "The turn did not start.").split())[:REPORT_CHARS]
        now = time.time()
        self.svc.sessions.update_nest(sid, status="failed", report=text, updated=now)
        self.svc.sessions.push_nest_note(nest["parent_id"], {
            "id": uuid.uuid4().hex, "child_id": sid, "name": nest.get("name", ""), "status": "failed",
            "report": text, "driver": "parent" if parent_driven else "user", "at": now,
            "wake": parent_driven,
        })
        bump_rev()
        self.deliver(nest["parent_id"])

    def _record_child_turn(self, sid: str, nest: dict, runner: Any, *,
                           outcome: str, parent_driven: bool) -> None:
        stopped = bool(getattr(runner, "_stop_holds_idle", False)) or outcome == "stopped"
        status = "stopped" if stopped else ("failed" if outcome == "failed" else "done")
        history = list(getattr(runner, "_history", None) or []) if runner is not None else []
        report = report_from_history(history)
        now = time.time()
        self.svc.sessions.update_nest(sid, status=status, report=report, boot_resumes=0, updated=now)
        driver = "parent" if parent_driven else "user"
        self.svc.sessions.push_nest_note(nest["parent_id"], {
            "id": uuid.uuid4().hex, "child_id": sid, "name": nest.get("name", ""), "status": status,
            "report": report, "driver": driver, "at": now,
            "wake": parent_driven and status in ("done", "failed"),
        })
        bump_rev()
        self.deliver(nest["parent_id"])

    def deliver(self, parent_id: str) -> bool:
        """Move inbox notes into an idle parent. Wake it when the rule allows.

        Each note arrives once. Notes leave the inbox only after the parent
        transcript that holds them is saved, and a note whose row is already
        in the transcript is not added again. A busy parent gets a retry.
        Returns True when a wake turn started.
        """
        sessions = self.svc.sessions
        runner = self.svc.get_runner(parent_id)
        if runner is None and self.svc.ensure_runner is not None and self._wants_wake(parent_id):
            try:
                runner = self.svc.ensure_runner(parent_id)
            except Exception as exc:
                self.svc.diag("nested.wake_runner", exc)
                return False
        if runner is None or not hasattr(runner, "_display_transcript"):
            return False
        if self.svc.runner_status(parent_id) in ("running", "attaching"):
            self._retry_later(parent_id)
            return False
        busy = getattr(runner, "_busy", None)
        if busy is None or not busy.acquire(blocking=False):
            self._retry_later(parent_id)
            return False
        appended = False
        notes: List[dict] = []
        try:
            notes, fresh, rows = self._take_fresh(parent_id, runner)
            if fresh:
                pending_events = getattr(runner, "_nest_note_events", None)
                if pending_events is None:
                    pending_events = []
                    runner._nest_note_events = pending_events
                # The next turn streams the rows to a client that shows this session.
                pending_events.extend(dict(row) for row in rows)
                appended = True
                if any(n.get("wake") for n in fresh):
                    sessions.nest_parent_state(parent_id, pending_wake=True)
        finally:
            busy.release()
        if notes:
            # Save before the drop, also when no row is new: a failed save or
            # the running turn (``take_into_turn``) put the rows in memory only.
            try:
                self.svc.persist(parent_id, runner)
            except Exception as exc:
                # The notes stay in the inbox. The rows in memory stop a second copy.
                self.svc.diag("nested.persist_parent", exc)
                return False
            if appended:
                bump_rev()
            sessions.drop_nest_notes(parent_id, [note_id(n) for n in notes])
        state = sessions.nest_parent_state(parent_id)
        siblings_working = any(
            c["status"] == "working" for c in self.children(parent_id)
        )
        last_is_user = bool(runner._history) and runner._history[-1].get("role") == "user"
        if not should_wake(
            pending_wake=bool(state.get("pending_wake")) and last_is_user,
            siblings_working=siblings_working,
            parent_idle=True,
            auto_wakes=int(state.get("auto_wakes") or 0),
            stop_held=bool(getattr(runner, "_stop_holds_idle", False)),
        ):
            return False
        sessions.nest_parent_state(
            parent_id, pending_wake=False, auto_wakes=int(state.get("auto_wakes") or 0) + 1,
        )
        self._begin(parent_id, "", driver="wake", resume=True)
        return True

    def _take_fresh(self, parent_id: str, runner: Any, *, in_turn: bool = False) -> "tuple[List[dict], List[dict], List[dict]]":
        """Put the inbox notes that ``runner`` does not hold yet into its history and transcript.

        The caller owns the runner's turn (``_busy``). Returns all inbox notes,
        the fresh notes and their transcript rows. The inbox keeps every note.
        ``in_turn`` marks rows that join a running turn: they do not start a
        turn in the transcript (a wake turn starts at its note).
        """
        notes = self.svc.sessions.peek_nest_notes(parent_id)
        seen = {row.get("note_id") for row in runner._display_transcript
                if isinstance(row, dict) and row.get("type") == "session_note"}
        fresh = [n for n in notes if note_id(n) not in seen]
        if not fresh:
            return notes, [], []
        history = runner._history
        text = "\n\n".join(note_text(n) for n in fresh)
        if history and history[-1].get("role") == "user" and isinstance(history[-1].get("content"), str):
            history[-1]["content"] = history[-1]["content"].rstrip() + "\n\n" + text
        else:
            history.append({"role": "user", "content": text})
        rows = [note_display_row(n) for n in fresh]
        if in_turn:
            for row in rows:
                row["in_turn"] = True
        runner._display_transcript.extend(rows)
        return notes, fresh, rows

    def take_into_turn(self, parent_id: str, runner: Any) -> List[dict]:
        """Child reports for a parent whose turn runs. Returns the new transcript rows.

        The turn thread calls this at a step start, before the next model call,
        so the running turn reads the report. Before, a busy parent got the
        report only after its turn ended. The inbox keeps the notes: the
        turn-end ``deliver`` finds their rows, drops the notes, and starts no
        wake turn for them.
        """
        if not parent_id or runner is None or not hasattr(runner, "_display_transcript"):
            return []
        return self._take_fresh(parent_id, runner, in_turn=True)[2]

    def _retry_later(self, parent_id: str) -> None:
        """Try ``deliver`` again while the parent is busy (one thread per parent).

        The parent's own turn end delivers too. This covers a report that
        lands while that turn is closing.
        """
        if not self._has_inbox(parent_id):
            return
        with self._lock:
            if parent_id in self._retrying:
                return
            self._retrying.add(parent_id)

        def _run() -> None:
            try:
                for _ in range(RETRY_TRIES):
                    time.sleep(RETRY_SECONDS)
                    if not self._has_inbox(parent_id):
                        return
                    if self.svc.runner_status(parent_id) in ("running", "attaching"):
                        continue
                    runner = self.svc.get_runner(parent_id)
                    busy = getattr(runner, "_busy", None)
                    if busy is not None and busy.locked():
                        continue
                    with self._lock:
                        self._retrying.discard(parent_id)
                    self.deliver(parent_id)
                    return
            except Exception as exc:
                self.svc.diag("nested.deliver_retry", exc)
            finally:
                with self._lock:
                    self._retrying.discard(parent_id)

        threading.Thread(target=_run, name=f"nested-retry-{parent_id}", daemon=True).start()

    def reconcile_on_boot(self) -> List[str]:
        """A child still marked ``working`` lost its turn to a restart.

        Mark it ``stopped`` and send it one turn to continue. Returns the ids.
        The resume is counted on the row before it runs, so a resume that
        takes the app down again cannot loop over restarts: after
        ``BOOT_RESUME_LIMIT`` resumes in a row the child fails with one note.
        The pass runs some seconds after the start. A child with a turn from
        this process, or with a turn the user started, was not cut.
        """
        with self._lock:
            return self._resume_cut_children()

    def _resume_cut_children(self) -> List[str]:
        resumed, gave_up = [], False
        for row in self.svc.sessions.nested_rows():
            nest = row.get("nest") or {}
            if not nest.get("parent_id") or nest.get("status") != "working":
                continue
            sid = row["id"]
            if sid in self._begun or self.svc.runner_status(sid) == "running":
                continue
            now = time.time()
            if os.environ.get("HARNESS_NESTED_RESUME_ON_BOOT", "1") == "0":
                self.svc.sessions.update_nest(sid, status="stopped", updated=now)
                continue
            count = int(nest.get("boot_resumes") or 0)
            if count >= BOOT_RESUME_LIMIT:
                text = ("The app restarted during each of the last %d resumed turns of this "
                        "session, so it was not resumed again." % count)
                self.svc.sessions.update_nest(sid, status="failed", report=text, updated=now)
                self.svc.sessions.push_nest_note(nest["parent_id"], {
                    "id": uuid.uuid4().hex, "child_id": sid, "name": nest.get("name", ""),
                    "status": "failed", "report": text, "driver": "parent", "at": now,
                    "wake": False,
                })
                gave_up = True
                continue
            self.svc.sessions.update_nest(sid, status="stopped", boot_resumes=count + 1, updated=now)
            self._begin(sid, "The app restarted during your last turn. Continue the task "
                             "from where you stopped.", driver="parent")
            resumed.append(sid)
        if resumed or gave_up:
            bump_rev()
        return resumed

    # -- helpers -------------------------------------------------------

    def _has_inbox(self, sid: str) -> bool:
        return any(r.get("id") == sid and r.get("nest_inbox") for r in self.svc.sessions.nested_rows())

    def _wants_wake(self, parent_id: str) -> bool:
        row = next((r for r in self.svc.sessions.rows() if r.get("id") == parent_id), None)
        if row is None:
            return False
        pending = any(n.get("wake") for n in row.get("nest_inbox") or [])
        if not pending:
            return False
        return not any(c["status"] == "working" for c in self.children(parent_id))

    def _child_row(self, parent: Any, child: str) -> Optional[dict]:
        parent_id = getattr(parent, "harness_session_id", "") or ""
        key = (child or "").strip()
        for row in self.svc.sessions.children_of(parent_id):
            if row.get("id") == key or (row.get("nest") or {}).get("name") == key:
                return row
        return None

    def _link_todo(self, parent: Any, todo: str, sid: str, name: str) -> Optional[dict]:
        link = getattr(parent, "link_todo_session", None)
        if not callable(link):
            return None
        try:
            return link(todo, sid, name)
        except Exception as exc:
            self.svc.diag("nested.link_todo", exc)
            return None


def with_live_status(rows: Any) -> Any:
    """Put the live child status into session list rows (``nest.status``).

    The stored status can say ``working`` after its turn died. The rail reads
    this list, so it must get the same status as the plan chips.
    """
    sup = _supervisor
    if sup is None or not isinstance(rows, list):
        return rows
    for row in rows:
        nest = row.get("nest") if isinstance(row, dict) else None
        if not isinstance(nest, dict) or not nest.get("parent_id"):
            continue
        sid = row.get("id", "")
        try:
            status = live_status(nest.get("status", ""), sup.svc.runner_status(sid), sup.in_flight(sid))
        except Exception:
            continue
        row["nest"] = {**nest, "status": status}
    return rows


def active_child_tree() -> str:
    """The worktree of the active session when it is a nested session, or "".

    The view stays on the parent project while a child is open, so the
    workspace read adds the child's own repo and branch from this path.
    """
    sup = _supervisor
    if sup is None:
        return ""
    sid = getattr(sup.svc.sessions, "active", None) or ""
    if not sid:
        return ""
    row = next((r for r in sup.svc.sessions.nested_rows() if r.get("id") == sid), None)
    if not row or not (row.get("nest") or {}).get("parent_id"):
        return ""
    return run_repo(row)


def take_reports_into_turn(session: Any) -> List[dict]:
    """``NestedSupervisor.take_into_turn`` for the running turn of ``session``. Never raises."""
    sup = _supervisor
    sid = getattr(session, "harness_session_id", "") or ""
    if sup is None or not sid:
        return []
    try:
        return sup.take_into_turn(sid, session)
    except Exception as exc:
        sup.svc.diag("nested.take_into_turn", exc)
        return []


def deliver_when_ready(session_id: str, get_runner: Callable[[str], Any]) -> None:
    """After a view switch: deliver waiting notes once the runner is built."""
    sup = _supervisor
    if sup is None:
        return
    rows = [r for r in sup.svc.sessions.nested_rows() if r.get("id") == session_id]
    if not rows or not rows[0].get("nest_inbox"):
        return

    def _run() -> None:
        runner = get_runner(session_id)
        wait = getattr(runner, "ensure_ready", None)
        if callable(wait) and not hasattr(runner, "_display_transcript"):
            try:
                wait(timeout=120.0)
            except Exception:
                return
        try:
            sup.deliver(session_id)
        except Exception as exc:
            sup.svc.diag("nested.deliver_after_switch", exc)

    threading.Thread(target=_run, name=f"nested-deliver-{session_id}", daemon=True).start()


def lock_worktree(path: str, reason: str) -> None:
    """Keep worktree cleanup away from a child's tree."""
    try:
        run_git(["git", "-C", path, "worktree", "lock", "--reason", reason, path],
                       capture_output=True, text=True, timeout=10)
    except Exception:
        pass


def _git_out(cwd: str, *args: str) -> tuple:
    try:
        proc = run_git(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=30)
    except Exception as exc:
        return 1, "", str(exc)
    return proc.returncode, proc.stdout.rstrip("\n"), proc.stderr.strip()  # A folder name can end in a space.


def branch_state(root: str, worktree: str, branch: str) -> dict:
    """What a child worktree holds that the project HEAD does not.

    ``ahead`` counts commits on ``branch`` that the project HEAD lacks.
    ``dirty`` is True for tracked changes or untracked files (not ignored
    files, not the CodeGraph index: its ``.codegraph/.gitignore`` ignores all
    but itself, so git lists that one file in every child). ``error`` is set
    when git cannot answer.
    """
    state: dict = {"ahead": 0, "dirty": False, "error": ""}
    if branch:
        rc, out, err = _git_out(root, "rev-list", "--count", f"HEAD..refs/heads/{branch}")
        if rc != 0:
            state["error"] = err or "git rev-list failed"
            return state
        state["ahead"] = int(out or 0)
    rc, out, err = _git_out(worktree, "status", "--porcelain", "--", ".", ":(exclude).codegraph")
    if rc != 0:
        state["error"] = err or "git status failed"
        return state
    state["dirty"] = bool(out)
    return state


def state_reason(state: dict) -> str:
    """Why a worktree stays after archive, or "" when it can go."""
    if state.get("error"):
        return f"git could not check the branch: {state['error'][:200]}"
    parts = []
    ahead = int(state.get("ahead") or 0)
    if ahead:
        parts.append(f"{ahead} commit{'s' if ahead != 1 else ''} that the parent branch does not have")
    if state.get("dirty"):
        parts.append("uncommitted changes")
    return ("The worktree has " + " and ".join(parts) + ".") if parts else ""


def release_worktree(root: str, path: str) -> str:
    """Unlock and remove a child worktree. Returns "" or the git error.

    The caller checked that no commit or change is lost. Ignored files (the
    CodeGraph seed, caches) go with the worktree.
    """
    _git_out(root, "worktree", "unlock", path)
    try:
        from .worktrees import reap_worktree_processes
        reap_worktree_processes(path)
    except Exception:
        pass
    rc, out, err = _git_out(root, "worktree", "remove", "--force", path)
    if rc != 0:
        lock_worktree(path, "Marionette nested session")
        return (err or out or "git worktree remove failed")[:300]
    return ""


_CODEGRAPH_SEED = ("codegraph.db", "config.json", ".gitignore")


def seed_codegraph(project: str, worktree: str) -> bool:
    """Copy the project's CodeGraph index into a new child worktree.

    Without it, the first CodeGraph read in the child (a switch to it, or its
    first turn) runs a full ``codegraph init --index`` of the worktree. The
    index keys files by path and content hash, so the copy needs only an
    incremental pass for the files the child changes. The directory time is set
    to 0 so the first staleness check runs that pass once. Clone copies on
    APFS cost no disk space. Returns False when the project has no index.
    """
    src = os.path.join(project, ".codegraph")
    if not os.path.isfile(os.path.join(src, "codegraph.db")):
        return False
    dst = os.path.join(worktree, ".codegraph")
    try:
        os.makedirs(dst, exist_ok=True)
        for name in _CODEGRAPH_SEED:
            path = os.path.join(src, name)
            if not os.path.isfile(path):
                continue
            target = os.path.join(dst, name)
            cloned = sys.platform == "darwin" and subprocess.run(
                ["cp", "-c", path, target], capture_output=True, timeout=30).returncode == 0
            if not cloned:
                shutil.copy2(path, target)
        os.utime(dst, (0, 0))
        return True
    except Exception:
        return False


_supervisor: Optional[NestedSupervisor] = None


def set_supervisor(supervisor: Optional[NestedSupervisor]) -> None:
    global _supervisor
    _supervisor = supervisor


def supervisor() -> Optional[NestedSupervisor]:
    return _supervisor
