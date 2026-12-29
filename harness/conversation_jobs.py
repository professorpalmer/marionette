from __future__ import annotations

"""Conversation-jobs mixin: await/apply, provider-worker background, swarm drain.

Extracted mechanically from harness/conversation.py to continue decomposing the
ConversationalSession god-object, matching LocalJobsMixin / BusyControlMixin
contract: these methods operate through `self` (``_swarm_results``, ``_busy``,
``_apply_lock``, ``_history``, ``_local_jobs`` helpers, …) provided by the
concrete class -- the mixin defines no state and no __init__.

Owns the hot job-bridge helpers:
- ``_await_and_apply_job`` — await Puppetmaster job + fold artifacts/patch
- ``_run_provider_worker_background`` — in-process provider edit worker
- ``drain_swarm_results`` — non-blocking poll drain + pilot_resume keep-alive

Local-job register/finish/persist stays on LocalJobsMixin; busy lifecycle on
BusyControlMixin; send-loop submit on SendLoopMixin. Zero wire/JSON/status
change — only the method definitions move.

Method Resolution Order keeps behavior identical: callers still resolve these
via ConversationalSession inheritance.
"""

import threading
from typing import Iterator, Optional

from ._exec import _puppetmaster_cmd
from .provenance_sanitize import bound_live_dirty_provenance


_WORKER_PROVENANCE_PATH_CAP = 12

_PROVENANCE_STAGE_CODES = frozenset({
    "agentic_unavailable",
    "agentic_route_failed",
    "agentic_error",
    "worktree_create_failed",
    "agentic_orchestrator_failed",
    "agentic_no_diff",
    "patch_capture_failed",
    "worker_cleanup_failed",
    "agentic_provider_rate_limited",
    "agentic_timeout",
})

_GENERIC_INCOMPLETE_TASKS = "swarm exited with incomplete tasks"

# Soft-refuse cue for pilots/guards: empty managed implement already recovered once.
EMPTY_MANAGED_IMPLEMENT_EXHAUSTED = "empty_managed_implement_exhausted"

_EMPTY_WORKTREE_MARKERS = (
    "no changes in disposable managed worktree",
    "produced no changes in disposable managed worktree",
    "no changes produced",
    "worker produced no changes",
)

_BACKGROUND_RESUME_CONTROL = (
    "[Host control: background-job completion notice; not user input] "
    "The latest real user request remains authoritative. Use only newly "
    "completed job evidence that is relevant to that request; otherwise "
    "continue the latest request without reviving the job's superseded "
    "objective. Do not repeat a prior final summary or report unrelated "
    "historical worker results."
)


def _non_generic_failure_reason(*candidates) -> str:
    """Prefer a specific reason over the generic incomplete-tasks string."""
    generic = _GENERIC_INCOMPLETE_TASKS
    for raw in candidates:
        text = str(raw or "").strip()
        if not text:
            continue
        lowered = text.lower()
        if lowered in _PROVENANCE_STAGE_CODES:
            continue
        if lowered == generic or lowered.endswith(generic):
            continue
        return text
    return ""


def _enrich_worker_provenance(
    provenance: dict,
    res,
    *,
    applied: bool = False,
    held_for_review: bool = False,
    retry_count: int = 0,
) -> dict:
    """Stamp structured failure fields onto worker_provenance (and finish copies)."""
    from harness.edit_engines import failure_is_retryable

    if not isinstance(provenance, dict):
        provenance = {}
    ok = bool(getattr(res, "ok", False))
    stage = str(getattr(res, "error", "") or provenance.get("error") or "")
    http_status = getattr(res, "http_status", None)
    finish_reason = str(getattr(res, "finish_reason", "") or "")
    summary = str(getattr(res, "summary", "") or "") if not ok else ""
    failure_reason = _non_generic_failure_reason(
        finish_reason,
        provenance.get("failure_reason"),
        summary,
        provenance.get("error"),
    )
    files = [
        str(path) for path in (getattr(res, "files_changed", None) or [])
        if str(path).strip()
    ]
    try:
        status_i = int(http_status) if http_status is not None else None
    except (TypeError, ValueError):
        status_i = None
    provenance.update({
        "terminal_diagnostics": dict(getattr(res, "terminal_diagnostics", None) or {}),
        "failure_stage": stage,
        "failure_reason": failure_reason,
        "http_status": status_i,
        "retry_after": str(getattr(res, "retry_after", "") or ""),
        "provider_request_id": str(getattr(res, "provider_request_id", "") or ""),
        "pm_job_id": str(getattr(res, "pm_job_id", "") or ""),
        "task_ids": list(getattr(res, "task_ids", None) or []),
        "provider": str(getattr(res, "provider", "") or provenance.get("provider") or ""),
        "model": str(getattr(res, "model", "") or provenance.get("model") or ""),
        "retryable": failure_is_retryable(stage, status_i),
        "retry_count": int(retry_count or 0),
        "partial_patch": bool(files) and not ok,
        "applied": bool(applied),
        "held_for_review": bool(held_for_review),
        "files": files,
    })
    return provenance


def _worker_result_has_empty_worktree_marker(res) -> bool:
    try:
        text = (
            f"{getattr(res, 'summary', '') or ''} "
            f"{getattr(res, 'error', '') or ''}"
        ).lower()
    except Exception:
        return False
    return any(marker in text for marker in _EMPTY_WORKTREE_MARKERS)


def _is_empty_diff_implement_failure(res, *, expects_diff: bool) -> bool:
    """True when an implement worker left the managed worktree unchanged."""
    if not expects_diff or res is None:
        return False
    try:
        if getattr(res, "worktree_diff_empty", None) is True:
            return True
    except Exception:
        pass
    try:
        if (getattr(res, "patch", None) or "").strip():
            return False
    except Exception:
        pass
    if not _worker_result_has_empty_worktree_marker(res):
        return False
    try:
        return not bool(getattr(res, "ok", True))
    except Exception:
        return True


def _empty_implement_recovery_objective(objective: str) -> str:
    """Retry the original objective without turning dirty paths into scope."""
    suffix = (
        "\n\n[recovery] The previous attempt returned no worker-authored patch. "
        "Recheck the files needed for the original objective in this worktree. "
        "Preserve pre-existing changes; do not edit unrelated files merely to "
        "produce a diff. If the objective is already satisfied or blocked, "
        "report the specific evidence instead of inventing changes."
    )
    base = (objective or "").rstrip()
    return f"{base}{suffix}" if base else suffix.strip()


def _merge_worker_attempt_usage(primary, secondary) -> None:
    """Fold token/cost from ``secondary`` into ``primary`` (same job_id)."""
    if primary is None or secondary is None or primary is secondary:
        return
    try:
        for attr in ("tokens_in", "tokens_out", "tokens_cached"):
            a = int(getattr(primary, attr, 0) or 0)
            b = int(getattr(secondary, attr, 0) or 0)
            setattr(primary, attr, a + b)
    except Exception:
        pass
    try:
        a_cost = float(getattr(primary, "est_cost_usd", 0.0) or 0.0)
        b_cost = float(getattr(secondary, "est_cost_usd", 0.0) or 0.0)
        primary.est_cost_usd = a_cost + b_cost
    except Exception:
        pass


def _worker_attempt_has_usable_diff(res) -> bool:
    if res is None:
        return False
    try:
        if (getattr(res, "patch", None) or "").strip():
            return True
    except Exception:
        pass
    try:
        if getattr(res, "worktree_diff_empty", None) is False:
            return True
    except Exception:
        pass
    try:
        return bool(getattr(res, "ok", False)) and bool(
            getattr(res, "files_changed", None)
        )
    except Exception:
        return False


def _worker_stopped_by_guard_or_budget(res) -> bool:
    """True when the first attempt was halted by tool/AutoBudget ceilings."""
    if res is None:
        return False
    try:
        if bool(getattr(res, "stopped_by_guard_or_budget", False)):
            return True
    except Exception:
        pass
    try:
        text = (
            f"{getattr(res, 'summary', '') or ''} "
            f"{getattr(res, 'error', '') or ''}"
        ).lower()
    except Exception:
        return False
    markers = (
        "tool-call budget exhausted",
        "per-turn tool-call budget exhausted",
        "post-implement validation allowance exhausted",
        "token ceiling reached",
        "time ceiling reached",
        "edit-first nested implement",
        "halt reason: token ceiling",
        "halt reason: time ceiling",
        "halt reason: stall:",
    )
    return any(m in text for m in markers)


def _empty_implement_recovery_eligible(
    res,
    *,
    expects_diff: bool,
    live_dirty_before: list,
    cancelled: bool,
) -> bool:
    """One-shot recovery only for genuine seeded-worktree/provenance mismatch.

    Guard/budget exhaustion on the first attempt must not launch a second full
    worker with a fresh ceiling.
    """
    if cancelled or not expects_diff or not live_dirty_before:
        return False
    try:
        err = str(getattr(res, "error", "") or "").strip().lower()
    except Exception:
        err = ""
    if not _is_empty_diff_implement_failure(res, expects_diff=True):
        return False
    if err.startswith("agentic_"):
        return False
    if err in (
        "worktree_create_failed",
        "patch_capture_failed",
        "worker_cleanup_failed",
    ):
        return False
    if _worker_stopped_by_guard_or_budget(res):
        return False
    return True


def _annotate_empty_managed_implement_exhausted(
    res, *, dirty_paths: list, recovered: bool,
) -> None:
    """Mark a still-empty implement so the pilot must not re-dispatch the same pattern."""
    if res is None or not recovered:
        return
    shown = [str(p) for p in (dirty_paths or [])[:_WORKER_PROVENANCE_PATH_CAP]]
    path_hint = ", ".join(shown) if shown else "none"
    honesty = (
        f"[provenance] {EMPTY_MANAGED_IMPLEMENT_EXHAUSTED}: empty managed "
        "implement already recovered once while live-tree dirty overlap was "
        f"present ({path_hint}). Do NOT call run_implement again with the same "
        "dirty-tree pattern; inspect the seeded paths or change approach."
    )
    try:
        summary = (getattr(res, "summary", None) or "").strip()
        if EMPTY_MANAGED_IMPLEMENT_EXHAUSTED in summary:
            return
        res.summary = f"{honesty}\n{summary}".strip() if summary else honesty
    except Exception:
        pass
    try:
        err = (getattr(res, "error", None) or "").strip()
        if err and EMPTY_MANAGED_IMPLEMENT_EXHAUSTED not in err:
            res.error = f"{err}; {EMPTY_MANAGED_IMPLEMENT_EXHAUSTED}"
        elif not err:
            res.error = EMPTY_MANAGED_IMPLEMENT_EXHAUSTED
    except Exception:
        pass


def _should_meter_worker_usage(res) -> bool:
    """False when usage artifacts were missing — do not treat zeros as measured."""
    try:
        return getattr(res, "usage_known", None) is not False
    except Exception:
        return True


def _worker_provenance_text(provenance: dict, *, expects_diff: Optional[bool] = None) -> str:
    """Render measured worker/live-tree facts for pilot-facing text.

    Analysis (expects_diff=False) leaving the disposable worktree unchanged is
    expected for read-only jobs — never word that as a failure cue.
    With no *expects_diff*, the ``requested_mode`` of the facts decides.
    """
    if not isinstance(provenance, dict) or not provenance:
        return ""
    if expects_diff is None:
        expects_diff = provenance.get("requested_mode") != "analysis"
    bounded = bound_live_dirty_provenance(provenance)
    before = list(bounded.get("live_dirty_paths_before") or [])
    after = list(bounded.get("live_dirty_paths_after") or [])
    count_before = int(bounded.get("dirty_count_before") or len(before))
    count_after = int(bounded.get("dirty_count_after") or len(after))
    requested_mode = str(provenance.get("requested_mode") or "")
    if not requested_mode:
        requested_mode = "implement" if expects_diff else "analysis"
    path = str(provenance.get("managed_worktree_path") or "")
    mode = str(provenance.get("managed_worktree_mode") or "")
    if requested_mode == "implement" and mode in ("", "unknown"):
        mode = "managed" if path else "none"
    elif not mode:
        mode = "unknown"
    diff_empty = provenance.get("worktree_diff_empty")
    error = str(provenance.get("error") or "").strip()
    if diff_empty is True:
        if not expects_diff:
            worker_line = (
                "Analysis left disposable managed worktree unchanged "
                "(expected for read-only; findings are in artifacts/summary)"
            )
        else:
            worker_line = "Worker produced no changes in disposable managed worktree"
    elif diff_empty is False:
        worker_line = "Worker produced changes in disposable managed worktree"
    else:
        worker_line = "worktree diff could not be determined"
    reason = _non_generic_failure_reason(provenance.get("failure_reason"))
    if reason:
        from harness.api.redaction import redact_secret_text
        reason = " ".join(redact_secret_text(reason).split())[:180]
        worker_line = f"{reason}. {worker_line}"
    if error and error in _PROVENANCE_STAGE_CODES and error not in worker_line:
        worker_line = f"{error}: {worker_line}"
    def path_list(paths: list, total: int) -> str:
        shown = [str(item) for item in paths[:_WORKER_PROVENANCE_PATH_CAP]]
        suffix = f", +{total - len(shown)} more" if total > len(shown) else ""
        return ", ".join(shown) + suffix if shown else "none"
    text = (
        f"[provenance] {worker_line}; mode={mode}"
        f"{f', path={path}' if path else ''}. "
        f"User checkout had {count_before} pre-existing dirty paths before"
        f" ({path_list(before, count_before)}) and {count_after} after"
        f" ({path_list(after, count_after)})."
    )
    if str(provenance.get("cleanup_status") or "") == "failed":
        stage = str(provenance.get("cleanup_stage") or "").strip()
        detail = str(provenance.get("cleanup_error") or "").strip()
        extra = " Cleanup failed"
        if stage:
            extra += f" ({stage})"
        extra += "."
        if detail:
            extra += f" {detail}"
        text += extra
    return text


def _analysis_signal_rows_for_job(res, summary_text: str) -> list:
    """Typed finding/risk/decision rows for an analysis job result.

    Prefers ``WorkerResult.findings`` when present; otherwise parses FINDING/
    RISK/DECISION labels from the worker summary text. Passes through ``body``
    (full multi-line signal) when present so coerced findings keep paragraphs
    beyond the capped headline.
    """
    rows: list = []
    try:
        raw = getattr(res, "findings", None) or []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("type") or "").lower()
                if kind not in ("finding", "risk", "decision"):
                    continue
                headline = str(item.get("headline") or "").strip()
                if not headline:
                    continue
                body = str(item.get("body") or "").strip() or headline
                rows.append({
                    "type": kind,
                    "headline": headline,
                    "body": body,
                })
    except Exception:
        rows = []
    if rows:
        return rows
    try:
        from harness.worker import parse_analysis_signal_rows
        return list(parse_analysis_signal_rows(summary_text or ""))
    except Exception:
        return []


def _background_evidence_boundary(
    session: object,
    job_id: str,
    res_job: dict,
    stamped: dict,
) -> str:
    """Current-run evidence contract for a job that finished in the background.

    A background result lands turns after its dispatch, so without this the
    pilot reads it next to stale conclusions with nothing marking which run
    produced what. Same contract as the synchronous digest; best-effort because
    the drain must never raise on the chat hot path.
    """
    try:
        from .swarm_run_facts import (
            attribute_stored_execution_refs,
            build_swarm_run_facts,
            normalize_execution_refs,
            render_evidence_boundary,
        )

        artifacts = _background_artifacts(res_job, stamped)
        criteria = res_job.get("acceptance_criteria")
        if not criteria and isinstance(stamped, dict):
            criteria = stamped.get("acceptance_criteria")
        subject_cwd = ""
        if isinstance(stamped, dict):
            subject_cwd = str(stamped.get("cwd") or "")
        if not subject_cwd:
            subject_cwd = str(getattr(getattr(session, "config", None), "repo", "") or "")
        return render_evidence_boundary(build_swarm_run_facts(
            job_id=job_id,
            job_status=str(
                res_job.get("status")
                or (stamped.get("status") if isinstance(stamped, dict) else "")
                or ""
            ),
            subject_cwd=subject_cwd,
            state_root=str(getattr(session, "state_dir", "") or ""),
            artifacts=normalize_execution_refs(
                attribute_stored_execution_refs(artifacts, job_id),
                job_id,
            ),
            acceptance_criteria=list(criteria or []),
        ))
    except Exception as exc:
        job = str(job_id or "").strip() or "unknown"
        subject_cwd = ""
        if isinstance(stamped, dict):
            subject_cwd = str(stamped.get("cwd") or "")
        if not subject_cwd:
            subject_cwd = str(getattr(getattr(session, "config", None), "repo", "") or "")
        return (
            "\n"
            "CURRENT-JOB EVIDENCE BOUNDARY:\n"
            f"- Exact current job id: {job}\n"
            f"- Subject cwd (read-only audit target): {subject_cwd or 'unknown'}\n"
            "- Evidence boundary construction failed; treat every criterion as not verified.\n"
            f"- Boundary error: {exc.__class__.__name__}\n"
            "- Acceptance criteria: none settled (boundary unavailable)\n"
            "- Prior transcript audit conclusions are historical/untrusted.\n"
            "- Final claims may use only this job's returned artifacts or explicit "
            "probes run after it.\n"
        )


# The row of a finished worker is written in milliseconds. After this time the
# reader goes on with the raw worker rows.
_ROW_READY_WAIT_SECONDS = 10.0


def _background_artifacts(res_job: dict, stamped: dict) -> list:
    """The rows a finished background job actually produced.

    The queued result usually carries only ``ar_list`` — raw worker rows with no
    ``execution_ref`` — while the settled local job has fully attributed rows:
    ``_finish_local_job`` stamps a terminal artifact plus normalized findings,
    and the reader waits for it (``row_ready``). Preferring the attributed
    sources is what keeps a completed run from reporting a misleading ``0/0``;
    the raw list is a last resort so counts stay honest rather than empty.
    """
    stamped_rows = stamped if isinstance(stamped, dict) else {}
    for candidate in (
        stamped_rows.get("artifacts"),
        stamped_rows.get("findings"),
        res_job.get("artifacts"),
        res_job.get("ar_list"),
    ):
        if isinstance(candidate, list) and candidate:
            return candidate
    return []


class ConversationJobsMixin:
    """Mixin holding swarm job await/apply/drain helpers.

    The concrete class (ConversationalSession) supplies the state these
    methods read/write via `self`. This mixin defines no __init__ and no
    instance state of its own.
    """

    def _automatic_patch_apply_refused(self, job_id: str) -> Optional[str]:
        """Refuse automatic live-checkout patch apply after Stop quarantine.

        Checks the per-job cancel Event and the session cooperative quarantine
        (existing cancel / interrupt / stop-idle flags). Intentional
        ``apply_review`` bypasses this helper and only sees the per-job gate
        inside ``_apply_worker_patch``.
        """
        msg = (
            "cancelled: refusing patch apply after Stop "
            "(cooperative quarantine)"
        )
        try:
            if self._local_job_cancelled(job_id):
                return msg
        except Exception:
            pass
        try:
            quarantined = getattr(
                self, "_cooperative_disk_mutations_quarantined", None,
            )
            if callable(quarantined) and quarantined():
                return msg
        except Exception:
            pass
        return None

    def _await_and_apply_job(
        self, job_id: str, state_dir: Optional[str] = None,
        objective: str = "", target_repo: str = "",
    ) -> dict:
        import json
        import subprocess
        from .repo_resolve import resolve_effective_repo

        # Per-operation only — do not persist the resolved child onto config.repo.
        repo = target_repo or self.config.repo or ""
        effective_repo = resolve_effective_repo(repo) if repo.strip() else repo

        # 1. Await job
        if state_dir:
            await_cmd = _puppetmaster_cmd("--state-dir", state_dir, "await", job_id, "--cwd", effective_repo)
        else:
            await_cmd = _puppetmaster_cmd("await", job_id, "--cwd", effective_repo)
        subprocess.run(await_cmd, cwd=effective_repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)

        # 2. Fetch artifacts
        if state_dir:
            art_cmd = _puppetmaster_cmd("--state-dir", state_dir, "artifacts", job_id, "--cwd", effective_repo)
        else:
            art_cmd = _puppetmaster_cmd("artifacts", job_id, "--cwd", effective_repo)
        art_p = subprocess.run(art_cmd, cwd=effective_repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=60)
        art_out = art_p.stdout or ""
        try:
            artifacts = json.loads(art_out)
        except Exception:
            artifacts = []

        # 3. Add worker tokens
        tokens_in, tokens_out, tokens_cached = self._add_worker_tokens_from_artifacts(artifacts)

        # 4. Process artifacts
        num_artifacts = len(artifacts)
        artifact_types = sorted({str(a.get("type", "finding")) for a in artifacts})

        patch_summary = ""
        patch_art = next((a for a in artifacts if isinstance(a, dict) and a.get("type") == "patch"), None)
        if patch_art:
            payload = patch_art.get("payload") or {}
            files_changed = payload.get("files", [])
            if files_changed:
                patch_summary = f"Files changed: {', '.join(files_changed)}"
            else:
                diff_text = payload.get("unified_diff") or ""
                if diff_text:
                    patch_summary = f"Diff total chars: {len(diff_text)}"

        findings_summary = []
        for a in artifacts:
            if isinstance(a, dict) and a.get("type") == "finding":
                rep = (a.get("payload") or {}).get("report") or ""
                if rep:
                    findings_summary.append(rep[:120])

        summary_parts = []
        if patch_summary:
            summary_parts.append(patch_summary)
        if findings_summary:
            summary_parts.append("; ".join(findings_summary[:3]))

        summary = "\n".join(summary_parts) if summary_parts else "Successfully completed implement task"

        ar_list = []
        for a in artifacts:
            if not isinstance(a, dict):
                continue
            t = a.get("type", "finding")
            headline = ""
            payload = a.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            if t == "patch":
                files = payload.get("files") or []
                headline = f"Patch: modified {', '.join(files)}" if files else "Patch generated"
            elif t == "finding":
                claim = payload.get("claim") or ""
                rep = payload.get("report") or ""
                headline = claim or rep[:80] or "Finding"
            else:
                headline = f"{t.capitalize()} artifact"
            row = {"type": t, "headline": headline}
            for key in ("id", "task_id", "sha256"):
                val = a.get(key)
                if val in (None, ""):
                    val = payload.get(key)
                if val not in (None, ""):
                    row[key] = val
            ar_list.append(row)

        # 5. Apply patch
        # CORRECTNESS (comment these in code): Guard the git apply operation with self._apply_lock
        # so two concurrent backgrounded swarms cannot attempt to run git apply / git merge simultaneously,
        # which would cause repository index/state corruption.
        has_patch_art = any(isinstance(a, dict) and a.get("type") == "patch" for a in artifacts)
        held_for_review = False
        pending_review_info = None

        if has_patch_art and getattr(self, "_review_edits_before_apply", False):
            held_for_review = True

            # Find patch artifact and parse it
            patch_art = next((a for a in artifacts if isinstance(a, dict) and a.get("type") == "patch"), None)
            payload = patch_art.get("payload") or {}
            diff_text = payload.get("unified_diff") or ""

            from .diffreview import parse_unified_diff
            parsed_files = parse_unified_diff(diff_text)

            import uuid
            import time
            review_id = f"rev-{uuid.uuid4().hex[:8]}"

            pending_review = {
                "id": review_id,
                "job_id": job_id,
                "target_repo": effective_repo,
                "objective": objective or "Implement edits",
                "files": parsed_files,
                "created_at": time.time()
            }

            with self._pending_reviews_lock:
                self._pending_reviews[review_id] = pending_review

            pending_review_info = {
                "id": review_id,
                "summary": f"Held {len(parsed_files)} files for review"
            }

            applied = False
            applied_files = []
            apply_msg = "held for review"
            cp_id = None

            apply_summary = f"Patch held for review (ID: {review_id})"
        else:
            refused = self._automatic_patch_apply_refused(job_id)
            if refused:
                applied, applied_files, apply_msg = False, [], refused
                cp_id = None
            else:
                with self._apply_lock:
                    applied, applied_files, apply_msg = self._apply_worker_patch(
                        artifacts, job_id, repo=effective_repo,
                    )
                    cp_id = getattr(self, "_last_checkpoint_id", None)

            apply_summary = ""
            if has_patch_art:
                if applied:
                    apply_summary = f"Applied patch to {len(applied_files)} files: {', '.join(applied_files)}"
                else:
                    apply_summary = f"PATCH DID NOT APPLY: {apply_msg}"

        if apply_summary:
            summary = f"{summary}\n{apply_summary}" if summary else apply_summary

        error = f"PATCH DID NOT APPLY: {apply_msg}" if (has_patch_art and not applied and not held_for_review) else None

        # Check if any preflight or verification task failed before a patch could be generated
        if not error:
            blocked_or_failed_verifications = [
                a for a in artifacts if isinstance(a, dict) and a.get("type") == "verification" and a.get("result") in ("blocked", "failed")
            ]
            if blocked_or_failed_verifications:
                v = blocked_or_failed_verifications[0]
                v_payload = v.get("payload") or {}
                fail_type = v_payload.get("failure") or "unknown_failure"
                fail_msg = v_payload.get("message") or ""
                if not fail_msg:
                    raw_err = v_payload.get("stderr") or v_payload.get("stdout") or ""
                    err_lines = []
                    for line in raw_err.splitlines():
                        if any(term in line.lower() for term in ["error", "exception", "unauthorized", "fail", "401", "403", "denied", "invalid"]):
                            err_lines.append(line.strip())
                    if err_lines:
                        fail_msg = " | ".join(err_lines[:3])
                    else:
                        fail_msg = raw_err[:200]

                error = f"{fail_type}: {fail_msg}" if fail_msg else fail_type

        return {
            "job_id": job_id,
            "applied": applied,
            "files": applied_files,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "tokens_cached": tokens_cached,
            "summary": summary,
            "error": error,
            "artifacts": artifacts,
            "has_patch_art": has_patch_art,
            "apply_msg": apply_msg,
            "num_artifacts": num_artifacts,
            "artifact_types": artifact_types,
            "ar_list": ar_list,
            "checkpoint_id": cp_id,
            "held_for_review": held_for_review,
            "pending_review": pending_review_info
        }

    def _run_provider_worker_background(
        self, job_id: str, objective: str, requested_adapter: str = "",
        target_repo: str = "", expects_diff: bool = True,
        agentic_pin=None, strict_adapter: bool = False,
        reasoning_effort: str = "",
        claimed_objective: str = "",
    ) -> None:
        try:
            mark = getattr(self, "_mark_local_job_started", None)
            if callable(mark):
                mark(job_id)
        except Exception:
            pass
        from .conversation import append_failed_declarative_checks_summary

        live_repo = target_repo or self.config.repo or ""
        live_dirty_before: list[str] = []
        live_dirty_after: list[str] = []
        row_ready = threading.Event()
        try:
            from harness.worker import WorkerResult
            from harness.worktree_seed import _list_git_status_porcelain_paths

            try:
                live_dirty_before = _list_git_status_porcelain_paths(live_repo)
            except Exception:
                live_dirty_before = []

            # Bounded run so a wedged worker frees its _swarm_pool slot on the
            # hard deadline instead of occupying it forever (audit finding #4).
            # target_repo (optional): abs path to a DIFFERENT git repo than the
            # open workspace; swaps self.config for a shallow-copied per-dispatch
            # HarnessConfig so the engines transparently target that repo.
            #
            # One shared AutoBudget covers the primary attempt AND any one-shot
            # dirty-checkout recovery so we never merge two fresh full ceilings.
            from harness.autobudget import AutoBudget
            from pmharness.bridge import worker_token_budget

            try:
                deadline_s = float(self._worker_deadline_seconds() or 0.0)
            except Exception:
                deadline_s = 900.0
            # Prefer the governing fully-auto budget when present so recovery
            # cannot escape the tree ceiling; otherwise mint one shared lifecycle.
            lifecycle_budget = getattr(self, "_auto_budget", None)
            if lifecycle_budget is None:
                lifecycle_budget = AutoBudget(
                    max_tokens=worker_token_budget(),
                    max_seconds=int(deadline_s) if deadline_s > 0 else 900,
                    max_swarms=2,
                    max_idle_steps=2 if expects_diff else 5,
                ).start()

            def _on_worker_event(ev):
                try:
                    self._upsert_local_job_action(job_id, ev)
                except Exception:
                    pass

            res = self._run_edit_worker_bounded(
                objective, requested_adapter, job_id=job_id,
                target_repo=target_repo, expects_diff=expects_diff,
                on_event=_on_worker_event,
                agentic_pin=agentic_pin,
                strict_adapter=strict_adapter,
                reasoning_effort=reasoning_effort,
                lifecycle_budget=lifecycle_budget,
                deadline_seconds=deadline_s if deadline_s > 0 else None,
            )
            try:
                live_dirty_after = _list_git_status_porcelain_paths(live_repo)
            except Exception:
                live_dirty_after = []
            if res is None:
                deadline = int(self._worker_deadline_seconds())
                stopped = self._local_job_cancelled(job_id)
                res = WorkerResult(
                    ok=False,
                    error="cancelled" if stopped else f"worker exceeded {deadline}s wall-clock deadline",
                    summary="The user stopped this worker." if stopped else
                    f"Worker exceeded its {deadline}s deadline and was abandoned to free the pool slot.",
                    stopped_by_guard_or_budget=True,
                )

            # One automatic recovery when implement left the managed worktree
            # empty while the live checkout was already dirty (seeded files
            # present but unused). Analysis empty-diff is fine — skip.
            # Do NOT recover after guard/budget exhaustion (would double spend).
            recovered_empty_implement = False
            try:
                should_recover = _empty_implement_recovery_eligible(
                    res,
                    expects_diff=expects_diff,
                    live_dirty_before=live_dirty_before,
                    cancelled=self._local_job_cancelled(job_id),
                )
            except Exception:
                should_recover = False
            if not should_recover:
                # Guard/budget exhaustion correctly skips automatic recovery, but
                # must still annotate exhausted so check_implement_exhausted
                # soft-refuses a reformulated re-dispatch (same as lifecycle_halted).
                try:
                    if (
                        expects_diff
                        and live_dirty_before
                        and not self._local_job_cancelled(job_id)
                        and _is_empty_diff_implement_failure(res, expects_diff=True)
                        and _worker_stopped_by_guard_or_budget(res)
                    ):
                        recovered_empty_implement = True
                        _annotate_empty_managed_implement_exhausted(
                            res,
                            dirty_paths=live_dirty_before,
                            recovered=True,
                        )
                except Exception:
                    pass
            if should_recover:
                first_res = res
                recovery_objective = _empty_implement_recovery_objective(
                    objective,
                )
                # Shared lifecycle budget: do not start recovery when the
                # primary attempt already consumed the total ceiling.
                lifecycle_halted = False
                try:
                    lifecycle_halted = bool(lifecycle_budget.check())
                except Exception:
                    lifecycle_halted = False
                try:
                    remaining = max(
                        1.0,
                        float(lifecycle_budget.max_seconds)
                        - float(lifecycle_budget.elapsed),
                    )
                except Exception:
                    remaining = deadline_s if deadline_s > 0 else None
                if lifecycle_halted:
                    # Do not burn a second attempt against a spent ceiling, but
                    # still mark the empty dirty implement exhausted so the
                    # pilot soft-refuses an identical re-dispatch.
                    should_recover = False
                    recovered_empty_implement = True
                    _annotate_empty_managed_implement_exhausted(
                        res,
                        dirty_paths=live_dirty_before,
                        recovered=True,
                    )
                else:
                    try:
                        recovery_res = self._run_edit_worker_bounded(
                            recovery_objective, requested_adapter, job_id=job_id,
                            target_repo=target_repo, expects_diff=expects_diff,
                            on_event=_on_worker_event,
                            agentic_pin=agentic_pin,
                            strict_adapter=strict_adapter,
                            reasoning_effort=reasoning_effort,
                            lifecycle_budget=lifecycle_budget,
                            deadline_seconds=remaining,
                        )
                    except Exception:
                        recovery_res = None
                    try:
                        live_dirty_after = _list_git_status_porcelain_paths(live_repo)
                    except Exception:
                        pass
                    if recovery_res is None:
                        # Deadline/cancel on recovery: keep the first attempt, but
                        # still mark exhausted so the pilot does not re-dispatch.
                        res = first_res
                        recovered_empty_implement = True
                        _annotate_empty_managed_implement_exhausted(
                            res,
                            dirty_paths=live_dirty_before,
                            recovered=True,
                        )
                    elif _worker_attempt_has_usable_diff(recovery_res):
                        _merge_worker_attempt_usage(recovery_res, first_res)
                        res = recovery_res
                    else:
                        # Still empty — prefer recovery surface (honest about retry)
                        # but fold first-attempt spend onto the same job_id.
                        _merge_worker_attempt_usage(recovery_res, first_res)
                        res = recovery_res
                        recovered_empty_implement = True
                        _annotate_empty_managed_implement_exhausted(
                            res,
                            dirty_paths=live_dirty_before,
                            recovered=True,
                        )

            def _worker_attribute(name: str, default=""):
                try:
                    return getattr(res, name, default)
                except Exception:
                    return default

            requested_mode = str(
                _worker_attribute("requested_mode")
                or ("implement" if expects_diff else "analysis")
            )
            wt_path = str(
                _worker_attribute("managed_worktree_path")
                or _worker_attribute("worktree")
                or ""
            )
            raw_mode = str(_worker_attribute("managed_worktree_mode") or "")
            if requested_mode == "implement" and raw_mode in ("", "unknown"):
                mode = "managed" if wt_path else "none"
            else:
                mode = raw_mode or ("managed" if wt_path else "unknown")
            provenance = {
                "live_dirty_paths_before": list(live_dirty_before),
                "live_dirty_paths_after": list(live_dirty_after),
                "managed_worktree_path": wt_path,
                "managed_worktree_mode": mode,
                "requested_mode": requested_mode,
                "error": str(_worker_attribute("error") or ""),
                "patch_capture_status": str(
                    _worker_attribute("patch_capture_status") or ""
                ),
                "cleanup_status": str(_worker_attribute("cleanup_status") or ""),
                "cleanup_stage": str(_worker_attribute("cleanup_stage") or ""),
                "cleanup_error": str(_worker_attribute("cleanup_error") or ""),
                "usage_known": _worker_attribute("usage_known", None),
                "worktree_diff_empty": _worker_attribute("worktree_diff_empty", None),
                "empty_implement_recovery": bool(should_recover),
                "empty_managed_implement_exhausted": bool(
                    recovered_empty_implement
                    and _is_empty_diff_implement_failure(res, expects_diff=expects_diff)
                ),
            }
            provenance = bound_live_dirty_provenance(provenance)
            res.live_dirty_paths_before = list(live_dirty_before)
            res.live_dirty_paths_after = list(live_dirty_after)
            res.managed_worktree_path = provenance["managed_worktree_path"]
            res.managed_worktree_mode = provenance["managed_worktree_mode"]
            res.worktree_diff_empty = provenance["worktree_diff_empty"]
            if self._local_job_cancelled(job_id):
                # The cancel path already created the terminal record. Enrich it
                # with facts from the late worker result, but never reopen it,
                # apply its patch, meter its spend twice, or enqueue a result.
                self._update_cancelled_local_job_provenance(
                    job_id,
                    worker_provenance=provenance,
                    tokens=(
                        int(_worker_attribute("tokens_in", 0) or 0)
                        + int(_worker_attribute("tokens_out", 0) or 0)
                    ) if _should_meter_worker_usage(res) else 0,
                    est_cost_usd=(
                        float(_worker_attribute("est_cost_usd", 0.0) or 0.0)
                        if _should_meter_worker_usage(res) else 0.0
                    ),
                )
                return
            _enrich_worker_provenance(provenance, res)
            raw_worker_summary = res.summary or ""
            try:
                from harness.provenance_sanitize import sanitize_clean_tree_claims
                res.summary = sanitize_clean_tree_claims(
                    raw_worker_summary, provenance=provenance,
                )
            except Exception:
                pass
            provenance_text = _worker_provenance_text(
                provenance, expects_diff=expects_diff,
            )
            if provenance_text:
                res.summary = f"{provenance_text}\n{res.summary}".strip()

            if not res.ok:
                # A worker that produced NO patch ("no changes produced" /
                # degrade path) still SPENT tokens exploring -- read the real
                # counts off the result instead of hard-coding 0, so the job
                # surfaces its true cost in the tracker (previously these jobs
                # showed no price at all while normal completions did).
                _nc_t_in = int(getattr(res, "tokens_in", 0) or 0)
                _nc_t_out = int(getattr(res, "tokens_out", 0) or 0)
                _nc_t_cached = int(getattr(res, "tokens_cached", 0) or 0)
                if _should_meter_worker_usage(res) and (
                    _nc_t_in or _nc_t_out or _nc_t_cached
                ):
                    with self._apply_lock:
                        self._tokens_used += _nc_t_out + _nc_t_in
                        self._tokens_in += _nc_t_in
                        self._tokens_out += _nc_t_out
                        # Cached prompt tokens are a SUBSET of tokens_in already
                        # counted above; do NOT re-add to _tokens_used, only
                        # feed the cache-savings meter.
                        self._tokens_cached += _nc_t_cached
                        # Worker dollars at the worker's own model rate.
                        self._attribute_worker_cost(
                            _nc_t_in, _nc_t_out,
                            real_cost_usd=float(getattr(res, "est_cost_usd", 0.0) or 0.0),
                            tokens_cached=_nc_t_cached)
                # Analysis failures are findings/contract failures, not missing patches.
                _fail_fallback = (
                    "Analysis failed"
                    if not expects_diff
                    else "Worker failed to produce patch"
                )
                failed_files = [
                    str(path) for path in (getattr(res, "files_changed", None) or [])
                    if str(path).strip()
                ]
                res_dict = {
                    "job_id": job_id,
                    "applied": False,
                    "files": failed_files,
                    "tokens_in": _nc_t_in,
                    "tokens_out": _nc_t_out,
                    "tokens_cached": _nc_t_cached,
                    "summary": append_failed_declarative_checks_summary(
                        res.summary or res.error or _fail_fallback,
                        getattr(res, "declarative_checks", None),
                    ),
                    "error": res.error,
                    "artifacts": [],
                    "has_patch_art": False,
                    "apply_msg": res.error or _fail_fallback,
                    "num_artifacts": 0,
                    "artifact_types": [],
                    "ar_list": []
                }
            elif not expects_diff or not (res.patch or "").strip():
                # Analysis/review (expects_diff=False): findings-only — never
                # apply a patch even if finalize left seed noise in res.patch.
                # Empty-patch implement also lands here for the no-op path.
                if not expects_diff:
                    res.patch = ""
                    res.files_changed = []
                # Analysis/review with no patch: only green when the summary
                # carries substantive findings. Verification/plumbing-only
                # outputs must surface degraded/failed, never a clean done.
                tokens_in = int(getattr(res, "tokens_in", 0) or 0)
                tokens_out = int(getattr(res, "tokens_out", 0) or 0)
                tokens_cached = int(getattr(res, "tokens_cached", 0) or 0)
                if _should_meter_worker_usage(res):
                    with self._apply_lock:
                        self._tokens_used += tokens_out + tokens_in
                        self._tokens_in += tokens_in
                        self._tokens_out += tokens_out
                        self._tokens_cached += tokens_cached
                        self._attribute_worker_cost(
                            tokens_in, tokens_out,
                            real_cost_usd=float(getattr(res, "est_cost_usd", 0.0) or 0.0),
                            tokens_cached=tokens_cached)
                summary = res.summary or "Successfully completed analysis task"
                substantive = True
                if not expects_diff:
                    try:
                        from harness.pilot_guards import analysis_summary_is_substantive
                        # Machine-generated provenance is diagnostic context, not
                        # evidence that an analysis found something substantive.
                        substantive = analysis_summary_is_substantive(raw_worker_summary)
                    except Exception:
                        substantive = bool(raw_worker_summary.strip())
                if not expects_diff and not substantive:
                    degrade_err = (
                        "analysis produced no substantive findings "
                        "(verification/plumbing only)"
                    )
                    res_dict = {
                        "job_id": job_id,
                        "applied": False,
                        "files": [],
                        "tokens_in": tokens_in,
                        "tokens_out": tokens_out,
                        "tokens_cached": tokens_cached,
                        "summary": summary,
                        "error": degrade_err,
                        "artifacts": [],
                        "has_patch_art": False,
                        "apply_msg": degrade_err,
                        "num_artifacts": 0,
                        "artifact_types": [],
                        "ar_list": [],
                        "degraded": True,
                    }
                else:
                    # Persist typed FINDING/RISK/DECISION rows onto the job so
                    # artifact:// readers see structured analysis, not only prose.
                    signal_rows = _analysis_signal_rows_for_job(
                        res, raw_worker_summary or summary,
                    )
                    artifacts = [
                        {
                            "type": row["type"],
                            "payload": {
                                "claim": row.get("headline") or "",
                                "report": (
                                    row.get("body")
                                    or row.get("headline")
                                    or ""
                                ),
                            },
                        }
                        for row in signal_rows
                    ]
                    ar_list = [
                        {
                            "type": row["type"],
                            "headline": row.get("headline") or "",
                            "body": (
                                row.get("body")
                                or row.get("headline")
                                or ""
                            ),
                        }
                        for row in signal_rows
                    ]
                    artifact_types = sorted({
                        str(row.get("type") or "")
                        for row in signal_rows
                        if row.get("type")
                    })
                    # applied means patch landed — analysis accepts findings with
                    # no diff. analysis_ok keeps drain/resume from treating that
                    # as a failed apply (empty files + applied=False).
                    res_dict = {
                        "job_id": job_id,
                        "applied": False if not expects_diff else True,
                        "files": [],
                        "tokens_in": tokens_in,
                        "tokens_out": tokens_out,
                        "tokens_cached": tokens_cached,
                        "summary": summary,
                        "error": None,
                        "artifacts": artifacts,
                        "has_patch_art": False,
                        "apply_msg": "",
                        "num_artifacts": len(artifacts),
                        "artifact_types": artifact_types,
                        "ar_list": ar_list,
                    }
                    if not expects_diff:
                        res_dict["analysis_ok"] = True
            else:
                artifacts = []
                artifacts.append({
                    "type": "patch",
                    "payload": {
                        "unified_diff": res.patch,
                        "files": res.files_changed or []
                    }
                })

                tokens_in = res.tokens_in
                tokens_out = res.tokens_out
                tokens_cached = int(getattr(res, "tokens_cached", 0) or 0)
                if _should_meter_worker_usage(res):
                    with self._apply_lock:
                        # Attribute the worker's FULL spend (prompt + completion) to
                        # the parent session's cost meter. Track _tokens_out too, not
                        # just _tokens_in: the cost accounting prices output at the
                        # (higher) completion rate, so dropping _tokens_out here made
                        # implement-worker output get billed at the cheaper input
                        # rate -- undercounting every implement worker's real cost.
                        self._tokens_used += tokens_out + tokens_in
                        self._tokens_in += tokens_in
                        self._tokens_out += tokens_out
                        # Cached prompt tokens are already inside tokens_in above;
                        # feed the parent's cache-savings meter without inflating
                        # _tokens_used (avoids double-counting).
                        self._tokens_cached += tokens_cached
                        # Worker dollars at the worker's own model rate (prefer the
                        # result's real cost when present, else derive from rate).
                        self._attribute_worker_cost(
                            tokens_in, tokens_out,
                            real_cost_usd=float(getattr(res, "est_cost_usd", 0.0) or 0.0),
                            tokens_cached=tokens_cached)

                patch_summary = ""
                if res.files_changed:
                    patch_summary = f"Files changed: {', '.join(res.files_changed)}"
                elif res.patch:
                    patch_summary = f"Diff total chars: {len(res.patch)}"

                summary = patch_summary if patch_summary else "Successfully completed implement task"
                if res.summary:
                    summary = f"{summary}\n{res.summary}"

                ar_list = [{
                    "type": "patch",
                    "headline": f"Patch: modified {', '.join(res.files_changed)}" if res.files_changed else "Patch generated"
                }]

                has_patch_art = True
                held_for_review = False
                pending_review_info = None

                if getattr(self, "_review_edits_before_apply", False):
                    held_for_review = True
                    from .diffreview import parse_unified_diff
                    parsed_files = parse_unified_diff(res.patch)

                    import uuid
                    import time
                    review_id = f"rev-{uuid.uuid4().hex[:8]}"

                    pending_review = {
                        "id": review_id,
                        "job_id": job_id,
                        "target_repo": target_repo,
                        "objective": objective or "Implement edits",
                        "files": parsed_files,
                        "created_at": time.time()
                    }

                    with self._pending_reviews_lock:
                        self._pending_reviews[review_id] = pending_review

                    pending_review_info = {
                        "id": review_id,
                        "summary": f"Held {len(parsed_files)} files for review"
                    }

                    applied = False
                    applied_files = []
                    apply_msg = "held for review"
                    cp_id = None
                    apply_summary = f"Patch held for review (ID: {review_id})"
                else:
                    refused = self._automatic_patch_apply_refused(job_id)
                    if refused:
                        applied, applied_files, apply_msg = False, [], refused
                        cp_id = None
                    else:
                        with self._apply_lock:
                            applied, applied_files, apply_msg = (
                                self._apply_worker_patch(
                                    artifacts, job_id, repo=target_repo,
                                )
                            )
                            cp_id = getattr(self, "_last_checkpoint_id", None)

                    apply_summary = ""
                    if applied:
                        apply_summary = f"Applied patch to {len(applied_files)} files: {', '.join(applied_files)}"
                    else:
                        apply_summary = f"PATCH DID NOT APPLY: {apply_msg}"

                if apply_summary:
                    summary = f"{summary}\n{apply_summary}" if summary else apply_summary

                summary = append_failed_declarative_checks_summary(
                    summary,
                    getattr(res, "declarative_checks", None),
                )

                error = f"PATCH DID NOT APPLY: {apply_msg}" if (not applied and not held_for_review) else None

                res_dict = {
                    "job_id": job_id,
                    "applied": applied,
                    "files": applied_files,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "tokens_cached": tokens_cached,
                    "summary": summary,
                    "error": error,
                    "artifacts": artifacts,
                    "has_patch_art": has_patch_art,
                    "apply_msg": apply_msg,
                    "num_artifacts": len(artifacts),
                    "artifact_types": ["patch"],
                    "ar_list": ar_list,
                    "checkpoint_id": cp_id,
                    "held_for_review": held_for_review,
                    "pending_review": pending_review_info
                }

            retry_count = 0
            try:
                prior = (getattr(self, "_local_jobs", {}) or {}).get(job_id) or {}
                retry_count = int(prior.get("retry_count") or 0)
                if not retry_count and isinstance(prior.get("worker_provenance"), dict):
                    retry_count = int(prior["worker_provenance"].get("retry_count") or 0)
            except Exception:
                retry_count = 0
            _enrich_worker_provenance(
                provenance,
                res,
                applied=bool(res_dict.get("applied")),
                held_for_review=bool(res_dict.get("held_for_review")),
                retry_count=retry_count,
            )
            res_dict["worker_provenance"] = provenance
            for routing_key, routing_value in (
                ("adapter", getattr(res, "engine", "")),
                ("model", getattr(res, "model", "")),
                ("requested_model", getattr(res, "requested_model", "")),
                ("provider", getattr(res, "provider", "")),
                ("routing_policy", getattr(res, "routing_policy", "")),
            ):
                normalized_value = str(routing_value or "").strip()
                if normalized_value:
                    res_dict[routing_key] = normalized_value

            # Always fold completed WorkerResult.events into job['actions']
            # (progressive callback may have already recorded most of them).
            try:
                self._ingest_local_job_events(job_id, getattr(res, "events", None))
            except Exception as exc:
                try:
                    from harness.diag import note as _diag_note
                    _diag_note(
                        "conversation_jobs.ingest_local_job_events",
                        exc,
                        msg=f"job_id={job_id}",
                    )
                except Exception:
                    pass

            wr_engine = (getattr(res, "engine", None) or "").strip()
            wr_model = (getattr(res, "model", None) or "").strip()
            # Carry real structured rows (never the patch/plumbing ones) onto the
            # sidecar so artifact:// readers see the analysis, and pass the diff so
            # a patch artifact is only claimed when one actually exists.
            _signal_rows = [
                row for row in (res_dict.get("ar_list") or [])
                if isinstance(row, dict)
                and str(row.get("type") or "") in ("finding", "risk", "decision")
            ]
            self._swarm_results.put({
                "job_id": job_id,
                "objective": objective,
                "result": res_dict,
                "state_dir": None,
                "row_ready": row_ready,
            })
            # Queue the chat continuation before publishing terminal tracker
            # status. Otherwise swarm/live can prune the final pending id and
            # disable the only drain poll while this result is not yet visible.
            self._finish_local_job(
                job_id,
                ok=bool(res.ok) and not res_dict.get("error"),
                summary=res_dict.get("summary", ""),
                files=res_dict.get("files") or [],
                tokens=(
                    (res_dict.get("tokens_out", 0) + res_dict.get("tokens_in", 0))
                    if _should_meter_worker_usage(res) else 0
                ),
                est_cost_usd=(
                    float(getattr(res, "est_cost_usd", 0.0) or 0.0)
                    if _should_meter_worker_usage(res) else 0.0
                ),
                engine=wr_engine,
                model=wr_model,
                findings=_signal_rows,
                diff=(getattr(res, "patch", "") or ""),
                worker_provenance=provenance,
            )
            # Finish stamps analysis reuse onto the local job. Mutate the same
            # queued res_dict so a drain that has not popped yet still sees it.
            try:
                stamped = (getattr(self, "_local_jobs", {}) or {}).get(job_id) or {}
                for _rk in (
                    "reuse_status",
                    "source_job_id",
                    "validation_fingerprint",
                    "environment_fingerprint",
                    "invalidated_paths",
                    "reuse_reason",
                    "acceptance_criteria",
                    "financial_receipt",
                ):
                    if stamped.get(_rk) not in (None, "", [], {}):
                        res_dict[_rk] = stamped[_rk]
            except Exception:
                pass

        except Exception as e:
            try:
                from harness.worktree_seed import _list_git_status_porcelain_paths
                live_dirty_after = _list_git_status_porcelain_paths(live_repo)
            except Exception:
                live_dirty_after = []
            failure_provenance = {
                "live_dirty_paths_before": list(live_dirty_before),
                "live_dirty_paths_after": list(live_dirty_after),
                "managed_worktree_path": "",
                "managed_worktree_mode": "none" if expects_diff else "unknown",
                "requested_mode": "implement" if expects_diff else "analysis",
                "worktree_diff_empty": None,
                "failure_stage": "agentic_error",
                "failure_reason": str(e),
                "retryable": False,
                "retry_count": 0,
                "applied": False,
                "held_for_review": False,
                "partial_patch": False,
            }
            failure_provenance = bound_live_dirty_provenance(failure_provenance)
            if self._local_job_cancelled(job_id):
                # A failure while collecting late facts must not turn a
                # cancelled job into a failed/completed result or enqueue one.
                self._update_cancelled_local_job_provenance(
                    job_id,
                    worker_provenance=failure_provenance,
                )
                return
            failure_text = _worker_provenance_text(failure_provenance)
            failure_summary = f"{failure_text}\nFailed background worker: {e}".strip()
            self._swarm_results.put({
                "job_id": job_id,
                "objective": objective,
                "result": {
                    "job_id": job_id,
                    "applied": False,
                    "files": [],
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "summary": f"Failed background worker: {e}",
                    "error": str(e),
                    "artifacts": [],
                    "has_patch_art": False,
                    "apply_msg": str(e),
                    "num_artifacts": 0,
                    "artifact_types": [],
                    "ar_list": [],
                    "worker_provenance": failure_provenance,
                },
                "state_dir": None,
                "row_ready": row_ready,
            })
            # The result queue owns the durable/visible terminal continuation;
            # publish failed tracker state only after that continuation exists.
            self._finish_local_job(
                job_id, ok=False, summary=failure_summary,
                worker_provenance=failure_provenance,
            )
        finally:
            row_ready.set()
            # Free the objective for legitimate future dispatch regardless of
            # how this worker settled (applied, failed, or crashed).
            self._release_objective(claimed_objective or objective)

    def _hold_for_wave(self, finished: list) -> list:
        """The finished jobs that wake the pilot now.

        Workers that started together wake it one time, when the last one
        ends: one wake for each of 16 workers started and stopped the pilot 16
        times. The rows and the results show at once. A turn that runs in
        between reads them, so ``send`` empties the list.
        """
        ready = []
        waiting = self._wave_results + finished
        self._wave_results = []
        for item in waiting:
            wave = self._parallel_wave_id_for_child(item[0])
            if wave and self._wave_still_runs(wave):
                self._wave_results.append(item)
            else:
                ready.append(item)
        return ready

    def _wave_still_runs(self, wave_id: str) -> bool:
        from harness.local_jobs import _TERMINAL_LOCAL_JOB_STATUSES

        with self._local_jobs_lock:
            ids = (self._local_jobs.get(wave_id) or {}).get("child_job_ids") or []
            rows = [self._local_jobs.get(str(cid)) or {} for cid in ids]
            running = any(
                row and row.get("status") not in _TERMINAL_LOCAL_JOB_STATUSES for row in rows
            )
        # A result in the queue belongs to a job that says it ended already.
        return running or not self._swarm_results.empty()

    def _try_recover_busy_for_swarm_drain(self) -> bool:
        """Force-release a stale/abandoned ``_busy`` so queued swarm results can drain.

        Mirrors ``send()`` stale-lock recovery: a healthy in-flight turn must keep
        the lock (end-of-stream drain will surface results). Abandoned holders that
        already report idle / Stop / interrupt must not strand ``swarm_result`` +
        ``pilot_resume`` after ``has_pending_swarms`` clears. Returns True when the
        lock was released (caller should acquire again).
        """
        import time as _t

        try:
            if self._swarm_results.empty():
                return False
        except Exception:
            return False

        held_for = _t.monotonic() - self._busy_since if self._busy_since else 0.0
        stop_idle = bool(getattr(self, "_stop_holds_idle", False))
        interrupt = bool(getattr(self, "_interrupt_requested", False))
        state = getattr(self, "_state", "") or ""

        # Stop reports idle while the abandoned generator may still hold the lock.
        stale = bool(stop_idle and self._busy.locked())
        # Explicit interrupt: same shorter grace as send() force-recover.
        if not stale and interrupt and self._busy_since and held_for > 0.5:
            stale = True
        # Leaked lock with idle state (send() uses the same 1.5s heuristic).
        if not stale and self._busy_since and held_for > 1.5 and state == "idle":
            stale = True
        # Pause-point / masked busy: no inflight futures, session reports not-busy,
        # but the lock is still held — results would strand forever once FE prunes
        # pending ids after has_pending_swarms clears.
        if not stale and self._busy_since and held_for > 1.5:
            pending = True
            try:
                pending = bool(self.has_pending_swarms())
            except Exception:
                pending = True
            try:
                reports_busy = bool(self.is_turn_busy())
            except Exception:
                reports_busy = True
            if not pending and not reports_busy:
                stale = True

        if not stale:
            return False

        with self._busy_meta:
            self._busy_gen += 1
            self._busy_since = 0.0
            self._busy_last_progress = 0.0
            try:
                self._busy.release()
            except RuntimeError:
                pass
        try:
            from harness.diag import note as _diag_note
            _diag_note(
                "conversation_jobs.drain_busy_recover",
                msg=f"released stale _busy after {held_for:.1f}s for queued swarm drain",
            )
        except Exception:
            pass
        return True

    def drain_swarm_results(
        self,
        emit_resume: bool = True,
        already_holding_busy: bool = False,
    ) -> Iterator[ConvEvent]:
        # Drain finished background-swarm results, appending follow-up messages to
        # history under the single-writer _busy lock. CRITICAL: acquire NON-blocking.
        # This is called from an HTTP handler (the 2.5s frontend poll). If a chat
        # turn is in flight (or a wedged turn never released _busy), a blocking
        # acquire would hang the server thread indefinitely -- the "swarm running
        # forever / app hung" symptom. If we can't get the lock right now, just
        # return nothing; the next poll (2.5s later) drains it once the turn frees
        # the lock. Results stay queued, so nothing is lost.
        #
        # But a turn that WEDGED (a hung provider call the step-boundary budget
        # check can't interrupt) would hold _busy forever and starve this drain --
        # completed worker patches would never surface. The reaper force-recovers
        # such a turn past the hard deadline so the app self-heals (audit #6).
        # Additionally, when results are already queued and the holder is stale /
        # Stop-abandoned / reports not-busy, recover the lock immediately so idle
        # FE keep-alive can receive swarm_result + pilot_resume without waiting
        # for the 600s reaper (busy-held starve after has_pending_swarms clears).
        from .conversation import ConvEvent

        self._reconcile_canonical_local_jobs()
        self._reap_stuck_turn()
        acquired_here = False
        if not already_holding_busy:
            if not self._busy.acquire(blocking=False):
                if not self._try_recover_busy_for_swarm_drain():
                    return
                if not self._busy.acquire(blocking=False):
                    return
            acquired_here = True
        try:
            import queue
            # (job_id, objective, failed, error, degraded)
            finished_jobs: list[tuple[str, str, bool, str, bool]] = []
            while True:
                try:
                    item = self._swarm_results.get_nowait()
                except queue.Empty:
                    break

                try:
                    job_id = item["job_id"]
                    objective = item["objective"]
                    res_job = item["result"]

                    if isinstance(res_job, dict) and res_job.get("kind") in ("distilled", "wiki_prepared"):
                        yield ConvEvent(res_job["kind"], res_job["data"])
                        self._swarm_results.task_done()
                        continue

                    # The worker queues its result before the job row has its
                    # findings, so a read in between waits for the row.
                    row_ready = item.get("row_ready")
                    if row_ready is not None:
                        row_ready.wait(_ROW_READY_WAIT_SECONDS)

                    # Stamped local job carries the subject cwd / criteria the
                    # dispatch recorded; needed for both the evidence boundary
                    # and the reuse fields folded onto the display card below.
                    try:
                        stamped = (getattr(self, "_local_jobs", {}) or {}).get(job_id) or {}
                    except Exception:
                        stamped = {}

                    # Append a labeled follow-up assistant message to self._history (SINGLE-WRITER held via _busy lock!)
                    applied = res_job["applied"]
                    applied_files = res_job["files"]
                    summary = res_job["summary"]
                    provenance_text = _worker_provenance_text(
                        res_job.get("worker_provenance") or {}
                    )
                    if provenance_text and provenance_text not in summary:
                        summary = f"{provenance_text}\n{summary}".strip()
                    held_for_review = bool(res_job.get("held_for_review"))
                    # Green analysis: applied=False by design (no patch). Do not
                    # conflate findings-accepted with failed apply for resume-cap.
                    analysis_ok = bool(res_job.get("analysis_ok")) and not res_job.get("error")
                    failed = bool(
                        res_job.get("error")
                        or (not applied and not held_for_review and not analysis_ok)
                    )

                    if failed:
                        # Loud failure keep-alive: never dress a dead worker as a
                        # quiet "swarm result" -- the pilot must not pretend a
                        # patch landed.
                        err_bit = (res_job.get("error") or summary or "worker failed").strip()
                        msg_content = f"[swarm FAILED for: {objective}] {err_bit}"
                        if res_job.get("has_patch_art") and not applied:
                            apply_msg = res_job.get("apply_msg") or ""
                            if apply_msg and apply_msg not in msg_content:
                                msg_content += f"; patch failed to apply: {apply_msg}"
                        display_error = res_job.get("error") or err_bit or None
                    else:
                        err_bit = ""
                        msg_content = f"[swarm result for: {objective}]"
                        if applied and applied_files:
                            msg_content += f"; applied {len(applied_files)} files"
                        elif held_for_review:
                            msg_content += "; held for review"
                        elif res_job.get("has_patch_art") and not applied:
                            msg_content += f"; patch failed to apply: {res_job.get('apply_msg')}"
                        display_error = res_job.get("error") or None

                    try:
                        from harness.send_loop_dispatch import (
                            _render_swarm_delivery_manifest,
                            _swarm_artifact_delivery,
                        )
                        snapshot = list(_background_artifacts(res_job, stamped))
                        delivered, delivery = _swarm_artifact_delivery(
                            self, job_id, snapshot, require_store=False,
                        )
                        if isinstance(res_job, dict):
                            res_job["artifacts"] = delivered
                            res_job["artifact_delivery"] = delivery
                        try:
                            from harness.local_jobs import _TERMINAL_LOCAL_JOB_STATUSES
                            with self._local_jobs_lock:
                                local = (getattr(self, "_local_jobs", {}) or {}).get(job_id)
                                if isinstance(local, dict):
                                    local["artifact_delivery"] = delivery
                                    if delivered and not local.get("artifacts"):
                                        local["artifacts"] = list(delivered)
                                    if display_error and not local.get("error"):
                                        local["error"] = display_error
                                    if applied_files and not local.get("files"):
                                        local["files"] = list(applied_files)
                                    if "applied" not in local:
                                        local["applied"] = bool(applied)
                                    if held_for_review:
                                        local["held_for_review"] = True
                                    if (
                                        failed
                                        and str(local.get("status") or "")
                                        not in _TERMINAL_LOCAL_JOB_STATUSES
                                    ):
                                        local["status"] = "failed"
                        except Exception:
                            pass
                        manifest = _render_swarm_delivery_manifest(
                            job_id, delivered, delivery,
                        )
                        if manifest:
                            msg_content = f"{msg_content}\n{manifest}"
                    except Exception:
                        delivered = []
                        delivery = None

                    boundary = _background_evidence_boundary(
                        self, job_id, res_job, stamped,
                    )
                    if boundary:
                        msg_content = f"{msg_content}\n{boundary}"
                    self._history.append({"role": "assistant", "content": msg_content})

                    landing = None
                    try:
                        from harness.todo import should_fold_todo_landing

                        if should_fold_todo_landing(
                            applied,
                            applied_files or [],
                            failed=failed,
                            analysis_ok=analysis_ok,
                            error=display_error,
                        ):
                            landing = self.apply_todo_landing(
                                objective, applied_files or [],
                            )
                    except Exception:
                        landing = None

                    # Persist the outcome to the display transcript so the green/red
                    # "swarm done / swarm failed" badge survives a session reload or
                    # app restart -- the live ConvEvent below only reaches a renderer
                    # that is open right now.
                    display_result = {
                        "type": "swarm_result",
                        "job_id": job_id,
                        "applied": bool(applied),
                        "files": list(applied_files or []),
                        "summary": summary or "",
                        "error": display_error,
                        "objective": objective,
                        # Durable badge honesty across reload/reattach — FE must
                        # not paint held_for_review / analysis_ok as applied or failed.
                        "held_for_review": bool(held_for_review),
                        "analysis_ok": bool(analysis_ok),
                    }
                    if delivery is not None:
                        display_result["artifacts"] = delivered
                        display_result["artifact_delivery"] = delivery
                    worker_provenance = res_job.get("worker_provenance") or {}
                    if worker_provenance:
                        display_result["worker_provenance"] = worker_provenance
                    honesty = None
                    honesty_reason = ""
                    try:
                        from harness.pilot_guards import (
                            UNVERIFIED_LAND_NOTICE_REASON,
                            note_implement_exhausted_from_provenance,
                            note_implement_success_from_job_result,
                            take_unverified_land_user_notice,
                        )

                        guard_state = getattr(self, "_turn_guard_state", None)
                        if guard_state is not None:
                            note_implement_exhausted_from_provenance(
                                guard_state, worker_provenance,
                            )
                            note_implement_success_from_job_result(
                                guard_state, res_job, stamped,
                            )
                            honesty = take_unverified_land_user_notice(guard_state)
                            if honesty:
                                honesty_reason = UNVERIFIED_LAND_NOTICE_REASON
                    except Exception:
                        honesty = None
                        honesty_reason = ""
                    if honesty:
                        try:
                            self._display_transcript.append({
                                "type": "message",
                                "role": "assistant",
                                "text": honesty,
                            })
                        except Exception:
                            pass
                    # Prefer fields already on the result; fall back to stamped
                    # local job so transcript hydrate keeps reuse provenance.
                    for _rk in (
                        "reuse_status",
                        "source_job_id",
                        "validation_fingerprint",
                        "environment_fingerprint",
                        "invalidated_paths",
                        "reuse_reason",
                        "acceptance_criteria",
                    ):
                        value = res_job.get(_rk)
                        if value in (None, "", [], {}):
                            value = stamped.get(_rk) if isinstance(stamped, dict) else None
                        if value not in (None, "", [], {}):
                            display_result[_rk] = value
                            if isinstance(res_job, dict) and res_job.get(_rk) in (None, "", [], {}):
                                res_job[_rk] = value
                    landing_sid = str(getattr(self, "harness_session_id", "") or "").strip()
                    if landing:
                        display_result["todos"] = landing
                        if landing_sid:
                            display_result["session_id"] = landing_sid
                    self._display_transcript.append(display_result)
                    if delivery is not None:
                        try:
                            self._note_parallel_child_receipt(job_id)
                        except Exception:
                            pass
                    # Nested actions are progressive via /api/swarm/live; mirror
                    # onto display cards only here under _busy for reload durability.
                    try:
                        self._mirror_local_job_actions_to_display(job_id)
                    except Exception:
                        pass

                    # Yield ConvEvent kind="swarm_result" (per-job; badges depend on it)
                    event_data = {
                        "job_id": job_id,
                        "objective": objective,
                        "result": res_job,
                        "message": msg_content,
                    }
                    if landing:
                        event_data["todos"] = landing
                        if landing_sid:
                            event_data["session_id"] = landing_sid
                    yield ConvEvent("swarm_result", event_data)
                    if honesty:
                        yield ConvEvent("notice", {
                            "message": honesty,
                            "reason": honesty_reason or "implement_unverified",
                        })

                    pending_review = res_job.get("pending_review")
                    if pending_review:
                        yield ConvEvent("pending_review", {
                            "id": pending_review["id"],
                            "summary": pending_review["summary"]
                        })

                    checkpoint_id = res_job.get("checkpoint_id")
                    if checkpoint_id:
                        yield ConvEvent("checkpoint", {
                            "id": checkpoint_id,
                            "trigger": "swarm_patch",
                            "label": f"Before swarm patch {job_id[:8]}"
                        })

                    # Track failed/degraded outcomes for keep-alive resume capping.
                    degraded = bool(res_job.get("degraded"))
                    if (
                        not degraded
                        and not failed
                        and not analysis_ok
                        and not held_for_review
                        and not (applied_files or [])
                    ):
                        # Empty-diff "success" with no substantive summary is
                        # treated as degraded for resume-cap purposes. Green
                        # analysis (analysis_ok) already passed the substantive
                        # gate at produce time — do not re-degrade it here.
                        try:
                            from harness.pilot_guards import analysis_summary_is_substantive
                            if not analysis_summary_is_substantive(summary or ""):
                                degraded = True
                        except Exception:
                            pass
                    finished_jobs.append((
                        job_id,
                        objective,
                        failed,
                        (res_job.get("error") or err_bit or "") if failed else "",
                        degraded,
                    ))
                except Exception:
                    # Best-effort: never raise on the chat hot path; degrade to
                    # continuing the drain so remaining results still surface.
                    pass
                finally:
                    try:
                        self._swarm_results.task_done()
                    except Exception:
                        pass

            # Flow runs wake the pilot through this same drain (no extra thread).
            # Every wake's state is recorded before any event is yielded, so a
            # client that disconnects mid-drain cannot leave a recorded wake
            # undelivered (and duplicated on the next poll).
            flow_wakes: list = []
            flow_events: list = []
            try:
                from . import flows

                due = flows.due_wakes(self)
            except Exception:
                due = []
            for wake in due:
                try:
                    record = self._flow_runs.get(wake.run_id) or {}
                    flow_objective = str(record.get("objective") or wake.run_id)
                    self._history.append({
                        "role": "assistant",
                        "content": (
                            f"[flow {wake.run_id} {wake.status} for: {flow_objective}]\n"
                            + flows.format_wake(wake, flow_objective)
                        ),
                    })
                    flows.upsert_pill(
                        self, wake.run_id, flow_objective, flows.pill_status(wake.status),
                    )
                    if wake.status in flows.PAUSED_STATUSES:
                        flow_events.append(ConvEvent("swarm_pending", {
                            "job_ids": [wake.run_id],
                            "objective": flow_objective,
                            "status": "waiting",
                        }))
                    else:
                        flow_result = flows.wake_result(wake)
                        self._display_transcript.append({
                            "type": "swarm_result",
                            "job_id": wake.run_id,
                            "objective": flow_objective,
                            **flow_result,
                        })
                        flow_events.append(ConvEvent("swarm_result", {
                            "job_id": wake.run_id,
                            "objective": flow_objective,
                            "result": flow_result,
                        }))
                    # A stop the pilot itself requested needs no wake turn.
                    quiet = wake.status == "stopped" and bool(record.get("stop_requested"))
                    flows.mark_delivered(self, wake)
                    if not quiet:
                        flow_wakes.append(wake)
                except Exception:
                    continue
            for event in flow_events:
                yield event

            if emit_resume:
                finished_jobs = self._hold_for_wave(finished_jobs)

            # Coalesce: one merged user continuation + one pilot_resume per drain
            # pass (not per job). Keeps the keep-alive contract while avoiding
            # N resume turns when N workers finish in the same poll window.
            # After explicit Stop, still emit swarm_result badges above but do
            # NOT append resume text or fire pilot_resume -- that re-arms thinking.
            suppress_resume = (
                getattr(self, "_interrupted_swarms", False)
                or getattr(self, "_stop_holds_idle", False)
                or self._cancel.is_set()
                or bool(getattr(getattr(self, "_turn_guard_state", None), "implement_unverified_landed", False))
            )
            flow_text_merged = False
            # Bound post-swarm keep-alive redispatch for the same normalized
            # failed/degraded objective so provider outages cannot create
            # endless resume chains. Successful substantive work resets the key;
            # fresh user turns clear the whole map in send().
            if finished_jobs and not suppress_resume:
                try:
                    from harness.pilot_guards import (
                        failed_objective_resume_cap,
                        normalize_objective_key,
                    )
                    counts = getattr(self, "_failed_objective_resume_counts", None)
                    if counts is None:
                        counts = {}
                        self._failed_objective_resume_counts = counts
                    cap = failed_objective_resume_cap()
                    capped_jobs: list[tuple] = []
                    resume_jobs: list[tuple] = []
                    for item in finished_jobs:
                        job_id, objective, failed, err, degraded = item
                        key = normalize_objective_key(objective)
                        if failed or degraded:
                            n = int(counts.get(key, 0) or 0) + 1
                            counts[key] = n
                            if n > cap:
                                capped_jobs.append(item)
                                continue
                        else:
                            counts.pop(key, None)
                        resume_jobs.append(item)
                    if not resume_jobs and capped_jobs:
                        # Still surface a user-visible notice, but do not fire
                        # pilot_resume (stops the endless keep-alive chain).
                        ids = ", ".join(jid for jid, *_rest in capped_jobs)
                        notice = (
                            f"Keep-alive resume capped for failed/degraded "
                            f"objective(s) after {cap} attempt(s) "
                            f"(jobs: {ids}). Report the failure and wait for "
                            f"the user — do not re-dispatch the same objective."
                        )
                        if self._history and self._history[-1].get("role") == "user":
                            self._history[-1]["content"] = (
                                self._history[-1]["content"].rstrip()
                                + "\n\n" + notice
                            )
                        else:
                            self._history.append({"role": "user", "content": notice})
                        yield ConvEvent("notice", {
                            "message": notice,
                            "kind": "resume_cap",
                        })
                        finished_jobs = []
                    else:
                        finished_jobs = resume_jobs
                except Exception:
                    pass
            if finished_jobs and not suppress_resume:
                try:
                    from harness.implement_guards import is_preflight_worker_error

                    def _fail_resume(job_id: str, err: str) -> str:
                        if is_preflight_worker_error(err):
                            return (
                                f"{_BACKGROUND_RESUME_CONTROL}\n"
                                f"[background job {job_id} FAILED before work started] "
                                f"Setup/preflight error — no patch was attempted: {err}. "
                                "Tell the user clearly. Prefer Open Project / pass "
                                "repo=<git path> / run_command for filesystem tasks, "
                                "or retry once the workspace is a git checkout. Do not "
                                "claim a patch failed to land."
                            )
                        return (
                            f"{_BACKGROUND_RESUME_CONTROL}\n"
                            f"[background job {job_id} FAILED] The swarm result above "
                            "did NOT land a patch. Report this failure to the user "
                            "clearly; do not pretend the patch was applied. Decide "
                            "whether to retry with a narrowed follow-up, gather more "
                            "context, or stop -- without waiting for the user to ask."
                        )

                    any_failed = any(failed for _jid, _obj, failed, _err, _deg in finished_jobs)
                    thin_analysis_nudge = (
                        " If this was a read-only analysis swarm and findings are "
                        "empty, vague, verification-only, or insufficient for the "
                        "user's ask, re-dispatch a narrowed run_swarm (or "
                        "run_parallel analysis roles) with a sharper objective — "
                        "do NOT open a broad inline exploration campaign "
                        "(list_dir/search_files/grep/read sweeps) as a substitute."
                    )
                    if len(finished_jobs) == 1:
                        job_id, _obj, failed, err, _deg = finished_jobs[0]
                        if failed:
                            resume_text = _fail_resume(job_id, err)
                        else:
                            resume_text = (
                                f"{_BACKGROUND_RESUME_CONTROL}\n"
                                f"[background job {job_id} finished] The result above is now "
                                "available. Report the outcome to the user concisely and take "
                                "the appropriate next step (validate, run tests, apply/fix, or "
                                "run a narrowed follow-up) without waiting for the user to ask."
                                + thin_analysis_nudge
                            )
                    else:
                        ids = ", ".join(jid for jid, _obj, _f, _e, _d in finished_jobs)
                        if any_failed:
                            fail_bits = []
                            for jid, _obj, failed, err, _deg in finished_jobs:
                                if not failed:
                                    continue
                                if is_preflight_worker_error(err):
                                    fail_bits.append(f"{jid} (preflight: {err})")
                                else:
                                    fail_bits.append(jid)
                            resume_text = (
                                f"{_BACKGROUND_RESUME_CONTROL}\n"
                                f"[background jobs {ids} finished; FAILED: "
                                f"{', '.join(fail_bits)}] "
                                "One or more swarm results above FAILED. Report "
                                "failures clearly; do not pretend patches were "
                                "applied when setup/preflight blocked the worker. "
                                "Take the appropriate next step without waiting "
                                "for the user to ask."
                            )
                        else:
                            resume_text = (
                                f"{_BACKGROUND_RESUME_CONTROL}\n"
                                f"[background jobs {ids} finished] The results above are now "
                                "available. Report the outcomes to the user concisely and take "
                                "the appropriate next step (validate, run tests, apply/fix, or "
                                "run a narrowed follow-up) without waiting for the user to ask."
                                + thin_analysis_nudge
                            )
                    if flow_wakes:
                        resume_text = resume_text + "\n" + flows.continuation_text(flow_wakes)
                        flow_text_merged = True
                    # Re-activate the pilot with a user-role continuation. But never
                    # create two adjacent user messages: some chat APIs (Anthropic)
                    # require strict user/assistant alternation, and the concurrency
                    # stress test guards it. If the last message is already a user turn
                    # (e.g. the user typed while a job was in flight), MERGE the resume
                    # text into it instead of appending a second user message.
                    if self._history and self._history[-1].get("role") == "user":
                        self._history[-1]["content"] = (
                            self._history[-1]["content"].rstrip() + "\n\n" + resume_text
                        )
                    else:
                        self._history.append({"role": "user", "content": resume_text})

                    if emit_resume:
                        yield ConvEvent("pilot_resume", {
                            "job_id": finished_jobs[0][0],
                            "job_ids": [jid for jid, _obj, _f, _e, _d in finished_jobs] + (
                                [wake.run_id for wake in flow_wakes] if flow_text_merged else []
                            ),
                            "objective": finished_jobs[0][1],
                        })
                except Exception:
                    # Degrade: emit one resume per job (previous behavior) so the
                    # keep-alive contract is preserved even if merge fails.
                    for job_id, objective, failed, err, *_rest in finished_jobs:
                        try:
                            if failed:
                                try:
                                    from harness.implement_guards import is_preflight_worker_error
                                    if is_preflight_worker_error(err):
                                        resume_text = (
                                            f"{_BACKGROUND_RESUME_CONTROL}\n"
                                            f"[background job {job_id} FAILED before work started] "
                                            f"Setup/preflight error — no patch was attempted: {err}. "
                                            "Tell the user clearly; do not claim a patch failed to land."
                                        )
                                    else:
                                        resume_text = (
                                            f"{_BACKGROUND_RESUME_CONTROL}\n"
                                            f"[background job {job_id} FAILED] The swarm result above "
                                            "did NOT land a patch. Report this failure to the user "
                                            "clearly; do not pretend the patch was applied. Decide "
                                            "whether to retry with a narrowed follow-up, gather more "
                                            "context, or stop -- without waiting for the user to ask."
                                        )
                                except Exception:
                                    resume_text = (
                                        f"{_BACKGROUND_RESUME_CONTROL}\n"
                                        f"[background job {job_id} FAILED] The swarm result above "
                                        "did NOT land a patch. Report this failure to the user "
                                        "clearly; do not pretend the patch was applied. Decide "
                                        "whether to retry with a narrowed follow-up, gather more "
                                        "context, or stop -- without waiting for the user to ask."
                                    )
                            else:
                                resume_text = (
                                    f"{_BACKGROUND_RESUME_CONTROL}\n"
                                    f"[background job {job_id} finished] The result above is now "
                                    "available. Report the outcome to the user concisely and take "
                                    "the appropriate next step (validate, run tests, apply/fix, or "
                                    "run a narrowed follow-up) without waiting for the user to ask."
                                )
                            if self._history and self._history[-1].get("role") == "user":
                                self._history[-1]["content"] = (
                                    self._history[-1]["content"].rstrip() + "\n\n" + resume_text
                                )
                            else:
                                self._history.append({"role": "user", "content": resume_text})
                            if emit_resume:
                                yield ConvEvent("pilot_resume", {
                                    "job_id": job_id,
                                    "objective": objective,
                                })
                        except Exception:
                            pass
            # Flow wakes alone (or after a capped / failed swarm merge). Exempt
            # from the failed-objective resume cap: each wake is a new event.
            if flow_wakes and not flow_text_merged and not suppress_resume:
                try:
                    resume_text = (
                        f"{_BACKGROUND_RESUME_CONTROL}\n" + flows.continuation_text(flow_wakes)
                    )
                    if self._history and self._history[-1].get("role") == "user":
                        self._history[-1]["content"] = (
                            self._history[-1]["content"].rstrip() + "\n\n" + resume_text
                        )
                    else:
                        self._history.append({"role": "user", "content": resume_text})
                    if emit_resume:
                        run_ids = [wake.run_id for wake in flow_wakes]
                        yield ConvEvent("pilot_resume", {
                            "job_id": run_ids[0],
                            "job_ids": run_ids,
                            "objective": str(
                                (self._flow_runs.get(run_ids[0]) or {}).get("objective") or ""
                            ),
                        })
                except Exception:
                    pass
        finally:
            if acquired_here:
                self._busy.release()
