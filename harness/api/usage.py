"""Usage / cost HTTP route bodies (peeled from ``harness.server``).

Owns ``GET /api/usage`` (StatusBar boot pill) and ``GET /api/context/usage``.
Auth/token gates stay on ``server.Handler``; this module never imports
``harness.server`` at top level.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import time
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union


@dataclass
class UsageServices:
    """Explicit deps for usage HTTP handlers (injected by ``server.py``)."""

    cfg: Any
    boot_repos: Callable[[], set]
    boot_usage_meters: Callable[[], dict]
    usage_cache_get: Callable[[str], Optional[dict]]
    usage_cache_put: Callable[[str, dict], None]
    boot_session_cost: Callable[[float, float], float]
    scoped_jobs_with_stores: Callable[..., tuple]
    job_in_cost_window: Callable[[Any], bool]
    swarm_registry: Callable[[], list]
    job_swarm_accounting: Callable[..., tuple]
    tokens_cached_swarm: Callable[..., int]
    active_session_total: Callable[..., Any]
    sum_job_set_savings: Callable[..., tuple]
    sum_job_set_savings_detail: Callable[..., dict]
    cache_savings: Callable[..., float]
    cache_savings_gross: Callable[..., float]
    boot_cost_source: Callable[[], str]
    tool_output_savings_fields: Callable[..., dict]
    persist_boot_usage: Callable[..., None]
    retry_on_locked: Callable[..., Any]
    diag: Callable[..., Any]
    get_pilot: Callable[[], Any]
    get_runner: Callable[[str], Any] = lambda session_id: None
    active_session_id: Callable[[], str] = lambda: ""
    active_session_fingerprint: Callable[[], Any] = lambda: ()
    usage_store_fingerprint: Callable[[str, set], Any] = lambda repo, roots: ()
    usage_request_lock: Callable[[], Any] = nullcontext
    # Job rows of each workspace between two requests; None keeps them for one request only.
    job_rows_cache: Optional[dict] = None
    job_owner_fingerprint: Callable[[], Any] = tuple
    # Usage ledger: the session's accounting view, and a fingerprint that
    # changes on every recorded call (part of the response cache key).
    ledger_view: Optional[Callable[[str, list], dict]] = None
    ledger_fingerprint: Callable[[str], Any] = lambda session_id: ()


JsonPayload = Union[dict, list]

# Limits of ``UsageServices.job_rows_cache``: the time covers a store that changes unseen.
_JOB_ROWS_TTL = 10.0
_JOB_ROWS_MAX = 16


def _registry_fingerprint(registry: list) -> list:
    fields = (
        "id",
        "adapter_model_name",
        "input_per_mtok_usd",
        "output_per_mtok_usd",
        "cached_input_per_mtok_usd",
        "cache_write_per_mtok_usd",
        "billing",
    )
    rows = []
    for entry in registry or []:
        get = entry.get if isinstance(entry, dict) else lambda key: getattr(entry, key, None)
        rows.append(tuple(get(field) for field in fields))
    return sorted(rows, key=lambda row: tuple(str(value or "") for value in row))


def _usage_cache_key(parts: dict) -> str:
    raw = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _usage_spent_usd(payload: dict) -> float:
    """Reuse GET /api/usage session dollars — no second cost formula."""
    session = payload.get("session") if isinstance(payload, dict) else None
    if not isinstance(session, dict):
        return 0.0
    try:
        return max(0.0, float(session.get("est_cost_usd") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def attach_billing_envelope(payload: dict) -> dict:
    """Fold monthly envelope onto a usage payload (works with no runner)."""
    from harness.billing_envelope import observe_spend

    out = dict(payload) if isinstance(payload, dict) else {"session": {}, "jobs": []}
    try:
        out["envelope"] = observe_spend(_usage_spent_usd(out))
    except Exception:
        from harness.billing_envelope import snapshot, load_envelope

        try:
            out["envelope"] = snapshot(load_envelope())
        except Exception:
            out["envelope"] = {
                "month_key": "",
                "spent_usd": 0.0,
                "cap": None,
                "remaining": None,
                "blocked": False,
                "auto_reload": {"enabled": False, "amount": 0.0},
                "last_reload": None,
            }
    return out


def post_usage(body: dict) -> tuple[int, JsonPayload]:
    """POST /api/usage — set monthly cap and optional auto-reload intent."""
    from harness.billing_envelope import apply_settings

    try:
        env = apply_settings(body if isinstance(body, dict) else {})
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"envelope": env}



def _merge_swarm_by_model(acc: dict, by_model) -> None:
    if not isinstance(by_model, dict):
        return
    for mid, bucket in by_model.items():
        info = bucket if isinstance(bucket, dict) else {}
        key = str(mid or "unknown")
        row = acc.setdefault(
            key,
            {"model": key, "est_cost_usd": 0.0, "tokens_used": 0, "calls": 0},
        )
        try:
            row["est_cost_usd"] = round(float(row["est_cost_usd"]) + float(info.get("est_cost_usd") or 0.0), 6)
        except (TypeError, ValueError):
            pass
        try:
            row["tokens_used"] += int(info.get("tokens_used") or 0)
            row["calls"] += int(info.get("calls") or 0)
        except (TypeError, ValueError):
            pass


def _usage_swarm_by_model_payload(acc: dict) -> list:
    rows = [
        r for r in acc.values()
        if float(r.get("est_cost_usd") or 0.0) > 0 or int(r.get("tokens_used") or 0) > 0
    ]
    rows.sort(key=lambda r: (-float(r["est_cost_usd"]), str(r["model"])))
    return rows


def _usage_pilot_by_model() -> list:
    """Best-effort per-model rows; never fail the usage pill."""
    try:
        from .usage_meters import _boot_pilot_by_model_payload

        rows = _boot_pilot_by_model_payload()
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def get_context_usage(svc: UsageServices, session_id: str = "") -> tuple[int, JsonPayload]:
    """GET /api/context/usage."""
    try:
        from ..deferred_attach import is_deferred_placeholder

        pilot = svc.get_runner(session_id) if session_id else svc.get_pilot()
        sid = session_id or getattr(pilot, "harness_session_id", "")
        if pilot is None:
            return 200, {"available": False, "reason": "no_runner", "session_id": sid}
        if is_deferred_placeholder(pilot):
            if not pilot.is_ready():
                return 200, {"available": False, "reason": "building", "session_id": sid}
            pilot = pilot.ensure_ready(timeout=0)
        return 200, {**pilot.get_context_usage(), "available": True, "session_id": sid}
    except Exception as e:
        return 500, {"error": str(e)}


def get_usage(repo_override: str, svc: UsageServices) -> tuple[int, JsonPayload]:
    """GET /api/usage — process-lifetime StatusBar cost pill.

    Must succeed with no live turn / no session runner: meters default to
    zero and the billing envelope is still returned.
    """
    try:
        with svc.usage_request_lock():
            return _get_usage_body(repo_override, svc)
    except Exception:
        return 200, attach_billing_envelope({"session": {"read_status": "unavailable"},
                                             "session_total": {"read_status": "unavailable"}, "jobs": []})


def _get_usage_body(repo_override: str, svc: UsageServices) -> tuple[int, JsonPayload]:
    """GET /api/usage — process-lifetime StatusBar cost pill."""
    # Resolve real per-Mtok pricing for the active driver via resolve_price
    # (historical seam: live → catalog → defaults). Surface price_source so
    # the UI can mark silent default fallbacks without bypassing that seam.
    try:
        from pmharness.registry import resolve_price, price_with_source
        from .cost_accounting import PRICE_SOURCE_UNKNOWN, _normalize_price_source

        price_in, price_out = resolve_price(svc.cfg.driver)
        raw_in, raw_out, _price_src = price_with_source(svc.cfg.driver)
        if price_in is None or price_out is None:
            # Explicit OpenRouter unknown: fail closed (no fabricated dollars).
            price_in, price_out, price_source = 0.0, 0.0, PRICE_SOURCE_UNKNOWN
        else:
            price_source = _normalize_price_source(
                None if raw_in is None or raw_out is None else _price_src
            )
    except Exception as exc:
        try:
            import logging

            logging.getLogger("harness.cost").warning(
                "usage price resolve fell back to default 0.5/2.0 MTok: %s: %s",
                type(exc).__name__,
                exc,
            )
        except Exception:
            pass
        price_in, price_out, price_source = 0.5, 2.0, "default"
    # Boot pill: process-lifetime meters (carry + ALL live runners), not
    # just the active view -- so attaching another session never drops
    # spend that already happened on a background runner.
    boot_meters = svc.boot_usage_meters()
    boot_repos_set = svc.boot_repos()
    active_repo = (repo_override or "").strip() or (svc.cfg.repo or "")
    active_session_id = svc.active_session_id() or ""
    try:
        pilot = svc.get_pilot()
    except Exception:
        pilot = None
    pilot_driver = getattr(getattr(pilot, "config", None), "driver", "") or ""
    registry = svc.swarm_registry()
    active_session_fingerprint = svc.active_session_fingerprint()
    store_fingerprint = svc.usage_store_fingerprint(active_repo, set(boot_repos_set))
    fingerprints_available = store_fingerprint is not None and (
        not active_session_id or active_session_fingerprint is not None
    )
    usage_cache_key = _usage_cache_key({
        "repo": active_repo,
        "boot_repos": sorted(boot_repos_set),
        "boot_meters": sorted((str(k), v) for k, v in boot_meters.items()),
        "active_session_id": active_session_id,
        "active_session": active_session_fingerprint,
        "ledger": svc.ledger_fingerprint(active_session_id) if active_session_id else (),
        "driver": svc.cfg.driver,
        "pilot_driver": pilot_driver,
        "price": [price_in, price_out, price_source],
        "registry": _registry_fingerprint(registry),
        "stores": store_fingerprint,
    })
    cached_usage = svc.usage_cache_get(usage_cache_key) if fingerprints_available else None
    if cached_usage is not None:
        cached_usage = copy.deepcopy(cached_usage)
        cached_usage['session'].update(svc.tool_output_savings_fields(price_in, process_wide=True))
        return 200, attach_billing_envelope(cached_usage)
    tokens_used = int(boot_meters.get("_tokens_used", 0) or 0)
    t_in = int(boot_meters.get("_tokens_in", 0) or 0)
    t_cached = int(boot_meters.get("_tokens_cached", 0) or 0)
    w_in = int(boot_meters.get("_worker_tokens_in", 0) or 0)
    w_out = int(boot_meters.get("_worker_tokens_out", 0) or 0)
    w_cached = int(boot_meters.get("_worker_tokens_cached", 0) or 0)
    # Price each live runner (and carry) via _session_cost_split so
    # worker dollars stay at each worker's own model rate.
    est_session_cost = svc.boot_session_cost(price_in, price_out)
    jobs_list = []
    swarm_by_model_acc: dict = {}
    session_total = None
    routing_saved_usd = 0.0
    delegation_saved_usd = 0.0
    cache_saved_usd_swarm = 0.0
    routing_savings_basis = "unknown"
    delegation_savings_basis = "unknown"
    routing_tokens_compared = 0
    delegation_tokens_compared = 0
    swarm_cache_savings_basis = "unknown"
    swarm_cache_unpriced_tokens = 0
    swarm_cached = 0
    swarm_input = 0
    usage_incomplete = False
    session_incomplete = False
    job_coverage = {"expected": None, "read": 0}
    # Cost reports loaded for the session's jobs (reused by the ledger view).
    job_reports: dict = {}
    try:
        # Same merged, Marionette-owned job set the tracker uses
        # (/api/swarm/live): harness store + owned CLI rows only.
        from ..cli_job_merge import (
            bulk_load_store_artifacts,
            job_read_key,
            job_stores_for_read,
        )
        from ..job_scoping import filter_accountable_jobs
        from .economics import _conversation_jobs

        session_id = active_session_id or getattr(pilot, 'harness_session_id', '') or ''

        # Boot-pill swarm dollars: merge epoch-windowed jobs across every
        # workspace opened this process (not only active _cfg.repo).
        # session_total below still uses the active-workspace set.
        boot_repos = set(boot_repos_set)
        if active_repo:
            boot_repos.add(
                os.path.abspath(active_repo) if os.path.isdir(active_repo) else active_repo
            )
        if not boot_repos and active_repo:
            boot_repos.add(active_repo)

        all_jobs_by_key: dict = {}
        stores_by_key: dict = {}
        # A turn moves the meters every few seconds. The jobs stay as they are until a store
        # changes on disk, and a list of some hundred old jobs costs most of this request.
        kept = svc.job_rows_cache if svc.job_rows_cache is not None and store_fingerprint is not None else {}
        kept_for = (store_fingerprint, svc.job_owner_fingerprint())

        def keyed_jobs(repo_root):
            """The stores by job key, and the (key, job) rows, of one workspace."""
            effective_repo = (repo_root or "").strip() or (svc.cfg.repo or "")
            place = (effective_repo, session_id)
            hit = kept.get(place)
            if hit is not None and hit[0] == kept_for and hit[1] > time.monotonic():
                return hit[2]
            scoped, st, cli_st = svc.scoped_jobs_with_stores(repo_root=repo_root)
            rows = []
            for job in scoped:
                if job.get("id"):
                    default = cli_st if job.get("source") == "cli" else st
                    rows.append((job_read_key(job) if job.get("cli_state_dir") else job_read_key(job, default), job))
            found = (job_stores_for_read(scoped, st, cli_st), rows)
            if len(kept) >= _JOB_ROWS_MAX:
                kept.clear()
            kept[place] = (kept_for, time.monotonic() + _JOB_ROWS_TTL, found)
            return found

        def collect(resolved, rows):
            stores_by_key.update(resolved)
            keys = []
            for key, job in rows:
                if key not in all_jobs_by_key or job.get("accounting_owned"):
                    all_jobs_by_key[key] = job
                if job.get("accounting_owned"):
                    keys.append(key)
            return keys

        boot_keys = set()
        for repo_path in sorted(boot_repos) or [active_repo or None]:
            try:
                boot_keys.update(collect(*keyed_jobs(repo_path or None)))
            except Exception as e:
                usage_incomplete = True
                svc.diag("server.usage_jobs_aggregate", e)
        try:
            active_keys = collect(*keyed_jobs(repo_override or None))
        except Exception as e:
            active_keys = []
            session_incomplete = True
            svc.diag("server.usage_session_aggregate", e)
        jids = [key for key, job in all_jobs_by_key.items()
                if key in boot_keys and svc.job_in_cost_window(job.get("created_at"))
                and filter_accountable_jobs([job])]
        session_jids = list(dict.fromkeys(
            key for key in active_keys
            if (
                _conversation_jobs([all_jobs_by_key[key]], session_id)
                if session_id
                else filter_accountable_jobs([all_jobs_by_key[key]])
            )
        ))
        job_coverage["expected"] = None if usage_incomplete else len(jids)
        arts_by_job: dict = {}
        unavailable = set()
        ids_by_store: dict = {}
        for key in dict.fromkeys(jids + session_jids):
            owning = stores_by_key.get(key)
            if owning is None:
                unavailable.add(key)
            else:
                ids_by_store.setdefault(key[:2], []).append(key[2])
        for prefix, ids in ids_by_store.items():
            failed = set()
            loaded = bulk_load_store_artifacts(stores_by_key[(*prefix, ids[0])], ids, unavailable=failed)
            for jid in ids:
                key = (*prefix, jid)
                arts_by_job[key] = loaded.get(jid, [])
                if jid in failed:
                    unavailable.add(key)

        def _job_arts(key):
            if key in unavailable:
                raise OSError("Job artifacts unavailable")
            return arts_by_job.get(key, [])

        for key in jids:
            jid = key[2]
            identity = {"job_id": jid, "source": key[1]}
            if key[0]:
                identity["job_ref"] = {"job_id": jid, "state_id": key[0]}
            if key in unavailable:
                jobs_list.append({**identity, "read_status": "unavailable"})
                continue
            job_row = dict(identity)
            jobs_list.append(job_row)
            try:
                raw_arts = _job_arts(key)
                # Spend always goes through the injected 2-tuple helper so
                # hermetic tests can monkeypatch harness.server._job_swarm_accounting.
                tokens, est_cost_usd = svc.job_swarm_accounting(raw_arts, registry)
                job_row.update(tokens=tokens, est_cost_usd=est_cost_usd)
                provenance = "default"
                job_estimated = True
                detail = {}
                try:
                    from .cost import _server_attr
                    from .swarm_cost import _job_swarm_accounting_detail

                    detail_fn = _server_attr(
                        "_job_swarm_accounting_detail", _job_swarm_accounting_detail
                    )
                    detail = detail_fn(raw_arts, registry)
                    # Only trust provenance when it agrees with the spend helper
                    # (detects monkeypatched stubs that return fixed dollars).
                    detail_trusted = (
                        int(detail.get("tokens") or 0) == int(tokens or 0)
                        and abs(
                            float(detail.get("est_cost_usd") or 0.0)
                            - float(est_cost_usd or 0.0)
                        )
                        < 1e-9
                    )
                    if detail_trusted:
                        provenance = detail.get("cost_provenance") or "default"
                        job_estimated = bool(detail.get("estimated", True))
                    else:
                        detail = {}
                except Exception:
                    usage_incomplete = True
                    job_row["read_status"] = "unavailable"
                try:
                    swarm_cached += int(svc.tokens_cached_swarm(raw_arts) or 0)
                except Exception:
                    usage_incomplete = True
                    job_row["read_status"] = "unavailable"
                try:
                    from .swarm_cost import _tokens_in_swarm

                    swarm_input += int(_tokens_in_swarm(raw_arts) or 0)
                except Exception:
                    usage_incomplete = True
                    job_row["read_status"] = "unavailable"
                savings_fields = {}
                owning = stores_by_key.get(key)
                if getattr(owning, "root", None):
                    from ..tool_output_savings import merged_savings_summary, savings_usd

                    summary = merged_savings_summary(
                        "" if key[1] == "cli" else str(owning.root),
                        cli_state_dirs=[str(owning.root)] if key[1] == "cli" else None,
                        job_id=jid,
                    )
                    savings_fields = {
                        "tool_output_tokens_saved": summary.tokens_saved,
                        "tool_output_savings_usd": round(savings_usd(summary.tokens_saved, price_in), 6),
                        "tool_output_compactions": summary.record_count,
                    }
                job_row.update({
                    **identity,
                    "tokens": tokens,
                    "est_cost_usd": est_cost_usd,
                    "cost_provenance": provenance,
                    "estimated": bool(job_estimated),
                    **savings_fields,
                })
                detail_models = {}
                try:
                    detail_models = detail.get("by_model") or {}
                except Exception:
                    detail_models = {}
                if detail_models:
                    _merge_swarm_by_model(swarm_by_model_acc, detail_models)
                elif float(est_cost_usd or 0.0) > 0:
                    _merge_swarm_by_model(
                        swarm_by_model_acc,
                        {
                            "unknown": {
                                "est_cost_usd": float(est_cost_usd or 0.0),
                                "tokens_used": int(tokens or 0),
                                "calls": 1,
                            }
                        },
                    )
            except Exception as e:
                unavailable.add(key)
                job_row["read_status"] = "unavailable"
                svc.diag("server.usage_job_cost", e, msg=f"job={jid}")
        usage_incomplete = usage_incomplete or bool(unavailable.intersection(jids))
        job_coverage["read"] = len([k for k in jids if k not in unavailable])
        for key in set(session_jids).difference(jids, unavailable):
            try:
                svc.job_swarm_accounting(_job_arts(key), registry)
            except Exception as e:
                unavailable.add(key)
                svc.diag("server.usage_session_job", e, msg=f"job={key[2]}")
        session_incomplete = session_incomplete or bool(unavailable.intersection(session_jids))
        failed_reports = set()

        def _job_report(key):
            from ..financial_receipt import load_pm_cost_report

            if key in job_reports:
                return job_reports[key]
            try:
                store = stores_by_key.get(key)
                if store is None:
                    raise OSError("Job financial store unavailable")
                job_reports[key] = load_pm_cost_report(store, key[2], registry=registry)
                return job_reports[key]
            except Exception:
                failed_reports.add(key)
                raise

        try:
            session_total = svc.active_session_total(
                [k for k in session_jids if k not in unavailable], _job_arts, registry, _job_report
            )
            if isinstance(session_total, dict):
                if session_id and session_total.get('session_id') != session_id:
                    session_total = {'read_status': 'unavailable'}
                    session_incomplete = True
                else:
                    session_total.update(svc.sum_job_set_savings_detail(
                        [k for k in session_jids if k not in unavailable], _job_arts, registry))
                    session_total['list_price_complete'] = bool(
                        session_total.get('list_price_complete') and not session_incomplete
                    )
        except Exception as e:
            session_incomplete = True
            svc.diag("server.usage_session_aggregate", e)
        session_incomplete = session_incomplete or (
            isinstance(session_total, dict) and session_total.get("read_status") == "unavailable"
        )
        if isinstance(session_total, dict):
            session_total = {**session_total, "job_coverage": {
                "expected": None if session_incomplete and not session_jids else len(session_jids),
                "read": len([k for k in session_jids if k not in unavailable and k not in failed_reports]),
            }}
        if session_incomplete:
            session_total = {**(session_total or {}), "read_status": "unavailable"}
        jids = [k for k in jids if k not in unavailable]
        # Boot-pill savings: epoch job set across boot repos (jids), not
        # active-workspace-only session_jids -- so dir/session swaps keep
        # routing/cache saved meters process-lifetime.
        try:
            savings_detail = svc.sum_job_set_savings_detail(
                jids,
                _job_arts,
                registry,
                active_price_in=price_in,
                active_price_out=price_out,
            )
            routing_saved_usd = float(savings_detail.get("routing_saved_usd") or 0.0)
            delegation_saved_usd = float(
                savings_detail.get("delegation_saved_usd") or 0.0
            )
            cache_saved_usd_swarm = float(
                savings_detail.get("cache_saved_usd_swarm") or 0.0
            )
            routing_savings_basis = str(
                savings_detail.get("routing_savings_basis") or "unknown"
            )
            delegation_savings_basis = str(
                savings_detail.get("delegation_savings_basis") or "unknown"
            )
            routing_tokens_compared = int(
                savings_detail.get("routing_tokens_compared") or 0
            )
            delegation_tokens_compared = int(
                savings_detail.get("delegation_tokens_compared") or 0
            )
            swarm_cache_savings_basis = str(
                savings_detail.get("swarm_cache_savings_basis") or "unknown"
            )
            swarm_cache_unpriced_tokens = int(
                savings_detail.get("swarm_cache_unpriced_tokens") or 0
            )
        except Exception:
            usage_incomplete = True
            # Compatible with monkeypatched 3-arg sum_job_set_savings stubs.
            try:
                routing_saved_usd, cache_saved_usd_swarm = svc.sum_job_set_savings(
                    jids,
                    _job_arts,
                    registry,
                    active_price_in=price_in,
                    active_price_out=price_out,
                )
            except TypeError:
                routing_saved_usd, cache_saved_usd_swarm = svc.sum_job_set_savings(
                    jids, _job_arts, registry
                )
    except Exception as e:
        usage_incomplete = True
        if session_total is None:
            session_incomplete = True
            session_total = {"read_status": "unavailable"}
        svc.diag("server.usage_jobs_aggregate", e)
    if svc.job_rows_cache and (usage_incomplete or session_incomplete):
        svc.job_rows_cache.clear()  # A failed read is not kept.
    # Swarm store jobs: dollars come ONLY from here (usage artifacts x
    # registry). Token display = pilot-only meters (boot total minus
    # worker in/out already folded into pilot) + authoritative store
    # job token sums -- mirrors SwarmPane job.tokens without undercount.
    swarm_cost = sum(float(j.get("est_cost_usd") or 0.0) for j in jobs_list)
    est_session_cost += swarm_cost
    pilot_only_tokens = max(0, tokens_used - w_in - w_out)
    job_tokens_sum = sum(int(j.get("tokens") or 0) for j in jobs_list)
    tokens_used = pilot_only_tokens + job_tokens_sum
    # Source-owned cache lanes: peel worker-folded cache from the pilot
    # meter, then add authoritative store-job cache. Never subtract
    # independent swarm cache from the pilot counter (that zeros
    # legitimate pilot hits whenever swarm > pilot).
    try:
        from .cost_accounting import _source_owned_cache_lanes

        cache_lanes = _source_owned_cache_lanes(
            pilot_tokens_in=t_in,
            pilot_tokens_cached=t_cached,
            worker_tokens_in=w_in,
            worker_tokens_cached=w_cached,
            swarm_tokens_in=swarm_input,
            swarm_tokens_cached=swarm_cached,
        )
    except Exception:
        cache_lanes = {
            "pilot_input_tokens": max(0, t_in - w_in),
            "pilot_cache_read_tokens": max(0, t_cached - w_cached),
            "pilot_cache_hit_ratio": None,
            "swarm_input_tokens": int(swarm_input),
            "swarm_cache_read_tokens": int(swarm_cached),
            "swarm_cache_hit_ratio": None,
            "prompt_input_tokens": max(0, t_in - w_in) + int(swarm_input),
            "prompt_cache_read_tokens": max(0, t_cached - w_cached) + int(swarm_cached),
            "prompt_cache_hit_ratio": None,
            "tokens_cached": max(0, t_cached - w_cached) + int(swarm_cached),
            "pilot_cache_savings_tokens": max(0, t_cached - w_cached),
        }
    pilot_only_cached = int(cache_lanes["pilot_cache_savings_tokens"])
    tokens_cached = int(cache_lanes["tokens_cached"])
    usage_cost_source = svc.boot_cost_source()
    # Swarm store dollars are still catalog/usage-priced; do not claim
    # the whole pill is provider-billed when those are folded in.
    if swarm_cost > 0 and usage_cost_source == "provider":
        usage_cost_source = "mixed"
    # Cap catalog cache-savings only by known provider-billed spend.
    # Estimated / plan_estimated paths keep uncapped catalog savings
    # (still labeled estimated) — never clamp against estimated totals.
    provider_cost = float(boot_meters.get("_provider_cost_usd", 0) or 0.0)
    cache_provider_cap = (
        provider_cost if usage_cost_source in ("provider", "mixed") else None
    )
    try:
        from .cost_accounting import _spend_is_estimated
        from .usage_meters import _boot_pilot_cache_savings

        cache_savings_usd, cache_savings_gross_usd, cache_savings_basis = (
            _boot_pilot_cache_savings(
                fallback_cached=pilot_only_cached,
                fallback_price_in=price_in,
                provider_cost_usd=cache_provider_cap,
            )
        )
        spend_estimated = _spend_is_estimated(usage_cost_source, price_source)
    except Exception:
        cache_savings_usd = svc.cache_savings(pilot_only_cached, price_in)
        cache_savings_basis = "catalog"
        try:
            cache_savings_gross_usd = float(
                svc.cache_savings_gross(pilot_only_cached, price_in) or 0.0
            )
        except Exception:
            cache_savings_gross_usd = float(cache_savings_usd or 0.0)
        spend_estimated = usage_cost_source != "provider"
    live_fields = svc.tool_output_savings_fields(price_in, process_wide=True)
    response_data = {
        "session": {
            **({"read_status": "unavailable"} if usage_incomplete else {}),
            "job_coverage": job_coverage,
            "tokens_used": tokens_used,
            "est_cost_usd": round(est_session_cost, 6),
            # provider = OpenRouter usage.cost (etc.); estimated =
            # token*catalog fallback; mixed = both slices present.
            "cost_source": usage_cost_source,
            # live | static | default — how display rates were resolved.
            "price_source": price_source,
            # True when spend is not a full provider receipt (or rates defaulted).
            "estimated": bool(spend_estimated),
            "driver": svc.cfg.driver,
            "price_in": price_in,
            "price_out": price_out,
            # Prompt-cache hits (billed at the cache-read discount) and
            # the USD that discount saved vs full input price (pilot-
            # only; store-job cache USD is cache_saved_usd_swarm).
            "tokens_cached": tokens_cached,
            "pilot_input_tokens": int(cache_lanes["pilot_input_tokens"]),
            "pilot_cache_read_tokens": int(cache_lanes["pilot_cache_read_tokens"]),
            "pilot_cache_hit_ratio": cache_lanes["pilot_cache_hit_ratio"],
            "swarm_input_tokens": int(cache_lanes["swarm_input_tokens"]),
            "swarm_cache_read_tokens": int(cache_lanes["swarm_cache_read_tokens"]),
            "swarm_cache_hit_ratio": cache_lanes["swarm_cache_hit_ratio"],
            "prompt_input_tokens": int(cache_lanes["prompt_input_tokens"]),
            "prompt_cache_read_tokens": int(cache_lanes["prompt_cache_read_tokens"]),
            "prompt_cache_hit_ratio": cache_lanes["prompt_cache_hit_ratio"],
            "cache_savings_usd": round(cache_savings_usd, 6),
            "cache_savings_gross_usd": round(cache_savings_gross_usd, 6),
            # catalog = uncapped estimate; capped = limited to provider
            # spend; unknown = provider path present but net spend ≤ 0.
            "cache_savings_basis": cache_savings_basis,
            # Locked cumulative spend per pilot that actually ran. Picker
            # swaps must not reprice these rows at the newly selected model.
            "pilot_by_model": _usage_pilot_by_model(),
            "swarm_by_model": _usage_swarm_by_model_payload(swarm_by_model_acc),
            "swarm_cost_usd": round(swarm_cost, 6),
            # Routing + delegation + swarm-cache savings over the boot-repo
            # epoch job set (additive to the pilot cache/compaction figures).
            "routing_saved_usd": round(routing_saved_usd, 6),
            "routing_savings_basis": routing_savings_basis,
            "routing_tokens_compared": int(routing_tokens_compared),
            "delegation_saved_usd": round(delegation_saved_usd, 6),
            "delegation_savings_basis": delegation_savings_basis,
            "delegation_tokens_compared": int(delegation_tokens_compared),
            "cache_saved_usd_swarm": round(cache_saved_usd_swarm, 6),
            "swarm_cache_savings_basis": swarm_cache_savings_basis,
            "swarm_cache_unpriced_tokens": int(swarm_cache_unpriced_tokens),
            **live_fields,
        },
        # Lifetime running total for the active chat session
        # (persisted meters + all-time session-stamped / workspace-
        # visible swarm jobs); unlike "session" above, it survives
        # restarts and updates.
        "session_total": session_total,
        "jobs": jobs_list,
    }
    if active_session_id and svc.ledger_view is not None:
        try:
            reports = [(key[2], report) for key, report in job_reports.items()]
            response_data["ledger"] = svc.ledger_view(active_session_id, reports)
        except Exception as e:
            svc.diag("server.usage_ledger", e)
    try:
        svc.persist_boot_usage(fold_live=False)
    except Exception:
        pass
    try:
        identity_unchanged = (svc.active_session_id() or '') == active_session_id
        if not identity_unchanged:
            response_data['session_total'] = {'read_status': 'unavailable'}
        cache_has_session_identity = (not active_session_id and session_total is None) or (
            active_session_id and isinstance(session_total, dict)
            and session_total.get('session_id') == active_session_id
        )
        if (fingerprints_available and not usage_incomplete and not session_incomplete
                and identity_unchanged and cache_has_session_identity):
            # Each reply reads the live fields again. One that is gone, such as
            # compaction_advice, must not come back from the cache.
            cacheable = copy.deepcopy(response_data)
            for key in live_fields:
                cacheable["session"].pop(key, None)
            svc.usage_cache_put(usage_cache_key, cacheable)
    except Exception:
        pass
    return 200, attach_billing_envelope(response_data)
