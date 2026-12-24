"""Cooperative dual-store job cancel helpers (PM-free seam).

Shared by ``POST /api/swarm/cancel`` and ``BusyControlMixin.interrupt`` so both
paths resolve harness + CLI durable stores the same way. Cancel is cooperative
only — never force-kills Python threads.
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator, Optional


_ENDED_STATUSES = frozenset({"complete", "failed", "cancelled"})


def _ended_status(store: Any, job_id: str) -> str:
    """The status of a job that is over, else ""."""
    try:
        status = store.get_job(job_id).status
    except Exception:
        return ""
    status = str(getattr(status, "value", status) or "").lower()
    return status if status in _ENDED_STATUSES else ""


def mark_store_job_cancelled(store: Any, job_id: str) -> bool:
    """Best-effort mark ``job_id`` cancelled on a durable store.

    Tries ``cancel_job`` / ``set_job_status`` / ``update_job_status`` in that
    order. Returns True when any method succeeds. A job that is over keeps its
    status and end time, and the result is False.
    """
    if store is None or not job_id or _ended_status(store, job_id):
        return False
    for meth in ("cancel_job", "set_job_status", "update_job_status"):
        fn = getattr(store, meth, None)
        if fn is None:
            continue
        try:
            fn(job_id) if meth == "cancel_job" else fn(job_id, "cancelled")
            return True
        except Exception:
            continue
    return False


def iter_dual_stores(
    harness_store: Any = None,
    *,
    repo_root: str = "",
) -> Iterator[Any]:
    """Yield harness then CLI durable stores (skipping missing/None)."""
    seen: set[int] = set()
    if harness_store is not None:
        seen.add(id(harness_store))
        yield harness_store
    try:
        from .cli_job_merge import open_cli_durable_state

        cli_state = open_cli_durable_state(repo_root or "")
        cli_store = getattr(cli_state, "store", None) if cli_state is not None else None
        if cli_store is not None and id(cli_store) not in seen:
            yield cli_store
    except Exception:
        return


def store_knows_job(store: Any, job_id: str, list_jobs=None) -> bool:
    """True when ``job_id`` appears in the store's job list."""
    if store is None or not job_id:
        return False
    try:
        rows = list_jobs() if list_jobs is not None else store.list_jobs()
    except Exception:
        return False
    for j in rows or []:
        jid = j.get("id") if isinstance(j, dict) else getattr(j, "id", None)
        if jid == job_id:
            return True
    return False


def _cancel_known_job(store: Any, job_id: str) -> dict:
    ended = _ended_status(store, job_id)
    if ended:
        return {"ok": False, "job_id": job_id, "durable": True, "marked": False, "status": ended}
    return {"ok": True, "job_id": job_id, "durable": True,
            "marked": mark_store_job_cancelled(store, job_id)}


def cancel_job_dual_store(
    job_id: str,
    *,
    harness_store: Any = None,
    harness_list_jobs=None,
    repo_root: str = "",
) -> Optional[dict]:
    """Cancel ``job_id`` when it is a member of harness or primary CLI store.

    Membership-gated (HTTP cancel): only the store that lists the job is
    written. Sibling project stores are resolved and ownership-checked by
    ``post_swarm_cancel``, not here. Returns ``{ok, job_id, durable, marked}``
    or None if unknown in these two stores. For a job that is over, ``ok`` is
    False and ``status`` says how it ended.
    """
    job_id = (job_id or "").strip()
    if not job_id:
        return None

    # Harness first (may use DurableState.list_jobs wrapper).
    if harness_store is not None and store_knows_job(
        harness_store, job_id, harness_list_jobs
    ):
        return _cancel_known_job(harness_store, job_id)

    for store in iter_dual_stores(None, repo_root=repo_root):
        if store is harness_store:
            continue
        if not store_knows_job(store, job_id):
            continue
        return _cancel_known_job(store, job_id)
    return None


def drain_job_ids_dual_store(
    job_ids: Iterable[str],
    *,
    harness_store: Any = None,
    repo_root: str = "",
) -> list[str]:
    """Cooperatively cancel every id across harness + CLI stores.

    Used by session interrupt: session-tracked ids must not strand as
    actionable in either store. Membership-gated like
    ``cancel_job_dual_store`` so a sibling store that upserts on
    ``update_job_status`` cannot gain phantom cancelled rows for jobs it
    never listed. Returns ids for which at least one store accepted a
    mark. Never raises; never force-kills threads.
    """
    cancelled: list[str] = []
    for raw in job_ids:
        jid = (raw or "").strip()
        if not jid:
            continue
        hit = False
        for store in iter_dual_stores(harness_store, repo_root=repo_root):
            if not store_knows_job(store, jid):
                continue
            if mark_store_job_cancelled(store, jid):
                hit = True
        if hit:
            cancelled.append(jid)
    return cancelled
