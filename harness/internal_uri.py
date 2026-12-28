"""OMP-inspired internal URI read surfaces for Marionette/Puppetmaster.

Agents interact with durable state through a filesystem-shaped interface
instead of bespoke per-resource schemas. Supported schemes:

  job://       durable job store (jobs, tasks, artifact index, events)
  artifact://  full artifact payloads and fields
  agent://     worker run records and fields
  conflict://  git merge-conflict listing and resolution dry-run previews
  spill://     oversized tool outputs persisted by the context budget layer
               (?json=/RFC6901-pointer for read-only structural JSON views)

Read-only by design; existing store APIs and HTTP endpoints are untouched.
Paths are normalized to POSIX segments, traversal is rejected, and backslashes
in URI paths are rejected so Windows drive-letter confusion cannot bypass checks.
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from puppetmaster.models import to_jsonable
from puppetmaster.store_factory import create_store

from .paths import path_within
from .state import DurableState, normalize_event_include

EMPTY_DIRECTORY = "(empty directory)"
SUPPORTED_SCHEMES = frozenset({"job", "artifact", "agent", "conflict", "spill"})

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")
# Git always writes a label after the first and the last marker. A line of only
# "<" is a divider in the text.
_CONFLICT_MARKER = re.compile(r"(?:<{7,}|>{7,})(?= )|(?:={7,}|\|{7,})(?=\s|$)")

_LINE_SELECTOR = re.compile(r":(\d+)(?:-(\d+))?$")

# Read-only spill JSON query guards (RFC 6901 pointer via ?json=/path).
_MAX_JSON_POINTER_LEN = 4096
_MAX_JSON_POINTER_DEPTH = 64
_MAX_JSON_PARSE_CHARS = 10_485_760  # 10 MiB spill payload cap for json queries
_MAX_JSON_QUERY_OUTPUT_CHARS = 262_144  # 256 KiB resolved view cap


class InternalUriError(ValueError):
    """Invalid or unsafe internal URI, or missing backing resource."""


@dataclass(frozen=True)
class ParsedInternalUri:
    scheme: str
    path: str
    raw: str
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    json_pointer: Optional[str] = None


@dataclass(frozen=True)
class InternalResource:
    url: str
    content: str
    content_type: str = "text/plain"
    is_directory: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class InternalUriContext:
    state_dir: str
    repo: Optional[str] = None
    session_id: Optional[str] = None
    live_jobs: Optional[list] = None
    registered_job_ids: Optional[list] = None

    def store(self):
        if not self.state_dir:
            raise InternalUriError("state_dir is required for internal URI reads")
        store = create_store("sqlite", self.state_dir)
        store.init()
        return store

    def durable(self) -> DurableState:
        return DurableState(self.state_dir)


_LOCAL_JOBS_FILE = "swarm_local_jobs.json"
_LOCAL_JOBS_MAX_BYTES = 4 * 1024 * 1024
_LOCAL_TEXT_CAP = 4000
_LOCAL_SECRET_KEYS = frozenset({
    "api_key", "apikey", "authorization", "cookie", "env", "headers",
    "password", "secret", "token",
})


def _local_jobs(ctx: InternalUriContext) -> list[dict]:
    """Read the provider-worker sidecar as an untrusted, read-only index."""
    if not ctx.state_dir:
        return []
    path = os.path.join(ctx.state_dir, _LOCAL_JOBS_FILE)
    try:
        if os.path.getsize(path) > _LOCAL_JOBS_MAX_BYTES:
            return []
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError, TypeError):
        return []
    rows = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    valid = [
        row for row in rows
        if isinstance(row, dict) and str(row.get("id") or "").startswith("local-")
    ]
    for row in (ctx.live_jobs or []):
        if isinstance(row, dict) and str(row.get("id") or "").startswith("local-"):
            if not any(str(v.get("id") or "") == str(row.get("id") or "") for v in valid):
                valid.append(row)
    try:
        from .job_scoping import cwd_under_repo, filter_local_jobs
        visible = filter_local_jobs(
            valid,
            active_session_id=str(ctx.session_id or ""),
            repo_root=str(ctx.repo or ""),
            registered_job_ids=ctx.registered_job_ids,
        )
        # URI reads stay session-isolated even though tracker lists all owned jobs.
        if ctx.session_id:
            sid = str(ctx.session_id)
            visible = [
                job for job in visible
                if str(job.get("session_id") or "") == sid
            ]
        if ctx.repo:
            visible = [
                job for job in visible
                if not job.get("cwd") or cwd_under_repo(str(job["cwd"]), str(ctx.repo))
            ]
        return visible
    except Exception:
        return []


def without_secret_fields(value: Any) -> Any:
    """A copy of *value* with no secret-shaped field, at its full length."""
    if isinstance(value, (list, tuple)):
        return [without_secret_fields(item) for item in value]
    if isinstance(value, dict):
        return {name: without_secret_fields(item) for name, item in value.items()
                if str(name).lower() not in _LOCAL_SECRET_KEYS}
    return value


def _sanitize_local_value(value: Any, *, key: str = "") -> Any:
    """Bound sidecar data and remove secret-shaped fields before serving it."""
    if key.lower() in _LOCAL_SECRET_KEYS:
        return "[redacted]"
    if isinstance(value, str):
        return value[:_LOCAL_TEXT_CAP]
    if isinstance(value, list):
        return [_sanitize_local_value(item) for item in value[:80]]
    if isinstance(value, dict):
        return {
            str(name)[:120]: _sanitize_local_value(item, key=str(name))
            for name, item in list(value.items())[:120]
            if str(name).lower() not in _LOCAL_SECRET_KEYS
        }
    return value


def _local_job_payload(job: dict) -> dict:
    payload = _sanitize_local_value(job)
    artifacts = payload.get("artifacts") if isinstance(payload, dict) else []
    payload["artifacts"] = artifacts if isinstance(artifacts, list) else []
    # A sidecar row is a bookkeeping projection, not a claim that durable
    # Puppetmaster artifacts exist in the store: routing cards, placeholders and
    # error rows alone never make a job look like it produced readable work.
    from .local_job_artifacts import artifacts_are_complete

    payload["artifacts_complete"] = artifacts_are_complete(payload["artifacts"])
    return payload


def _local_artifact_id(
    job_id: str,
    index: int,
    artifact: dict,
    artifacts: Optional[list[dict]] = None,
) -> str:
    explicit = str(artifact.get("id") or "").strip()
    explicit_is_unique = artifacts is None or sum(
        str(candidate.get("id") or "").strip() == explicit
        for candidate in artifacts
    ) == 1
    if explicit and _SAFE_SEGMENT.fullmatch(explicit) and explicit_is_unique:
        return explicit
    basis = json.dumps(
        [job_id, index, explicit, artifact.get("type"), artifact.get("headline")],
        sort_keys=True,
        default=str,
    )
    return "local-artifact-" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _local_job_artifacts(job: dict) -> list[dict]:
    raw = job.get("artifacts")
    if not isinstance(raw, list):
        return []
    return [artifact for artifact in raw if isinstance(artifact, dict)]


def _find_local_job(job_id: str, ctx: InternalUriContext) -> Optional[dict]:
    return next((job for job in _local_jobs(ctx) if job.get("id") == job_id), None)


def _store_job_tasks(store, job_id: str) -> list:
    try:
        return list(store.list_tasks(job_id) or [])
    except Exception:
        return []


def _durable_job_readable(job, store, ctx: InternalUriContext) -> bool:
    """True when a durable store job passes ownership and the session read cut."""
    from .job_scoping import job_owned_by_marionette, parse_job_session_id

    jid = str(getattr(job, "id", "") or "")
    if not jid:
        return False
    label = getattr(job, "label", None)
    tasks = _store_job_tasks(store, jid)
    if not job_owned_by_marionette(
        session_id=parse_job_session_id(label, tasks),
        label=label,
        tasks=tasks,
        job_id=jid,
        registered_job_ids=ctx.registered_job_ids,
        origin=str(getattr(job, "origin", "") or ""),
        source="harness",
        allow_registered_heal=True,
    ):
        return False
    if ctx.session_id:
        sid = parse_job_session_id(label, tasks)
        if sid and sid != str(ctx.session_id):
            return False
        if not sid and jid not in {
            str(x).strip() for x in (ctx.registered_job_ids or []) if x
        }:
            return False
    return True


def _iter_owned_store_jobs(store, ctx: InternalUriContext):
    for job in store.list_jobs():
        if _durable_job_readable(job, store, ctx):
            yield job


def _require_readable_store_job(store, job_id: str, ctx: InternalUriContext):
    """Return the store job if readable; raise the same not-found shape otherwise."""
    job = None
    try:
        job = store.get_job(job_id)
    except Exception:
        job = None
    if job is None:
        for candidate in store.list_jobs():
            if getattr(candidate, "id", "") == job_id:
                job = candidate
                break
    if job is None or not _durable_job_readable(job, store, ctx):
        raise InternalUriError(f"job not found: {job_id}")
    return job


def is_internal_uri(path: str) -> bool:
    if not path or "://" not in path:
        return False
    scheme = path.split("://", 1)[0].lower()
    return scheme in SUPPORTED_SCHEMES


def parse_internal_uri(uri: str) -> ParsedInternalUri:
    """Parse and validate an internal URI. Rejects traversal and backslashes."""
    raw = (uri or "").strip()
    if not raw:
        raise InternalUriError("empty URI")

    path_and_query = raw.split("#", 1)[0]
    path_only = path_and_query
    query_string = ""
    if "?" in path_and_query:
        qmark = path_and_query.index("?")
        if "://" in path_and_query[:qmark]:
            path_only, query_string = path_and_query.split("?", 1)

    start_line: Optional[int] = None
    end_line: Optional[int] = None
    path_part = path_only
    selector = _LINE_SELECTOR.search(path_only)
    if selector and "://" in path_only[: selector.start()]:
        path_part = path_only[: selector.start()]
        start_line = int(selector.group(1))
        end_line = int(selector.group(2) or selector.group(1))

    if "://" not in path_part:
        raise InternalUriError(f"not an internal URI: {uri!r}")

    scheme, _, remainder = path_part.partition("://")
    scheme = scheme.lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise InternalUriError(f"unsupported scheme {scheme!r}")

    json_pointer: Optional[str] = None
    if query_string:
        if scheme == "spill":
            json_pointer = _parse_spill_json_query(query_string)
        elif _query_has_json_param(query_string):
            raise InternalUriError("json query is only supported for spill:// URIs")

    if json_pointer is not None and start_line is not None:
        raise InternalUriError("json query cannot be combined with line selectors")

    if not remainder and scheme not in ("job", "agent", "conflict", "spill"):
        raise InternalUriError(f"{scheme}:// requires a path")

    # Reject Windows-style separators and null bytes in the URI itself.
    if "\\" in remainder or "\x00" in remainder:
        raise InternalUriError("backslashes and null bytes are not allowed in internal URI paths")

    remainder = unquote(remainder)
    if remainder.startswith("/"):
        remainder = remainder[1:]
    if remainder.endswith("/") and len(remainder) > 1:
        remainder = remainder.rstrip("/")

    segments = [segment for segment in remainder.split("/") if segment]
    for segment in segments:
        if segment in (".", ".."):
            raise InternalUriError(f"path traversal rejected in {uri!r}")
        if "\\" in segment or "\x00" in segment:
            raise InternalUriError(f"unsafe path segment in {uri!r}")

    path = "/".join(segments)
    return ParsedInternalUri(
        scheme=scheme,
        path=path,
        raw=raw,
        start_line=start_line,
        end_line=end_line,
        json_pointer=json_pointer,
    )


def resolve_internal_uri(
    uri: str,
    ctx: InternalUriContext,
    *,
    start_line: Optional[int] = None,
    limit: Optional[int] = None,
) -> InternalResource:
    """Resolve an internal URI to readable text content."""
    parsed = parse_internal_uri(uri)
    if parsed.json_pointer is not None and parsed.scheme != "spill":
        raise InternalUriError("json query is only supported for spill:// URIs")
    if parsed.json_pointer is not None and parsed.start_line is not None:
        raise InternalUriError("json query cannot be combined with line selectors")
    if parsed.start_line is not None:
        start_line = parsed.start_line
        limit = (parsed.end_line - parsed.start_line + 1) if parsed.end_line else None

    if parsed.scheme == "job":
        resource = _resolve_job(parsed, ctx)
    elif parsed.scheme == "artifact":
        resource = _resolve_artifact(parsed, ctx)
    elif parsed.scheme == "agent":
        resource = _resolve_agent(parsed, ctx)
    elif parsed.scheme == "spill":
        resource = _resolve_spill(parsed, ctx)
    else:
        resource = _resolve_conflict(parsed, ctx)

    if not resource.is_directory and (start_line is not None or limit is not None):
        resource = _apply_line_slice(resource, start_line, limit)
    return resource


def search_internal_uris(
    query: str,
    ctx: InternalUriContext,
    *,
    scheme: Optional[str] = None,
    max_results: int = 50,
) -> str:
    """Search internal URI surfaces for ``query`` (case-insensitive)."""
    needle = (query or "").strip().lower()
    if not needle:
        return "search_internal_uris: empty query"
    if not ctx.state_dir:
        return "search_internal_uris: state_dir not configured"

    schemes = [scheme] if scheme else sorted(SUPPORTED_SCHEMES)
    hits: list[str] = []

    # Store-backed schemes need Puppetmaster state; spill and conflict do not.
    # Build the store lazily so those schemes remain searchable without it.
    store = None
    durable = None
    if any(sch in ("job", "artifact", "agent") for sch in schemes):
        store = ctx.store()
        durable = ctx.durable()

    for sch in schemes:
        if len(hits) >= max_results:
            break
        if sch == "job":
            for job in _iter_owned_store_jobs(store, ctx):
                goal = getattr(job, "goal", "") or ""
                jid = getattr(job, "id", "")
                if needle in goal.lower() or needle in jid.lower():
                    hits.append(f"job://{jid}\t{goal[:120]}")
                    if len(hits) >= max_results:
                        break
            for job in _local_jobs(ctx):
                jid = str(job.get("id") or "")
                goal = str(job.get("goal") or "")
                preview = str(job.get("command_preview") or job.get("command") or "")
                hay = f"{jid} {goal} {preview}".lower()
                if needle in hay:
                    hits.append(f"job://{jid}\t{(preview or goal)[:120]}")
                    if len(hits) >= max_results:
                        break
        elif sch == "artifact":
            for job in _iter_owned_store_jobs(store, ctx):
                for art in durable.format_artifacts(store.list_artifacts(job.id)):
                    headline = str(art.get("headline") or "")
                    aid = str(art.get("id") or "")
                    if needle in headline.lower() or needle in aid.lower():
                        hits.append(
                            f"artifact://{job.id}/{aid}\t{art.get('type', '')}: {headline[:100]}"
                        )
                        if len(hits) >= max_results:
                            break
            for job in _local_jobs(ctx):
                jid = str(job.get("id") or "")
                artifacts = _local_job_artifacts(job)
                for index, artifact in enumerate(artifacts):
                    aid = _local_artifact_id(jid, index, artifact, artifacts)
                    headline = str(artifact.get("headline") or "")
                    if needle in headline.lower() or needle in aid.lower():
                        hits.append(
                            f"artifact://{jid}/{aid}\t"
                            f"{artifact.get('type', '')}: {headline[:100]}"
                        )
                        if len(hits) >= max_results:
                            break
        elif sch == "agent":
            for job in _iter_owned_store_jobs(store, ctx):
                for run in _list_runs(store, job.id):
                    blob = json.dumps(to_jsonable(run), sort_keys=True).lower()
                    if needle in blob:
                        hits.append(f"agent://{job.id}/{run['id']}\t{run.get('role', '')}")
                        if len(hits) >= max_results:
                            break
        elif sch == "conflict":
            for rel in _git_unmerged_files(ctx.repo):
                if needle in rel.lower():
                    hits.append(f"conflict://{rel}\tunmerged")
                    if len(hits) >= max_results:
                        break
        elif sch == "spill":
            from .spill_registry import list_spills

            for row in list_spills(ctx.state_dir):
                haystack = f"{row['session_id']}/{row['tool_call_id']} {row['path']}".lower()
                if needle in haystack:
                    hits.append(
                        f"spill://{row['session_id']}/{row['tool_call_id']}"
                        f"\t{row['chars']:,} chars"
                    )
                    if len(hits) >= max_results:
                        break

    if not hits:
        return f"(no internal URI matches for {query!r})"
    body = "\n".join(hits[:max_results])
    if len(hits) > max_results:
        body += f"\n... truncated to {max_results} results ..."
    return body


def _text_lines(text: str) -> list[str]:
    """Lines with their ends. Newlines only: splitlines() also breaks a line at
    a form feed."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _apply_line_slice(
    resource: InternalResource,
    start_line: Optional[int],
    limit: Optional[int],
) -> InternalResource:
    lines = _text_lines(resource.content)
    total = len(lines)
    s_idx = max(0, (start_line or 1) - 1)
    e_idx = total if limit is None or limit < 1 else min(total, s_idx + limit)
    sliced = lines[s_idx:e_idx]
    prefix = f"[lines {s_idx + 1}-{e_idx} of {total}]\n"
    if s_idx >= total:
        prefix = f"[lines none: start_line {s_idx + 1} is past the end ({total} lines)]\n"
    return InternalResource(
        url=resource.url,
        content=prefix + "".join(sliced),
        content_type=resource.content_type,
        is_directory=False,
        notes=list(resource.notes),
    )


def _json_resource(url: str, payload: Any, *, is_directory: bool = False) -> InternalResource:
    if is_directory:
        if isinstance(payload, list):
            content = "\n".join(str(item) for item in payload) or EMPTY_DIRECTORY
        else:
            content = str(payload)
        content_type = "text/plain"
    else:
        content = json.dumps(payload, indent=2, sort_keys=True, default=str)
        content_type = "application/json"
    return InternalResource(url=url, content=content, content_type=content_type, is_directory=is_directory)


def _resolve_job(parsed: ParsedInternalUri, ctx: InternalUriContext) -> InternalResource:
    if parsed.path.startswith("local-"):
        job_id = parsed.path.split("/", 1)[0]
        _require_safe_id(job_id, "job id")
        job = _find_local_job(job_id, ctx)
        if job is None:
            raise InternalUriError(f"local job not found: {job_id}")
        url = f"job://{parsed.path}"
        if parsed.path == job_id:
            return _json_resource(url, _local_job_payload(job))
        raise InternalUriError(f"unknown local job path: {parsed.path}")
    store = ctx.store()
    url = f"job://{parsed.path}" if parsed.path else "job://"

    if not parsed.path:
        entries = [f"{job.id}\t{getattr(job, 'status', '')}\t{getattr(job, 'goal', '')[:80]}"
                   for job in _iter_owned_store_jobs(store, ctx)]
        return _json_resource(url, entries, is_directory=True)

    parts = parsed.path.split("/")
    job_id = parts[0]
    _require_safe_id(job_id, "job id")
    _require_readable_store_job(store, job_id, ctx)

    if len(parts) == 1:
        job = store.get_job(job_id)
        return _json_resource(url, to_jsonable(job))

    section = parts[1]
    if len(parts) > (4 if section == "events" else 3):
        raise InternalUriError(f"unknown job path: {parsed.path}")
    if section == "tasks":
        if len(parts) == 2:
            tasks = [to_jsonable(t) for t in store.list_tasks(job_id)]
            lines = [f"{t['id']}\t{t.get('role', '')}\t{t.get('status', '')}" for t in tasks]
            return _json_resource(url, lines, is_directory=True)
        task_id = parts[2]
        _require_safe_id(task_id, "task id")
        try:
            task = store.get_task_by_id(task_id)
        except FileNotFoundError as exc:
            raise InternalUriError(str(exc)) from exc
        if task.job_id != job_id:
            raise InternalUriError(f"task {task_id} does not belong to job {job_id}")
        return _json_resource(url, to_jsonable(task))

    if section == "artifacts":
        durable = ctx.durable()
        formatted = durable.format_artifacts(store.list_artifacts(job_id))
        if len(parts) == 2:
            lines = [
                f"{a.get('id')}\t{a.get('type')}\t{a.get('headline', '')[:100]}"
                for a in formatted
            ]
            return _json_resource(url, lines, is_directory=True)
        artifact_id = parts[2]
        _require_safe_id(artifact_id, "artifact id")
        for art in store.list_artifacts(job_id):
            if art.id == artifact_id:
                return _json_resource(url, to_jsonable(art))
        raise InternalUriError(f"artifact not found: {artifact_id}")

    if section == "events":
        cursor = 0
        if len(parts) > 2:
            if parts[2] != "since":
                raise InternalUriError(f"unknown job path: {parsed.path}")
            try:
                cursor = int(parts[3])
            except (IndexError, ValueError) as exc:
                raise InternalUriError("events cursor must be an integer") from exc
        include = _job_events_include(parsed.raw)
        try:
            payload = ctx.durable().events_since(job_id, cursor, include=include)
        except TypeError:
            payload = ctx.durable().events_since(job_id, cursor)
        return _json_resource(url, payload)

    raise InternalUriError(f"unknown job path: {parsed.path}")


def _resolve_artifact(parsed: ParsedInternalUri, ctx: InternalUriContext) -> InternalResource:
    if parsed.path.startswith("local-"):
        parts = parsed.path.split("/")
        if len(parts) not in (2, 3):
            raise InternalUriError("artifact://local-* requires job_id/artifact_id")
        job_id, artifact_id = parts[0], parts[1]
        _require_safe_id(job_id, "job id")
        _require_safe_id(artifact_id, "artifact id")
        job = _find_local_job(job_id, ctx)
        if job is None:
            raise InternalUriError(f"local job not found: {job_id}")
        artifacts = _local_job_artifacts(job)
        for index, artifact in enumerate(artifacts):
            if _local_artifact_id(job_id, index, artifact, artifacts) != artifact_id:
                continue
            data = dict(_sanitize_local_value(artifact))
            data["id"] = artifact_id
            data["job_id"] = job_id
            # Join parent execution provenance for finding/risk/decision without
            # copying spend onto the child (usage aggregators read job meters).
            kind = str(data.get("type") or "").strip().lower()
            if kind in ("finding", "risk", "decision"):
                try:
                    from harness.local_job_artifacts import (
                        execution_ref_for,
                        resolve_execution_provenance,
                    )
                    if not isinstance(data.get("execution_ref"), dict):
                        data["execution_ref"] = execution_ref_for(
                            job_id,
                            task_id=data.get("task_id"),
                            default_local_terminal=True,
                        )
                    resolved = resolve_execution_provenance(data, job)
                    if resolved:
                        # Display-only sibling; never promotes tokens/cost onto
                        # the finding row itself.
                        data["execution"] = resolved
                except Exception:
                    pass
            url = f"artifact://{parsed.path}"
            if len(parts) == 2:
                return _json_resource(url, data)
            field_name = parts[2]
            _require_safe_id(field_name, "artifact field")
            if field_name not in data:
                raise InternalUriError(f"artifact field not found: {field_name}")
            return _text_resource(url, _stringify(data[field_name]))
        raise InternalUriError(f"local artifact not found: {artifact_id}")
    store = ctx.store()
    parts = parsed.path.split("/")
    if len(parts) < 2:
        raise InternalUriError("artifact:// requires job_id/artifact_id[/field...]")

    job_id, artifact_id = parts[0], parts[1]
    _require_safe_id(job_id, "job id")
    _require_safe_id(artifact_id, "artifact id")
    _require_readable_store_job(store, job_id, ctx)
    url = f"artifact://{parsed.path}"

    artifact = None
    for art in store.list_artifacts(job_id):
        if art.id == artifact_id:
            artifact = art
            break
    if artifact is None:
        raise InternalUriError(f"artifact not found: {artifact_id}")

    data = to_jsonable(artifact)
    if len(parts) == 2:
        return _json_resource(url, data)

    if parts[2] == "payload":
        payload = data.get("payload") or {}
        if len(parts) == 3:
            return _json_resource(url, payload)
        key = "/".join(parts[3:])
        if key not in payload:
            raise InternalUriError(f"payload field not found: {key}")
        return _text_resource(url, _stringify(payload[key]))

    field_name = parts[2]
    if field_name not in data:
        raise InternalUriError(f"artifact field not found: {field_name}")
    return _text_resource(url, _stringify(data[field_name]))


def _resolve_agent(parsed: ParsedInternalUri, ctx: InternalUriContext) -> InternalResource:
    store = ctx.store()
    url = f"agent://{parsed.path}" if parsed.path else "agent://"

    if not parsed.path:
        entries: list[str] = []
        for job in _iter_owned_store_jobs(store, ctx):
            for run in _list_runs(store, job.id):
                entries.append(
                    f"{job.id}/{run['id']}\t{run.get('role', '')}\t{run.get('status', '')}"
                )
        return _json_resource(url, entries, is_directory=True)

    parts = parsed.path.split("/")
    job_id = parts[0]
    _require_safe_id(job_id, "job id")
    _require_readable_store_job(store, job_id, ctx)

    if len(parts) == 1:
        runs = _list_runs(store, job_id)
        lines = [f"{r['id']}\t{r.get('role', '')}\t{r.get('worker_id', '')}" for r in runs]
        return _json_resource(url, lines, is_directory=True)

    run_id = parts[1]
    _require_safe_id(run_id, "run id")
    run = _get_run(store, job_id, run_id)
    if len(parts) == 2:
        return _json_resource(url, run)

    field_name = parts[2]
    if field_name not in run:
        raise InternalUriError(f"agent field not found: {field_name}")
    return _text_resource(url, _stringify(run[field_name]))


def _resolve_spill(parsed: ParsedInternalUri, ctx: InternalUriContext) -> InternalResource:
    from .spill_registry import list_spills, resolve_spill

    if not ctx.state_dir:
        raise InternalUriError("spill:// requires a configured state_dir")

    url = f"spill://{parsed.path}" if parsed.path else "spill://"

    if not parsed.path:
        if parsed.json_pointer is not None:
            raise InternalUriError("json query requires a single spill resource (session_id/tool_call_id)")
        entries = [
            f"{row['session_id']}/{row['tool_call_id']}\t{row['chars']:,} chars"
            for row in list_spills(ctx.state_dir)
        ]
        return _json_resource(url, entries, is_directory=True)

    parts = parsed.path.split("/")
    session_id = parts[0]
    _require_safe_id(session_id, "session id")

    if len(parts) == 1:
        if parsed.json_pointer is not None:
            raise InternalUriError("json query requires a single spill resource (session_id/tool_call_id)")
        entries = [
            f"{row['tool_call_id']}\t{row['chars']:,} chars"
            for row in list_spills(ctx.state_dir, session_id=session_id)
        ]
        return _json_resource(url, entries, is_directory=True)

    if len(parts) != 2:
        raise InternalUriError("spill:// takes session_id/tool_call_id")

    tool_call_id = parts[1]
    _require_safe_id(tool_call_id, "tool call id")

    row = resolve_spill(ctx.state_dir, session_id, tool_call_id)
    if row is None:
        raise InternalUriError(f"spill not found: {session_id}/{tool_call_id}")

    file_path = str(row["path"])
    # The registry only ever indexes files under pmharness-results, but the db
    # is on-disk state -- re-verify confinement before serving the content.
    results_root = os.path.join(os.path.abspath(ctx.state_dir), "pmharness-results")
    if not path_within(os.path.realpath(file_path), results_root, allow_equal=False):
        raise InternalUriError(f"spill path escapes the results directory: {tool_call_id}")
    if not os.path.isfile(file_path):
        raise InternalUriError(f"spill file no longer exists: {tool_call_id}")

    if parsed.json_pointer is not None:
        text = _read_spill_text(file_path, for_json_query=True, owner=str(ctx.session_id or ""))
        return _resolve_spill_json_query(url, text, parsed.json_pointer)

    return _text_resource(
        url, _read_spill_text(file_path, for_json_query=False, owner=str(ctx.session_id or "")),
    )


def _resolve_conflict(parsed: ParsedInternalUri, ctx: InternalUriContext) -> InternalResource:
    repo = ctx.repo
    if not repo:
        raise InternalUriError("conflict:// requires an open git repository (config.repo)")

    url = f"conflict://{parsed.path}" if parsed.path else "conflict://"

    if not parsed.path:
        files = _git_unmerged_files(repo)
        return _json_resource(url, files, is_directory=True)

    parts = parsed.path.split("/")
    if parts[0] == "resolve":
        if len(parts) < 2:
            raise InternalUriError("conflict://resolve/<path> requires a file path")
        rel_path = "/".join(parts[1:])
        strategy = _parse_conflict_strategy(parsed.raw)
        preview = _conflict_resolution_dry_run(ctx, rel_path, strategy)
        notes = [f"dry-run only; no files were modified (strategy={strategy})"]
        return InternalResource(
            url=url,
            content=preview,
            content_type="text/plain",
            notes=notes,
        )

    rel_path = parsed.path
    regions = _extract_conflict_regions(_read_conflict_file(ctx, rel_path))
    payload = {
        "path": rel_path,
        "unmerged": rel_path in _git_unmerged_files(repo),
        "regions": regions,
    }
    return _json_resource(url, payload)


def _parse_conflict_strategy(raw_uri: str) -> str:
    parsed = urlparse(raw_uri)
    query = parsed.query.lower()
    for part in query.split("&"):
        if part.startswith("strategy="):
            strategy = part.split("=", 1)[1]
            if strategy in ("ours", "theirs"):
                return strategy
    return "ours"


def _read_conflict_file(ctx: InternalUriContext, rel_path: str) -> str:
    """Text of a file in the repository, unless the privacy rules close it."""
    from .privacy_paths import closed_check

    repo = str(ctx.repo)
    _require_repo_relative_path(repo, rel_path)
    abs_path = os.path.join(repo, rel_path.replace("/", os.sep))
    if closed_check(repo, ctx.state_dir or None)(abs_path):
        raise InternalUriError(f'Access denied: "{os.path.basename(abs_path)}" is blocked for security.')
    if not os.path.isfile(abs_path):
        raise InternalUriError(f"conflict file not found: {rel_path}")
    with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _conflict_resolution_dry_run(ctx: InternalUriContext, rel_path: str, strategy: str) -> str:
    original = _read_conflict_file(ctx, rel_path)
    resolved, changed = _apply_conflict_strategy(original, strategy)
    header = (
        f"# conflict resolution dry-run\n"
        f"path: {rel_path}\n"
        f"strategy: {strategy}\n"
        f"would_change_file: {changed}\n\n"
    )
    return header + resolved


def _marker_length(line: str, char: str) -> int:
    """Length of the conflict marker of ``char`` at the start, 0 for other text.
    All markers of one conflict have one length; a conflict inside the base part
    of diff3 has longer ones."""
    marker = _CONFLICT_MARKER.match(line)
    return marker.end() if marker and line.startswith(char) else 0


def _apply_conflict_strategy(text: str, strategy: str) -> tuple[str, bool]:
    """Return (resolved_text, changed). Does not write to disk."""
    out: list[str] = []
    changed = False
    idx = 0
    lines = _text_lines(text)

    while idx < len(lines):
        line = lines[idx]
        size = _marker_length(line, "<")
        if size >= 7:
            changed = True
            idx += 1
            ours: list[str] = []
            in_base = False
            while idx < len(lines) and _marker_length(lines[idx], "=") != size:
                in_base = in_base or _marker_length(lines[idx], "|") == size
                if not in_base:
                    ours.append(lines[idx])
                idx += 1
            if idx >= len(lines):
                raise InternalUriError("malformed conflict marker block (missing =======)")
            idx += 1
            theirs: list[str] = []
            while idx < len(lines) and _marker_length(lines[idx], ">") != size:
                theirs.append(lines[idx])
                idx += 1
            if idx >= len(lines):
                raise InternalUriError("malformed conflict marker block (missing >>>>>>>)")
            idx += 1
            out.extend(ours if strategy == "ours" else theirs)
            continue
        out.append(line)
        idx += 1

    resolved = "".join(out)
    return resolved, changed


def _extract_conflict_regions(text: str) -> list[dict[str, Any]]:
    regions: list[dict[str, Any]] = []
    idx = 0
    line_no = 1
    lines = _text_lines(text)
    while idx < len(lines):
        size = _marker_length(lines[idx], "<")
        if size >= 7:
            start = line_no
            idx += 1
            line_no += 1
            while idx < len(lines) and _marker_length(lines[idx], "=") != size:
                idx += 1
                line_no += 1
            if idx < len(lines):
                idx += 1
                line_no += 1
            while idx < len(lines) and _marker_length(lines[idx], ">") != size:
                idx += 1
                line_no += 1
            if idx < len(lines):
                idx += 1
                line_no += 1
            regions.append({"start_line": start, "end_line": line_no - 1})
            continue
        idx += 1
        line_no += 1
    return regions


def _list_runs(store, job_id: str) -> list[dict[str, Any]]:
    runs_dir = store.job_dir(job_id) / "runs"
    if runs_dir.exists():
        files = sorted(runs_dir.glob("*.json"))
        if files:
            return [store.read_json(path) for path in files]

    if getattr(store, "backend_name", "") == "sqlite":
        connection = store.connect()
        try:
            rows = connection.execute(
                "SELECT data FROM runs WHERE job_id = ? ORDER BY id",
                (job_id,),
            ).fetchall()
        finally:
            connection.close()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                out.append(json.loads(row[0]))
            except (TypeError, json.JSONDecodeError):
                continue
        return out
    return []


def _get_run(store, job_id: str, run_id: str) -> dict[str, Any]:
    path = store.job_dir(job_id) / "runs" / f"{run_id}.json"
    if path.exists():
        return store.read_json(path)

    if getattr(store, "backend_name", "") == "sqlite":
        connection = store.connect()
        try:
            row = connection.execute(
                "SELECT data FROM runs WHERE job_id = ? AND id = ?",
                (job_id, run_id),
            ).fetchone()
        finally:
            connection.close()
        if row:
            return json.loads(row[0])

    raise InternalUriError(f"agent run not found: {run_id}")


def _git_unmerged_files(repo: Optional[str]) -> list[str]:
    if not repo:
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", repo, "diff", "--name-only", "--diff-filter=U"],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    return [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]


def _require_safe_id(value: str, label: str) -> None:
    if not value or not _SAFE_SEGMENT.match(value):
        raise InternalUriError(f"invalid {label}: {value!r}")


def _require_repo_relative_path(repo: str, rel_path: str) -> None:
    if not rel_path or rel_path.startswith("/"):
        raise InternalUriError(f"invalid repository-relative path: {rel_path!r}")
    if ".." in rel_path.split("/"):
        raise InternalUriError(f"path traversal rejected: {rel_path!r}")
    abs_path = os.path.realpath(os.path.join(repo, rel_path.replace("/", os.sep)))
    if not path_within(abs_path, repo, allow_equal=True):
        raise InternalUriError(f"path escapes repository: {rel_path!r}")


def _job_events_include(raw: str) -> str:
    """Read ``?include=`` from a job:// URI; unknown/missing -> lifecycle."""
    try:
        if "?" not in (raw or ""):
            return "lifecycle"
        qs = parse_qs(raw.split("?", 1)[1], keep_blank_values=True)
        val = (qs.get("include") or ["lifecycle"])[0]
        return normalize_event_include(val)
    except Exception:
        return "lifecycle"


def _query_has_json_param(query_string: str) -> bool:
    for part in query_string.split("&"):
        if not part:
            continue
        key = part.split("=", 1)[0]
        if unquote(key).lower() == "json":
            return True
    return False


def _parse_spill_json_query(query_string: str) -> str:
    """Parse ``?json=/pointer`` for spill URIs. Returns decoded RFC 6901 pointer."""
    params = parse_qs(query_string, keep_blank_values=True, strict_parsing=False)
    if "json" not in params:
        unknown = sorted(k for k in params if k)
        if unknown:
            raise InternalUriError(
                f"unsupported spill query parameter(s): {', '.join(unknown)}"
            )
        raise InternalUriError("empty spill query string")

    for key in params:
        if key != "json":
            raise InternalUriError(f"unsupported spill query parameter: {key!r}")

    values = params["json"]
    if len(values) != 1:
        raise InternalUriError("duplicate json query parameter")

    pointer = unquote(values[0])
    _validate_json_pointer(pointer)
    return pointer


def _validate_json_pointer(pointer: str) -> None:
    if len(pointer) > _MAX_JSON_POINTER_LEN:
        raise InternalUriError("json pointer exceeds maximum length")
    if pointer and not pointer.startswith("/"):
        raise InternalUriError("json pointer must start with '/' or be empty")
    token_count = len(pointer.split("/")) - 1 if pointer else 0
    if token_count > _MAX_JSON_POINTER_DEPTH:
        raise InternalUriError("json pointer exceeds maximum depth")


def _json_pointer_tokens(pointer: str) -> list[str]:
    _validate_json_pointer(pointer)
    if not pointer:
        return []
    return pointer.split("/")[1:]


def _unescape_json_pointer_token(token: str) -> str:
    out: list[str] = []
    idx = 0
    while idx < len(token):
        ch = token[idx]
        if ch != "~":
            out.append(ch)
            idx += 1
            continue
        if idx + 1 >= len(token):
            raise InternalUriError("invalid json pointer escape sequence")
        nxt = token[idx + 1]
        if nxt == "0":
            out.append("~")
        elif nxt == "1":
            out.append("/")
        else:
            raise InternalUriError("invalid json pointer escape sequence")
        idx += 2
    return "".join(out)


def _resolve_json_pointer(document: Any, pointer: str) -> Any:
    current = document
    for raw_token in _json_pointer_tokens(pointer):
        key = _unescape_json_pointer_token(raw_token)
        if isinstance(current, dict):
            if key not in current:
                raise InternalUriError(f"json pointer key not found: {key!r}")
            current = current[key]
            continue
        if isinstance(current, list):
            if key == "-":
                raise InternalUriError("json pointer array index '-' is not readable")
            if not key.isdigit() or (len(key) > 1 and key[0] == "0"):
                raise InternalUriError(f"invalid json pointer array index: {key!r}")
            index = int(key)
            if index >= len(current):
                raise InternalUriError(f"json pointer array index out of range: {index}")
            current = current[index]
            continue
        raise InternalUriError("json pointer traverses a non-container value")
    return current


def _format_json_query_result(value: Any) -> str:
    if isinstance(value, (dict, list)):
        rendered = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    elif isinstance(value, str):
        rendered = value
    elif value is None:
        rendered = "null"
    elif isinstance(value, bool):
        rendered = "true" if value else "false"
    elif isinstance(value, (int, float)):
        rendered = json.dumps(value)
    else:
        raise InternalUriError("json query result has unsupported scalar type")
    if len(rendered) > _MAX_JSON_QUERY_OUTPUT_CHARS:
        raise InternalUriError("json query result exceeds maximum output size")
    return rendered


def _read_spill_text(file_path: str, *, for_json_query: bool, owner: str = "") -> str:
    """Read spill content for JSON queries with a hard size cap before full load."""
    try:
        size = os.path.getsize(file_path)
    except OSError as exc:
        raise InternalUriError(f"spill file is not readable: {file_path}") from exc
    if for_json_query and size > _MAX_JSON_PARSE_CHARS:
        raise InternalUriError("spill content exceeds maximum size for json query")
    from .seal import is_envelope, read_file

    with open(file_path, "rb") as fh:
        sealed = is_envelope(fh.read(4))
    if sealed:
        # A sealed spill opens whole; the size cap applies to its plaintext.
        chunk = read_file(file_path, owner=owner)
        if for_json_query and len(chunk) > _MAX_JSON_PARSE_CHARS:
            raise InternalUriError("spill content exceeds maximum size for json query")
        return chunk.decode("utf-8", errors="replace")
    if for_json_query:
        with open(file_path, "rb") as fh:
            chunk = fh.read(_MAX_JSON_PARSE_CHARS + 1)
        if len(chunk) > _MAX_JSON_PARSE_CHARS:
            raise InternalUriError("spill content exceeds maximum size for json query")
        return chunk.decode("utf-8", errors="replace")
    with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _resolve_spill_json_query(url: str, text: str, pointer: str) -> InternalResource:
    if len(text) > _MAX_JSON_PARSE_CHARS:
        raise InternalUriError("spill content exceeds maximum size for json query")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InternalUriError("spill content is not valid JSON") from exc

    try:
        value = _resolve_json_pointer(document, pointer)
    except InternalUriError:
        raise
    except Exception as exc:
        raise InternalUriError("json pointer could not be resolved") from exc

    content = _format_json_query_result(value)
    content_type = (
        "application/json"
        if isinstance(value, (dict, list))
        else "text/plain"
    )
    return InternalResource(url=url, content=content, content_type=content_type)


def _text_resource(url: str, content: str) -> InternalResource:
    return InternalResource(url=url, content=content, content_type="text/plain")


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=2, sort_keys=True, default=str)
