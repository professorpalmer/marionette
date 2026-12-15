from __future__ import annotations

"""Session-owned nested todos — OMP phased tree, Marionette persistence.

Steal the oh-my-pi contract (phases + incremental ops + one in-progress +
next-actionable reminder). Do not clone the TUI. The transcript last-wins
snapshot and a session sidecar are the durable unit.
"""

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .paths import resolve_workspace_path

TODO_STATUSES = ("pending", "in_progress", "completed", "abandoned", "blocked")
TODO_OPS = ("init", "advance", "start", "done", "rm", "drop", "block", "unblock", "append", "view")
DEFAULT_INIT_PHASE = "Tasks"
TODO_FILENAME = "session_todos.json"
COLLAPSED_OPEN_CAP = 5
COLLAPSED_CLOSED_CONTEXT = 2
TODO_LANDING_MIN_TOKEN_OVERLAP = 3
TODO_VERIFICATION_MIN_TOKEN_OVERLAP = 1
_VERIFY_SIGNAL_TOKENS = frozenset({
    "test",
    "tests",
    "lint",
    "typecheck",
    "build",
    "ci",
    "vitest",
    "pytest",
    "playwright",
    "tsc",
    "eslint",
    "unit",
    "integration",
    "e2e",
})
_VERIFY_COMMAND_RE = re.compile(
    r"(?:"
    r"\bnpm(?:\s+run)?\s+(?:test|lint|typecheck|build|ci)\b|"
    r"\b(?:pnpm|yarn|bun)(?:\s+run)?\s+(?:test|lint|typecheck|build|ci)\b|"
    r"\bnpx\s+(?:tsx\s+--test|vitest|tsc|eslint|playwright)\b|"
    # pytest/vitest only as the program of a command (not "pip install pytest").
    r"(?:^|[;&|(]|\b(?:uv|poetry|pipenv|pdm|hatch|rye)\s+run)\s*(?:\w+=\S*\s+)*"
    r"(?:\S*/)?(?:pytest|vitest)\b|"
    r"\btsc\s+--noEmit\b|"
    r"\bpython(?:\d+(?:\.\d+)*)?\s+-m\s+pytest\b|"
    r"\bnode\s+scripts/tests/run\.mjs\b"
    r")",
    re.IGNORECASE,
)
_LANDING_GENERIC_TOKENS = frozenset({
    "implement",
    "explore",
    "audit",
    "review",
    "architect",
    "worker",
    "swarm",
    "plan",
    "agentic",
    "analysis",
    "parallel",
    "wave",
    "coder",
    "create",
    "add",
    "edit",
    "file",
    "files",
    "src",
    "lib",
    "ts",
    "tsx",
    "js",
    "jsx",
    "test",
    "tests",
    "spec",
    "only",
    "other",
    "with",
    "from",
    "the",
    "and",
    "for",
    "via",
    "using",
    "new",
    "plus",
    "slice",
    "this",
    "that",
    "into",
    "onto",
    "than",
    "then",
    "also",
    "just",
    "more",
    "some",
    "each",
    "both",
})


@dataclass
class TodoItem:
    content: str
    status: str = "pending"
    blocker: Optional[str] = None
    # Nested session that owns this step (child session id and short name).
    session: Optional[str] = None
    session_name: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"content": self.content, "status": self.status}
        if self.blocker:
            out["blocker"] = self.blocker
        if self.session:
            out["session"] = self.session
            out["session_name"] = self.session_name or ""
        return out


@dataclass
class TodoPhase:
    name: str
    tasks: List[TodoItem] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "tasks": [task.to_dict() for task in self.tasks]}

    def progress(self) -> Tuple[int, int]:
        done = sum(1 for task in self.tasks if task.status in ("completed", "abandoned"))
        return done, len(self.tasks)


def phases_to_dicts(phases: Sequence[TodoPhase]) -> List[Dict[str, Any]]:
    return [phase.to_dict() for phase in phases]


def clone_item(task: TodoItem) -> TodoItem:
    return TodoItem(content=task.content, status=task.status, blocker=task.blocker,
                    session=task.session, session_name=task.session_name)


def clone_phases(phases: Sequence[TodoPhase]) -> List[TodoPhase]:
    return [
        TodoPhase(name=phase.name, tasks=[clone_item(task) for task in phase.tasks])
        for phase in phases
    ]


def is_todo_phase(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if not isinstance(value.get("name"), str) or not isinstance(value.get("tasks"), list):
        return False
    for task in value["tasks"]:
        if not isinstance(task, dict) or not isinstance(task.get("content"), str):
            return False
        if task.get("status") not in TODO_STATUSES:
            return False
    return True


def phases_from_raw(raw: Any) -> List[TodoPhase]:
    if not isinstance(raw, list):
        return []
    phases: List[TodoPhase] = []
    for entry in raw:
        if not is_todo_phase(entry):
            continue
        tasks = [
            TodoItem(
                content=str(task.get("content") or ""),
                status=str(task.get("status") or "pending"),
                blocker=(str(task["blocker"]).strip() or None) if task.get("blocker") else None,
                session=str(task["session"]) if task.get("session") else None,
                session_name=str(task.get("session_name") or "") or None,
            )
            for task in entry["tasks"]
        ]
        phases.append(TodoPhase(name=str(entry["name"]), tasks=tasks))
    return phases


def find_task_by_content(
    phases: Sequence[TodoPhase], content: str
) -> Optional[Tuple[TodoItem, TodoPhase]]:
    for phase in phases:
        for task in phase.tasks:
            if task.content == content:
                return task, phase
    return None


def find_phase_by_name(phases: Sequence[TodoPhase], name: str) -> Optional[TodoPhase]:
    for phase in phases:
        if phase.name == name:
            return phase
    return None


def link_task_session(
    phases: Sequence[TodoPhase], content: str, session_id: str, name: str,
) -> Optional[TodoItem]:
    """Link one step to a nested session: the named step, else the step in progress."""
    target: Optional[TodoItem] = None
    wanted = (content or "").strip()
    if wanted:
        hit = find_task_by_content(phases, wanted)
        if hit is None:
            needle = normalize_for_todo_match(wanted)
            matches = [
                task for phase in phases for task in phase.tasks
                if needle and needle in normalize_for_todo_match(task.content)
            ]
            target = matches[0] if len(matches) == 1 else None
        else:
            target = hit[0]
    if target is None and not wanted:
        target = next(
            (task for phase in phases for task in phase.tasks if task.status == "in_progress"),
            None,
        )
    if target is not None:
        target.session = session_id
        target.session_name = name
    return target


def next_actionable_task(phases: Sequence[TodoPhase]) -> Optional[TodoItem]:
    first_pending: Optional[TodoItem] = None
    for phase in phases:
        for task in phase.tasks:
            if task.status == "in_progress":
                return task
            if first_pending is None and task.status == "pending":
                first_pending = task
    return first_pending


def normalize_in_progress(phases: List[TodoPhase]) -> None:
    ordered = [task for phase in phases for task in phase.tasks]
    if not ordered:
        return
    in_progress = [task for task in ordered if task.status == "in_progress"]
    for extra in in_progress[1:]:
        extra.status = "pending"
    if in_progress:
        return
    for task in ordered:
        if task.status == "pending":
            task.status = "in_progress"
            return


def infer_todo_op(args: Dict[str, Any], has_existing: bool) -> Optional[str]:
    if isinstance(args.get("list"), list) and args["list"]:
        return "init"
    items = args.get("items")
    if isinstance(items, list) and items:
        phase = args.get("phase")
        if isinstance(phase, str) and phase.strip():
            return "append"
        if not has_existing:
            return "init"
    return None


def resolve_todo_params(raw: Any, has_existing: bool) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(raw, dict):
        return None, "todo arguments must be an object"
    args = dict(raw)
    if "op" not in args and "list" not in args and isinstance(args.get("init"), list):
        args["op"] = "init"
        args["list"] = args.pop("init")
    op = str(args.get("op") or "").strip().lower()
    if not op:
        inferred = infer_todo_op(args, has_existing)
        if inferred:
            op = inferred
            args["op"] = inferred
    if op not in TODO_OPS:
        return None, "todo requires op: init|advance|start|done|rm|drop|block|unblock|append|view"
    return args, ""


def _string_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            out.append(text)
    return out


def _init_list_entries(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_list = entry.get("list")
    if isinstance(raw_list, list) and raw_list:
        parsed: List[Dict[str, Any]] = []
        for row in raw_list:
            if not isinstance(row, dict):
                continue
            phase = str(row.get("phase") or row.get("name") or "").strip()
            items = _string_list(row.get("items") or row.get("tasks"))
            if phase and items:
                parsed.append({"phase": phase, "items": items})
        return parsed
    items = _string_list(entry.get("items"))
    if items:
        phase = str(entry.get("phase") or DEFAULT_INIT_PHASE).strip() or DEFAULT_INIT_PHASE
        return [{"phase": phase, "items": items}]
    return []


def init_phases(entry: Dict[str, Any], errors: List[str]) -> List[TodoPhase]:
    listing = _init_list_entries(entry)
    if not listing:
        errors.append("Missing list for init operation")
        return []
    seen_phases: set[str] = set()
    seen_tasks: set[str] = set()
    for row in listing:
        if row["phase"] in seen_phases:
            errors.append('Duplicate phase "%s" in init list' % row["phase"])
        seen_phases.add(row["phase"])
        for content in row["items"]:
            if content in seen_tasks:
                errors.append('Duplicate task "%s" in init list' % content)
            seen_tasks.add(content)
    if errors:
        return []
    return [
        TodoPhase(
            name=row["phase"],
            tasks=[TodoItem(content=content) for content in row["items"]],
        )
        for row in listing
    ]


def _resolve_task(
    phases: Sequence[TodoPhase], content: Optional[str], errors: List[str]
) -> Optional[Tuple[TodoItem, TodoPhase]]:
    if not content:
        errors.append("Missing task content")
        return None
    hit = find_task_by_content(phases, content)
    if hit is None:
        if content.startswith("task-") and content[5:].isdigit():
            errors.append(
                'Task "%s" not found. Tasks are referenced by content, not by IDs — '
                "pass the task's full text from the previous result." % content
            )
        else:
            total = sum(len(phase.tasks) for phase in phases)
            hint = " (todo list is empty — was it replaced or not yet created?)" if total == 0 else ""
            errors.append('Task "%s" not found%s' % (content, hint))
    return hit


def _resolve_phase(
    phases: Sequence[TodoPhase], name: Optional[str], errors: List[str]
) -> Optional[TodoPhase]:
    if not name:
        errors.append("Missing phase name")
        return None
    phase = find_phase_by_name(phases, name)
    if phase is None:
        errors.append('Phase "%s" not found' % name)
    return phase


def _task_targets(
    phases: Sequence[TodoPhase], entry: Dict[str, Any], errors: List[str]
) -> List[TodoItem]:
    task = str(entry.get("task") or "").strip()
    phase_name = str(entry.get("phase") or "").strip()
    if task:
        hit = _resolve_task(phases, task, errors)
        return [hit[0]] if hit else []
    if phase_name:
        phase = _resolve_phase(phases, phase_name, errors)
        return list(phase.tasks) if phase else []
    return [task for phase in phases for task in phase.tasks]


def append_items(phases: List[TodoPhase], entry: Dict[str, Any], errors: List[str]) -> List[TodoPhase]:
    phase_name = str(entry.get("phase") or "").strip()
    items = _string_list(entry.get("items"))
    if not phase_name:
        errors.append("Missing phase name for append operation")
        return phases
    if not items:
        errors.append("Missing items for append operation")
        return phases
    seen: set[str] = set()
    duplicate = False
    for content in items:
        if content in seen or find_task_by_content(phases, content):
            errors.append('Task "%s" already exists' % content)
            duplicate = True
        seen.add(content)
    if duplicate:
        return phases
    phase = find_phase_by_name(phases, phase_name)
    if phase is None:
        phase = TodoPhase(name=phase_name, tasks=[])
        phases.append(phase)
    for content in items:
        phase.tasks.append(TodoItem(content=content))
    return phases


def remove_tasks(phases: List[TodoPhase], entry: Dict[str, Any], errors: List[str]) -> List[TodoPhase]:
    task = str(entry.get("task") or "").strip()
    phase_name = str(entry.get("phase") or "").strip()
    if task:
        hit = _resolve_task(phases, task, errors)
        if not hit:
            return phases
        item, phase = hit
        phase.tasks = [candidate for candidate in phase.tasks if candidate is not item]
        return phases
    if phase_name:
        phase = _resolve_phase(phases, phase_name, errors)
        if not phase:
            return phases
        phase.tasks = []
        return phases
    for phase in phases:
        phase.tasks = []
    return phases


def apply_entry(phases: List[TodoPhase], entry: Dict[str, Any], errors: List[str]) -> List[TodoPhase]:
    op = str(entry.get("op") or "").strip().lower()
    if op == "init":
        fresh = init_phases(entry, errors)
        # A new plan keeps each nested-session link on a step with the same text.
        links = {t.content: t for p in phases for t in p.tasks if t.session}
        for phase in fresh:
            for task in phase.tasks:
                old = links.get(task.content)
                if old is not None:
                    task.session, task.session_name = old.session, old.session_name
        return fresh
    if op == "start":
        hit = _resolve_task(phases, str(entry.get("task") or "").strip(), errors)
        if not hit:
            return phases
        target, _phase = hit
        for phase in phases:
            for candidate in phase.tasks:
                if candidate.status == "in_progress" and candidate is not target:
                    candidate.status = "pending"
        target.status = "in_progress"
        return phases
    if op == "advance":
        # Complete the step in progress. normalize_in_progress then starts the
        # next pending step. With no step in progress the list stays as it is,
        # so a repeated advance at the end of the work is not an error.
        for phase in phases:
            for candidate in phase.tasks:
                if candidate.status == "in_progress":
                    candidate.status = "completed"
        return phases
    if op == "done":
        for task in _task_targets(phases, entry, errors):
            task.status = "completed"
        return phases
    if op == "drop":
        for task in _task_targets(phases, entry, errors):
            task.status = "abandoned"
        return phases
    if op == "block":
        if not str(entry.get("task") or "").strip() and not str(entry.get("phase") or "").strip():
            errors.append("block requires a task or phase target")
            return phases
        reason = str(entry.get("reason") or "").replace("\n", " ")
        reason = " ".join(reason.split()).strip() or None
        for task in _task_targets(phases, entry, errors):
            if task.status not in ("pending", "in_progress", "blocked"):
                continue
            task.status = "blocked"
            task.blocker = reason
        return phases
    if op == "unblock":
        if not str(entry.get("task") or "").strip() and not str(entry.get("phase") or "").strip():
            errors.append("unblock requires a task or phase target")
            return phases
        for task in _task_targets(phases, entry, errors):
            if task.status == "blocked":
                task.status = "pending"
                task.blocker = None
        return phases
    if op == "rm":
        return remove_tasks(phases, entry, errors)
    if op == "append":
        return append_items(phases, entry, errors)
    if op == "view":
        return phases
    errors.append("unknown todo op: %s" % op)
    return phases


def apply_todo_op(
    current: Sequence[TodoPhase],
    raw: Any,
) -> Tuple[List[TodoPhase], List[str], str]:
    """Apply one op. Returns (phases, errors, resolved_op)."""
    params, err = resolve_todo_params(raw, bool(current))
    if params is None:
        return clone_phases(current), [err], ""
    next_phases = clone_phases(current)
    errors: List[str] = []
    next_phases = apply_entry(next_phases, params, errors)
    if errors:
        return clone_phases(current), errors, str(params.get("op") or "")
    normalize_in_progress(next_phases)
    return next_phases, [], str(params.get("op") or "")


def _is_closed(status: str) -> bool:
    return status in ("completed", "abandoned")


def _collapse_tasks(tasks: Sequence[TodoItem]) -> Tuple[List[TodoItem], int]:
    closed = [task for task in tasks if _is_closed(task.status)]
    open_tasks = [task for task in tasks if not _is_closed(task.status)]
    lead = closed[-COLLAPSED_CLOSED_CONTEXT:]
    if len(open_tasks) <= COLLAPSED_OPEN_CAP:
        shown = lead + list(open_tasks)
        hidden = len(tasks) - len(shown)
        return shown, hidden
    shown = lead + list(open_tasks[:COLLAPSED_OPEN_CAP])
    hidden = len(tasks) - len(shown)
    return shown, hidden


def format_todo_tree(phases: Sequence[TodoPhase], *, collapsed: bool = True) -> str:
    if not phases:
        return "TODO (empty)"
    total_done = 0
    total = 0
    lines = []
    for index, phase in enumerate(phases, start=1):
        done, count = phase.progress()
        total_done += done
        total += count
        roman = _to_roman(index)
        lines.append("%s. %s · %d/%d" % (roman, phase.name, done, count))
        visible, hidden = _collapse_tasks(phase.tasks) if collapsed else (list(phase.tasks), 0)
        for task in visible:
            mark = {
                "completed": "[x]",
                "abandoned": "[-]",
                "in_progress": "[>]",
                "blocked": "[!]",
            }.get(task.status, "[ ]")
            extra = " — %s" % task.blocker if task.status == "blocked" and task.blocker else ""
            if task.session:
                extra += " (session %s)" % (task.session_name or task.session)
            lines.append("  %s %s%s" % (mark, task.content, extra))
        if hidden:
            lines.append("  ... %d more todo%s" % (hidden, "s" if hidden != 1 else ""))
    header = "TODO %d/%d" % (total_done, total)
    nxt = next_actionable_task(phases)
    body = "\n".join([header] + lines)
    if nxt:
        body += "\nNext: %s" % nxt.content
    return body


def _to_roman(value: int) -> str:
    table = (
        (10, "X"),
        (9, "IX"),
        (5, "V"),
        (4, "IV"),
        (1, "I"),
    )
    remaining = max(1, int(value))
    out = []
    for arabic, glyph in table:
        while remaining >= arabic:
            out.append(glyph)
            remaining -= arabic
    return "".join(out)


def snapshot_payload(phases: Sequence[TodoPhase], op: str = "") -> Dict[str, Any]:
    nxt = next_actionable_task(phases)
    return {
        "op": op or None,
        "phases": phases_to_dicts(phases),
        "storage": "session",
        "next": nxt.content if nxt else None,
    }


class SessionTodoStore:
    """Load/save todo JSON under a harness state_dir, keyed by conversation id.

    One file is shared across sessions in the same home. Unscoped ``phases``
    (legacy) are never attached to a real session id — that leaked beyblade
    todos into marionette conversations.
    """

    def __init__(self, state_dir: str) -> None:
        self.state_dir = state_dir or ""
        self.path = os.path.join(self.state_dir, TODO_FILENAME) if self.state_dir else ""

    def _read_raw(self) -> dict:
        if not self.path or not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write_raw(self, payload: dict) -> None:
        if not self.path or not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="session_todos.", dir=self.state_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _sealed_path(self, sid: str) -> str:
        from .session_files import sealed_data_path, sealed_owner

        if not sid or not self.state_dir or not sealed_owner(sid):
            return ""
        return sealed_data_path(sid, TODO_FILENAME)

    def load(self, session_id: str = "") -> List[TodoPhase]:
        sid = (session_id or "").strip()
        sealed_path = self._sealed_path(sid)
        if sealed_path:
            # A sealed session keeps its list in its own sealed file. A locked
            # seal raises here; an unreadable file is an empty list, as for plain.
            from .session_files import read_json

            try:
                return phases_from_raw(read_json(sealed_path, sid, "todos"))
            except (OSError, ValueError):
                return []
        raw = self._read_raw()
        sessions = raw.get("sessions")
        if sid:
            if not isinstance(sessions, dict):
                return []
            bucket = sessions.get(sid)
            if isinstance(bucket, dict):
                return phases_from_raw(bucket.get("phases"))
            return phases_from_raw(bucket)
        if isinstance(sessions, dict) and sessions:
            return []
        return phases_from_raw(raw.get("phases"))

    def save(self, phases: Sequence[TodoPhase], session_id: str = "") -> None:
        sid = (session_id or "").strip()
        sealed_path = self._sealed_path(sid)
        if sealed_path:
            from .session_files import write_json

            write_json(sealed_path, phases_to_dicts(phases), sid, "todos")
            return
        if sid:
            raw = self._read_raw()
            sessions = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
            sessions[sid] = {"phases": phases_to_dicts(phases)}
            self._write_raw({"sessions": sessions})
            return
        self._write_raw({"phases": phases_to_dicts(phases)})


DEFAULT_TODO_MARKDOWN = "TODO.md"

STATUS_TO_MARKER = {
    "pending": " ",
    "in_progress": "/",
    "completed": "x",
    "abandoned": "-",
    "blocked": "!",
}

MARKER_TO_STATUS = {
    " ": "pending",
    "": "pending",
    "x": "completed",
    "X": "completed",
    "/": "in_progress",
    ">": "in_progress",
    "-": "abandoned",
    "~": "abandoned",
    "!": "blocked",
}

TODO_SLASH_USAGE = (
    "Usage: /todo <verb> [args]\n"
    "  /todo                              Show current todos\n"
    "  /todo copy                         Print todos as Markdown\n"
    "  /todo export [<path>]              Write todos to file (default: TODO.md)\n"
    "  /todo import [<path>]              Replace todos from file (default: TODO.md)\n"
    "  /todo clear                        Clear the session checklist\n"
    "  /todo append [<phase>] <task...>   Append a task\n"
    "  /todo start  <task>                Mark task in_progress (fuzzy match)\n"
    "  /todo done   [<task|phase>]        Mark task/phase/all completed\n"
    "  /todo drop   [<task|phase>]        Mark task/phase/all abandoned\n"
    "  /todo rm     [<task|phase>]        Remove task/phase/all\n"
    "  /todo block  <task> [-- reason]    Block a task\n"
    "  /todo unblock <task>               Unblock a task"
)


def normalize_for_todo_match(value: str) -> str:
    chars: List[str] = []
    for ch in (value or "").lower():
        if ch.isalnum():
            chars.append(ch)
        elif chars and chars[-1] != " ":
            chars.append(" ")
    return "".join(chars).strip()


def _stem_todo_token(token: str) -> str:
    if token.endswith("lists") and len(token) > 6:
        return token[:-5]
    if token.endswith("ing") and len(token) > 5:
        return token[:-3]
    if token.endswith("ed") and len(token) > 4:
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss") and len(token) > 4:
        return token[:-1]
    return token


def distinctive_todo_tokens(value: str) -> set:
    tokens = set()
    for raw in normalize_for_todo_match(value).split():
        if raw in _LANDING_GENERIC_TOKENS:
            continue
        if len(raw) < 3 and not any(ch.isdigit() for ch in raw):
            continue
        tokens.add(_stem_todo_token(raw))
    return tokens


def _tokens_overlap(left: set, right: set) -> int:
    score = 0
    used_right = set()
    for token in sorted(left):
        for candidate in sorted(right):
            if candidate in used_right:
                continue
            if token == candidate:
                score += 1
                used_right.add(candidate)
                break
            if (
                len(token) >= 4
                and len(candidate) >= 4
                and (token.startswith(candidate) or candidate.startswith(token))
            ):
                score += 1
                used_right.add(candidate)
                break
    return score


def _missing_required_surface(todo_tokens: set, job_tokens: set) -> bool:
    if ("ui" in todo_tokens or "ux" in todo_tokens) and not (
        "ui" in job_tokens or "ux" in job_tokens
    ):
        return True
    if "server" in todo_tokens and "action" in todo_tokens:
        if not ("server" in job_tokens and "action" in job_tokens):
            return True
    return False


def _is_validate_gate(content: str) -> bool:
    return (content or "").strip().lower().startswith("validate")


def landing_token_score(
    content: str, phase_name: str, descriptions: Sequence[str]
) -> int:
    if _is_validate_gate(content):
        return 0
    todo_tokens = distinctive_todo_tokens(content) | distinctive_todo_tokens(phase_name)
    if not todo_tokens:
        return 0
    job_tokens: set = set()
    for desc in descriptions:
        job_tokens |= distinctive_todo_tokens(desc)
    if not job_tokens:
        return 0
    if _missing_required_surface(todo_tokens, job_tokens):
        return 0
    return _tokens_overlap(todo_tokens, job_tokens)


def distinctive_verify_tokens(value: str) -> set:
    tokens = set()
    for raw in normalize_for_todo_match(value).split():
        stemmed = _stem_todo_token(raw)
        if raw in _VERIFY_SIGNAL_TOKENS or stemmed in _VERIFY_SIGNAL_TOKENS:
            tokens.add(stemmed if stemmed in _VERIFY_SIGNAL_TOKENS else raw)
            continue
        if raw in _LANDING_GENERIC_TOKENS:
            continue
        if len(raw) < 3 and not any(ch.isdigit() for ch in raw):
            continue
        tokens.add(stemmed)
    return tokens


def verification_token_score(
    content: str, phase_name: str, descriptions: Sequence[str]
) -> int:
    if not _is_validate_gate(content):
        return 0
    todo_tokens = distinctive_verify_tokens(content) | distinctive_verify_tokens(phase_name)
    if not todo_tokens:
        return 0
    job_tokens: set = set()
    for desc in descriptions:
        job_tokens |= distinctive_verify_tokens(desc)
    if not job_tokens:
        return 0
    return _tokens_overlap(todo_tokens, job_tokens)


def is_verify_command(command: str) -> bool:
    return bool(_VERIFY_COMMAND_RE.search(command or ""))


def should_fold_todo_verification(
    command: str,
    exit_code: Any = 0,
    status: str = "ok",
) -> bool:
    run_status = str(status or "").strip().lower()
    if run_status in ("success", ""):
        run_status = "ok"
    try:
        code = int(exit_code)
    except (TypeError, ValueError):
        return False
    return run_status == "ok" and code == 0 and is_verify_command(command)


def best_matching_open_todo(
    phases: Sequence[TodoPhase],
    descriptions: Sequence[str],
    score_fn=None,
    min_score: Optional[int] = None,
) -> Optional[str]:
    if score_fn is None:
        score_fn = landing_token_score
    if min_score is None:
        min_score = TODO_LANDING_MIN_TOKEN_OVERLAP
    best_score = 0
    winners: List[TodoItem] = []
    for phase in phases:
        for task in phase.tasks:
            if task.status not in ("pending", "in_progress"):
                continue
            score = score_fn(task.content, phase.name, descriptions)
            if score < min_score:
                continue
            if score > best_score:
                best_score = score
                winners = [task]
            elif score == best_score:
                winners.append(task)
    if not winners:
        return None
    if len(winners) == 1:
        return winners[0].content
    progressing = [task for task in winners if task.status == "in_progress"]
    if len(progressing) == 1:
        return progressing[0].content
    return None


def apply_successful_landing(
    phases: Sequence[TodoPhase], descriptions: Sequence[str]
) -> Tuple[List[TodoPhase], Optional[str]]:
    """Complete one uniquely matching open todo after an applied implement."""
    hit = best_matching_open_todo(phases, descriptions)
    if not hit:
        return clone_phases(phases), None
    nxt, errors, _op = apply_todo_op(phases, {"op": "done", "task": hit})
    if errors:
        return clone_phases(phases), None
    return nxt, hit


def apply_successful_verification(
    phases: Sequence[TodoPhase], descriptions: Sequence[str]
) -> Tuple[List[TodoPhase], Optional[str]]:
    """Complete one uniquely matching open validate gate after a verify command."""
    hit = best_matching_open_todo(
        phases,
        descriptions,
        score_fn=verification_token_score,
        min_score=TODO_VERIFICATION_MIN_TOKEN_OVERLAP,
    )
    if not hit:
        return clone_phases(phases), None
    nxt, errors, _op = apply_todo_op(phases, {"op": "done", "task": hit})
    if errors:
        return clone_phases(phases), None
    return nxt, hit


def should_fold_todo_landing(
    applied: bool,
    files: Sequence[str],
    failed: bool = False,
    analysis_ok: bool = False,
    error: Optional[str] = None,
) -> bool:
    if failed or analysis_ok or error:
        return False
    return bool(applied) and any(str(path).strip() for path in (files or []))


def phases_to_markdown(phases: Sequence[TodoPhase]) -> str:
    if not phases:
        return "# Todos\n"
    out: List[str] = []
    for index, phase in enumerate(phases):
        if index:
            out.append("")
        out.append("# %s" % phase.name)
        for task in phase.tasks:
            marker = STATUS_TO_MARKER.get(task.status, " ")
            blocker = ""
            if task.status == "blocked" and task.blocker:
                blocker = " <!-- blocker: %s -->" % task.blocker
            out.append("- [%s] %s%s" % (marker, task.content, blocker))
    return "%s\n" % "\n".join(out)


def markdown_to_phases(md: str) -> Tuple[List[TodoPhase], List[str]]:
    errors: List[str] = []
    phases: List[TodoPhase] = []
    current: Optional[TodoPhase] = None
    heading = re.compile(r"^#{1,6}\s+(.+?)\s*$")
    task_re = re.compile(r"^[-*+]\s*\[(.?)\]\s+(.+?)\s*$")
    blocker_re = re.compile(r"^(.*?)\s*<!--\s*blocker:\s*(.*?)\s*-->$")
    for line_num, raw in enumerate((md or "").splitlines(), start=1):
        trimmed = raw.strip()
        if not trimmed:
            continue
        heading_match = heading.match(trimmed)
        if heading_match:
            current = TodoPhase(name=heading_match.group(1).strip(), tasks=[])
            phases.append(current)
            continue
        task_match = task_re.match(trimmed)
        if task_match:
            if current is None:
                current = TodoPhase(name="Todos", tasks=[])
                phases.append(current)
            marker = task_match.group(1)
            status = MARKER_TO_STATUS.get(marker)
            if status is None:
                errors.append(
                    'Line %d: unknown status marker "[%s]" (use [ ], [x], [/], [-], [!])'
                    % (line_num, marker)
                )
                continue
            raw_content = task_match.group(2).strip()
            blocker_match = blocker_re.match(raw_content)
            if status == "blocked" and blocker_match:
                current.tasks.append(
                    TodoItem(
                        content=blocker_match.group(1).strip(),
                        status=status,
                        blocker=blocker_match.group(2).strip() or None,
                    )
                )
            else:
                current.tasks.append(TodoItem(content=raw_content, status=status))
            continue
        errors.append('Line %d: unrecognized syntax "%s"' % (line_num, trimmed))
    normalize_in_progress(phases)
    return phases, errors


def resolve_todo_markdown_path(workspace_root: str, user_path: str) -> Tuple[str, str]:
    raw = (user_path or "").strip() or DEFAULT_TODO_MARKDOWN
    return resolve_workspace_path(workspace_root, raw)


def export_todo_markdown(
    phases: Sequence[TodoPhase], workspace_root: str, user_path: str = ""
) -> Tuple[str, str]:
    abs_path, rel = resolve_todo_markdown_path(workspace_root, user_path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(abs_path, "w", encoding="utf-8") as fh:
        fh.write(phases_to_markdown(phases))
    return abs_path, rel


def import_todo_markdown(
    workspace_root: str, user_path: str = ""
) -> Tuple[List[TodoPhase], List[str], str]:
    abs_path, rel = resolve_todo_markdown_path(workspace_root, user_path)
    if not os.path.isfile(abs_path):
        return [], ['Todo markdown not found: %s' % (rel or DEFAULT_TODO_MARKDOWN)], rel
    with open(abs_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    phases, errors = markdown_to_phases(text)
    return phases, errors, rel


def find_phase_fuzzy(phases: Sequence[TodoPhase], query: str) -> Optional[TodoPhase]:
    normalized = (query or "").strip().lower()
    if not normalized:
        return None
    exact = [phase for phase in phases if phase.name.lower() == normalized]
    if len(exact) == 1:
        return exact[0]
    prefixes = [phase for phase in phases if phase.name.lower().startswith(normalized)]
    if len(prefixes) == 1:
        return prefixes[0]
    substr = [phase for phase in phases if normalized in phase.name.lower()]
    if len(substr) == 1:
        return substr[0]
    return None


def find_task_fuzzy(
    phases: Sequence[TodoPhase], query: str
) -> Optional[Tuple[TodoItem, TodoPhase]]:
    normalized = (query or "").strip().lower()
    if not normalized:
        return None
    for phase in phases:
        for task in phase.tasks:
            if task.content.lower() == normalized:
                return task, phase
    matches: List[Tuple[TodoItem, TodoPhase]] = []
    for phase in phases:
        for task in phase.tasks:
            if normalized in task.content.lower():
                matches.append((task, phase))
    if len(matches) == 1:
        return matches[0]
    active = [
        hit for hit in matches if hit[0].status in ("in_progress", "pending")
    ]
    if len(active) == 1:
        return active[0]
    return None


def _split_task_reason(rest: str) -> Tuple[str, str]:
    if " -- " in rest:
        task, reason = rest.split(" -- ", 1)
        return task.strip(), reason.strip()
    return rest.strip(), ""


@dataclass
class SlashTodoResult:
    ok: bool
    mutated: bool = False
    phases: List[TodoPhase] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    tree: str = ""
    markdown: str = ""
    notice: str = ""
    path: str = ""
    usage: str = ""

    def public_dict(self) -> Dict[str, Any]:
        payload = snapshot_payload(self.phases)
        out: Dict[str, Any] = {
            "ok": self.ok,
            "mutated": self.mutated,
            "tree": self.tree or format_todo_tree(self.phases),
            "markdown": self.markdown or phases_to_markdown(self.phases),
            "notice": self.notice,
            "todos": payload,
        }
        if self.errors:
            out["error"] = "; ".join(self.errors)
        if self.path:
            out["path"] = self.path
        if self.usage:
            out["usage"] = self.usage
        return out


def _slash_result(
    phases: Sequence[TodoPhase],
    *,
    ok: bool = True,
    mutated: bool = False,
    errors: Optional[List[str]] = None,
    notice: str = "",
    path: str = "",
    usage: str = "",
    markdown: str = "",
) -> SlashTodoResult:
    cloned = clone_phases(phases)
    return SlashTodoResult(
        ok=ok,
        mutated=mutated,
        phases=cloned,
        errors=list(errors or []),
        tree=format_todo_tree(cloned),
        markdown=markdown or phases_to_markdown(cloned),
        notice=notice,
        path=path,
        usage=usage,
    )


def _apply_or_error(
    current: Sequence[TodoPhase], raw: Dict[str, Any]
) -> SlashTodoResult:
    phases, errors, _op = apply_todo_op(current, raw)
    if errors:
        return _slash_result(current, ok=False, errors=errors)
    return _slash_result(phases, mutated=True, notice=format_todo_tree(phases))


def _slash_target_op(
    current: Sequence[TodoPhase], verb: str, rest: str
) -> SlashTodoResult:
    query = (rest or "").strip()
    payload: Dict[str, Any] = {"op": verb}
    if query:
        hit = find_task_fuzzy(current, query)
        if hit:
            payload["task"] = hit[0].content
        else:
            phase = find_phase_fuzzy(current, query)
            if phase:
                payload["phase"] = phase.name
            else:
                return _slash_result(
                    current,
                    ok=False,
                    errors=['No unique task or phase matching "%s"' % query],
                )
    return _apply_or_error(current, payload)


def handle_todo_slash_command(
    raw: str,
    current: Sequence[TodoPhase],
    workspace_root: str = "",
) -> SlashTodoResult:
    text = (raw or "").strip()
    if text.lower().startswith("/todo"):
        text = text[5:].strip()
    if not text or text.lower() in ("help", "-h", "--help"):
        return _slash_result(
            current,
            notice=format_todo_tree(current) if current else TODO_SLASH_USAGE,
            usage=TODO_SLASH_USAGE,
        )
    parts = text.split(None, 1)
    verb = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if verb in ("view", "show", "list"):
        return _slash_result(current, notice=format_todo_tree(current))
    if verb in ("clear", "dismiss"):
        return _slash_result([], mutated=bool(current), notice="Todos cleared.")
    if verb == "copy":
        md = phases_to_markdown(current)
        return _slash_result(current, markdown=md, notice=md.strip() or "No todos.")
    if verb == "export":
        if not (workspace_root or "").strip():
            return _slash_result(current, ok=False, errors=["No open workspace"])
        try:
            _abs_path, rel = export_todo_markdown(current, workspace_root, rest)
        except ValueError as exc:
            return _slash_result(current, ok=False, errors=[str(exc)])
        except OSError as exc:
            return _slash_result(current, ok=False, errors=[str(exc)])
        return _slash_result(
            current,
            notice="Wrote todos to %s" % (rel or DEFAULT_TODO_MARKDOWN),
            path=rel or DEFAULT_TODO_MARKDOWN,
        )
    if verb == "import":
        if not (workspace_root or "").strip():
            return _slash_result(current, ok=False, errors=["No open workspace"])
        try:
            phases, errors, rel = import_todo_markdown(workspace_root, rest)
        except ValueError as exc:
            return _slash_result(current, ok=False, errors=[str(exc)])
        except OSError as exc:
            return _slash_result(current, ok=False, errors=[str(exc)])
        if errors:
            return _slash_result(current, ok=False, errors=errors, path=rel)
        return _slash_result(
            phases,
            mutated=True,
            notice="Imported todos from %s" % (rel or DEFAULT_TODO_MARKDOWN),
            path=rel or DEFAULT_TODO_MARKDOWN,
        )
    if verb == "append":
        if not rest:
            return _slash_result(current, ok=False, errors=["Missing task for append"])
        tokens = rest.split()
        phase_name = current[-1].name if current else DEFAULT_INIT_PHASE
        task_text = rest
        if len(tokens) >= 2:
            phase = find_phase_fuzzy(current, tokens[0])
            phase_name = phase.name if phase is not None else tokens[0]
            task_text = " ".join(tokens[1:]).strip()
        return _apply_or_error(
            current, {"op": "append", "phase": phase_name, "items": [task_text]}
        )
    if verb == "start":
        if not rest:
            return _slash_result(current, ok=False, errors=["Missing task for start"])
        hit = find_task_fuzzy(current, rest)
        if hit is None:
            return _slash_result(
                current, ok=False, errors=['No unique task matching "%s"' % rest]
            )
        return _apply_or_error(current, {"op": "start", "task": hit[0].content})
    if verb in ("done", "drop", "rm"):
        return _slash_target_op(current, verb, rest)
    if verb == "block":
        task_q, reason = _split_task_reason(rest)
        if not task_q:
            return _slash_result(current, ok=False, errors=["Missing task for block"])
        hit = find_task_fuzzy(current, task_q)
        if hit is None:
            phase = find_phase_fuzzy(current, task_q)
            if phase is None:
                return _slash_result(
                    current, ok=False, errors=['No unique task or phase matching "%s"' % task_q]
                )
            return _apply_or_error(
                current, {"op": "block", "phase": phase.name, "reason": reason}
            )
        return _apply_or_error(
            current, {"op": "block", "task": hit[0].content, "reason": reason}
        )
    if verb == "unblock":
        if not rest:
            return _slash_result(current, ok=False, errors=["Missing task for unblock"])
        hit = find_task_fuzzy(current, rest)
        if hit is None:
            phase = find_phase_fuzzy(current, rest)
            if phase is None:
                return _slash_result(
                    current, ok=False, errors=['No unique task or phase matching "%s"' % rest]
                )
            return _apply_or_error(current, {"op": "unblock", "phase": phase.name})
        return _apply_or_error(current, {"op": "unblock", "task": hit[0].content})
    return _slash_result(
        current,
        ok=False,
        errors=["Unknown /todo verb: %s" % verb],
        usage=TODO_SLASH_USAGE,
    )
