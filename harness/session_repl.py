from __future__ import annotations

"""Session-local persistent REPL (L2): Python objects live in the session kernel.

Large eval/log/verifier output is bound as kernel variables (or spill-backed
text loaded into the kernel). Values are serialized into the pilot context only
when ``show_kernel`` asks — they do not enter transcript tokens or compaction
summaries by default. Reuses the ipython kernel owner and spill registry.
"""

import keyword
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .ipython_kernel import get_or_create_kernel
from .session_files import read_json, sealed_data_path, sealed_owner, write_json

BINDINGS_FILENAME = "session_repl_bindings.json"
MAX_KERNEL_BINDINGS = 32
OFFLOAD_OUTPUT_CHARS = 4096
MAX_SHOWN_CHARS = 12000
_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,47}$")
_SEAL_PURPOSE = "repl_bindings"
# All plain sessions share one file, so a change must see the last one.
_STORE_LOCK = threading.Lock()
# The variables of the kernel, with no name that a binding can hide.
_VARS = "(lambda: 0).__globals__"
# The names that this kernel process has. The space keeps it out of the way of
# each name that a cell or a binding can use.
_BOUND = _VARS + ".setdefault('kernel bindings', {})"


class SessionReplError(ValueError):
    """Invalid binding name, cap exceeded, or kernel failure."""


class SessionReplStore:
    """Durable binding index under the session state_dir (metadata only)."""

    def __init__(self, state_dir: str, session_id: str = "") -> None:
        self.state_dir = state_dir or ""
        self.session_id = session_id

    @property
    def path(self) -> str:
        if not self.state_dir:
            return ""
        owner = sealed_owner(self.session_id)
        if owner:
            return sealed_data_path(owner, BINDINGS_FILENAME)
        return os.path.join(self.state_dir, BINDINGS_FILENAME)

    def _load(self) -> Dict[str, dict]:
        path = self.path
        if not path or not os.path.isfile(path):
            return {}
        try:
            raw = read_json(path, self.session_id, _SEAL_PURPOSE)
            if not isinstance(raw, dict):
                raise ValueError("not a JSON object")
        except OSError:
            return {}
        except ValueError:
            # Keep the damaged list: the next change writes a new file.
            os.replace(path, f"{path}.corrupt.{int(time.time())}")
            return {}
        out: Dict[str, dict] = {}
        for key, meta in raw.items():
            name = str(key or "").strip()
            if not name or not isinstance(meta, dict):
                continue
            out[name] = dict(meta)
        return out

    def _save(self, data: Dict[str, dict]) -> None:
        if not self.path or not self.state_dir:
            raise SessionReplError("session repl store has no state_dir")
        write_json(self.path, data, self.session_id, _SEAL_PURPOSE)

    @staticmethod
    def _refuse_over_cap(data: Dict[str, dict], name: str) -> None:
        if name not in data and len(data) >= MAX_KERNEL_BINDINGS:
            raise SessionReplError(
                f"kernel binding cap reached ({MAX_KERNEL_BINDINGS} max)"
            )

    def check_room(self, name: str) -> None:
        """Raise now what ``register`` would raise for ``name``."""
        if not self.path:
            raise SessionReplError("session repl store has no state_dir")
        with _STORE_LOCK:
            self._refuse_over_cap(self._load(), name)

    def register(
        self,
        name: str,
        *,
        kind: str,
        char_estimate: int = 0,
        spill_uri: str = "",
    ) -> None:
        cleaned = _validate_name(name)
        with _STORE_LOCK:
            data = self._load()
            self._refuse_over_cap(data, cleaned)
            data[cleaned] = {
                "kind": kind,
                "char_estimate": int(char_estimate),
                "spill_uri": spill_uri or "",
                "created_at": time.time(),
            }
            self._save(data)

    def remove(self, name: str) -> bool:
        cleaned = (name or "").strip()
        if not cleaned:
            return False
        with _STORE_LOCK:
            data = self._load()
            if cleaned not in data:
                return False
            del data[cleaned]
            self._save(data)
            return True

    def list_meta(self) -> List[Tuple[str, dict]]:
        with _STORE_LOCK:
            return sorted(self._load().items(), key=lambda row: row[0])

    def clear(self) -> int:
        with _STORE_LOCK:
            data = self._load()
            n = len(data)
            if n or (self.path and os.path.isfile(self.path)):
                self._save({})
            return n


def _validate_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned or not _SAFE_NAME.match(cleaned):
        raise SessionReplError(
            "kernel binding name must match [A-Za-z_][A-Za-z0-9_]{0,47}"
        )
    # __import__ and __builtins__ are names that each later cell needs.
    if keyword.iskeyword(cleaned) or (cleaned.startswith("__") and cleaned.endswith("__")):
        raise SessionReplError(f"kernel binding name is a word of Python: {cleaned!r}")
    return cleaned


def _get_store(session: Any) -> SessionReplStore:
    store = getattr(session, "_repl_store", None)
    if isinstance(store, SessionReplStore):
        return store
    state_dir = (
        getattr(session, "state_dir", None)
        or getattr(getattr(session, "config", None), "state_dir", None)
        or ""
    )
    store = SessionReplStore(str(state_dir), _session_id(session))
    try:
        setattr(session, "_repl_store", store)
    except Exception:
        pass
    return store


def _session_id(session: Any) -> str:
    sid = getattr(session, "harness_session_id", None) or getattr(session, "session_id", None)
    return str(sid or "default")


def bind_text(session: Any, name: str, text: str) -> str:
    """Store large text in the kernel namespace under ``name``."""
    cleaned = _validate_name(name)
    payload = "" if text is None else str(text)
    store = _get_store(session)
    # Before the kernel gets the text: no list would show it after a refusal.
    store.check_room(cleaned)
    kernel = get_or_create_kernel(session)
    # repr, not JSON: JSON writes an emoji as two halves, and Python reads two.
    code = f"{cleaned} = {payload!r}\n{_BOUND}.update({{{cleaned!r}: True}})"
    result = kernel.execute(code)
    if not result.ok:
        raise SessionReplError(result.error or "kernel bind failed")
    store.register(cleaned, kind="text", char_estimate=len(payload))
    return cleaned


def bind_spill(session: Any, name: str, spill_uri: str) -> str:
    """Load a spill:// body into the kernel under ``name``."""
    cleaned = _validate_name(name)
    uri = (spill_uri or "").strip()
    if not uri.startswith("spill://"):
        raise SessionReplError("bind_spill requires a spill:// URI")
    from .internal_uri import InternalUriContext, resolve_internal_uri

    ctx = InternalUriContext(
        state_dir=str(
            getattr(session, "state_dir", None)
            or getattr(getattr(session, "config", None), "state_dir", None)
            or ""
        ),
        session_id=_session_id(session),
    )
    resource = resolve_internal_uri(uri, ctx)
    text = resource.content if resource and not resource.is_directory else ""
    if not isinstance(text, str) or not text:
        raise SessionReplError(f"spill empty or unreadable: {uri}")
    bound = bind_text(session, cleaned, text)
    _get_store(session).register(
        bound, kind="spill", char_estimate=len(text), spill_uri=uri
    )
    return bound


def list_bindings(session: Any) -> List[dict]:
    rows = []
    for name, meta in _get_store(session).list_meta():
        rows.append(
            {
                "name": name,
                "kind": meta.get("kind") or "object",
                "char_estimate": int(meta.get("char_estimate") or 0),
                "spill_uri": meta.get("spill_uri") or "",
            }
        )
    return rows


def serialize_bindings(session: Any, names: Optional[List[str]] = None) -> str:
    """On-demand serialization of kernel bindings for prompt injection."""
    store = _get_store(session)
    available = [n for n, _ in store.list_meta()]
    if not available:
        return "(kernel bindings empty)"
    wanted = [n for n in ((raw or "").strip() for raw in names or ()) if n] or available
    targets = [n for n in wanted if n in available]
    if not targets:
        return f"(not bound: {', '.join(wanted)}. Bound names: {', '.join(available)})"
    kernel = get_or_create_kernel(session)
    lines = []
    for name in targets:
        # The name goes in as a text, never as code: it comes from a file. The
        # ``if`` keeps the count that write returns out of the output and ``_``.
        code = (
            f"if __import__('sys').stdout.write(__import__('pprint').pformat("
            f"{_VARS}.get({name!r}, '<missing>'), width=120)): pass"
        )
        result = kernel.execute(code, output_cap=MAX_SHOWN_CHARS)
        body = (result.output or result.error or "").strip() or "<empty>"
        lines.append(f"## {name}\n{body}")
    return "\n\n".join(lines)


def offload_ipython_output(session: Any, output: str, *, prefix: str = "_repl_out") -> Tuple[str, Optional[str]]:
    """When stdout is large, bind it in-kernel and return a short handle."""
    text = output or ""
    if len(text) < OFFLOAD_OUTPUT_CHARS:
        return text, None
    seq = int(getattr(session, "_repl_offload_seq", 0) or 0) + 1
    try:
        setattr(session, "_repl_offload_seq", seq)
    except Exception:
        pass
    name = f"{prefix}_{seq}"
    try:
        bind_text(session, name, text)
    except SessionReplError:
        return text, None
    summary = (
        f"(kernel L2: bound {len(text)} chars as {name}; "
        f"use show_kernel with path={name!r} to serialize into context)"
    )
    return summary, name


def clear_bindings(session: Any, name: str = "") -> int:
    store = _get_store(session)
    if name:
        cleaned = _validate_name(name)
        kernel = get_or_create_kernel(session)
        # A variable that no binding made belongs to the user and stays.
        kernel.execute(
            f"({_BOUND}.pop({cleaned!r}, None) and {_VARS}.pop({cleaned!r}, None), None)[1]")
        return 1 if store.remove(cleaned) else 0
    kernel = get_or_create_kernel(session)
    kernel.execute(
        f"([{_VARS}.pop(name, None) for name in {_VARS}.pop('kernel bindings', ())], None)[1]")
    return store.clear()
