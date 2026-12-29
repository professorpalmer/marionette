"""Workspace HTTP route bodies (peeled from ``harness.server``).

Owns forget/get/symbols/workspaces CRUD and ``POST /api/workspace/open``.
Also owns recent-list persistence helpers (``record_recent_workspace`` /
``forget_recent_workspace``) with injected path/app-install deps.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile as _tf
from dataclasses import dataclass
from typing import Any, Callable, Optional, Type, Union


@dataclass
class WorkspaceRecentDeps:
    """Path/app-install deps for recent-list persistence (injected by server)."""

    workspace_json_path: Callable[[], str]
    resolve_existing_state_file: Callable[[str], str]
    paths_same_workspace: Callable[[str, str], bool]
    is_app_install_root: Callable[[str], bool]
    restrict_to_owner: Callable[[str], bool]
    diag: Callable[..., Any]


_recent_deps: Optional[WorkspaceRecentDeps] = None


def bind_recent_deps(deps: WorkspaceRecentDeps) -> None:
    """Wire server path helpers once during server module import."""
    global _recent_deps
    _recent_deps = deps


def _require_recent_deps() -> WorkspaceRecentDeps:
    if _recent_deps is None:
        raise RuntimeError("workspace.bind_recent_deps() was not called")
    return _recent_deps


def _read_workspace_json(path: str) -> tuple[str, list]:
    """``(repo, recents)``, empty for a file that does not parse. An entry that
    is no text is left out."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return "", []
    if not isinstance(data, dict):
        return "", []
    repo, recents = data.get("repo"), data.get("recents")
    return (
        repo if isinstance(repo, str) else "",
        [r for r in recents if isinstance(r, str)] if isinstance(recents, list) else [],
    )


def _write_workspace_json(path: str, repo: str, recents: list) -> None:
    from ..secure_files import keep_unreadable

    deps = _require_recent_deps()
    keep_unreadable(path)
    fd, temp_path = _tf.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"repo": repo, "recents": recents}, f)
        os.replace(temp_path, path)
    except Exception:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise
    if not deps.restrict_to_owner(path):
        deps.diag("secure_files.restrict_failed", msg=path)


def _persistable_recent_path(path: str, is_app_install_root: Callable[[str], bool]) -> bool:
    """True when ``path`` may be written into workspace.json recents/repo."""
    if not path:
        return False
    from ..paths import path_within
    if "PYTEST_CURRENT_TEST" not in os.environ:
        # Temp-dir only (realpath both sides). Do not use a bare
        # ``/var/folders/`` match -- macOS pytest tmp_path lives there too.
        try:
            if path_within(path, _tf.gettempdir(), allow_equal=True):
                return False
        except Exception:
            pass
    if is_app_install_root(path):
        return False
    return os.path.isdir(path)


def record_recent_workspace(target_repo: str, *, as_active: bool = True) -> list:
    """Append ``target_repo`` to workspace.json recents (scrub ephemeral). Above
    8 entries the oldest go, but never the target or the active project."""
    deps = _require_recent_deps()
    ws_json_path = deps.workspace_json_path()
    ws_read_path = deps.resolve_existing_state_file("workspace.json")
    try:
        os.makedirs(os.path.dirname(ws_json_path), exist_ok=True)
        prior_repo, recents = _read_workspace_json(ws_read_path)

        def persistable(path: str) -> bool:
            return _persistable_recent_path(path, deps.is_app_install_root)

        # Stable order: if path already in recents (any slash/case spelling),
        # leave its position; if new, append. Do NOT prepend-to-front on every
        # open (that snapped the rail). Still persist active "repo" below for
        # boot restore. Cap 8 + ephemeral guards unchanged. App install root is
        # never added (manual open stays process-local only).
        already = any(deps.paths_same_workspace(target_repo, r) for r in recents)
        if target_repo and not already and persistable(target_repo):
            recents = list(recents) + [target_repo]
        # Collapse slash/case duplicate spellings of the same root.
        deduped = []
        for recent in recents:
            if not persistable(recent):
                continue
            if any(deps.paths_same_workspace(recent, kept) for kept in deduped):
                continue
            deduped.append(recent)

        # The "repo" key is what boot restores as the active workspace, so a
        # temp dir / app checkout here resurrects as a phantom project on next
        # launch. Keep the prior persisted repo when the new target is not a
        # user project. as_active=False (Home seed) only appends to recents.
        if as_active and persistable(target_repo):
            persisted_repo = target_repo
        elif prior_repo and persistable(prior_repo):
            persisted_repo = prior_repo
        elif as_active:
            persisted_repo = ""
        else:
            persisted_repo = prior_repo if persistable(prior_repo) else ""

        extra = len(deduped) - 8
        recents = []
        for recent in deduped:
            if extra > 0 and not any(
                deps.paths_same_workspace(recent, keep) for keep in (target_repo, persisted_repo)
            ):
                extra -= 1
                continue
            recents.append(recent)

        _write_workspace_json(ws_json_path, persisted_repo, recents)
        return recents
    except Exception:
        return _read_workspace_json(ws_json_path)[1]


def forget_recent_workspace(forget_path: str) -> list:
    """Remove ``forget_path`` from workspace.json recents (all path spellings).

    Raises when the list cannot be saved: the folder would come back.
    """
    deps = _require_recent_deps()
    ws_json_path = deps.workspace_json_path()
    os.makedirs(os.path.dirname(ws_json_path), exist_ok=True)
    repo, recents = _read_workspace_json(deps.resolve_existing_state_file("workspace.json"))

    # Drop every slash/case spelling of forget_path (exact == left siblings).
    recents = [r for r in recents if not deps.paths_same_workspace(r, forget_path)]
    recents = [r for r in recents if _persistable_recent_path(r, deps.is_app_install_root)]
    recents = recents[:8]

    # Forgetting the active workspace must clear the boot-restore repo key,
    # otherwise buildProjectsList re-appends currentRepo and the row sticks
    # as a phantom after Remove from list.
    if repo and deps.paths_same_workspace(repo, forget_path):
        repo = ""

    _write_workspace_json(ws_json_path, repo, recents)
    return recents


@dataclass
class WorkspaceServices:
    """Explicit deps for workspace HTTP handlers."""

    cfg: Any
    parse_bool: Callable[[Any], bool]
    ws: Any  # harness.workspaces module-like
    paths_same_workspace: Callable[[str, str], bool]
    forget_recent_workspace: Callable[[str], list]
    clear_active_codegraph: Callable[[], None]
    get_codegraph_status: Callable[[Optional[str]], str]
    workspace_json_path: Callable[[], str]
    home_workspace_path: Callable[[], str]
    prepare_home_workspace: Callable[[], str]
    is_app_install_root: Callable[[str], bool]
    diag: Callable[..., Any]
    # POST /api/workspace/open
    invalidate_metadata_view: Optional[Callable[[], Any]] = None
    restore_metadata_view: Optional[Callable[[Any], None]] = None
    invalidate_metadata_sources: Optional[Callable[[], None]] = None
    sessions: Any = None
    save_active_transcript: Optional[Callable[[], None]] = None
    note_boot_repo: Optional[Callable[[str], None]] = None
    get_workspace_driver: Optional[Callable[[str], Any]] = None
    apply_model_context_window: Optional[Callable[[], None]] = None
    record_recent_workspace: Optional[Callable[..., list]] = None
    sessions_state_dir: Optional[Callable[[], str]] = None
    session_belongs_to_workspace: Optional[Callable[..., bool]] = None
    attach_view: Optional[Callable[..., Any]] = None
    lease_exhausted_body: Optional[Callable[..., dict]] = None
    lease_exhausted_error: Optional[Type[BaseException]] = None
    puppetmaster_available: Optional[Callable[[], bool]] = None
    set_codegraph_status: Optional[Callable[..., None]] = None
    index_codegraph_bg: Optional[Callable[[str], None]] = None
    maybe_refresh_codegraph: Optional[Callable[..., None]] = None


JsonPayload = Union[dict, list]


def _git_branch(repo: str) -> str:
    """Name of the branch, ``HEAD`` when detached, empty when git has no answer."""
    # The full ref: git's short form is "heads/main" when a tag is also named "main".
    for args in (["symbolic-ref", "HEAD"], ["rev-parse", "--abbrev-ref", "HEAD"]):
        proc = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        if proc.returncode == 0:
            return proc.stdout.strip().removeprefix("refs/heads/")
    return ""


def post_workspace_open(body: dict, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """POST /api/workspace/open."""
    target_repo = body.get("path")
    target_repo = target_repo.strip() if isinstance(target_repo, str) else ""
    if not target_repo or not os.path.isdir(target_repo):
        return 400, {"error": "Path is not an existing directory"}

    is_git = False
    branch = ""
    try:
        from ..paths import git_toplevel, opened_workspace_path
        target_repo = opened_workspace_path(target_repo)
        if git_toplevel(target_repo):
            is_git = True
            branch = _git_branch(target_repo)
    except Exception:
        pass

    # Save outgoing conversation transcript for the current active runner
    if svc.save_active_transcript is not None:
        svc.save_active_transcript()

    # Snapshot so a lease-exhausted attach can roll back without leaving
    # the process pointed at the target repo / session.
    prev_repo = svc.cfg.repo
    prev_driver = svc.cfg.driver
    prev_active = svc.sessions.active if svc.sessions is not None else None
    prev_env_repo = os.environ.get("HARNESS_REPO")

    old_repo = (prev_repo or "").strip()
    metadata_transition = svc.invalidate_metadata_view() if svc.invalidate_metadata_view else None
    svc.cfg.repo = target_repo
    os.environ["HARNESS_REPO"] = target_repo
    if old_repo != target_repo:
        try:
            from ..context_switch_guard import note_switch
            note_switch("repo", old_repo, target_repo)
        except Exception as e:
            svc.diag("workspace.open_note_guard", e)
    # Boot often locked swarm_adapter=demo before workspace restore; promote.
    try:
        from ..swarm_adapter import ensure_repo_swarm_adapter
        ensure_repo_swarm_adapter(svc.cfg)
    except Exception:
        pass
    if svc.note_boot_repo is not None:
        svc.note_boot_repo(target_repo)
    try:
        from ..cli_job_merge import ensure_workspace_project_store

        ensure_workspace_project_store(target_repo)
    except Exception as e:
        svc.diag("workspace.open_project_store", e)

    # Restore the model last used in this workspace (if any + still
    # available), so each dir remembers its model across switches.
    try:
        if svc.get_workspace_driver is not None:
            saved_driver = svc.get_workspace_driver(target_repo)
            if saved_driver and saved_driver != svc.cfg.driver:
                from .. import model_visibility as _mv
                avail = {row["spec"] for row in _mv.catalog(available_only=True)}
                if saved_driver in avail or not avail:
                    svc.cfg.driver = saved_driver
                    if svc.apply_model_context_window is not None:
                        svc.apply_model_context_window()
    except Exception as e:
        svc.diag("server.restore_workspace_driver", e)

    # Select/create the target project's session, then attach via registry
    # (do not rebuild in a way that orphans busy runners).
    created_session = False
    if svc.sessions is not None and svc.session_belongs_to_workspace is not None:
        state_dir = svc.sessions_state_dir() if svc.sessions_state_dir else ""
        target_sessions = [
            s for s in svc.sessions.list()
            if svc.session_belongs_to_workspace(s, target_repo, state_dir)
            and not s.get("archived")
        ]
        if target_sessions:
            newest_session = max(target_sessions, key=lambda s: s.get("created", 0))
            target_session_id = newest_session["id"]
            svc.sessions.switch(target_session_id)
        else:
            basename = os.path.basename(os.path.abspath(target_repo)) or "Workspace"
            created = svc.sessions.create(title=basename, repo=target_repo, branch=branch)
            target_session_id = created["id"]
            created_session = True

        if target_session_id and svc.attach_view is not None:
            try:
                svc.attach_view(target_session_id, defer_cold_build=True, view_repo=target_repo)
            except Exception as e:
                lease_cls = svc.lease_exhausted_error
                if lease_cls is not None and isinstance(e, lease_cls):
                    owns_selection = (svc.sessions.active == target_session_id
                                      and svc.cfg.repo == target_repo)
                    if created_session:
                        svc.sessions.delete(target_session_id)
                    if owns_selection:
                        svc.cfg.repo = prev_repo
                        svc.cfg.driver = prev_driver
                        if svc.apply_model_context_window is not None:
                            svc.apply_model_context_window()
                        if prev_env_repo is None:
                            os.environ.pop("HARNESS_REPO", None)
                        else:
                            os.environ["HARNESS_REPO"] = prev_env_repo
                        if prev_active:
                            try:
                                svc.sessions.switch(prev_active)
                            except Exception as roll_e:
                                svc.diag("server.workspace_open_lease_rollback", roll_e)
                    body_payload = (
                        svc.lease_exhausted_body(e)
                        if svc.lease_exhausted_body is not None
                        else {"error": "lease exhausted"}
                    )
                    if owns_selection and metadata_transition is not None and svc.restore_metadata_view is not None:
                        svc.restore_metadata_view(metadata_transition)
                    return 409, body_payload
                raise

    try:
        if svc.record_recent_workspace is not None:
            svc.record_recent_workspace(target_repo)
    except Exception as e:
        svc.diag("server.record_recent_workspace", e)

    from .codegraph_index import codegraph_indexed

    if not codegraph_indexed(target_repo):
        # Set indexing before spawn/preflight so the open response and
        # immediate polls never flash unsupported.
        if svc.puppetmaster_available and svc.puppetmaster_available():
            if svc.set_codegraph_status is not None:
                svc.set_codegraph_status("indexing", reason=None)
        if svc.index_codegraph_bg is not None:
            svc.index_codegraph_bg(target_repo)
    else:
        if svc.puppetmaster_available and svc.puppetmaster_available():
            if svc.set_codegraph_status is not None:
                svc.set_codegraph_status("ready")
            if svc.maybe_refresh_codegraph is not None:
                svc.maybe_refresh_codegraph(target_repo)
        else:
            if svc.set_codegraph_status is not None:
                svc.set_codegraph_status("unsupported")

    return 200, {
        "ok": True,
        "repo": target_repo,
        "branch": branch,
        "is_git": is_git,
        "codegraph": svc.get_codegraph_status(target_repo),
        "active_session": svc.sessions.active if svc.sessions is not None else None,
        "created_session": created_session,
    }


def post_workspace_forget(body: dict, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """POST /api/workspace/forget."""
    target_repo = (body.get("path") or "").strip()
    if not target_repo:
        return 400, {"error": "Path is required"}
    cleared_active = False
    try:
        recents = svc.forget_recent_workspace(target_repo)
        repo = svc.cfg.repo
        # Clear live process state when forgetting the open workspace so
        # the rail does not keep re-appending currentRepo after forget.
        if repo and svc.paths_same_workspace(repo, target_repo):
            if svc.invalidate_metadata_view is not None:
                svc.invalidate_metadata_view()
            svc.cfg.repo = ""
            os.environ.pop("HARNESS_REPO", None)
            cleared_active = True
            svc.clear_active_codegraph()
    except Exception as e:
        return 500, {"error": str(e)}
    return 200, {
        "ok": True,
        "recents": recents,
        "cleared_active": cleared_active,
        "repo": svc.cfg.repo or "",
    }


def post_workspaces_switch(body: dict, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """POST /api/workspaces/switch."""
    name = body.get("name", "")
    # The open folder can change between the press on a branch and this request.
    repo = body.get("repo")
    if repo and not svc.paths_same_workspace(repo, svc.cfg.repo):
        return 200, {"ok": False, "error": "The open folder changed. The branch did not change."}
    if svc.invalidate_metadata_sources is not None:
        svc.invalidate_metadata_sources()
    try:
        result = svc.ws.switch_workspace(
            svc.cfg.repo,
            name,
            allow_dirty=svc.parse_bool(body.get("allow_dirty")),
        )
    finally:
        if svc.invalidate_metadata_sources is not None:
            svc.invalidate_metadata_sources()
    if isinstance(result, dict) and result.get("ok") is not False:
        try:
            from ..context_switch_guard import note_switch
            note_switch(
                "workspace",
                getattr(svc.cfg, "repo", "") or "",
                str(result.get("active") or name or getattr(svc.cfg, "repo", "") or ""),
            )
        except Exception as e:
            svc.diag("workspace.switch_note_guard", e)
    return 200, result


def post_workspaces_confirm(body: dict, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """POST /api/workspaces/confirm — clear the context-switch latch."""
    from ..context_switch_guard import confirm_workspace
    root = (
        body.get("workspace_root")
        or body.get("path")
        or getattr(svc.cfg, "repo", None)
        or ""
    )
    return 200, confirm_workspace(str(root or ""))


def post_workspaces_create(body: dict, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """POST /api/workspaces/create."""
    if svc.invalidate_metadata_sources is not None:
        svc.invalidate_metadata_sources()
    try:
        return 200, svc.ws.create_workspace(
            svc.cfg.repo,
            body.get("name", ""),
            body.get("branch") or None,
        )
    finally:
        if svc.invalidate_metadata_sources is not None:
            svc.invalidate_metadata_sources()


def get_workspaces(qs: dict, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """GET /api/workspaces. Optional ?repo= lists another recent root without switching."""
    repo_override = ""
    if qs:
        repo_override = (qs.get("repo", [""])[0] or "").strip()
    root = repo_override or (svc.cfg.repo or "")
    return 200, svc.ws.list_workspaces(root)


def get_workspace(svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """GET /api/workspace."""
    repo = svc.cfg.repo
    is_git = False
    branch = ""
    head_unborn = False
    if repo and os.path.isdir(repo):
        try:
            proc = subprocess.run(
                ["git", "-C", repo, "rev-parse", "--is-inside-work-tree"],
                capture_output=True, text=True, timeout=5,
            )
            # In a bare repository or a .git folder git prints "false" and exits 0.
            if proc.returncode == 0 and proc.stdout.strip() == "true":
                is_git = True
                branch = _git_branch(repo)
                try:
                    from ..validation_reuse import _git_head_unborn

                    head_unborn = bool(_git_head_unborn(repo))
                except Exception:
                    head_unborn = False
        except Exception:
            pass
    cg_status = svc.get_codegraph_status(repo) if repo else "none"
    _, recents = _read_workspace_json(svc.workspace_json_path())
    from ..paths import path_within

    tmproot = _tf.gettempdir()
    recents = [
        r for r in recents
        if r and os.path.isdir(r)
        and not path_within(r, tmproot, allow_equal=True)
        and not svc.is_app_install_root(r)
    ]
    # Ensure the durable Home bind root exists for first-run seeding, but do
    # not re-record it in recents -- forgetting Home must stick across refresh.
    try:
        svc.prepare_home_workspace()
    except Exception as e:
        svc.diag("server.workspace_home_prepare", e)
    payload = {
        "repo": repo,
        "branch": branch,
        "is_git": is_git,
        "head_unborn": head_unborn,
        "codegraph_status": cg_status,
        "recents": recents,
        "home": svc.home_workspace_path(),
    }
    # A nested session works in its own worktree while the view stays on the
    # parent project. The header reads the child's branch from here.
    from ..nested_sessions import active_child_tree
    tree = active_child_tree()
    if tree:
        try:
            session_branch = _git_branch(tree)
            if session_branch:
                payload["session_repo"] = tree
                payload["session_branch"] = session_branch
        except Exception as e:
            svc.diag("server.workspace_session_branch", e)
    return 200, payload


def get_workspace_symbols(query: str, svc: WorkspaceServices) -> tuple[int, JsonPayload]:
    """GET /api/workspace/symbols."""
    repo = svc.cfg.repo
    cg_status = svc.get_codegraph_status(repo) if repo else "unsupported"

    if not repo or not os.path.isdir(repo):
        return 200, {"symbols": [], "status": cg_status}

    try:
        import puppetmaster.codegraph as cg
        if not cg.codegraph_available() or not cg.codegraph_ready(repo):
            return 200, {"symbols": [], "status": cg_status}
    except Exception:
        return 200, {"symbols": [], "status": "unsupported"}

    # A word with "-" before it would be an option of the CodeGraph program.
    q = (query or "").strip().lstrip("-").strip()
    if len(q) < 1:
        return 200, {"symbols": [], "status": "ready"}

    try:
        import puppetmaster.codegraph as cg
        res = cg.codegraph_query(search=q, cwd=repo, limit=20)
        symbols_list = []
        if res.get("ok") and res.get("stdout"):
            try:
                data = json.loads(res["stdout"])
                if isinstance(data, list):
                    for item in data:
                        node = item.get("node")
                        if not node:
                            continue
                        name = node.get("name")
                        kind = node.get("kind")
                        file_path = node.get("filePath")
                        start_line = node.get("startLine")
                        if name and file_path and start_line is not None:
                            symbols_list.append({
                                "name": str(name),
                                "kind": str(kind or "unknown"),
                                "path": str(file_path),
                                "line": int(start_line),
                            })
                        if len(symbols_list) >= 20:
                            break
            except Exception:
                pass
        return 200, {"symbols": symbols_list, "status": "ready"}
    except Exception as e:
        return 200, {"symbols": [], "error": str(e), "status": cg_status}
