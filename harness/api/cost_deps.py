"""What the cost helpers need from the server. This module imports no other cost module."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass
class CostDeps:
    """Server-side deps cost helpers must not import from ``harness.server``."""

    diag: Callable[..., Any]
    get_cfg: Callable[[], Any]
    get_pilot: Callable[[], Any]
    get_runners: Callable[[], Any]
    get_sessions: Callable[[], Any]
    get_session: Callable[[], Any]
    jobs_snapshot: Callable[[], list]


_deps: Optional[CostDeps] = None


def bind_deps(deps: CostDeps) -> None:
    """Wire server callables once during server module import."""
    global _deps
    _deps = deps


def _require_deps() -> CostDeps:
    if _deps is None:
        raise RuntimeError("cost.bind_deps() was not called")
    return _deps


def _diag(*args: Any, **kwargs: Any) -> Any:
    return _require_deps().diag(*args, **kwargs)


def _cfg():
    return _require_deps().get_cfg()


def _pilot():
    return _require_deps().get_pilot()


def _runners():
    return _require_deps().get_runners()


def _sessions():
    return _require_deps().get_sessions()


def _session():
    return _require_deps().get_session()


def _jobs_snapshot():
    return _require_deps().jobs_snapshot()


def _server_attr(name: str, fallback: Any) -> Any:
    """Prefer ``harness.server.<name>`` so test monkeypatches still land.

    After this peel, helpers live here but historical tests patch
    ``harness.server._job_swarm_accounting`` (etc.). Call-time lookup through
    the server module keeps that contract without importing server at top level.
    """
    try:
        srv = sys.modules.get("harness.server")
        if srv is not None:
            return getattr(srv, name)
    except Exception:
        pass
    return fallback
