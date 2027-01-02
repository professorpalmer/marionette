from __future__ import annotations

"""On-demand tool discovery (OMP-inspired): keep a small core toolset in the
pilot prompt and let the agent search/activate the rest via ``search_tools``.

Uses deterministic stdlib-only BM25-ish ranking over built-in pilot tools plus
connected MCP tool descriptions. Cross-platform: Windows path separators in
MCP metadata are normalized for stable JSON output.
"""

import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, TYPE_CHECKING

if TYPE_CHECKING:
    from .mcp_client import McpTool

from .diag import note as _diag_note
from .pilot import _parse_mcp_wire_name, build_tools_schema
from .task_container import HIDDEN_TOOLS, active as _task_container_active, hides

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\/\s\"']|[\\/])+")
_MAX_DESC_CHARS = 160
_DEFAULT_LIMIT = 10
_MAX_LIMIT = 25
_AVG_DOC_LEN = 48.0
_BM25_K1 = 1.2
_BM25_B = 0.75

# Always-visible built-ins (plus ``search_tools`` when discovery is on).
CORE_ALWAYS: Set[str] = {
    "read_file",
    "write_file",
    "edit_file",
    "run_command",
    "run_ipython",
    "wait",
    "list_dir",
    "search_tools",
    "view_image",
}


def _core_always() -> Set[str]:
    core = set(CORE_ALWAYS)
    try:
        from .hash_edit import hash_edit_enabled
        if hash_edit_enabled():
            core.add("hash_edit")
    except Exception as exc:
        _diag_note("tool_discovery.core_always_hash_edit", exc)
    return core

# Main interactive pilot extras that stay visible without activation.
# The moat tools (delegation verbs, CodeGraph, wiki) MUST be here: the swarm
# gate blocks broad-intent turns until run_swarm/run_implement/run_parallel is
# dispatched, so hiding those verbs behind search_tools activation deadlocks
# the pilot into suppression loops -- and every model, regardless of tool-use
# quality, should see the durable-orchestration surface out of the gate.
_PILOT_EXTRAS: Set[str] = {
    "search_codegraph",
    "search_files",
    "todo",
    "wait",
    "run_command_batch",
    "cancel_job",
    "query_wiki",
    "run_swarm",
    "run_implement",
    "run_parallel",
    "run_flow",
    "flow_control",
    "nested_session",
}

# Session plumbing a coding turn rarely calls. Their schemas were 9.4k chars
# of every request. search_tools finds them, and a first call by name
# activates them (LAZY_ACTIVATE_NAMES).
_PILOT_ON_DEMAND: Set[str] = {
    "search_state",
    "search_archive",
    "read_archived_chat",
    "memory",
    "store_scratch",
    "load_scratch",
    "list_scratch",
    "clear_scratch",
    "bind_kernel",
    "show_kernel",
    "list_kernel",
    "clear_kernel",
    "peek_history",
    "peek_artifact",
    "job_findings",
    "manage_mcp",
    "open_project",
    "relocate_session",
    "session_bank",
    "route_task",
}

# Worker leaf extras (no delegation tools).
_WORKER_EXTRAS: Set[str] = {"route_task"}


def core_visible_names(
    no_delegation: bool = False,
    profile: Optional[str] = None,
) -> Set[str]:
    """Core always-visible tool names for the current pilot mode / task profile.

    MICRO returns the compact micro set (plus hash_edit when enabled) so prompts
    stay small, but only for the interactive pilot (``no_delegation=False``).
    A no-delegation leaf worker keeps CORE_WORKER — it cannot run_swarm and
    needs the full non-delegation toolkit. STANDARD/DEEP keep CORE_PILOT /
    CORE_WORKER regardless.
    """
    try:
        from .task_profile import MICRO, micro_visible_tool_names, normalize_profile

        resolved = normalize_profile(profile)
        if resolved == MICRO and not no_delegation:
            names = set(micro_visible_tool_names())
            try:
                from .hash_edit import hash_edit_enabled

                if hash_edit_enabled():
                    names.add("hash_edit")
                else:
                    names.discard("hash_edit")
            except Exception as exc:
                _diag_note("tool_discovery.core_visible_hash_edit", exc)
                names.discard("hash_edit")
            return names - HIDDEN_TOOLS if _task_container_active() else names
    except Exception as exc:
        _diag_note("tool_discovery.core_visible_profile", exc)

    base = _core_always()
    names = base | (_WORKER_EXTRAS if no_delegation else _PILOT_EXTRAS)
    return names - HIDDEN_TOOLS if _task_container_active() else names


# Backward-compatible aliases (static; prefer core_visible_names() at runtime).
CORE_PILOT: Set[str] = CORE_ALWAYS | _PILOT_EXTRAS
CORE_WORKER: Set[str] = CORE_ALWAYS | _WORKER_EXTRAS

# Hidden built-ins the model may still name on the first call. Activate then
# dispatch instead of INVALID TOOL CALL. They must not appear in the schema
# until activated (search_tools or this first-call path).
LAZY_ACTIVATE_NAMES: Set[str] = _PILOT_ON_DEMAND | {
    # Named in the pilot prompt or in tool results, so a first call by name
    # must activate rather than bounce off the catalog.
    "read_pdf",
    "lsp",
    "call_mcp",
    "request_secret",
    "web_search",
    "web_fetch",
    "browser_navigate",
    "browser_snapshot",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_back",
    "browser_get_text",
    "browser_screenshot",
    "browser_auth_handoff",
    "browser_tabs",
    "browser_tab_activate",
    "computer_use",
    "browser_input",
}


def is_lazy_activatable_name(name: str) -> bool:
    """True for a hidden tool that its first call activates."""
    key = (name or "").strip()
    if not key:
        return False
    return key in LAZY_ACTIVATE_NAMES and not hides(key)


def discovery_enabled() -> bool:
    """Return False when ``HARNESS_TOOL_DISCOVERY=0|false|no``."""
    raw = os.environ.get("HARNESS_TOOL_DISCOVERY", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def tool_schema_is_usable(schema: Any) -> bool:
    """True when *schema* is a JSON-object tool parameter schema providers accept.

    Missing ``type`` is treated as ``object``. Empty or missing ``properties``
    is fine. Reject a non-dict, a present ``type`` that is not ``object``,
    a string ``parameters`` field, ``properties`` that are no object, or a property
    key at any depth that a provider refuses.
    """
    if not isinstance(schema, dict):
        return False
    if "type" in schema and schema["type"] != "object":
        return False
    if isinstance(schema.get("parameters"), str):
        return False
    return _property_names_portable(schema)


# Provider limits for a function name and a schema property key (OpenAI,
# Anthropic, Gemini). One tool outside them makes the provider refuse the
# whole request, so every turn fails.
_SCHEMA_DATA_KEYS = frozenset({"default", "examples", "example", "const", "enum"})
# Keys whose value maps free names to schemas. A name there may be a keyword
# like "properties", so it must not be read as one.
_SCHEMA_MAP_KEYS = frozenset(
    {"$defs", "definitions", "patternProperties", "dependentSchemas", "dependencies"}
)
_PORTABLE_PROPERTY_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _property_names_portable(schema: dict) -> bool:
    stack: list = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in _SCHEMA_MAP_KEYS:
                defs = node.get(key)
                if isinstance(defs, dict):
                    stack.extend(defs.values())
            props = node.get("properties")
            if props is not None and not isinstance(props, dict):
                return False
            if isinstance(props, dict):
                if not all(
                    isinstance(key, str) and _PORTABLE_PROPERTY_NAME.fullmatch(key) for key in props
                ):
                    return False
                # Property names are not schema keywords, so each value is a schema.
                stack.extend(props.values())
            stack.extend(
                v
                for k, v in node.items()
                if k not in _SCHEMA_DATA_KEYS
                and not (k in _SCHEMA_MAP_KEYS and isinstance(v, dict))
                and not (k == "properties" and isinstance(v, dict))
            )
        elif isinstance(node, list):
            stack.extend(node)
    return True


def mcp_tool_is_usable(server: str, name: str, schema: Any) -> bool:
    """True when the tool gets a wire name (``mcp_wire_tool_name``) and *schema* is portable."""
    # Dispatch splits the wire name at the first "__", so a server name with
    # "__" or a trailing "_" would route the call to the wrong server and tool.
    # A name that is not portable gets a short wire name (mcp_wire_tool_name).
    from .mcp_client import mcp_wire_tool_name

    return mcp_wire_tool_name(server, name) is not None and tool_schema_is_usable(schema)


MCP_LIST_MAX_PAGES = 100
MCP_LIST_MAX_TOOLS = 2048
MCP_LIST_MAX_CURSOR_BYTES = 64 * 1024
MCP_LIST_DEADLINE_S = 60.0


def mcp_list_all_tools(
    server: str,
    request: Callable[[dict, float], Any],
    *,
    deadline_s: float = MCP_LIST_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Follow ``tools/list`` ``nextCursor`` pages into one ``{"tools": [...]}``.

    ``request(params, timeout)`` sends one ``tools/list``. A server that never
    sends ``nextCursor`` gets exactly one request with empty params. Guard
    violations raise ``McpError`` naming the guard.
    """
    from .mcp_client import McpError

    def guard(name: str, detail: str) -> McpError:
        return McpError(f"MCP server '{server}': tools/list {name} guard: {detail}")

    end = clock() + deadline_s
    tools: list = []
    seen: Set[str] = set()
    params: dict = {}
    for page in range(MCP_LIST_MAX_PAGES):
        remaining = end - clock()
        if remaining <= 0:
            raise guard("deadline", f"listing exceeded {deadline_s:g}s after {page} pages")
        result = request(params, remaining)
        if not isinstance(result, dict):
            return {"tools": tools}
        page_tools = result.get("tools")
        if isinstance(page_tools, list):
            tools.extend(page_tools)
        if len(tools) > MCP_LIST_MAX_TOOLS:
            raise guard("max_tools", f"more than {MCP_LIST_MAX_TOOLS} tools")
        cursor = result.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            return {"tools": tools}
        if len(cursor.encode("utf-8")) > MCP_LIST_MAX_CURSOR_BYTES:
            raise guard("cursor_size", f"cursor longer than {MCP_LIST_MAX_CURSOR_BYTES} bytes")
        if cursor in seen:
            raise guard("repeated_cursor", f"cursor repeated after {page + 1} pages")
        seen.add(cursor)
        params = {"cursor": cursor}
    raise guard("max_pages", f"more than {MCP_LIST_MAX_PAGES} pages")


def _json_type_of(value: Any) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return ""


def coerce_mcp_arguments(schema: Any, arguments: Any) -> "tuple[Any, List[str]]":
    """Fix top-level argument shapes the schema proves wrong.

    A JSON string for an ``object``/``array`` property is parsed when it
    decodes to exactly that type. An object or array for a ``string``
    property is serialized. All or nothing: one unprovable property returns
    the original arguments and no notes.
    """
    if not isinstance(schema, dict) or not isinstance(arguments, dict):
        return arguments, []
    props = schema.get("properties")
    if not isinstance(props, dict):
        return arguments, []
    fixed = dict(arguments)
    notes: List[str] = []
    for key, value in arguments.items():
        prop = props.get(key)
        want = prop.get("type") if isinstance(prop, dict) else None
        if want in ("object", "array") and isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                return arguments, []
            if _json_type_of(parsed) != want:
                return arguments, []
            fixed[key] = parsed
            notes.append(f"{key} (JSON string -> {want})")
        elif want == "string" and isinstance(value, (dict, list)):
            fixed[key] = json.dumps(value)
            notes.append(f"{key} ({_json_type_of(value)} -> JSON string)")
    if not notes:
        return arguments, []
    return fixed, notes


def mcp_tools_from_list_result(server: str, result: Any) -> List["McpTool"]:
    """Parse a ``tools/list`` result, skipping nameless or unusable entries.

    Fail-soft: one broken tool must not drop the rest of the list. Skipped
    names are recorded via diagnostics.
    """
    from .mcp_client import McpTool

    raw_tools: list = []
    if isinstance(result, dict):
        maybe = result.get("tools", [])
        if isinstance(maybe, list):
            raw_tools = maybe
    out: List[McpTool] = []
    skipped: List[str] = []
    for entry in raw_tools:
        if not isinstance(entry, dict):
            skipped.append("<non-object>")
            continue
        raw_name = entry.get("name")
        # Keep the raw name: tools/call must send the name the server listed.
        name = raw_name if isinstance(raw_name, str) else ""
        if not name.strip():
            skipped.append("<missing-name>")
            continue
        schema = entry.get("inputSchema", {})
        if schema is None:
            schema = {}
        if not mcp_tool_is_usable(server, name, schema):
            skipped.append(name)
            continue
        description = entry.get("description", "")
        annotations = entry.get("annotations")
        out.append(
            McpTool(
                server=server,
                name=name,
                description=description if isinstance(description, str) else "",
                input_schema=schema,
                read_only=isinstance(annotations, dict) and annotations.get("readOnlyHint") is True,
            )
        )
    if skipped:
        _diag_note(
            "tool_discovery.mcp_list_skip",
            msg=f"{server}: skipped unusable MCP tools: {', '.join(skipped)}",
        )
    return out


def _browser_tools_usable() -> bool:
    """Whether ``browser_*`` should appear in the catalog at all.

    Config saying browser support is on is not enough: without a standalone
    Chrome/Chromium every advertised ``builtin:browser_*`` tool can only return
    "browser unavailable", which reads to the pilot as a broken tool rather than
    an absent optional capability. Probing is TTL-cached, so this stays cheap
    per refresh while an install or PM_BROWSER_CHROME edit still shows up.
    """
    try:
        from .browser import standalone_browser_available
        from .desktop_browser import available as desktop_browser_available

        return desktop_browser_available() or standalone_browser_available()
    except Exception:
        return False


def _tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _normalize_path_text(text: str) -> str:
    """Normalize Windows paths for stable, cross-platform catalog text."""
    if not text:
        return ""

    def _repl(match: re.Match) -> str:
        return match.group(0).replace("\\", "/")

    # Only rewrite matched paths; other backslashes (regex, escapes) are meaningful.
    return _WIN_PATH_RE.sub(_repl, text)


def _truncate(text: str, limit: int = _MAX_DESC_CHARS) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _profile_compacts_descriptions(profile: Optional[str]) -> bool:
    """MICRO/STANDARD shrink tool descriptions; DEEP/None keep full text."""
    try:
        from .task_profile import MICRO, STANDARD, normalize_profile

        return normalize_profile(profile) in (MICRO, STANDARD)
    except Exception as exc:
        _diag_note("tool_discovery.profile_compacts", exc)
        return False


def _compact_description(text: str, limit: int = _MAX_DESC_CHARS) -> str:
    """First sentence (split on ``. ``), then hard-cap at ``limit`` chars."""
    text = (text or "").strip()
    if not text:
        return ""
    if ". " in text:
        text = text.split(". ", 1)[0]
    return _truncate(text, limit)


@dataclass
class CatalogEntry:
    tool_id: str
    name: str
    qualified: str
    description: str
    source: str  # "builtin" | "mcp"
    hidden: bool
    schema_entry: dict = field(repr=False)
    search_text: str = ""

    def to_search_row(self, *, activated: bool) -> dict:
        return {
            "tool_id": self.tool_id,
            "name": self.name,
            "qualified": self.qualified,
            "source": self.source,
            "hidden": self.hidden,
            "activated": activated,
            "description": _truncate(self.description),
        }


@dataclass
class SearchHit:
    entry: CatalogEntry
    score: float


class ToolCatalog:
    """Session-scoped catalog of pilot + MCP tools with on-demand activation."""

    def __init__(self) -> None:
        self._activated: Set[str] = set()
        self._entries: Dict[str, CatalogEntry] = {}
        self._doc_freq: Dict[str, int] = {}
        self._num_docs = 0
        self._last_mcp_tools: Optional[Sequence] = None
        self._last_no_delegation = False
        self._last_browser_enabled = True
        self._last_profile: Optional[str] = None

    @property
    def activated(self) -> Set[str]:
        return set(self._activated)

    def refresh(
        self,
        *,
        mcp_tools: Optional[Sequence] = None,
        no_delegation: bool = False,
        browser_enabled: bool = True,
        profile: Optional[str] = None,
    ) -> None:
        """Rebuild the search index from the current built-in + MCP tool set."""
        if mcp_tools is not None:
            self._last_mcp_tools = list(mcp_tools)
        mcp_tools = self._last_mcp_tools
        self._last_no_delegation = no_delegation
        self._last_browser_enabled = browser_enabled
        if profile is not None:
            self._last_profile = profile
        core = core_visible_names(no_delegation, profile=self._last_profile)
        schema = build_tools_schema(
            mcp_tools,
            no_delegation=no_delegation,
            browser_enabled=browser_enabled and _browser_tools_usable(),
            include_search_tools=discovery_enabled(),
        )
        entries: Dict[str, CatalogEntry] = {}
        compact = _profile_compacts_descriptions(self._last_profile)
        for item in schema:
            fn = item.get("function") or {}
            name = fn.get("name") or ""
            if not name or hides(name):
                continue
            raw_desc = _normalize_path_text(fn.get("description") or "")
            desc = _compact_description(raw_desc) if compact else raw_desc
            schema_entry = item
            if desc != raw_desc:
                schema_entry = {
                    **item,
                    "function": {**fn, "description": desc},
                }
            if name.startswith("mcp_"):
                qualified = _parse_mcp_wire_name(name)
                tool_id = f"mcp:{qualified}"
                source = "mcp"
            else:
                qualified = name
                tool_id = f"builtin:{name}"
                source = "builtin"
            hidden = discovery_enabled() and name not in core
            search_text = _normalize_path_text(
                " ".join([name, qualified, desc, source, tool_id.replace(":", " ")])
            )
            entries[tool_id] = CatalogEntry(
                tool_id=tool_id,
                name=name,
                qualified=qualified,
                description=desc,
                source=source,
                hidden=hidden,
                schema_entry=schema_entry,
                search_text=search_text,
            )

        self._entries = entries
        self._rebuild_idf()

    def _rebuild_idf(self) -> None:
        df: Dict[str, int] = {}
        for entry in self._entries.values():
            seen = set(_tokenize(entry.search_text))
            for tok in seen:
                df[tok] = df.get(tok, 0) + 1
        self._doc_freq = df
        self._num_docs = max(len(self._entries), 1)

    def _score(self, query_tokens: Sequence[str], entry: CatalogEntry) -> float:
        if not query_tokens:
            return 0.0
        doc_tokens = _tokenize(entry.search_text)
        if not doc_tokens:
            return 0.0
        tf = {}
        for tok in doc_tokens:
            tf[tok] = tf.get(tok, 0) + 1
        doc_len = len(doc_tokens)
        score = 0.0
        for qt in query_tokens:
            if qt not in tf:
                continue
            freq = tf[qt]
            df = self._doc_freq.get(qt, 0)
            idf = math.log(1.0 + (self._num_docs - df + 0.5) / (df + 0.5))
            denom = freq + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * doc_len / _AVG_DOC_LEN)
            score += idf * (freq * (_BM25_K1 + 1.0)) / max(denom, 1e-9)
            if qt == entry.name.lower() or qt == entry.qualified.lower():
                score += 3.0
        return score

    def search(self, query: str, *, limit: int = _DEFAULT_LIMIT) -> List[SearchHit]:
        query = (query or "").strip()
        limit = max(1, min(int(limit or _DEFAULT_LIMIT), _MAX_LIMIT))
        q_tokens = _tokenize(query)
        hits: List[SearchHit] = []
        for entry in self._entries.values():
            score = self._score(q_tokens, entry)
            if score <= 0.0 and q_tokens:
                continue
            if not q_tokens:
                score = 0.0
            hits.append(SearchHit(entry=entry, score=score))
        hits.sort(key=lambda h: (-h.score, h.entry.tool_id))
        if not q_tokens:
            # Empty query: stable catalog slice ordered by tool_id.
            rows = sorted(self._entries.values(), key=lambda e: e.tool_id)
            return [SearchHit(entry=e, score=0.0) for e in rows[:limit]]
        return hits[:limit]

    def resolve_activation_keys(self, keys: Iterable[str]) -> List[str]:
        """Map user-supplied names/ids to canonical tool_ids.

        Materialize ``keys`` first so a one-shot iterator cannot be consumed
        as an empty repeat. Refresh if the catalog is empty so a real first
        key (web_search / web_fetch / browser_*) does not resolve to [].
        """
        materialized = [str(raw or "").strip() for raw in keys]
        if not self._entries:
            try:
                self.refresh()
            except Exception as exc:
                _diag_note("tool_discovery.resolve_refresh", exc)
        resolved: List[str] = []
        by_name = {e.name: e.tool_id for e in self._entries.values()}
        by_name_l = {e.name.lower(): e.tool_id for e in self._entries.values()}
        by_qualified = {e.qualified: e.tool_id for e in self._entries.values()}
        by_qualified_l = {e.qualified.lower(): e.tool_id for e in self._entries.values()}
        for key in materialized:
            if not key:
                continue
            if key in self._entries:
                resolved.append(key)
                continue
            bare = key[8:] if key.startswith("builtin:") else key
            if key in by_name:
                resolved.append(by_name[key])
                continue
            if bare in by_name:
                resolved.append(by_name[bare])
                continue
            if key in by_qualified:
                resolved.append(by_qualified[key])
                continue
            if bare in by_qualified:
                resolved.append(by_qualified[bare])
                continue
            low = key.lower()
            bare_l = bare.lower()
            if low in by_name_l:
                resolved.append(by_name_l[low])
                continue
            if bare_l in by_name_l:
                resolved.append(by_name_l[bare_l])
                continue
            if low in by_qualified_l:
                resolved.append(by_qualified_l[low])
                continue
            if bare_l in by_qualified_l:
                resolved.append(by_qualified_l[bare_l])
                continue
            # Accept mcp_server_tool without prefix.
            if key.startswith("mcp_") and key in by_name:
                resolved.append(by_name[key])
                continue
        # Stable dedupe
        out: List[str] = []
        seen: Set[str] = set()
        for tid in resolved:
            if tid not in seen:
                seen.add(tid)
                out.append(tid)
        return out

    def activate(self, keys: Iterable[str]) -> List[str]:
        """Mark tools visible. Never a cached no-op: every call updates the set
        and returns the resolved ids, including already-activated keys.
        """
        activated = self.resolve_activation_keys(list(keys or []))
        self._activated.update(activated)
        return activated

    def try_lazy_activate(self, keys: Iterable[str]) -> List[str]:
        """Activate a hidden built-in (LAZY_ACTIVATE_NAMES) on its first call.

        Unknown names are ignored. Known lazy names that are not yet in the
        catalog (browser off) are still marked activated so parse can dispatch
        instead of INVALID TOOL CALL; they stay out of the schema until an
        entry exists.
        """
        newly: List[str] = []
        for raw in keys:
            name = (raw or "").strip()
            if not is_lazy_activatable_name(name):
                continue
            resolved = self.resolve_activation_keys([name])
            if resolved:
                self._activated.update(resolved)
                newly.extend(resolved)
                continue
        # Stable dedupe
        out: List[str] = []
        seen: Set[str] = set()
        for tid in newly:
            if tid not in seen:
                seen.add(tid)
                out.append(tid)
        return out

    def is_visible(self, tool_id: str) -> bool:
        if not discovery_enabled():
            return True
        entry = self._entries.get(tool_id)
        if not entry:
            return False
        if not entry.hidden:
            return True
        return tool_id in self._activated

    def visible_schema(
        self,
        *,
        mcp_tools: Optional[Sequence] = None,
        no_delegation: Optional[bool] = None,
        browser_enabled: Optional[bool] = None,
        profile: Optional[str] = None,
    ) -> List[dict]:
        """Build the tool schema exposed to the pilot for this turn.

        ``ConversationalSession`` snapshots the first successful result and
        reuses it on later sends until ``_invalidate_tools_schema``
        (manage_mcp add/remove/reload, /reload-mcp, discovery_enabled
        toggle) or the activated set changes.
        """
        self.refresh(
            mcp_tools=mcp_tools,
            no_delegation=self._last_no_delegation if no_delegation is None else no_delegation,
            browser_enabled=self._last_browser_enabled if browser_enabled is None else browser_enabled,
            profile=self._last_profile if profile is None else profile,
        )
        if not discovery_enabled():
            return [e.schema_entry for e in sorted(self._entries.values(), key=lambda x: x.name)]

        visible = [
            e.schema_entry
            for e in sorted(self._entries.values(), key=lambda x: x.name)
            if self.is_visible(e.tool_id)
        ]
        # Safety: never return an empty schema.
        if not visible:
            return build_tools_schema(
                self._last_mcp_tools,
                no_delegation=self._last_no_delegation,
                browser_enabled=self._last_browser_enabled,
                include_search_tools=True,
            )
        return visible

    def format_search_response(
        self,
        query: str,
        *,
        limit: int = _DEFAULT_LIMIT,
        activate: Optional[Sequence[str]] = None,
    ) -> str:
        """Stable-size JSON payload for ``search_tools`` results."""
        if not self._entries:
            self.refresh()
        newly = self.activate(list(activate or []))
        hits = self.search(query, limit=limit)
        rows = []
        for hit in hits:
            entry = hit.entry
            rows.append(
                {
                    **entry.to_search_row(activated=entry.tool_id in self._activated),
                    "score": round(hit.score, 4),
                }
            )
        payload = {
            "query": query or "",
            "count": len(rows),
            "activated": newly,
            "results": rows,
        }
        text = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        # Hard cap for prompt stability regardless of catalog size.
        if len(text) > 8000:
            payload["results"] = rows[: max(1, limit // 2)]
            payload["truncated"] = True
            text = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        return text

    def mcp_prompt_summary(self) -> str:
        """Compact MCP section for the system prompt when discovery is on."""
        mcp_entries = [e for e in self._entries.values() if e.source == "mcp"]
        if not mcp_entries:
            return ""
        active = [e.qualified for e in mcp_entries if e.tool_id in self._activated]
        active.sort()
        lines = [
            "## Connected MCP tools (on-demand discovery)",
            f"{len(mcp_entries)} MCP tool(s) connected. Use search_tools to find and activate hidden tools.",
            'Call MCP tools via native mcp_<server>_<tool> names or {"kind":"call_mcp","tool":"<server>.<tool>","arguments":{...}}.',
        ]
        if active:
            lines.append("Currently activated: " + ", ".join(active[:20]))
            if len(active) > 20:
                lines.append(f"(+{len(active) - 20} more activated)")
        return "\n".join(lines)
