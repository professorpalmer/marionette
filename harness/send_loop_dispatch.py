from __future__ import annotations

"""Delegate / swarm / memory action dispatch peeled from ``_send_locked_inner``.

Mechanical extractions of the remaining per-kind branches after read-only and
local tool-result assembly: ``run_swarm``, ``run_implement``, ``run_parallel``,
``route_task``, and ``memory``. Same ConvEvent shapes, same history appends,
same objective-claim / capacity-gate / assistant_done early-exit behavior.

Public orchestration stays on ``SendLoopMixin``; helpers take an explicit
``session`` plus the small counters / loop indices the kernel owns.
"""

import dataclasses
import os
import re
import subprocess
from typing import Any, Iterator, Optional

from pmharness.intent import DriverIntent

from ._exec import _puppetmaster_available, _puppetmaster_cmd
from .egress_redact import SLACK_TOKEN
from .financial_receipt import models_line
from .repo_resolve import resolve_effective_repo
from .send_loop_phases import read_stdout_thread, steer_cut_due, stream_swarm
from .swarm_run_facts import (
    build_swarm_run_facts,
    digest_line,
    normalize_execution_refs,
    render_evidence_boundary,
)
from .goal_mode import stash_turn_swarm_facts
from .local_job_metadata import local_swarm_id

DISPATCH_ACTION_KINDS: frozenset[str] = frozenset({
    "run_swarm", "run_implement", "run_parallel", "run_flow", "flow_control",
    "route_task", "memory",
})


def _cli_mode(mode: str) -> str:
    """The word of the Puppetmaster command line for a worker mode."""
    return "implement" if mode == "implement" else "analyze"


def _strict_agentic_dispatch(act) -> tuple[object, bool, str]:
    """Resolve an explicit vendor program pin or a direct provider pin without fallback."""

    requested_model = str(getattr(act, "model", "") or "").strip()
    requested_adapter = str(getattr(act, "adapter", "") or "").strip().lower()
    from harness.swarm_model_pin import (
        NATIVE_CLI_ADAPTERS, _parse_pin_provider_model, is_claude_model, native_cli_for_pin,
        resolve_worker_model_pin,
    )
    named, model = _parse_pin_provider_model(requested_model)
    if requested_adapter == "claude-code" and not named and is_claude_model(model):
        named, requested_model = requested_adapter, f"{requested_adapter}/{model}"
    native = native_cli_for_pin(requested_model)[0] if requested_model else ""
    if native:
        # A plain Claude pin names no program, so "agentic" beside it is no conflict.
        fits = ("", native) if named in NATIVE_CLI_ADAPTERS else ("", native, "agentic")
        if requested_adapter not in fits:
            return None, True, f"Native {native} model pin conflicts with the requested adapter"
        pin, error = resolve_worker_model_pin(
            requested_model, _worker_effort(act),
        )
        return pin, True, error
    if requested_adapter not in ("", "agentic"):
        if requested_model:
            return (
                None,
                True,
                (
                    f"model={requested_model!r} is an agentic worker pin and "
                    f"cannot be combined with adapter={requested_adapter!r}"
                ),
            )
        return (
            None,
            True,
            f"adapter={requested_adapter!r} is unsupported for product "
            "implement/parallel actions with no model; use adapter='agentic', or name a model",
        )
    if not requested_model:
        return None, True, ""
    from harness.swarm_model_pin import resolve_agentic_model_pin

    pin, error = resolve_agentic_model_pin(requested_model)
    return pin, True, error


def _stamp_local_job_agentic_pin(session, job_id: str, pin) -> None:
    """Persist immutable requested identity alongside the selected model."""

    if pin is None:
        return
    try:
        with session._local_jobs_lock:
            row = session._local_jobs.get(job_id)
            if not isinstance(row, dict):
                return
            row["requested_model"] = pin.requested
            row["provider"] = pin.provider
            row["routing_policy"] = pin.policy
            session._persist_local_jobs_locked()
    except Exception:
        return


def _objective_claim(session, goal: str, target_repo: str) -> str:
    """The text that stands for a running objective. One goal for two repos is two jobs."""
    home = resolve_effective_repo(session.config.repo) if session.config.repo else ""
    target = os.path.realpath(resolve_effective_repo(target_repo)) if target_repo else ""
    return goal if not target or target == os.path.realpath(home) else f"{goal} in {target}"


def _submit_local_worker(session, job_id: str, goal: str, requested_adapter: str, repo: str,
                         expects_diff: bool, pin, strict_adapter: bool, effort: str,
                         claimed_goal: str = "", **admission) -> bool:
    """Start the worker of a registered job. The row keeps how it started, for a run again after a
    crash. A refused worker never ran, so its row goes away."""
    session._keep_local_job_launch(job_id, {
        "goal": goal,
        "requested_adapter": requested_adapter or "",
        "expects_diff": bool(expects_diff),
        "pin": dataclasses.asdict(pin) if pin is not None else None,
        "strict_adapter": bool(strict_adapter),
        "reasoning_effort": effort or "",
    })
    if session._submit_swarm(
        session._run_provider_worker_background, job_id, goal, requested_adapter, repo,
        expects_diff, pin, strict_adapter, effort, claimed_goal, **admission,
    ):
        return True
    session._drop_unstarted_local_job(job_id)
    return False


def _artifact_ref(row: Any) -> dict[str, str]:
    if isinstance(row, dict):
        get = row.get
    else:
        get = lambda key, default="": getattr(row, key, default)
    return {
        "id": str(get("id", "") or "").strip(),
        "task_id": str(get("task_id", "") or "").strip(),
        "sha256": str(get("sha256", "") or "").strip(),
    }


def _artifact_job_id(row: Any) -> str:
    # Top-level job_id is store ownership. execution_ref is provenance of a
    # surfaced row and must not hide foreign-attributed evidence on this job.
    if isinstance(row, dict):
        return str(row.get("job_id") or "").strip()
    return str(getattr(row, "job_id", "") or "").strip()


def _rows_for_job(rows, job_id: str) -> list:
    """Drop rows that claim a different job — identical artifact ids may collide."""
    current = str(job_id or "").strip()
    out = []
    for row in rows or []:
        claimed = _artifact_job_id(row)
        if claimed and current and claimed != current:
            continue
        out.append(row)
    return out


def _bind_parallel_wave(session, aid, job_ids, objective: str) -> None:
    """Record accepted-child membership on the existing local-job owner."""
    register = getattr(session, "_register_parallel_wave", None)
    if not callable(register):
        return
    ids = [str(x) for x in (job_ids or []) if str(x)]
    if not ids:
        return
    try:
        register(
            f"local-wave-{aid}",
            child_job_ids=ids,
            objective=objective,
            action_id=str(aid or ""),
        )
    except Exception:
        pass


def _store_durable(store_dir: str):
    from .state import DurableState

    return DurableState(store_dir)


def _session_durable(session):
    """Resolve the DurableState-like ledger used for PM artifact listing.

    ConversationalSession.state() is the UI status string (thinking / idle /
    awaiting_swarm). The artifact store lives on the ``durable`` property.
    Tests may stub either ``durable`` or a store-bearing ``state()``.
    """
    durable = getattr(session, "durable", None)
    if durable is not None:
        if callable(durable) and not hasattr(durable, "store"):
            durable = durable()
        if hasattr(durable, "store") and hasattr(durable, "format_artifacts"):
            return durable
    state_fn = getattr(session, "state", None)
    if callable(state_fn):
        maybe = state_fn()
        if hasattr(maybe, "store") and hasattr(maybe, "format_artifacts"):
            return maybe
    raise AttributeError("session has no durable artifact store")



def _reuse_source_rows(decision) -> list[dict]:
    """Complete source evidence for reuse; compact_artifacts are not authority."""
    from harness.local_job_artifacts import is_bookkeeping_artifact

    cand = getattr(decision, "candidate", None)
    if isinstance(cand, dict):
        rows = [
            a for a in (cand.get("artifacts") or [])
            if isinstance(a, dict) and not is_bookkeeping_artifact(a)
        ]
        if rows:
            return rows
    return [
        a for a in (getattr(decision, "compact_artifacts", None) or [])
        if isinstance(a, dict)
    ]


def _reuse_findings(rows: list[dict]) -> list[dict]:
    return [
        {
            "type": a.get("type") or "finding",
            "headline": a.get("headline") or a.get("uri") or "",
            "id": a.get("id"),
            "task_id": a.get("task_id"),
            "sha256": a.get("sha256"),
        }
        for a in rows
        if isinstance(a, dict)
    ]


def _project_reused_delivery(session, decision):
    source_job_id = str(getattr(decision, "source_job_id", "") or "")
    source_rows = _reuse_source_rows(decision)
    delivered, delivery = _swarm_artifact_delivery(
        session, source_job_id, source_rows, require_store=False,
    )
    return source_job_id, source_rows, delivered, delivery


def _swarm_artifact_delivery(
    session,
    job_id: str,
    result_rows: list[dict],
    *,
    require_store: bool = True,
    durable=None,
) -> tuple[list[dict], dict]:
    """Reconcile the PM store with the result projection; never model-pull evidence.

    ``require_store=True`` (synchronous PM swarm): a missing ledger is incomplete.
    ``require_store=False`` (background / local / snapshot): a durable result
    snapshot is the accounting authority after ephemeral PM state is gone.
    """

    scoped_result = _rows_for_job(result_rows, job_id)
    expected_refs = [_artifact_ref(row) for row in scoped_result]
    canonical_rows: list[dict] = []
    store_ok = False
    try:
        if durable is None:
            durable = _session_durable(session)
        raw_rows = _rows_for_job(list(durable.store.list_artifacts(job_id)), job_id)
        store_ok = True
        if raw_rows:
            expected_refs = [_artifact_ref(row) for row in raw_rows]
            canonical_rows = _rows_for_job(
                list(durable.format_artifacts(raw_rows)), job_id,
            )
    except Exception:
        canonical_rows = []
        store_ok = False

    by_id: dict[str, dict] = {}
    anonymous_rows: list[dict] = []
    for row in [*scoped_result, *canonical_rows]:
        artifact_id = str(row.get("id") or "").strip()
        if not artifact_id:
            if row not in anonymous_rows:
                anonymous_rows.append(row)
            continue
        prior = by_id.get(artifact_id)
        by_id[artifact_id] = {**(prior or {}), **row}

    ordered: list[dict] = []
    missing: list[dict[str, str]] = []
    seen: set[str] = set()
    for ref in expected_refs:
        artifact_id = ref["id"]
        if artifact_id and artifact_id in by_id:
            row = dict(by_id[artifact_id])
            row.setdefault("task_id", ref["task_id"] or None)
            row.setdefault("sha256", ref["sha256"])
            ordered.append(row)
            seen.add(artifact_id)
        else:
            missing.append({"id": artifact_id or "unknown", "task_id": ref["task_id"]})
    for artifact_id, row in by_id.items():
        if artifact_id not in seen:
            ordered.append(row)
    ordered.extend(anonymous_rows)

    if not store_ok and require_store:
        missing.insert(0, {"id": "pm-store", "task_id": "unavailable"})
    pm_artifacts = len(expected_refs)
    artifact_missing = [row for row in missing if row.get("id") != "pm-store"]
    available = max(0, pm_artifacts - len(artifact_missing))
    store_complete = store_ok if require_store else True
    return ordered, {
        "pm_artifacts": pm_artifacts,
        "available_to_inspect": available,
        "complete": store_complete and not artifact_missing,
        "missing": missing,
    }


_RESULT_TYPES = ("finding", "risk", "decision")
# A routing choice, a passed check of a run, and the short copy of a finding.
_BOOKKEEPING_TYPES = ("routing", "verification", "gist")
_MANIFEST_CHARS = 60_000
_MANIFEST_DETAIL_CHARS = 1_200


def _row_kind(row: dict) -> str:
    return str(row.get("type") or "unknown").strip().lower()


def _row_failed(row: dict) -> bool:
    return _row_kind(row) == "verification" and bool(
        row.get("failure") or str(row.get("result") or "").strip().lower() in ("failed", "blocked", "error")
    )


def _names_source(line: str, source: str) -> bool:
    """True when the line holds this source itself: ``a.py:10`` does not name ``a.py:1``."""
    return bool(re.search(rf"(?<![\w./:-]){re.escape(source)}(?![\w/:-]|\.\w)", line))


def _manifest_row(row: dict, job_id: str, workers: dict) -> str:
    """The claim, its sources, the worker, and the address of the full record."""
    parts = [digest_line(row, job_id)]
    evidence = row.get("evidence")
    sources = [str(entry)[:200] for entry in evidence[:4]] if isinstance(evidence, (list, tuple)) else []
    more = len(evidence) - len(sources) if sources else 0
    if more or not all(_names_source(parts[0], source) for source in sources):
        parts.append(f"evidence: {'; '.join(sources)}" + (f"; and {more} more in the full record" if more else ""))
    notes = [workers.get(str(row.get("task_id")), "")]
    if str(row.get("id") or "").strip():
        notes.append(f"artifact://{job_id}/{str(row['id']).strip()}")
    if any(notes):
        parts.append(" ".join(note for note in notes if note))
    return "\n    ".join(parts)


def _render_swarm_delivery_manifest(
    job_id: str,
    rows: list[dict],
    delivery: dict,
    *,
    job_status: str = "",
) -> str:
    expected = int(delivery.get("pm_artifacts") or 0)
    available = int(delivery.get("available_to_inspect") or 0)
    findings = sum(
        1 for row in (rows or [])
        if str((row or {}).get("type") or "").strip().lower()
        in {"finding", "risk", "decision"}
    )
    lines = [
        "PM SWARM BIND:",
        f"- job_id: {job_id}",
    ]
    status = str(job_status or "").strip()
    if status:
        lines.append(f"- status: {status}")
    lines.append(f"- findings: {findings}")
    lines.extend([
        "PM SWARM ARTIFACT MANIFEST:",
        f"- PM artifacts: {expected}",
        f"- Available to inspect: {available}/{expected}",
    ])
    missing = list(delivery.get("missing") or [])
    if missing:
        lines.append("- WARNING: Synthesis continued with incomplete PM evidence.")
        for row in missing:
            lines.append(
                f"  - missing {row.get('id') or 'unknown'} task={row.get('task_id') or 'unknown'}"
            )
    shown, counted = [], {}
    for row in rows or []:
        kind = _row_kind(row)
        if kind in _BOOKKEEPING_TYPES and not _row_failed(row):
            counted[kind] = counted.get(kind, 0) + 1
        else:
            shown.append(row)
    if counted:
        lines.append("- Records with no result of their own: "
                     + ", ".join(f"{count} {kind}" for kind, count in sorted(counted.items())))
    workers = {str(row.get("task_id")): str(row["role"]) for row in rows or [] if row.get("task_id") and row.get("role")}
    reported = {str(row.get("task_id")) for row in shown if _row_kind(row) in _RESULT_TYPES}
    silent = sorted(role for task, role in workers.items() if task not in reported)
    if silent and reported:
        lines.append("- Workers with no finding: " + ", ".join(silent))
    shown.sort(key=lambda row: (_row_kind(row) not in _RESULT_TYPES, workers.get(str(row.get("task_id")), "")))
    heads = [_manifest_row(row, job_id, workers) for row in shown]
    # The detail of a row takes an equal part of the room that the rows leave.
    room = (_MANIFEST_CHARS - sum(map(len, heads))) // max(1, len(heads))
    for row, head in zip(shown, heads):
        lines.append(head)
        headline = " ".join(str(row.get("headline") or "").split())
        # The body of a failed run is its brief, so the reason stands there.
        text = f"{row.get('failure') or 'failed'}: {row.get('detail') or ''}" if _row_failed(row) else row.get("body")
        body = " ".join(str(text or "").split())
        if room >= 80 and (_row_failed(row) or len(body) > len(headline)):
            detail = body[:min(room, _MANIFEST_DETAIL_CHARS)]
            lines.append(f"    {detail}{'...' if len(detail) < len(body) else ''}")
    return "\n".join(lines)


def _looks_like_home_workspace(path: str) -> bool:
    """True for Marionette Home roots (``~/.pmharness/home`` / ``…/state/home``)."""
    import os
    import re

    raw = (path or "").strip()
    if not raw:
        return False
    try:
        abs_path = os.path.abspath(os.path.expanduser(raw))
    except Exception:
        abs_path = raw
    norm = abs_path.replace("\\", "/").rstrip("/").lower()
    if re.search(r"(?:^|/)(?:\.pmharness|pmharness)/(?:state/)?home$", norm):
        return True
    try:
        from harness.server import _is_home_workspace
        if _is_home_workspace(abs_path):
            return True
    except Exception:
        pass
    return False


def _home_workspace_swarm_error(repo: str) -> Optional[str]:
    """Refuse worker dispatch when the session is still on the durable Home root.

    Home (``~/.pmharness/home`` or ``{HARNESS_STATE_DIR}/home``) is a notes
    surface, not a git checkout. Workers must target a real project — nudge
    the pilot/user to open one from Projects.
    """
    import os

    path = (repo or "").strip()
    if not path:
        return None
    try:
        abs_path = os.path.abspath(os.path.expanduser(path))
    except Exception:
        abs_path = path
    if not _looks_like_home_workspace(abs_path):
        return None
    # If Home already resolved to a git child, allow it.
    git_marker = os.path.join(abs_path, ".git")
    try:
        if os.path.isdir(git_marker) or os.path.isfile(git_marker):
            return None
    except Exception:
        pass
    return (
        "Workers cannot start: session is on Marionette Home "
        f"({abs_path}), which is not a project git checkout. "
        "Open a real repo from Projects (or pass repo=<absolute git path>) "
        "before launching workers."
    )


def _non_git_workspace_error(repo: str) -> Optional[str]:
    """Calm refuse when the resolved workspace is not a git work tree.

    Used after ``resolve_effective_repo`` for swarm/implement/parallel so we
    never launch workers against a non-git Home parent. Returns None when
    ``repo`` is empty (callers handle missing workspace separately) or when
    the path looks like a git checkout.

    Prefer a filesystem ``.git`` marker check first — ``subprocess.run`` goes
    through ``Popen``, which tests (and some call sites) mock, so a git
    rev-parse-only check falsely refused real worktrees under those mocks.
    """
    import os

    path = (repo or "").strip()
    if not path:
        return None
    try:
        abs_path = os.path.abspath(path)
    except Exception:
        abs_path = path
    home_err = _home_workspace_swarm_error(abs_path)
    if home_err:
        return home_err
    git_marker = os.path.join(abs_path, ".git")
    try:
        if os.path.isdir(git_marker) or os.path.isfile(git_marker):
            return None
    except Exception:
        pass
    try:
        proc = subprocess.run(
            ["git", "-C", abs_path, "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if proc.returncode == 0 and (proc.stdout or "").strip() == "true":
            return None
    except Exception:
        pass
    if _looks_like_home_workspace(abs_path):
        return (
            "Workers cannot start: Marionette Home "
            f"({abs_path}) is not a git repository. "
            "Open a real project checkout from Projects, or nest a "
            "marionette git child under Home."
        )
    return (
        f"Workspace is not a git repository (resolved to {abs_path}). "
        "Open the project checkout or ensure Home has a marionette child."
    )

# Best-effort guard: refuse memory adds that look like pasted credentials.
_MEMORY_SECRET_RE = re.compile(
    r"(?:"
    r"(?:api[_-]?key|secret|password|token)\s*=\s*\S+"
    r"|sk-[A-Za-z0-9_-]{8,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|" + SLACK_TOKEN +
    r")",
    re.IGNORECASE,
)

_PATH_REF_RE = re.compile(
    r"[\w./\\-]+\.(py|ts|tsx|js|jsx|cjs|mjs|json|md|toml|yml|yaml|css|html|rs|go|java|c|h|cpp|sh|ps1|bat)\b"
    r"|line\s+\d+|[\w./\\-]+\.[a-z]\w*:\d+\b|\b(?:make|docker)file:\d+\b|https?://\S+",
    re.IGNORECASE,
)


def _resolved_swarm_model(result: Any, arts: Optional[list] = None) -> str:
    """Best-effort model id from a swarm/implement result (never raises).

    Prefers ``result.model``, then ROUTING artifact model via edit_engines
    helper / dict arts. Returns '' when nothing real is known — callers must
    not invent bare agentic/native.
    """
    try:
        from harness.model_identity import is_engine_only_model_id
    except Exception:
        def is_engine_only_model_id(mid: str) -> bool:  # type: ignore[misc]
            return not (mid or "").strip() or (mid or "").strip().lower() in (
                "agentic", "native",
            )

    try:
        mid = str(getattr(result, "model", None) or "").strip()
        if mid and not is_engine_only_model_id(mid):
            return mid
    except Exception:
        pass
    try:
        from harness.edit_engines import _routed_model_id
        routed = str(_routed_model_id(result) or "").strip()
        if routed and not is_engine_only_model_id(routed):
            return routed
    except Exception:
        pass
    model_id = ""
    for a in arts or []:
        try:
            if not isinstance(a, dict):
                continue
            if str(a.get("type") or "").strip().upper() != "ROUTING":
                continue
            cand = str(a.get("model") or a.get("model_id") or "").strip()
            if cand and not is_engine_only_model_id(cand):
                model_id = cand
        except Exception:
            continue
    return model_id


_SWARM_WORKER_MODES = ("subprocess", "inline", "daemon")
_DEFAULT_NO_TOOL_CALLS_NOTE = (
    "worker failed to call tools (no_tool_calls after 3 turns)"
)


def _explicit_swarm_worker_mode(act) -> str:
    """Return a valid run_swarm worker_mode, or empty when unspecified."""
    wm = str(getattr(act, "worker_mode", "") or "").strip().lower()
    if wm in _SWARM_WORKER_MODES:
        return wm
    args = getattr(act, "arguments", None)
    if isinstance(args, dict):
        wm = str(args.get("worker_mode") or "").strip().lower()
        if wm in _SWARM_WORKER_MODES:
            return wm
    return ""


def _sealed_adapter_refusal(session, act, agentic_pin) -> Optional[str]:
    """None with no strict encryption. With it: the refusal text when
    the call names a non-agentic adapter or pin, else "" (run agentic)."""
    from . import sealed_workers

    if not sealed_workers.is_strict(getattr(session, 'harness_session_id', '') or ''):
        return None
    named = (agentic_pin.adapter if agentic_pin is not None else (getattr(act, 'adapter', '') or '')).strip().lower()
    return sealed_workers.adapter_refused(named) if named not in ('', 'agentic') else ''


def _worker_effort(act, pin=None) -> str:
    """The worker effort the pilot chose for this dispatch, else the one its
    model pin names (GPT Luna Max), or ""."""
    chosen = str(getattr(act, "reasoning_effort", "") or "").strip().lower()
    return chosen or str(getattr(pin, "reasoning_effort", "") or "")


def _intent_worker_kwargs(act) -> dict:
    out = {}
    wm = _explicit_swarm_worker_mode(act)
    if wm:
        out["worker_mode"] = wm
    effort = _worker_effort(act)
    if effort:
        out["reasoning_effort"] = effort
    if getattr(act, "tasks", None):
        out["tasks"] = list(act.tasks)
    if getattr(act, "web", False):
        out["web"] = True
    return out


def _research_folder(session) -> str:
    import os

    from .config import default_state_dir
    from .paths import research_folder

    path = research_folder(getattr(session, "state_dir", "") or str(default_state_dir()))
    os.makedirs(path, exist_ok=True)
    return path


def _no_tool_calls_degrade_note(arts) -> str:
    """Human note when workers died on the no_tool_calls fail-fast.

    Empty when the run is not a no_tool_calls degrade. Prefer an artifact
    headline that already names the streak; otherwise the default copy.
    """
    for a in arts or []:
        if not isinstance(a, dict):
            continue
        fail = str(a.get("failure") or "").strip().lower()
        head = str(a.get("headline") or "").strip()
        body = str(a.get("body") or "").strip()
        blob = f"{head}\n{body}".lower()
        tagged = fail.startswith("no_tool_calls") or "no_tool_calls" in blob or (
            "never called any tool" in blob
        )
        if not tagged:
            continue
        if "no_tool_calls" in head.lower() or "never called any tool" in head.lower():
            return head
        if "no_tool_calls" in body.lower() or "never called any tool" in body.lower():
            # Keep it one line for the badge.
            line = body.splitlines()[0].strip() if body else ""
            if line:
                return line[:160]
        return _DEFAULT_NO_TOOL_CALLS_NOTE
    return ""


def _row_text(row: dict) -> str:
    return str(row.get('body') or '').strip() or str(row.get('headline') or '').strip()


def _is_substantive_artifact(a: dict) -> bool:
    """True when a FINDING/RISK/DECISION carries real analysis, not a stub.

    Workers that choke on a goal still emit one-line generic findings ("audit
    complete", "no issues found") with no evidence. Substance = enough prose to
    be an actual finding, or a shorter claim that at least cites a concrete
    file/line. Keeps the badge honest without judging content quality by LLM.

    Reasoning fragments ("Now let me look at...") and meta degrade markers
    (no_tool_calls / without structured findings) are never substantive --
    they must not turn the swarm badge green or masquerade as findings.
    """
    try:
        try:
            from pmharness.bridge import (
                _is_meta_degrade_artifact,
                looks_like_reasoning_fragment,
            )
            if _is_meta_degrade_artifact(a):
                return False
            text = _row_text(a)
            if looks_like_reasoning_fragment(text):
                return False
        except Exception:
            text = _row_text(a)
        if len(text) >= 200:
            return True
        evidence = a.get('evidence')
        if len(text) >= 20 and isinstance(evidence, (list, tuple)) and any(
            _PATH_REF_RE.search(str(entry)) for entry in evidence
        ):
            return True
        return len(text) >= 40 and bool(_PATH_REF_RE.search(text))
    except Exception:
        # Fail closed: thin/plumbing FINDINGs must not paint the badge green
        # when the gate itself cannot parse the payload.
        return False


# Puppetmaster MCP verbs that create jobs outside Marionette's local tracker.
# Host pilots must use native run_swarm / run_implement / run_parallel so
# the Swarm Tracker registers the job. MCP start_* bypasses swarm_pending
# + _register_local_job. Do not recommend a shell CLI path — the native
# CLI guard immediately bounces those commands.
_UNTRACKED_PM_START_TOOLS = frozenset({
    "start_cursor_swarm",
    "start_swarm",
    "start_implement",
    "start_cursor_implement",
    "start_claude_implement",
    "start_codex",
    "start_agentic",
    "start_browser_swarm",
    "start_openai",
    "start_prewalk",
    # Sync MCP wait verbs (after stripping puppetmaster_).
    "cursor_implement",
    "claude_implement",
    "cursor_swarm",
})

# Short names that collide with other MCP servers — only refuse when the
# original tool id was Puppetmaster-scoped.
_UNTRACKED_PM_AMBIGUOUS = frozenset({
    "codex",
    "agentic",
    "openai",
})


def is_untracked_pm_start_tool(tool: str) -> bool:
    """True when ``tool`` is a Puppetmaster start_* / sync implement verb that skips the tracker."""
    raw = (tool or "").strip().lower().replace("-", "_")
    if not raw:
        return False
    pm_scoped = "puppetmaster" in raw
    t = raw
    if "/" in t:
        t = t.rsplit("/", 1)[-1]
    if t.startswith("puppetmaster_"):
        t = t[len("puppetmaster_"):]
        pm_scoped = True
    if t in _UNTRACKED_PM_START_TOOLS:
        return True
    if t in _UNTRACKED_PM_AMBIGUOUS:
        return pm_scoped
    return False


_TRACKABLE_SWARM_REFUSAL = (
    "Untracked swarm/implement: do not call Puppetmaster MCP start_* tools. "
    "Use native run_swarm / run_implement / run_parallel so the Swarm Tracker "
    "registers the job."
)


def dispatch_swarm_action(session, act, aid, is_native, *, counters, turn_findings) -> Iterator[Any]:
    """Assemble tool-results for ``run_swarm`` (peeled from ``_send_locked_inner``).

Yields the same ConvEvent stream. Generator return value is ``None``
(continue the action loop) or ``"return"`` (close the turn / exit send).

The swarm of a strict encrypted session uses its own store in the sealed folder. The
store goes when the swarm thread ends: the result is then in the transcript.
"""
    from . import sealed_workers

    sid = getattr(session, 'harness_session_id', '') or ''
    if not sealed_workers.is_strict(sid):
        return (yield from _dispatch_swarm_action(
            session, act, aid, is_native, counters=counters, turn_findings=turn_findings,
            store_dir="", sealed=False, owner={},
        ))
    store_dir = sealed_workers.new_job_store(sid, 'swarm-')
    owner: dict = {}
    try:
        return (yield from _dispatch_swarm_action(
            session, act, aid, is_native, counters=counters, turn_findings=turn_findings,
            store_dir=store_dir, sealed=True, owner=owner,
        ))
    finally:
        sealed_workers.remove_job_store_after(owner.get('thread'), store_dir)


def _dispatch_swarm_action(session, act, aid, is_native, *, counters, turn_findings,
                           store_dir, sealed, owner) -> Iterator[Any]:
    from .conversation import ConvEvent
    from harness.environment_fingerprint import (
        format_prior_findings_block,
        normalize_acceptance_criteria,
        normalize_prior_findings,
    )
    _acceptance_criteria = list(getattr(act, 'acceptance_criteria', None) or [])
    _prior_findings = []
    if isinstance(getattr(act, 'arguments', None), dict):
        try:
            if not _acceptance_criteria:
                _acceptance_criteria = normalize_acceptance_criteria(
                    act.arguments.get('acceptance_criteria')
                )
            _prior_findings = normalize_prior_findings(
                act.arguments.get('prior_findings')
            )
        except Exception:
            _acceptance_criteria = _acceptance_criteria or []
            _prior_findings = []
    _sync_local_id = local_swarm_id(aid)
    _web = bool(getattr(act, 'web', False))
    _tasks = list(getattr(act, 'tasks', None) or [])
    # An explicit subject repo audits a DIFFERENT checkout read-only. It fails
    # closed on a non-git/missing path (same contract as run_implement) and
    # never becomes the pilot's own write surface — session.config.repo, and
    # therefore every write/edit/command tool, stays on the open workspace.
    _subject_repo = (getattr(act, 'repo', '') or '').strip()
    if _subject_repo:
        _subject_abs, _subject_err = session._validate_target_repo(_subject_repo)
        if _subject_err:
            error_msg = f'run_swarm: subject repo {_subject_repo} is not a valid git repository'
            yield ConvEvent('action_result', {'id': aid, 'error': error_msg})
            session._append_action_result(act, aid, f'(swarm {aid} failed: {error_msg})', is_native)
            return None
        _swarm_repo = resolve_effective_repo(_subject_abs)
    elif _web and _non_git_workspace_error(resolve_effective_repo(session.config.repo or '') or '/'):
        # Research needs no project: with none open, the workers start in an empty folder.
        _swarm_repo = _research_folder(session)
    else:
        _session_repo = (session.config.repo or '').strip()
        # Fail closed on bare Home before resolve can quietly no-op.
        _home_refuse = _home_workspace_swarm_error(_session_repo) if _session_repo else None
        if _home_refuse:
            # Only refuse when resolve cannot find a git child.
            _probe = resolve_effective_repo(_session_repo) if _session_repo else ''
            if (not _probe) or _probe == _session_repo or _looks_like_home_workspace(_probe):
                # Confirm probe is still non-git Home.
                _home_refuse = _home_workspace_swarm_error(_probe or _session_repo) or _home_refuse
                yield ConvEvent('action_result', {'id': aid, 'error': _home_refuse})
                session._append_action_result(
                    act, aid, f'(swarm {aid} failed: {_home_refuse})', is_native,
                )
                return None
        _swarm_repo = resolve_effective_repo(_session_repo) if _session_repo else ''
    _swarm_goal = act.goal
    if _prior_findings:
        _prior_block = format_prior_findings_block(_prior_findings)
        if _prior_block:
            _swarm_goal = f"{act.goal}\n\n{_prior_block}"
    intent = DriverIntent(
        action='run_swarm',
        goal=_swarm_goal,
        roles=act.roles or None,
        rationale='pilot',
        model=(act.model or '').strip() or None,
        acceptance_criteria=_acceptance_criteria or None,
        repo=_swarm_repo or None,
        **_intent_worker_kwargs(act),
    )
    _non_git = None if _web else _non_git_workspace_error(_swarm_repo)
    if _non_git:
        # action_start already emitted by execute_turn_actions for run_swarm
        yield ConvEvent('action_result', {'id': aid, 'error': _non_git})
        session._append_action_result(act, aid, f'(swarm {aid} failed: {_non_git})', is_native)
        return None
    # Read-before-dispatch validation reuse gate (deterministic; no adapter spend
    # on a clean fingerprint match).
    _reuse_decision = None
    try:
        from harness.validation_reuse import evaluate_reuse_gate
        _force_fresh = bool(
            (getattr(act, 'arguments', None) or {}).get('force_fresh')
            if isinstance(getattr(act, 'arguments', None), dict) else False
        ) or bool(_tasks) or _web
        _reuse_decision = evaluate_reuse_gate(
            session,
            objective=act.goal or '',
            role='explore',
            cwd=_swarm_repo,
            force_fresh=_force_fresh,
            acceptance_criteria=_acceptance_criteria,
        )
    except Exception:
        _reuse_decision = None
    if _reuse_decision is not None and _reuse_decision.outcome == 'reuse':
        _prov = _reuse_decision.as_provenance()
        _reuse_registered = False
        try:
            session._register_local_job(
                _sync_local_id, act.goal, role='explore', cwd=_swarm_repo,
                engine='agentic', skip_routing_preview=True,
            )
            _reuse_registered = True
            session._session_job_ids.append(_sync_local_id)
            session._finish_local_job(
                _sync_local_id,
                ok=True,
                summary=(
                    f"reused {_reuse_decision.source_job_id} "
                    f"({_reuse_decision.reason})"
                )[:200],
                status='done',
                engine='agentic',
                tokens=0,
                est_cost_usd=0.0,
                findings=_reuse_findings(_reuse_source_rows(_reuse_decision)),
                reuse_status='reused',
                source_job_id=_reuse_decision.source_job_id,
                validation_fingerprint=_reuse_decision.validation_fingerprint,
                reuse_reason=_reuse_decision.reason,
                environment_fingerprint=getattr(
                    _reuse_decision, 'environment_fingerprint', None,
                ) or '',
                acceptance_criteria=list(
                    getattr(_reuse_decision, 'acceptance_criteria', None)
                    or _acceptance_criteria
                    or []
                ),
            )
        except Exception as e:
            # Fail closed: never emit a green reused badge without a durable
            # stamped local job (mirrors non-reuse register failure).
            # If register succeeded but finish failed, settle/drop the orphan
            # so no live spinner remains.
            if _reuse_registered:
                try:
                    session._fail_or_drop_local_job(
                        _sync_local_id,
                        summary=f'tracker finish failed: {e}',
                    )
                except Exception:
                    pass
            err = f'tracker register/finish failed: {e}'
            yield ConvEvent('action_result', {'id': aid, 'error': err})
            session._append_action_result(
                act, aid, f'(swarm {aid} failed: {err})', is_native,
            )
            return None
        _source_job_id, _source_rows, _delivered_reuse, _delivery_reuse = (
            _project_reused_delivery(session, _reuse_decision)
        )
        if not _source_job_id:
            _source_job_id = _reuse_decision.source_job_id or _sync_local_id
        _badge = {
            'job_id': _sync_local_id,
            'applied': True,
            'files': [],
            'summary': f"reused prior analysis from {_reuse_decision.source_job_id}",
            'error': None,
            'objective': act.goal,
            'adapter': 'reuse',
            'artifacts': _delivered_reuse,
            'artifact_delivery': _delivery_reuse,
            **_prov,
        }
        yield ConvEvent('action_result', {
            'id': aid,
            'job_id': _sync_local_id,
            'num': len(_delivered_reuse),
            'types': sorted({
                str(a.get('type') or 'finding')
                for a in _delivered_reuse
            }),
            'artifacts': list(_delivered_reuse),
            'adapter': 'reuse',
            'mode': 'reuse',
            'auth_failure': '',
            'error': None,
            **_prov,
        })
        session._display_transcript.append({'type': 'swarm_result', **_badge})
        yield ConvEvent('swarm_result', {
            'job_id': _badge['job_id'],
            'objective': act.goal,
            'result': _badge,
        })
        manifest = _render_swarm_delivery_manifest(
            _source_job_id, _delivered_reuse, _delivery_reuse,
            job_status="reused",
        )
        session._append_action_result(
            act, aid,
            f"(swarm {aid} reused prior validation from {_source_job_id}; "
            f"zero new execution spend)\n{manifest}",
            is_native,
            force_inline=True,
        )
        return None
    _sync_register_role = 'tasks' if _tasks else 'research' if _web else 'explore'
    if _reuse_decision is not None and getattr(
        _reuse_decision, 'acceptance_criteria', None,
    ):
        _acceptance_criteria = list(_reuse_decision.acceptance_criteria or [])
    if _reuse_decision is not None and _reuse_decision.outcome == 'narrow_verify':
        # Verifier-only / narrow analysis — do not re-open explore/pipeline-mapper.
        narrow_suffix = _reuse_decision.narrow_goal_suffix or (
            'Re-verify invalidated paths only; do not re-run explore/pipeline-mapper.'
        )
        _sync_narrow_roles = list(
            _reuse_decision.narrow_roles or ('conflict-auditor',)
        )
        _sync_register_role = _sync_narrow_roles[0] if _sync_narrow_roles else 'conflict-auditor'
        _narrow_criteria = list(
            getattr(_reuse_decision, 'acceptance_criteria', None)
            or _acceptance_criteria
            or []
        )
        intent = DriverIntent(
            action='run_swarm',
            goal=f"{_swarm_goal}\n\n{narrow_suffix}",
            roles=_sync_narrow_roles,
            rationale='pilot-narrow-verify',
            model=(act.model or '').strip() or None,
            acceptance_criteria=_narrow_criteria or None,
            repo=_swarm_repo or None,
            **_intent_worker_kwargs(act),
        )
    elif (
        _reuse_decision is not None
        and _reuse_decision.outcome == 'full_swarm'
        and _acceptance_criteria
        and list(intent.acceptance_criteria or []) != list(_acceptance_criteria)
    ):
        # Preserve prior/explicit criteria into the fresh full-swarm workers.
        intent = DriverIntent(
            action='run_swarm',
            goal=_swarm_goal,
            roles=act.roles or None,
            rationale='pilot',
            model=(act.model or '').strip() or None,
            acceptance_criteria=list(_acceptance_criteria) or None,
            repo=_swarm_repo or None,
            **_intent_worker_kwargs(act),
        )
    try:
        session._register_local_job(
            _sync_local_id, act.goal, role=_sync_register_role,
            cwd=_swarm_repo, engine='agentic',
            dispatch_id=aid,
        )
        session._session_job_ids.append(_sync_local_id)
        # Pre-stamp narrow_verify / full_swarm rejection lineage so finish/drain
        # keep fingerprint + reuse_reason even if the finish caller omits them.
        if _reuse_decision is not None and _reuse_decision.outcome in (
            'narrow_verify', 'full_swarm',
        ):
            try:
                with session._local_jobs_lock:
                    _nj = session._local_jobs.get(_sync_local_id)
                    if isinstance(_nj, dict):
                        if _reuse_decision.outcome == 'narrow_verify':
                            _nj['reuse_status'] = 'partial'
                            _nj['source_job_id'] = _reuse_decision.source_job_id
                            _nj['validation_fingerprint'] = (
                                _reuse_decision.validation_fingerprint or ''
                            )
                            _nj['invalidated_paths'] = list(
                                getattr(_reuse_decision, 'invalidated_paths', None)
                                or []
                            )
                        else:
                            _nj['reuse_status'] = 'fresh'
                            if _reuse_decision.source_job_id:
                                _nj['source_job_id'] = _reuse_decision.source_job_id
                            if _reuse_decision.validation_fingerprint:
                                _nj['validation_fingerprint'] = (
                                    _reuse_decision.validation_fingerprint
                                )
                        _nj['reuse_reason'] = _reuse_decision.reason
                        _env_fp = getattr(
                            _reuse_decision, 'environment_fingerprint', None,
                        ) or ''
                        if _env_fp:
                            _nj['environment_fingerprint'] = _env_fp
                        _nj['acceptance_criteria'] = list(
                            getattr(_reuse_decision, 'acceptance_criteria', None)
                            or _acceptance_criteria
                            or []
                        )
            except Exception:
                pass
        else:
            try:
                with session._local_jobs_lock:
                    _nj = session._local_jobs.get(_sync_local_id)
                    if isinstance(_nj, dict):
                        _nj['acceptance_criteria'] = list(
                            _acceptance_criteria or []
                        )
            except Exception:
                pass
    except Exception as e:
        err = f'tracker register failed: {e}'
        yield ConvEvent('action_result', {'id': aid, 'error': err})
        session._append_action_result(act, aid, f'(swarm {aid} failed: {err})', is_native)
        return None
    yield ConvEvent('swarm_pending', {'job_ids': [_sync_local_id], 'objective': act.goal})
    import queue as _queue
    import threading as _threading
    from contextvars import copy_context
    _delta_q: '_queue.Queue' = _queue.Queue()
    _explicit_wm = _explicit_swarm_worker_mode(act) or None
    _swarm_kwargs = {"state_dir": store_dir, "sealed": True} if sealed else {}
    if _explicit_wm:
        _swarm_kwargs["worker_mode"] = _explicit_wm
    _swarm_thread = _threading.Thread(
        target=copy_context().run,
        args=(stream_swarm, session, intent, _delta_q, aid),
        kwargs=_swarm_kwargs,
        daemon=True,
    )
    owner['thread'] = _swarm_thread
    _swarm_thread.start()
    result = None
    swarm_error = None
    while True:
        if getattr(session, "_cancel", None) is not None:
            try:
                if session._cancel.is_set():
                    swarm_error = "interrupted"
                    break
            except Exception:
                pass
        if steer_cut_due(session):
            session.cancel_local_job(_sync_local_id)
            swarm_error = "stopped, because the user sent a message"
            break
        try:
            msg_kind, msg_val = _delta_q.get(timeout=2.0)
        except _queue.Empty:
            if not _swarm_thread.is_alive() and _delta_q.empty():
                swarm_error = "the swarm thread ended without a result"
                break
            yield ConvEvent("notice", {
                "kind": "wait",
                "message": "Waiting for swarm workers…",
            })
            continue
        if msg_kind == 'delta':
            wid, dkind, dtext = msg_val
            yield ConvEvent('worker_delta', {'id': aid, 'worker_id': wid, 'kind': dkind, 'text': dtext})
        elif msg_kind == 'done':
            result = msg_val
            break
        else:
            swarm_error = msg_val
            break
    if swarm_error is not None:
        try:
            session._finish_local_job(_sync_local_id, ok=False, summary=str(swarm_error)[:200], status='failed', engine='agentic')
        except Exception:
            pass
        yield ConvEvent('action_result', {'id': aid, 'error': f'execute: {swarm_error}'})
        session._append_action_result(act, aid, f'(swarm {aid} failed: {swarm_error})', is_native)
        return None
    if result is None:
        try:
            session._finish_local_job(_sync_local_id, ok=False, summary='no result', status='failed', engine='agentic')
        except Exception:
            pass
        yield ConvEvent('action_result', {'id': aid, 'error': 'execute: no result'})
        session._append_action_result(act, aid, f'(swarm {aid} failed: no result)', is_native)
        return None
    counters['swarms'] += 1
    if result.adapter == 'demo':
        counters['demo_swarms'] += 1
    # Product rule: never treat demo substrate as a successful audit, and never
    # surface its placeholder findings to the pilot/UI.
    _demo_refused = False
    try:
        from harness.swarm_adapter import refuse_demo_result
        _demo_refused = refuse_demo_result(getattr(result, 'adapter', '') or '')
    except Exception:
        _demo_refused = (getattr(result, 'adapter', '') or '') == 'demo'
    auth_failure = getattr(result, 'auth_failure', '') or ''
    # Re-derive from artifacts when the bridge field is empty so a zero-signal
    # auth death (verification-only http_status:401) still leads the badge.
    if not auth_failure:
        try:
            from pmharness.bridge import _auth_failure_note
            auth_failure = _auth_failure_note(list(result.artifacts) or []) or ''
        except Exception:
            auth_failure = ''
    provider_reject = ''
    if not auth_failure:
        try:
            from pmharness.bridge import _provider_http_reject_note
            provider_reject = _provider_http_reject_note(list(result.artifacts) or []) or ''
        except Exception:
            provider_reject = ''
    if auth_failure:
        yield ConvEvent('swarm_auth_failure', {'id': aid, 'job_id': result.job_id, 'message': auth_failure})
    elif provider_reject:
        yield ConvEvent('swarm_auth_failure', {'id': aid, 'job_id': result.job_id, 'message': provider_reject})
    _SIGNAL = {'finding', 'risk', 'decision'}
    # Strip demo artifacts entirely so placeholder headlines never reach the
    # transcript card or pilot digest.
    _all_arts = [] if _demo_refused else list(result.artifacts)
    # Stamp run identity + first evidence locus BEFORE anything reads the
    # artifacts, so every digest line, sidecar row, and UI card names the job
    # that produced it (parent attribution is left exactly as it arrived).
    _job_id_text = str(getattr(result, 'job_id', '') or _sync_local_id).strip() or _sync_local_id
    _all_arts = normalize_execution_refs(_all_arts, _job_id_text)
    # Reasoning-only fragments must never appear as finding/risk/decision
    # headlines in the digest (same submit contract as swarm workers).
    try:
        from pmharness.bridge import looks_like_reasoning_fragment as _reasoning_frag
    except Exception:
        def _reasoning_frag(_t):  # type: ignore[misc]
            return False
    _signal = [
        a for a in _all_arts
        if str(a.get('type')) in _SIGNAL
        and not _reasoning_frag(a.get('body') or a.get('headline') or '')
    ]
    _plumbing = [a for a in _all_arts if str(a.get('type')) not in _SIGNAL]
    # Keep auth-tagged plumbing (verification) ahead of other plumbing so a
    # zero-signal digest slice cannot drop the credential failure.
    if auth_failure and not _signal:
        try:
            from pmharness.bridge import _is_auth_failure_tag
            _auth_plumb = [a for a in _plumbing if _is_auth_failure_tag(a.get('failure'), a.get('headline'))]
            _other_plumb = [a for a in _plumbing if not _is_auth_failure_tag(a.get('failure'), a.get('headline'))]
            _plumbing = _auth_plumb + _other_plumb
        except Exception:
            pass
    ordered = _signal + _plumbing
    # Every user-visible count/label below describes the SURFACED artifacts, not
    # the raw bridge result. A refused demo surfaces nothing, so it must not
    # report a nonzero count or claim it ran "via demo".
    _ui_adapter = 'refused-demo' if _demo_refused else result.adapter
    _ui_num = len(_all_arts)
    _ui_types = sorted({str(a.get('type')) for a in _all_arts if a.get('type')})
    if _demo_refused:
        delivered_arts = []
        artifact_delivery = {
            "pm_artifacts": 0,
            "available_to_inspect": 0,
            "complete": True,
            "missing": [],
        }
    else:
        delivered_arts, artifact_delivery = _swarm_artifact_delivery(
            session, _job_id_text, ordered,
            durable=_store_durable(store_dir) if sealed else None,
        )
    _pm_receipt = None
    _store_jid_early = str(getattr(result, "job_id", "") or "").strip()
    if _store_jid_early.startswith("job_") and not _demo_refused:
        try:
            from harness.financial_receipt import load_pm_cost_report, persistable_pm_receipt
            durable = _store_durable(store_dir) if sealed else _session_durable(session)
            store = getattr(durable, "store", None)
            if store is not None:
                _pm_receipt = persistable_pm_receipt(
                    load_pm_cost_report(store, _store_jid_early)
                )
        except Exception:
            _pm_receipt = None
    _action_result = {
        'id': aid,
        'job_id': result.job_id,
        'num': _ui_num,
        'types': _ui_types,
        'artifacts': ordered[:12],
        'adapter': _ui_adapter,
        'mode': result.mode,
        'auth_failure': auth_failure,
        'error': ('demo substrate -- not real codebase analysis' if _demo_refused else None),
    }
    if _pm_receipt:
        _action_result['financial_receipt'] = _pm_receipt
    yield ConvEvent('action_result', _action_result)
    _has_signal = bool(_signal)
    # Quality gate: a "finding" with no substance (a one-liner with no file
    # reference) must not turn the badge green -- a swarm whose workers choked
    # on the goal used to read as a clean "N findings" success.
    _substantive = [a for a in _signal if _is_substantive_artifact(a)]
    from pmharness.bridge import PARTIAL_SWARM
    _swarm_status = str(getattr(result, 'status', '') or '')
    _unfinished = _swarm_status.startswith(PARTIAL_SWARM)
    # A provider can refuse one worker while the others find something: that swarm did its work.
    _swarm_ok = (
        bool(_substantive)
        and (not auth_failure)
        and (not _demo_refused)
    )
    # One silent worker does not stop a swarm in which others found something: the manifest names it.
    _ntc_note = "" if _demo_refused or auth_failure or _substantive else (
        _no_tool_calls_degrade_note(ordered) or _no_tool_calls_degrade_note(_all_arts)
    )
    if _demo_refused:
        _badge_summary = 'refused: demo substrate (not real codebase analysis)'
    elif auth_failure:
        # Lead with the provider/key note, never a generic "no findings" badge.
        _badge_summary = auth_failure[:160] if len(auth_failure) > 20 else 'auth failure'
    elif provider_reject and not _substantive:
        # Codex OAuth http_status:400 / empty findings must never green-complete.
        _badge_summary = provider_reject[:160]
    elif _ntc_note:
        _badge_summary = (
            _ntc_note if _ntc_note.lower().startswith('degraded:')
            else f'degraded: {_ntc_note}'
        )
    elif _substantive:
        _badge_summary = f'{len(_signal)} findings via {_ui_adapter} ({_ui_num} artifacts)'
        if _unfinished:
            _badge_summary += '. ' + _swarm_status.partition(': ')[2]
    elif _has_signal:
        _badge_summary = f'degraded: {len(_signal)} thin findings via {_ui_adapter} (no file-backed substance)'
    elif _ui_num:
        _badge_summary = f'degraded: {_ui_num} plumbing artifacts via {_ui_adapter}, no findings'
    else:
        _badge_summary = 'no artifacts produced'
    _badge_error = (
        'demo substrate -- not real codebase analysis' if _demo_refused
        else auth_failure or (
            provider_reject if (provider_reject and not _swarm_ok)
            else _ntc_note if (_ntc_note and not _swarm_ok)
            else None if _swarm_ok
            else 'swarm findings are thin/generic (no file-backed substance)' if _has_signal
            else 'swarm produced no FINDING/RISK/DECISION artifacts' if _ui_num
            else 'swarm produced no artifacts'))
    _store_jid = (result.job_id or '').strip() or _sync_local_id
    _badge = {
        'job_id': _store_jid,
        'applied': _swarm_ok,
        'files': [],
        'summary': _badge_summary,
        'error': _badge_error,
        'objective': act.goal,
        'cwd': _swarm_repo,
        'adapter': _ui_adapter,
        'artifacts': delivered_arts,
        'artifact_delivery': artifact_delivery,
    }
    if _pm_receipt:
        _badge['financial_receipt'] = _pm_receipt
    _job_engine = _ui_adapter if _demo_refused else (result.adapter or 'agentic')
    # Best-effort routed model so finish cannot clobber a preview ROUTING stamp
    # with bare agentic/native.
    _job_model = _resolved_swarm_model(result, _all_arts)
    # Substantive surfaced findings only: the sidecar must not carry plumbing or
    # refused-demo rows into artifact:// reads.
    _job_findings = _substantive
    _finish_reuse_status = 'fresh'
    _finish_source_job = ''
    _finish_invalidated: list = []
    _finish_reuse_reason = ''
    _finish_fingerprint = ''
    _finish_env_fingerprint = ''
    _finish_criteria = list(_acceptance_criteria or [])
    if _reuse_decision is not None and _reuse_decision.outcome == 'narrow_verify':
        _finish_reuse_status = 'partial'
        _finish_source_job = _reuse_decision.source_job_id
        _finish_invalidated = list(_reuse_decision.invalidated_paths or [])
        _finish_reuse_reason = _reuse_decision.reason
        _finish_fingerprint = _reuse_decision.validation_fingerprint or ''
        _finish_env_fingerprint = getattr(
            _reuse_decision, 'environment_fingerprint', None,
        ) or ''
        _finish_criteria = list(
            getattr(_reuse_decision, 'acceptance_criteria', None)
            or _finish_criteria
            or []
        )
        _badge['reuse_status'] = 'partial'
        _badge['source_job_id'] = _finish_source_job
        _badge['invalidated_paths'] = _finish_invalidated
        _badge['reuse_reason'] = _finish_reuse_reason
        if _finish_fingerprint:
            _badge['validation_fingerprint'] = _finish_fingerprint
        if _finish_env_fingerprint:
            _badge['environment_fingerprint'] = _finish_env_fingerprint
        if _finish_criteria:
            _badge['acceptance_criteria'] = list(_finish_criteria)
    elif _reuse_decision is not None and _reuse_decision.outcome == 'full_swarm':
        # Preserve the gate rejection reason on the fresh terminal job /
        # transcript / UI (environment_changed, outside_evidence_unproven, …).
        _finish_reuse_status = 'fresh'
        _finish_reuse_reason = _reuse_decision.reason or ''
        _finish_source_job = _reuse_decision.source_job_id or ''
        _finish_fingerprint = _reuse_decision.validation_fingerprint or ''
        _finish_env_fingerprint = getattr(
            _reuse_decision, 'environment_fingerprint', None,
        ) or ''
        _finish_criteria = list(
            getattr(_reuse_decision, 'acceptance_criteria', None)
            or _finish_criteria
            or []
        )
        _finish_invalidated = list(
            getattr(_reuse_decision, 'invalidated_paths', None) or []
        )
        _badge['reuse_status'] = 'fresh'
        if _finish_reuse_reason:
            _badge['reuse_reason'] = _finish_reuse_reason
        if _finish_source_job:
            _badge['source_job_id'] = _finish_source_job
        if _finish_fingerprint:
            _badge['validation_fingerprint'] = _finish_fingerprint
        if _finish_env_fingerprint:
            _badge['environment_fingerprint'] = _finish_env_fingerprint
        if _finish_invalidated:
            _badge['invalidated_paths'] = _finish_invalidated
        if _finish_criteria:
            _badge['acceptance_criteria'] = list(_finish_criteria)
    elif _swarm_ok and not _unfinished:
        _badge['reuse_status'] = 'fresh'
        if _finish_criteria:
            _badge['acceptance_criteria'] = list(_finish_criteria)
    if _unfinished:
        # A later swarm with the same goal must not take this result as its own.
        _finish_reuse_status, _finish_reuse_reason = 'invalidated', 'unfinished_workers'
    try:
        session._finish_local_job(
            _sync_local_id, ok=_swarm_ok, summary=_badge_summary,
            status='done' if _swarm_ok else 'failed', engine=_job_engine,
            model=_job_model,
            findings=_job_findings,
            reuse_status=_finish_reuse_status if _swarm_ok else '',
            source_job_id=_finish_source_job,
            invalidated_paths=_finish_invalidated,
            reuse_reason=_finish_reuse_reason,
            validation_fingerprint=_finish_fingerprint,
            environment_fingerprint=_finish_env_fingerprint,
            acceptance_criteria=list(_finish_criteria),
        )
        if _store_jid != _sync_local_id:
            if _store_jid not in session._session_job_ids:
                session._session_job_ids.append(_store_jid)
    except Exception:
        pass
    session._display_transcript.append({'type': 'swarm_result', **_badge})
    yield ConvEvent('swarm_result', {'job_id': _badge['job_id'], 'objective': act.goal, 'result': _badge})
    # Soft-refuse identical run_swarm redispatch after plumbing-only / no-FINDING.
    if (not _swarm_ok) and (not auth_failure) and (not _demo_refused) and (
        (not _has_signal) or (not _substantive)
    ):
        try:
            from .pilot_guards import record_plumbing_degraded_swarm, swarm_objective
            gs = getattr(session, '_turn_guard_state', None)
            if gs is not None:
                record_plumbing_degraded_swarm(
                    gs,
                    swarm_objective(act),
                    (getattr(act, 'model', None) or ''),
                )
        except Exception:
            pass
    try:
        from .pilot_guards import note_kernel_recovery_from_result
        gs = getattr(session, '_turn_guard_state', None)
        if gs is not None and not _swarm_ok:
            _art_notes = []
            for _art in list(getattr(result, 'artifacts', None) or []):
                if not isinstance(_art, dict):
                    continue
                _art_notes.append(str(
                    _art.get('headline') or _art.get('failure')
                    or _art.get('summary') or _art.get('body') or ''
                ))
            _kernel_blob = '\n'.join(
                str(part) for part in (
                    _badge_summary,
                    _badge_error,
                    auth_failure,
                    getattr(result, 'error', '') or '',
                    getattr(result, 'message', '') or '',
                    *_art_notes,
                ) if part
            )
            note_kernel_recovery_from_result(gs, 'run_swarm', _kernel_blob)
    except Exception:
        pass
    # Only surfaced artifacts become turn findings; a refused demo contributes none.
    turn_findings.extend((a for a in delivered_arts if a.get('type') != 'verification'))
    body = _render_swarm_delivery_manifest(
        _job_id_text, delivered_arts, artifact_delivery,
        job_status=str(getattr(result, "status", "") or ""),
    )
    stall = ''
    if _demo_refused or counters['demo_swarms'] >= 1:
        stall = '\n(NOTE: swarm hit the DEMO substrate and was refused -- Marionette never treats demo findings as real analysis. Do NOT retry or cite those findings. Tell the user analysis needs HARNESS_SWARM_ADAPTER=agentic and a provider key, then stop.)'
    if auth_failure:
        stall = f'\n(PROVIDER AUTH FAILURE -- {auth_failure} This is a dead/revoked/wrong API key, NOT a weak model or bad prompt. Do NOT re-run the swarm; tell the user to fix the named key, then stop.)' + stall
    elif _ntc_note:
        stall = (
            '\n(NO_TOOL_CALLS — workers reasoned but never called tools '
            f'({_ntc_note}). This is the kernel fail-fast on a reasoner-only '
            'pin, not a routing/provider outage and not thin findings. Do NOT '
            're-dispatch the same pinned model expecting tools; auto-route or '
            'pin a tool-using model, then stop.)'
        ) + stall
    elif not _has_signal:
        stall = (
            '\n(DEGRADED SWARM — only routing/verification plumbing, no '
            'FINDING/RISK/DECISION. Tell the user the audit did not produce '
            'real findings. Do NOT re-dispatch the identical audit. Change '
            'the worker model pin (Settings-enabled agentic or Cursor) or '
            'reformulate the goal before any follow-up swarm; do NOT claim '
            'the repo was reviewed.)'
        ) + stall
    elif not _substantive:
        stall = '\n(THIN SWARM FINDINGS — the findings above are generic one-liners with no file-backed evidence, a known failure mode when the goal is too long/multi-part for the workers. Do NOT present these as a completed audit. Re-dispatch narrowed workers with tight single-domain objectives.)' + stall
    if _unfinished and not (_demo_refused or auth_failure):
        stall += (
            f'\n(PARTIAL SWARM: {_swarm_status.partition(": ")[2]}. Say this in your answer. '
            'Run the task of a failed worker again only when its result is necessary. '
            'Do not run a stopped worker again unless the user asks.)'
        )
    _parts = [a['not_covered'] for a in _all_arts if a.get('not_covered')]
    if _parts:
        stall += (
            f'\n({len(_parts)} worker(s) covered only a part of the task. Say in your answer what was not covered:\n'
            + ''.join(f'- {p}\n' for p in _parts[:12]) + ')'
        )
    _pilot_via = 'refused demo substrate' if _demo_refused else f'via {_ui_adapter}'
    swarm_facts = build_swarm_run_facts(
        job_id=_job_id_text,
        job_status=str(getattr(result, 'status', '') or ''),
        subject_cwd=_swarm_repo,
        state_root=getattr(session, 'state_dir', '') or '',
        artifacts=_all_arts,
        acceptance_criteria=_finish_criteria,
    )
    evidence_boundary = render_evidence_boundary(swarm_facts)
    try:
        stash_turn_swarm_facts(
            session,
            swarm_facts,
            skip_continue=bool(
                _demo_refused or auth_failure or _ntc_note or (not _has_signal)
            ),
        )
    except Exception:
        pass
    _follow = (
        'Synthesize the available PM evidence. Artifact discovery is complete '
        'above; do not gather the result set with additional tools or rerun the swarm.'
    )
    if _web:
        _follow += (
            ' Put the findings that only one worker made, or that have one source, in a group of their own: '
            '"One source, not confirmed". Do not drop them because they are rare.'
        )
    session._append_action_result(
        act, aid,
        f"(swarm {aid} '{act.goal}' returned {_ui_num} artifacts {_pilot_via}:"
        f"{evidence_boundary}\n{models_line(_pm_receipt)}{body}\n{_follow}){stall}",
        is_native,
        force_inline=True,
    )
    return None

def dispatch_implement_action(session, act, aid, is_native, *, turn_actions, action_idx, action_seq, step, swarms) -> Iterator[Any]:
    """Assemble tool-results for ``run_implement`` (peeled from ``_send_locked_inner``).

Yields the same ConvEvent stream. Generator return value is ``None``
(continue the action loop) or ``"return"`` (close the turn / exit send).
"""
    from .conversation import ConvEvent
    from .conversation import _prewarm_worker_imports
    _target_repo_override = ''
    if (getattr(act, 'repo', '') or '').strip():
        _abs, _err = session._validate_target_repo(act.repo)
        if _err:
            error_msg = f'run_implement: target repo {act.repo} is not a valid git repository'
            _cwd = resolve_effective_repo(session.config.repo or '') if (session.config.repo or '').strip() else None
            yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': _cwd})
            yield ConvEvent('action_result', {'id': aid, 'error': error_msg})
            session._append_action_result(act, aid, f'(run_implement {aid} failed: {error_msg})', is_native)
            return None
        _target_repo_override = _abs
    effective_repo = _target_repo_override or session.config.repo
    if effective_repo:
        effective_repo = resolve_effective_repo(effective_repo)
    if not effective_repo:
        error_msg = 'No workspace directory (config.repo) is open.'
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': None})
        yield ConvEvent('action_result', {'id': aid, 'error': error_msg})
        session._append_action_result(act, aid, f'(run_implement {aid} failed: {error_msg})', is_native)
        return None
    _non_git = _non_git_workspace_error(effective_repo)
    if _non_git:
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'error': _non_git})
        session._append_action_result(act, aid, f'(run_implement {aid} failed: {_non_git})', is_native)
        return None
    try:
        from harness.implement_guards import check_implement_workspace
        git_msg = check_implement_workspace(effective_repo, goal=act.goal or '')
    except Exception:
        git_msg = None
    if git_msg:
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'error': git_msg})
        session._append_action_result(act, aid, f'(run_implement {aid} refused: {git_msg})', is_native)
        return None
    try:
        from harness.implement_guards import check_oversized_single_file_rewrite
        fanout_msg = check_oversized_single_file_rewrite(act.goal, effective_repo)
    except Exception:
        fanout_msg = None
    if fanout_msg:
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'error': fanout_msg})
        session._append_action_result(act, aid, f'(run_implement {aid} refused by fan-out guard: {fanout_msg})', is_native)
        return None
    claim = _objective_claim(session, act.goal, _target_repo_override)
    if not session._claim_objective(claim):
        dedup_msg = "An identical objective is already running in a background worker -- not dispatching a duplicate. Wait for the in-flight worker's patch instead of re-issuing the same edit; duplicate workers race the same files and cause PATCH-DID-NOT-APPLY."
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'status': 'skipped', 'message': dedup_msg})
        session._append_action_result(act, aid, f'(run_implement {aid} skipped -- duplicate objective already in flight)', is_native)
        return None
    claimed = True
    dispatched = False
    agentic_pin, strict_adapter, pin_error = _strict_agentic_dispatch(act)
    if pin_error:
        session._release_objective(claim)
        yield ConvEvent('action_start', {
            'id': aid, 'kind': 'run_implement', 'goal': act.goal,
            'cwd': effective_repo,
        })
        yield ConvEvent('action_result', {'id': aid, 'error': pin_error})
        session._append_action_result(
            act, aid, f'(run_implement {aid} failed: {pin_error})', is_native,
        )
        return None
    external_adapters = {'cursor', 'claude-code', 'codex', 'openai', 'hermes', 'antigravity'}
    requested_adapter, adapter_remap_note = session._resolve_requested_implement_adapter(act.adapter or '')
    if strict_adapter:
        requested_adapter = agentic_pin.adapter if agentic_pin is not None else 'agentic'
        adapter_remap_note = ''
    sealed_refusal = _sealed_adapter_refusal(session, act, agentic_pin)
    if sealed_refusal:
        session._release_objective(claim)
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'error': sealed_refusal})
        session._append_action_result(act, aid, f'(run_implement {aid} refused: {sealed_refusal})', is_native)
        return None
    if sealed_refusal is not None:
        requested_adapter, strict_adapter, adapter_remap_note = 'agentic', True, ''
    use_external = not strict_adapter and requested_adapter in external_adapters and _puppetmaster_available() and session._external_adapter_available(requested_adapter)
    if not strict_adapter and requested_adapter in external_adapters and (not use_external):
        if not adapter_remap_note:
            adapter_remap_note = f"adapter '{requested_adapter}' unavailable; using standalone agentic/native"
        requested_adapter = ''
    # Broad read-only audit/review goals must not silently default bare
    # run_implement to edit-capable implement mode — force analysis, or (when
    # the model already asked for implement on a clear audit) refuse with a
    # swarm/parallel-analysis redirect below.
    try:
        _requested_mode = (getattr(act, 'mode', None) or 'implement').strip().lower()
    except Exception:
        _requested_mode = 'implement'
    if _requested_mode not in ('implement', 'analysis', 'review'):
        _requested_mode = 'implement'
    _force_analysis = False
    if _requested_mode == 'implement':
        try:
            from harness.pilot_guards import is_read_only_analysis_goal
            _force_analysis = is_read_only_analysis_goal(act.goal or '')
        except Exception:
            _force_analysis = False

    if use_external:
        adapter = requested_adapter
        # External CLIs: refuse edit-capable implement for read-only audits and
        # redirect to swarm / parallel analysis (external path has no local
        # analysis-mode worker wiring here).
        if _force_analysis:
            refuse_msg = (
                'run_implement refused: this goal looks like a read-only '
                'audit/review. Re-dispatch with mode=analysis or mode=review '
                'on a provider worker, or use run_swarm / run_parallel with '
                'analysis roles instead of edit-capable implement mode.'
            )
            yield ConvEvent('action_start', {
                'id': aid, 'kind': 'run_implement', 'goal': act.goal,
                'cwd': effective_repo,
            })
            yield ConvEvent('action_result', {'id': aid, 'error': refuse_msg})
            session._append_action_result(
                act, aid, f'(run_implement {aid} refused: {refuse_msg})', is_native,
            )
            session._release_objective(claim)
            return None
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo})
        try:
            import json
            cmd = _puppetmaster_cmd(adapter, act.goal, '--cwd', effective_repo, '--mode', _cli_mode(_requested_mode), '--allow-dirty', '--allow-non-worktree', *session._job_dispatch_label_args())
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=effective_repo, encoding='utf-8', errors='replace')
            try:
                from harness.worktrees import bind_worktree_subprocess
                bind_worktree_subprocess(effective_repo, p, kind="worker")
            except Exception:
                pass
            job_id = None
            all_output_lines = []
            try:
                for line in p.stdout:
                    all_output_lines.append(line)
                    if not job_id:
                        match = re.search('\\b(job_[a-fA-F0-9]{12})\\b', line)
                        if match:
                            job_id = match.group(1)
                p.wait(timeout=600)
            finally:
                try:
                    from harness.worktrees import release_worktree_subprocess
                    release_worktree_subprocess(effective_repo, p)
                except Exception:
                    pass
            if job_id:
                session._session_job_ids.append(job_id)
                if not session._submit_swarm(
                    session._run_swarm_background,
                    job_id,
                    act.goal,
                    None,
                    effective_repo,
                    claim,
                ):
                    cap_msg = session._swarm_submit_reject_message()
                    session._release_objective(claim)
                    yield ConvEvent('action_result', {'id': aid, 'error': cap_msg})
                    session._append_action_result(act, aid, f'(run_implement {aid} deferred: {cap_msg})', is_native)
                    return None
                dispatched = True
                yield ConvEvent('swarm_pending', {'job_ids': [job_id], 'objective': act.goal})
                yield ConvEvent('action_result', {'id': aid, 'job_id': job_id, 'status': 'pending', 'message': f'Dispatched background swarm job {job_id}'})
                session._append_action_result(act, aid, f'(run_implement {aid} dispatched in background: job {job_id}' + (f'; {adapter_remap_note}' if adapter_remap_note else '') + ')', is_native)
                yield from session._answer_remaining_tool_calls(turn_actions, action_idx, is_native, action_seq)
                yield ConvEvent('assistant_done', {'turns': step + 1, 'swarms': swarms + 1, 'stop_cause': 'natural'})
                return 'return'
            else:
                session._release_objective(claim)
                output = ''.join(all_output_lines)[:5000]
                yield ConvEvent('action_result', {'id': aid, 'error': f'Failed to detect job_id. CLI output:\n{output}'})
                session._append_action_result(act, aid, f'(run_implement {aid} failed: no job_id detected. Output:\n{output})', is_native)
        except Exception as e:
            if claimed and (not dispatched):
                session._release_objective(claim)
            yield ConvEvent('action_result', {'id': aid, 'error': str(e)})
            session._append_action_result(act, aid, f'(run_implement {aid} failed: {e})', is_native)
        return None
    else:
        from harness.edit_engines import select_edit_engine
        engine = (
            requested_adapter
            if strict_adapter
            else select_edit_engine(session.config, requested_adapter)
        )
        _mode = _requested_mode
        if _force_analysis:
            _mode = 'analysis'
        expects_diff = _mode not in ('analysis', 'review')
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_implement', 'goal': act.goal, 'cwd': effective_repo, 'mode': engine})
        try:
            import uuid
            short = uuid.uuid4().hex[:8]
            job_id = f'local-{short}'
            try:
                session._register_local_job(
                    job_id, act.goal, role=_mode, cwd=effective_repo, engine=engine,
                    model=(
                        agentic_pin.router_model_id
                        if agentic_pin is not None
                        else (
                            session.config.driver or ''
                            if engine == 'native'
                            else ''
                        )
                    ),
                    **(
                        {"skip_routing_preview": True}
                        if agentic_pin is not None
                        else {}
                    ),
                )
                _stamp_local_job_agentic_pin(session, job_id, agentic_pin)
            except Exception as e:
                session._release_objective(claim)
                err = f'tracker register failed: {e}'
                yield ConvEvent('action_result', {'id': aid, 'error': err})
                session._append_action_result(act, aid, f'(run_implement {aid} failed: {err})', is_native)
                return None
            _prewarm_worker_imports()
            if not _submit_local_worker(
                session,
                job_id,
                act.goal,
                requested_adapter,
                effective_repo,
                expects_diff,
                agentic_pin,
                strict_adapter,
                _worker_effort(act, agentic_pin),
                claim,
            ):
                cap_msg = session._swarm_submit_reject_message()
                session._release_objective(claim)
                yield ConvEvent('action_result', {'id': aid, 'status': 'deferred', 'message': cap_msg})
                session._append_action_result(act, aid, f'(run_implement {aid} deferred: {cap_msg})', is_native)
                return None
            session._session_job_ids.append(job_id)
            dispatched = True
            yield ConvEvent('swarm_pending', {'job_ids': [job_id], 'objective': act.goal})
            dispatch_msg = f'Dispatched background swarm job {job_id}'
            if adapter_remap_note:
                dispatch_msg = f'{dispatch_msg} ({adapter_remap_note})'
            if _force_analysis:
                dispatch_msg = (
                    f'{dispatch_msg} (forced mode=analysis for read-only '
                    'audit/review goal; use run_swarm for multi-role coverage)'
                )
            yield ConvEvent('action_result', {'id': aid, 'job_id': job_id, 'status': 'pending', 'message': dispatch_msg})
            session._append_action_result(act, aid, f'(run_implement {aid} dispatched in background: job {job_id}' + (f'; {adapter_remap_note}' if adapter_remap_note else '') + ')', is_native)
            yield from session._answer_remaining_tool_calls(turn_actions, action_idx, is_native, action_seq)
            yield ConvEvent('assistant_done', {'turns': step + 1, 'swarms': swarms + 1, 'stop_cause': 'natural'})
            return 'return'
        except Exception as e:
            if claimed and (not dispatched):
                session._release_objective(claim)
            yield ConvEvent('action_result', {'id': aid, 'error': str(e)})
            session._append_action_result(act, aid, f'(run_implement {aid} failed: {e})', is_native)
        return None

def dispatch_parallel_action(session, act, aid, is_native, *, turn_actions, action_idx, action_seq, step, swarms) -> Iterator[Any]:
    """Assemble tool-results for ``run_parallel`` (peeled from ``_send_locked_inner``).

Yields the same ConvEvent stream. Generator return value is ``None``
(continue the action loop) or ``"return"`` (close the turn / exit send).
"""
    from .conversation import ConvEvent
    from .conversation import _prewarm_worker_imports
    _target_repo_override = ''
    if (getattr(act, 'repo', '') or '').strip():
        _abs, _err = session._validate_target_repo(act.repo)
        if _err:
            error_msg = f'run_parallel: target repo {act.repo} is not a valid git repository'
            yield ConvEvent('action_result', {'id': aid, 'error': error_msg})
            session._append_action_result(act, aid, f'(run_parallel {aid} failed: {error_msg})', is_native)
            return None
        _target_repo_override = _abs
    effective_repo = _target_repo_override or session.config.repo
    if effective_repo:
        effective_repo = resolve_effective_repo(effective_repo)
    if not effective_repo:
        error_msg = 'No workspace directory (config.repo) is open.'
        yield ConvEvent('action_result', {'id': aid, 'error': error_msg})
        session._append_action_result(act, aid, f'(run_parallel {aid} failed: {error_msg})', is_native)
        return None
    goals = act.goals or []
    if not goals:
        yield ConvEvent('action_result', {'id': aid, 'error': 'run_parallel requires a non-empty goals array'})
        session._append_action_result(act, aid, f'(run_parallel {aid} failed: run_parallel requires a non-empty goals array)', is_native)
        return None
    _non_git = _non_git_workspace_error(effective_repo)
    if _non_git:
        # Pair with action_start so chrome never shows a hanging start.
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_parallel', 'goals': goals, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'error': _non_git})
        session._append_action_result(act, aid, f'(run_parallel {aid} failed: {_non_git})', is_native)
        return None
    try:
        from harness.implement_guards import check_implement_workspace
        git_msg = check_implement_workspace(effective_repo, goal='; '.join(goals[:3]))
    except Exception:
        git_msg = None
    if git_msg:
        yield ConvEvent('action_result', {'id': aid, 'error': git_msg})
        session._append_action_result(act, aid, f'(run_parallel {aid} refused: {git_msg})', is_native)
        return None
    try:
        from harness.implement_guards import check_oversized_single_file_rewrite
        kept_goals = []
        refused_goals = []
        for g in goals:
            msg = check_oversized_single_file_rewrite(g, effective_repo)
            if msg:
                refused_goals.append((g, msg))
            else:
                kept_goals.append(g)
        if refused_goals:
            for g, msg in refused_goals:
                yield ConvEvent('notice', {'message': f'Fan-out guard refused goal: {msg}'})
            goals = kept_goals
        if not goals:
            err = 'run_parallel: every goal was refused by the fan-out guard (oversized single-file rewrite). Split each file into sectioned run_parallel goals.'
            yield ConvEvent('action_result', {'id': aid, 'error': err})
            session._append_action_result(act, aid, f'(run_parallel {aid} failed: {err})', is_native)
            return None
    except Exception:
        pass
    agentic_pin, strict_adapter, pin_error = _strict_agentic_dispatch(act)
    if pin_error:
        yield ConvEvent('action_start', {
            'id': aid, 'kind': 'run_parallel', 'goals': goals,
            'cwd': effective_repo,
        })
        yield ConvEvent('action_result', {'id': aid, 'error': pin_error})
        session._append_action_result(
            act, aid, f'(run_parallel {aid} failed: {pin_error})', is_native,
        )
        return None
    external_adapters = {'cursor', 'claude-code', 'codex', 'openai', 'hermes', 'antigravity'}
    requested_adapter, adapter_remap_note = session._resolve_requested_implement_adapter(act.adapter or '')
    if strict_adapter:
        requested_adapter = agentic_pin.adapter if agentic_pin is not None else 'agentic'
        adapter_remap_note = ''
    sealed_refusal = _sealed_adapter_refusal(session, act, agentic_pin)
    if sealed_refusal:
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_parallel', 'goals': goals, 'cwd': effective_repo})
        yield ConvEvent('action_result', {'id': aid, 'error': sealed_refusal})
        session._append_action_result(act, aid, f'(run_parallel {aid} refused: {sealed_refusal})', is_native)
        return None
    if sealed_refusal is not None:
        requested_adapter, strict_adapter, adapter_remap_note = 'agentic', True, ''
    use_external = not strict_adapter and requested_adapter in external_adapters and _puppetmaster_available() and session._external_adapter_available(requested_adapter)
    if not strict_adapter and requested_adapter in external_adapters and (not use_external):
        if not adapter_remap_note:
            adapter_remap_note = f"adapter '{requested_adapter}' unavailable; using standalone agentic/native"
        requested_adapter = ''
    if use_external:
        adapter = requested_adapter
        try:
            mode = (act.mode or 'implement').strip().lower() or 'implement'
        except Exception:
            mode = 'implement'
        # Parent card first so reload/hydrate never sees orphan child results.
        yield ConvEvent('action_start', {
            'id': aid, 'kind': 'run_parallel', 'goals': goals,
            'cwd': effective_repo, 'mode': adapter,
        })
        sub_aids = []
        for idx, sub_goal in enumerate(goals):
            sub_aid = f'{aid}_sub_{idx}'
            sub_aids.append(sub_aid)
            yield ConvEvent('action_start', {
                'id': sub_aid, 'kind': f'run_{mode}', 'goal': sub_goal,
                'cwd': effective_repo, 'parent_id': aid,
            })
        # Track which cards already got an action_result so an unexpected
        # exception (or a continue that skipped the parent) settles every
        # started id with the REAL error — never the opaque
        # "missing action_result" turn-end sweep.
        emitted_results = set()

        def _result(data):
            rid = data.get('id')
            if rid:
                emitted_results.add(rid)
            return ConvEvent('action_result', data)

        def _settle_unfinished(err_msg):
            for sub_aid in sub_aids:
                if sub_aid not in emitted_results:
                    yield ConvEvent('action_result', {'id': sub_aid, 'error': err_msg})
                    emitted_results.add(sub_aid)
            if aid not in emitted_results:
                yield ConvEvent('action_result', {'id': aid, 'error': err_msg})
                emitted_results.add(aid)
                try:
                    session._append_action_result(
                        act, aid, f'(run_parallel {aid} failed: {err_msg})', is_native,
                    )
                except Exception:
                    pass

        try:
            import threading
            import tempfile
            import shutil
            processes = []
            threads = []
            for idx, sub_goal in enumerate(goals):
                sub_aid = sub_aids[idx]
                try:
                    state_dir = tempfile.mkdtemp(prefix='pmh-par-')
                except Exception as e:
                    yield _result({'id': sub_aid, 'error': f'Failed to create temp state-dir: {e}'})
                    continue
                cmd = _puppetmaster_cmd('--state-dir', state_dir, adapter, sub_goal, '--cwd', effective_repo, '--mode', _cli_mode(mode), '--allow-dirty', '--allow-non-worktree', *session._job_dispatch_label_args())
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=effective_repo, encoding='utf-8', errors='replace')
                    try:
                        from harness.worktrees import bind_worktree_subprocess
                        bind_worktree_subprocess(effective_repo, proc, kind="worker")
                    except Exception:
                        pass
                    p_info = {'proc': proc, 'goal': sub_goal, 'id': sub_aid, 'job_id': None, 'lines': [], 'state_dir': state_dir}
                    processes.append(p_info)
                    t = threading.Thread(target=read_stdout_thread, args=(p_info,), daemon=True)
                    t.start()
                    threads.append(t)
                except Exception as e:
                    yield _result({'id': sub_aid, 'error': f'Failed to start: {e}'})
                    shutil.rmtree(state_dir, ignore_errors=True)
            for p_info in processes:
                try:
                    try:
                        p_info['proc'].wait(timeout=600)
                    except subprocess.TimeoutExpired:
                        p_info['proc'].kill()
                        p_info['proc'].wait()
                finally:
                    try:
                        from harness.worktrees import release_worktree_subprocess
                        release_worktree_subprocess(effective_repo, p_info['proc'])
                    except Exception:
                        pass
            for t in threads:
                t.join(timeout=5)
            aggregate_artifacts_summary = []
            job_ids_collected = []
            for idx, p_info in enumerate(processes):
                sub_aid = p_info['id']
                sub_goal = p_info['goal']
                state_dir = p_info.get('state_dir')
                try:
                    job_id = p_info['job_id']
                    if not job_id and state_dir:
                        try:
                            last_cmd = _puppetmaster_cmd('--state-dir', state_dir, 'last')
                            last_p = subprocess.run(last_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', timeout=10)
                            if last_p.returncode == 0:
                                last_out = last_p.stdout or ''
                                m = re.search('\\b(job_[a-fA-F0-9]{12})\\b', last_out)
                                if m:
                                    p_info['job_id'] = m.group(1)
                                    job_id = p_info['job_id']
                        except Exception:
                            pass
                    if job_id:
                        if not session._submit_swarm(
                            session._run_swarm_background,
                            job_id,
                            sub_goal,
                            state_dir,
                            effective_repo,
                            admission_group=f"parallel-{aid}",
                            admission_size=len(goals),
                        ):
                            cap_msg = session._swarm_submit_reject_message()
                            yield _result({'id': sub_aid, 'status': 'deferred', 'message': cap_msg})
                            aggregate_artifacts_summary.append(f"Sub-worker for '{sub_goal}' deferred: {cap_msg}")
                            continue
                        job_ids_collected.append(job_id)
                        session._session_job_ids.append(job_id)
                        p_info['state_dir'] = None
                        yield _result({'id': sub_aid, 'job_id': job_id, 'status': 'pending', 'message': f'Dispatched parallel background swarm job {job_id}'})
                    else:
                        ret_code = p_info['proc'].returncode
                        output_text = ''.join(p_info['lines'])
                        lower_out = output_text.lower()
                        has_success_marker = any((m in lower_out for m in ['success', 'complete', 'finished', 'done', 'written', 'saved']))
                        if ret_code != 0:
                            err_msg = f'worker process failed (exit {ret_code})'
                        elif has_success_marker:
                            err_msg = 'worker completed but job_id unrecoverable'
                        else:
                            err_msg = 'worker completed but job_id unrecoverable (no success marker found)'
                        yield _result({'id': sub_aid, 'error': err_msg})
                        aggregate_artifacts_summary.append(f"Sub-worker for '{sub_goal}' failed: {err_msg}")
                finally:
                    if p_info.get('state_dir'):
                        import shutil
                        shutil.rmtree(p_info['state_dir'], ignore_errors=True)
            # Settle any sub card that never entered the process list.
            for sub_aid in sub_aids:
                if sub_aid not in emitted_results:
                    yield _result({'id': sub_aid, 'error': 'No jobs successfully dispatched'})
            if job_ids_collected:
                _bind_parallel_wave(
                    session, aid, job_ids_collected,
                    f"Parallel wave of goals: {', '.join(goals)}",
                )
                yield ConvEvent('swarm_pending', {'job_ids': job_ids_collected, 'objective': f"Parallel wave of goals: {', '.join(goals)}"})
                yield _result({'id': aid, 'job_id': ','.join(job_ids_collected), 'status': 'pending', 'message': f"Dispatched parallel background swarm jobs: {', '.join(job_ids_collected)}"})
                session._append_action_result(act, aid, f"(run_parallel dispatched {len(job_ids_collected)} jobs in background: {', '.join(job_ids_collected)})", is_native)
                yield from session._answer_remaining_tool_calls(turn_actions, action_idx, is_native, action_seq)
                yield ConvEvent('assistant_done', {'turns': step + 1, 'swarms': swarms + len(job_ids_collected), 'stop_cause': 'natural'})
                return 'return'
            yield _result({'id': aid, 'error': 'No jobs successfully dispatched'})
            session._append_action_result(act, aid, f'(run_parallel failed to dispatch any jobs)', is_native)
            return None
        except Exception as e:
            err = str(e) or e.__class__.__name__
            yield from _settle_unfinished(err)
            return None
    else:
        from harness.edit_engines import select_edit_engine
        engine = (
            requested_adapter
            if strict_adapter
            else select_edit_engine(session.config, requested_adapter)
        )
        try:
            _mode = (getattr(act, 'mode', None) or 'implement').strip().lower()
        except Exception:
            _mode = 'implement'
        if _mode not in ('implement', 'analysis', 'review'):
            _mode = 'implement'
        expects_diff = _mode not in ('analysis', 'review')
        yield ConvEvent('action_start', {'id': aid, 'kind': 'run_parallel', 'goals': goals, 'cwd': effective_repo, 'mode': engine})
        try:
            import uuid
            _prewarm_worker_imports()
            job_ids_collected = []
            skipped_goals = []
            deferred_goals = []
            reused_goals = []
            # Buffer reused terminal results until after swarm_pending so the
            # multi-job pill exists before sibling swarm_result frames arrive.
            # Frontend also seeds terminal_job_ids on out-of-order/reattach.
            buffered_reuse_events = []
            _parallel_admission = f"parallel-{aid}"
            _reuse_mod = None
            if _mode in ('analysis', 'review') and agentic_pin is None:
                try:
                    from harness import validation_reuse as _reuse_mod
                except Exception:
                    _reuse_mod = None
            _parallel_criteria = list(getattr(act, 'acceptance_criteria', None) or [])
            if not _parallel_criteria and isinstance(getattr(act, 'arguments', None), dict):
                try:
                    from harness.environment_fingerprint import normalize_acceptance_criteria
                    _parallel_criteria = normalize_acceptance_criteria(
                        act.arguments.get('acceptance_criteria')
                    )
                except Exception:
                    _parallel_criteria = []
            for sub_goal in goals:
                asked_goal = sub_goal
                claimed_goal = _objective_claim(session, sub_goal, _target_repo_override)
                if not session._claim_objective(claimed_goal):
                    skipped_goals.append(sub_goal)
                    continue
                # The worker text can grow below (narrowed scope, criteria).
                # Every release must name the text that was claimed.
                # Analysis/review: skip adapter dispatch when a matching green
                # prior job is still valid for this objective.
                if _reuse_mod is not None and _mode in ('analysis', 'review'):
                    try:
                        decision = _reuse_mod.evaluate_reuse_gate(
                            session,
                            objective=sub_goal,
                            role=_mode,
                            cwd=effective_repo,
                            acceptance_criteria=_parallel_criteria,
                        )
                    except Exception:
                        decision = None
                    if decision is not None and decision.outcome == 'reuse':
                        short = uuid.uuid4().hex[:8]
                        job_id = f'local-{short}'
                        _reuse_registered = False
                        try:
                            session._register_local_job(
                                job_id, sub_goal, role=_mode, cwd=effective_repo,
                                engine=engine,
                                model=(
                                    agentic_pin.router_model_id
                                    if agentic_pin is not None
                                    else (
                                        session.config.driver or ''
                                        if engine == 'native'
                                        else ''
                                    )
                                ),
                                skip_routing_preview=True,
                            )
                            _stamp_local_job_agentic_pin(
                                session, job_id, agentic_pin,
                            )
                            _reuse_registered = True
                            _src_id, _src_rows, _delivered_reuse, _delivery_reuse = (
                                _project_reused_delivery(session, decision)
                            )
                            session._finish_local_job(
                                job_id,
                                ok=True,
                                summary=(
                                    f"reused {decision.source_job_id} "
                                    f"({decision.reason})"
                                )[:200],
                                status='done',
                                engine=engine,
                                tokens=0,
                                est_cost_usd=0.0,
                                findings=_reuse_findings(_src_rows or _delivered_reuse),
                                reuse_status='reused',
                                source_job_id=decision.source_job_id,
                                validation_fingerprint=decision.validation_fingerprint,
                                invalidated_paths=list(decision.invalidated_paths or []),
                                reuse_reason=decision.reason,
                                environment_fingerprint=getattr(
                                    decision, 'environment_fingerprint', None,
                                ) or '',
                                acceptance_criteria=list(
                                    getattr(decision, 'acceptance_criteria', None)
                                    or _parallel_criteria
                                    or []
                                ),
                            )
                            session._session_job_ids.append(job_id)
                            job_ids_collected.append(job_id)
                            reused_goals.append((sub_goal, decision))
                            # Terminal swarm_result before assistant_done so
                            # pending pills settle and SwarmResultCard paints.
                            # Yield after swarm_pending (buffered below).
                            _prov = decision.as_provenance()
                            _badge = {
                                'job_id': job_id,
                                'applied': True,
                                'files': [],
                                'summary': (
                                    f"reused prior analysis from "
                                    f"{decision.source_job_id}"
                                ),
                                'error': None,
                                'objective': sub_goal,
                                'adapter': 'reuse',
                                'artifacts': _delivered_reuse,
                                'artifact_delivery': _delivery_reuse,
                                **_prov,
                            }
                            session._display_transcript.append(
                                {'type': 'swarm_result', **_badge}
                            )
                            buffered_reuse_events.append(ConvEvent('swarm_result', {
                                'job_id': job_id,
                                'objective': sub_goal,
                                'result': _badge,
                            }))
                        except Exception as e:
                            # Fail closed: do not buffer/yield a green reused
                            # swarm_result when the durable tracker write fails.
                            # Settle/drop an already-registered orphan so the
                            # panel does not keep a live spinner.
                            if _reuse_registered:
                                try:
                                    session._fail_or_drop_local_job(
                                        job_id,
                                        summary=f'tracker finish failed: {e}',
                                    )
                                except Exception:
                                    pass
                            session._release_objective(claimed_goal)
                            err = f'tracker register/finish failed: {e}'
                            yield ConvEvent('action_result', {'id': aid, 'error': err})
                            session._append_action_result(
                                act, aid,
                                f'(run_parallel {aid} failed: {err})',
                                is_native, ok=False,
                            )
                            return None
                        session._release_objective(claimed_goal)
                        continue
                    if decision is not None and decision.outcome == 'narrow_verify':
                        # Narrow the worker goal; force verifier-only roles.
                        sub_goal = (
                            f"{sub_goal}\n\n{decision.narrow_goal_suffix}"
                            if decision.narrow_goal_suffix else sub_goal
                        )
                        narrow_role = (
                            list(decision.narrow_roles)[0]
                            if decision.narrow_roles
                            else 'conflict-auditor'
                        )
                        short = uuid.uuid4().hex[:8]
                        job_id = f'local-{short}'
                        try:
                            session._register_local_job(
                                job_id, sub_goal, role=narrow_role,
                                cwd=effective_repo, engine=engine,
                                model=(
                                    agentic_pin.router_model_id
                                    if agentic_pin is not None
                                    else (
                                        session.config.driver or ''
                                        if engine == 'native'
                                        else ''
                                    )
                                ),
                                initial_status="queued",
                                **(
                                    {"skip_routing_preview": True}
                                    if agentic_pin is not None
                                    else {}
                                ),
                            )
                            _stamp_local_job_agentic_pin(
                                session, job_id, agentic_pin,
                            )
                            # Pre-stamp partial reuse so background finish/drain
                            # keep invalidated_paths + source lineage.
                            try:
                                with session._local_jobs_lock:
                                    _nj = session._local_jobs.get(job_id)
                                    if isinstance(_nj, dict):
                                        _nj['reuse_status'] = 'partial'
                                        _nj['source_job_id'] = decision.source_job_id
                                        _nj['validation_fingerprint'] = (
                                            decision.validation_fingerprint or ''
                                        )
                                        _nj['invalidated_paths'] = list(
                                            decision.invalidated_paths or []
                                        )
                                        _nj['reuse_reason'] = decision.reason
                                        _env_fp = getattr(
                                            decision, 'environment_fingerprint', None,
                                        ) or ''
                                        if _env_fp:
                                            _nj['environment_fingerprint'] = _env_fp
                                        _nj['acceptance_criteria'] = list(
                                            getattr(decision, 'acceptance_criteria', None)
                                            or _parallel_criteria
                                            or []
                                        )
                            except Exception:
                                pass
                            submitted = _submit_local_worker(
                                session,
                                job_id,
                                sub_goal,
                                requested_adapter,
                                effective_repo,
                                expects_diff,
                                agentic_pin,
                                strict_adapter,
                                _worker_effort(act, agentic_pin),
                                claimed_goal,
                                admission_group=_parallel_admission,
                                admission_size=len(goals),
                            )
                        except Exception:
                            session._release_objective(claimed_goal)
                            raise
                        if not submitted:
                            session._release_objective(claimed_goal)
                            deferred_goals.append(asked_goal)
                            if session._last_swarm_submit_reason == "resource_pressure":
                                break
                            continue
                        job_ids_collected.append(job_id)
                        session._session_job_ids.append(job_id)
                        continue
                    if (
                        decision is not None
                        and decision.outcome == 'full_swarm'
                        and decision.reason
                        and decision.reason != 'first_pass'
                    ):
                        # Keep the gate rejection reason on the fresh job for
                        # transcript/UI (environment_changed, etc.).
                        short = uuid.uuid4().hex[:8]
                        job_id = f'local-{short}'
                        worker_goal = sub_goal
                        _crit = list(
                            getattr(decision, 'acceptance_criteria', None)
                            or _parallel_criteria
                            or []
                        )
                        if _crit:
                            try:
                                from harness.environment_fingerprint import (
                                    format_acceptance_criteria_block,
                                )
                                _block = format_acceptance_criteria_block(_crit)
                                if _block and _block not in worker_goal:
                                    worker_goal = f"{sub_goal}\n\n{_block}"
                            except Exception:
                                worker_goal = sub_goal
                        try:
                            session._register_local_job(
                                job_id, sub_goal, role=_mode,
                                cwd=effective_repo, engine=engine,
                                model=(
                                    agentic_pin.router_model_id
                                    if agentic_pin is not None
                                    else (
                                        session.config.driver or ''
                                        if engine == 'native'
                                        else ''
                                    )
                                ),
                                initial_status="queued",
                                **(
                                    {"skip_routing_preview": True}
                                    if agentic_pin is not None
                                    else {}
                                ),
                            )
                            _stamp_local_job_agentic_pin(
                                session, job_id, agentic_pin,
                            )
                            try:
                                with session._local_jobs_lock:
                                    _nj = session._local_jobs.get(job_id)
                                    if isinstance(_nj, dict):
                                        _nj['reuse_status'] = 'fresh'
                                        _nj['reuse_reason'] = decision.reason
                                        if decision.source_job_id:
                                            _nj['source_job_id'] = decision.source_job_id
                                        if decision.validation_fingerprint:
                                            _nj['validation_fingerprint'] = (
                                                decision.validation_fingerprint
                                            )
                                        _env_fp = getattr(
                                            decision, 'environment_fingerprint', None,
                                        ) or ''
                                        if _env_fp:
                                            _nj['environment_fingerprint'] = _env_fp
                                        _inv = getattr(
                                            decision, 'invalidated_paths', None,
                                        ) or []
                                        if _inv:
                                            _nj['invalidated_paths'] = list(_inv)
                                        _nj['acceptance_criteria'] = list(_crit)
                            except Exception:
                                pass
                            submitted = _submit_local_worker(
                                session,
                                job_id,
                                worker_goal,
                                requested_adapter,
                                effective_repo,
                                expects_diff,
                                agentic_pin,
                                strict_adapter,
                                _worker_effort(act, agentic_pin),
                                claimed_goal,
                                admission_group=_parallel_admission,
                                admission_size=len(goals),
                            )
                        except Exception:
                            session._release_objective(claimed_goal)
                            raise
                        if not submitted:
                            session._release_objective(claimed_goal)
                            deferred_goals.append(asked_goal)
                            if session._last_swarm_submit_reason == "resource_pressure":
                                break
                            continue
                        job_ids_collected.append(job_id)
                        session._session_job_ids.append(job_id)
                        continue
                short = uuid.uuid4().hex[:8]
                job_id = f'local-{short}'
                worker_goal = sub_goal
                if _parallel_criteria and _mode in ('analysis', 'review'):
                    try:
                        from harness.environment_fingerprint import (
                            format_acceptance_criteria_block,
                        )
                        _block = format_acceptance_criteria_block(_parallel_criteria)
                        if _block and _block not in worker_goal:
                            worker_goal = f"{sub_goal}\n\n{_block}"
                    except Exception:
                        worker_goal = sub_goal
                try:
                    session._register_local_job(
                        job_id, sub_goal, role=_mode, cwd=effective_repo,
                        engine=engine,
                        model=(
                            agentic_pin.router_model_id
                            if agentic_pin is not None
                            else (
                                session.config.driver or ''
                                if engine == 'native'
                                else ''
                            )
                        ),
                        initial_status="queued",
                        **(
                            {"skip_routing_preview": True}
                            if agentic_pin is not None
                            else {}
                        ),
                    )
                    _stamp_local_job_agentic_pin(
                        session, job_id, agentic_pin,
                    )
                    if _parallel_criteria and _mode in ('analysis', 'review'):
                        try:
                            with session._local_jobs_lock:
                                _nj = session._local_jobs.get(job_id)
                                if isinstance(_nj, dict):
                                    _nj['acceptance_criteria'] = list(_parallel_criteria)
                        except Exception:
                            pass
                    submitted = _submit_local_worker(
                        session,
                        job_id,
                        worker_goal,
                        requested_adapter,
                        effective_repo,
                        expects_diff,
                        agentic_pin,
                        strict_adapter,
                        _worker_effort(act, agentic_pin),
                        claimed_goal,
                        admission_group=_parallel_admission,
                        admission_size=len(goals),
                    )
                except Exception:
                    session._release_objective(claimed_goal)
                    raise
                if not submitted:
                    session._release_objective(claimed_goal)
                    deferred_goals.append(asked_goal)
                    if session._last_swarm_submit_reason == "resource_pressure":
                        break
                    continue
                job_ids_collected.append(job_id)
                session._session_job_ids.append(job_id)
            if deferred_goals:
                cap_msg = session._swarm_submit_reject_message()
                if session._last_swarm_submit_reason != "resource_pressure":
                    cap_msg = (
                        f'{cap_msg} deferred {len(deferred_goals)} of {len(goals)} goal(s): '
                        + ', '.join(deferred_goals)
                    )
                yield ConvEvent('notice', {'message': cap_msg})
            if not job_ids_collected and deferred_goals:
                yield ConvEvent('action_result', {'id': aid, 'status': 'deferred', 'message': cap_msg})
                session._append_action_result(act, aid, f'(run_parallel {aid} deferred: {cap_msg})', is_native)
                return None
            if not job_ids_collected:
                skip_msg = 'All parallel objectives are already running in background workers -- nothing new dispatched. Wait for the in-flight workers rather than re-issuing them.'
                yield ConvEvent('action_result', {'id': aid, 'status': 'skipped', 'message': skip_msg})
                session._append_action_result(act, aid, f'(run_parallel {aid} skipped -- all {len(goals)} objectives already in flight)', is_native)
                return None
            _bind_parallel_wave(
                session, aid, job_ids_collected,
                f"Parallel wave of goals: {', '.join(goals)}",
            )
            yield ConvEvent('swarm_pending', {'job_ids': job_ids_collected, 'objective': f"Parallel wave of goals: {', '.join(goals)}"})
            for _reuse_ev in buffered_reuse_events:
                yield _reuse_ev
            _reuse_note = ''
            if reused_goals:
                _reuse_note = (
                    f"; reused {len(reused_goals)} prior validation(s) with zero new spend: "
                    + ', '.join(
                        f"{g[:40]}→{d.source_job_id}" for g, d in reused_goals[:4]
                    )
                )
            yield ConvEvent('action_result', {
                'id': aid,
                'job_id': ','.join(job_ids_collected),
                'status': 'pending' if len(reused_goals) < len(job_ids_collected) else 'reused',
                'message': (
                    f"Dispatched parallel background swarm jobs: "
                    f"{', '.join(job_ids_collected)}{_reuse_note}"
                ),
                'reuse_status': 'reused' if reused_goals and len(reused_goals) == len(job_ids_collected) else (
                    'partial' if reused_goals else 'fresh'
                ),
            })
            session._append_action_result(
                act, aid,
                f"(run_parallel {aid} dispatched {len(job_ids_collected)} jobs"
                f"{_reuse_note}: {', '.join(job_ids_collected)})",
                is_native,
            )
            yield from session._answer_remaining_tool_calls(turn_actions, action_idx, is_native, action_seq)
            yield ConvEvent('assistant_done', {'turns': step + 1, 'swarms': swarms + len(job_ids_collected), 'stop_cause': 'natural'})
            return 'return'
        except Exception as e:
            err = str(e) or e.__class__.__name__
            try:
                yield ConvEvent('action_result', {'id': aid, 'error': err})
            except Exception:
                pass
            try:
                session._append_action_result(
                    act, aid, f'(run_parallel {aid} failed: {err})', is_native, ok=False,
                )
            except Exception:
                pass
        return None

def dispatch_flow_action(session, act, aid, is_native, *, turn_actions, action_idx, action_seq, step, swarms) -> Iterator[Any]:
    """Start a run_flow graph in the background and close the turn.

    The send loop already refused plan mode, no_delegation, and a missing
    worker route (``run_flow`` is in ``DELEGATION_KINDS``) and emitted
    ``action_start``. Generator return is ``None`` or ``"return"``.
    """
    from .conversation import ConvEvent
    from . import flows

    def _fail(message: str) -> Iterator[Any]:
        yield ConvEvent('action_result', {'id': aid, 'error': message})
        session._append_action_result(act, aid, f'(run_flow {aid} failed: {message})', is_native)

    repo_override = ''
    if (getattr(act, 'repo', '') or '').strip():
        _abs, _err = session._validate_target_repo(act.repo)
        if _err:
            yield from _fail(f'target repo {act.repo} is not a valid git repository')
            return None
        repo_override = _abs
    if not (repo_override or (session.config.repo or '').strip()):
        yield from _fail('No workspace directory (config.repo) is open.')
        return None
    try:
        run_id, _summary, objective = flows.launch(
            session,
            graph=act.graph,
            flow_input=act.flow_input,
            continue_from=act.continue_from,
            goal=act.goal,
            repo=repo_override,
        )
    except flows.FlowCallError as exc:
        yield from _fail(str(exc))
        return None
    node_ids = [
        str(node.get('id')) for node in (act.graph.get('nodes') or [])
        if isinstance(node, dict) and node.get('id')
    ]
    message = (
        f'Started flow {run_id} in the background (nodes: {", ".join(node_ids)}). '
        'You will be woken when it is done, failed, stuck, stopped, interrupted or '
        'waiting at a gate; node jobs show in the tracker. Background start is not completion.'
    )
    yield ConvEvent('swarm_pending', {'job_ids': [run_id], 'objective': objective, 'status': 'running'})
    yield ConvEvent('action_result', {'id': aid, 'job_id': run_id, 'status': 'pending', 'message': message})
    session._append_action_result(act, aid, f'(run_flow {aid} dispatched in background: {message})', is_native)
    yield from session._answer_remaining_tool_calls(turn_actions, action_idx, is_native, action_seq)
    yield ConvEvent('assistant_done', {'turns': step + 1, 'swarms': swarms + 1, 'stop_cause': 'natural'})
    return 'return'


def dispatch_flow_control_action(session, act, aid, is_native) -> Iterator[Any]:
    """Answer, resume, cut or stop a flow run of this session (turn continues)."""
    from .conversation import ConvEvent
    from . import flows

    def _fail(message: str) -> Iterator[Any]:
        yield ConvEvent('action_result', {'id': aid, 'error': message})
        session._append_action_result(act, aid, f'(flow_control {aid} failed: {message})', is_native)

    if getattr(session.config, 'no_delegation', False):
        yield from _fail('delegation is disabled for workers')
        return None
    if not (session.config.repo or '').strip():
        yield from _fail('No workspace directory (config.repo) is open.')
        return None
    if act.control in ('answer', 'resume', 'restart'):
        probe = getattr(session, '_worker_delegation_available', None)
        if callable(probe) and not probe():
            yield from _fail('no working worker route is available for this session')
            return None
    try:
        text = flows.control(session, act.run_id, act.control, act.answer, act.reason,
                             extra_steps=act.extra_steps)
    except flows.FlowCallError as exc:
        yield from _fail(str(exc))
        return None
    record = (getattr(session, '_flow_runs', None) or {}).get(act.run_id) or {}
    objective = record.get('objective') or ''
    if act.control in ('answer', 'resume', 'restart') and record.get('status') == 'running':
        yield ConvEvent('swarm_pending', {
            'job_ids': [act.run_id], 'objective': objective, 'status': 'running',
        })
    elif act.control == 'stop' and record.get('status') in flows.TERMINAL_STATUSES:
        # Stopped at once: close the pill now; no wake turn follows.
        stopped = flows.FlowWake(act.run_id, str(record.get('status')), str(record.get('delivered') or ''),
                                 {'reason': 'stopped by request'})
        yield ConvEvent('swarm_result', {
            'job_id': act.run_id, 'objective': objective, 'result': flows.wake_result(stopped),
        })
    yield ConvEvent('action_result', {'id': aid, 'job_id': act.run_id, 'status': 'ok', 'message': text})
    session._append_action_result(act, aid, f'(flow_control {aid}: {text})', is_native)
    return None


def dispatch_route_task_action(session, act, aid, is_native) -> Iterator[Any]:
    """Assemble tool-results for ``route_task`` (peeled from ``_send_locked_inner``).

Yields the same ConvEvent stream. Generator return value is ``None``
(continue the action loop) or ``"return"`` (close the turn / exit send).
"""
    from .conversation import ConvEvent
    if not _puppetmaster_available():
        error_msg = 'puppetmaster CLI not available in this environment'
        yield ConvEvent('action_result', {'id': aid, 'error': error_msg})
        session._append_action_result(act, aid, f'(route_task {aid} failed: {error_msg})', is_native)
        return None
    instruction = act.instruction or act.arguments.get('instruction') or ''
    role = act.arguments.get('role') or 'explore'
    try:
        import json
        cmd = _puppetmaster_cmd('route', instruction, '--role', role, '--json')
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', timeout=60)
        output = p.stdout or ''
        if p.returncode != 0:
            raise Exception(f'Exit code {p.returncode}: {output}')
        route_data = json.loads(output)
        model_id = route_data.get('model_id') or 'unknown'
        adapter = route_data.get('adapter') or 'unknown'
        cost = route_data.get('nominal_cost_usd', 0.0) or route_data.get('estimated_cost_usd', 0.0)
        reason = route_data.get('reason') or 'No reasoning provided.'
        res_str = f'**Routed Model**: {model_id} (via {adapter})\n**Estimated Cost**: ${cost:.6f}\n**Reasoning**: {reason}'
        yield ConvEvent('action_result', {'id': aid, 'num': 1, 'types': ['route_task'], 'adapter': 'local', 'mode': 'tool', 'artifacts': [{'type': 'route_task', 'headline': f'Routed to {model_id} (${cost:.6f})'}]})
        session._append_action_result(act, aid, f"(route_task for '{instruction}' returned):\n{res_str}", is_native)
    except Exception as e:
        yield ConvEvent('action_result', {'id': aid, 'error': str(e)})
        session._append_action_result(act, aid, f"(route_task for '{instruction}' failed: {e})", is_native)
    return None

def dispatch_memory_action(session, act, aid, is_native) -> Iterator[Any]:
    """Assemble tool-results for ``memory`` (peeled from ``_send_locked_inner``).

Yields the same ConvEvent stream. Generator return value is ``None``
(continue the action loop) or ``"return"`` (close the turn / exit send).
"""
    from .conversation import ConvEvent
    try:
        op = act.memory_action
        if op == 'add':
            if session._auto_mode:
                res_str = 'Memory add ignored: durable-memory proposals are disabled in Autopilot (unattended). Use Settings > Agent Memory for manual adds, or run interactively.'
            else:
                text = (act.memory_content or '').strip()
                cat = (act.memory_category or 'general').strip() or 'general'
                if not text:
                    raise ValueError('memory add requires content')
                already = any(((q.get('text') or '').strip().lower() == text.lower() for q in session._turn_memory_queue))
                if _MEMORY_SECRET_RE.search(text):
                    res_str = (
                        "Refused: memory add looks like it contains secrets "
                        "(API keys, tokens, or passwords). Do not save credentials "
                        "to durable memory."
                    )
                elif already:
                    res_str = f"Already queued for end-of-turn Save/Skip: '{text}' (category: {cat}). Not persisted yet."
                else:
                    session._turn_memory_queue.append({'text': text, 'category': cat})
                    res_str = f"Queued for end-of-turn Save/Skip (not persisted yet): '{text}' (category: {cat}). The user will confirm after this turn finishes."
        elif op == 'remove':
            ok = session._memory.remove(act.memory_id)
            if ok:
                res_str = f'Successfully removed memory entry with ID {act.memory_id}.'
            else:
                res_str = f'Error: memory entry with ID {act.memory_id} not found.'
        elif op == 'update':
            ok = session._memory.update(act.memory_id, act.memory_content)
            if ok:
                res_str = f"Successfully updated memory entry {act.memory_id} to: '{act.memory_content}'"
            else:
                res_str = f'Error: memory entry with ID {act.memory_id} not found.'
        elif op == 'list':
            entries = session._memory.visible_to(getattr(session.config, 'repo', '') or '')
            if entries:
                items = '\n'.join((f'- [{e.id}] ({e.category}): {e.text}' for e in entries))
                res_str = f'Durable memory entries:\n{items}'
            else:
                res_str = 'Durable memory is empty.'
        else:
            raise ValueError(f'Unknown memory action: {op}')
        yield ConvEvent('action_result', {'id': aid, 'num': 1, 'types': ['memory'], 'adapter': 'local', 'mode': 'tool', 'artifacts': [{'type': 'memory', 'headline': f'Memory {op} succeeded'}]})
        session._append_action_result(act, aid, res_str, is_native)
    except Exception as e:
        yield ConvEvent('action_result', {'id': aid, 'error': str(e)})
        session._append_action_result(act, aid, f'(memory tool execution failed: {e})', is_native)
    return None
