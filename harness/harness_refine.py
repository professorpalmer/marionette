from __future__ import annotations

"""Continual harness REFINE — propose supplemental deltas with human gate.

Kinds: memory | rule | skill | role. Scopes: local | global.
Never mutates the frozen system prompt. Autopilot skips (same as memory_propose).
Local scope writes session-scoped JSON; global uses MemoryStore / RuleStore /
SkillStore. An accept records what it changed; rollback takes back only that.
"""

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

REFINE_KINDS = ("memory", "rule", "skill", "role")
REFINE_SCOPES = ("local", "global")
FORBIDDEN_KINDS = ("system_prompt", "system", "frozen_system_prompt")
LOCAL_REFINE_FILENAME = "local_refine.json"
SNAPSHOT_FILENAME = "refine_snapshot.json"
HISTORY_FILENAME = "refinements.jsonl"


def _now() -> float:
    return time.time()


@dataclass
class RefineProposal:
    id: str
    kind: str
    scope: str
    text: str
    category: str = "general"
    name: str = ""
    body: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "scope": self.scope,
            "text": self.text,
            "category": self.category,
            "name": self.name,
            "body": self.body,
            "meta": dict(self.meta or {}),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RefineProposal":
        return cls(
            id=str(data.get("id") or ""),
            kind=str(data.get("kind") or "memory"),
            scope=str(data.get("scope") or "global"),
            text=str(data.get("text") or ""),
            category=str(data.get("category") or "general"),
            name=str(data.get("name") or ""),
            body=str(data.get("body") or ""),
            meta=dict(data.get("meta") or {}) if isinstance(data.get("meta"), dict) else {},
            created_at=float(data.get("created_at") or 0.0),
        )


class LocalRefineStore:
    """Session-scoped JSON bag for local memory/rule/skill/role entries."""

    def __init__(self, state_dir: str) -> None:
        self.state_dir = state_dir or ""
        self.path = (
            os.path.join(self.state_dir, LOCAL_REFINE_FILENAME) if self.state_dir else ""
        )

    def _load(self) -> Dict[str, List[dict]]:
        empty: Dict[str, List[dict]] = {
            "memory": [],
            "rule": [],
            "skill": [],
            "role": [],
        }
        if not self.path or not os.path.isfile(self.path):
            return empty
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return empty
            out = dict(empty)
            for kind in REFINE_KINDS:
                items = data.get(kind) or []
                if isinstance(items, list):
                    out[kind] = [x for x in items if isinstance(x, dict)]
            return out
        except Exception:
            return empty

    def _save(self, data: Dict[str, List[dict]]) -> None:
        if not self.path or not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, indent=2, ensure_ascii=False))
        os.replace(tmp, self.path)

    def list(self, kind: str) -> List[dict]:
        return list(self._load().get(kind) or [])

    def add(self, kind: str, entry: dict) -> dict:
        data = self._load()
        bucket = data.setdefault(kind, [])
        bucket.append(entry)
        self._save(data)
        return entry

    def remove(self, kind: str, entry_id: str) -> None:
        data = self._load()
        kept = [e for e in data[kind] if e.get("id") != entry_id]
        if len(kept) != len(data[kind]):
            data[kind] = kept
            self._save(data)


class HarnessRefineController:
    """Propose / accept / dismiss / rollback for supplemental harness state."""

    def __init__(self, session: Any) -> None:
        self.session = session
        state_dir = str(getattr(session, "state_dir", "") or "")
        self.local = LocalRefineStore(state_dir)
        self._pending: Dict[str, RefineProposal] = {}
        self._undo: Optional[Dict[str, Any]] = None
        self._undo_path = (
            os.path.join(state_dir, SNAPSHOT_FILENAME) if state_dir else ""
        )


    def _history_path(self) -> str:
        state_dir = str(getattr(self.session, "state_dir", "") or "")
        if not state_dir:
            return ""
        return os.path.join(state_dir, HISTORY_FILENAME)

    def _append_history(self, event: str, payload: Dict[str, Any]) -> None:
        path = self._history_path()
        if not path:
            return
        rec = {"event": event, "ts": _now(), **dict(payload or {})}
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def list_history(self, *, limit: int = 50) -> List[dict]:
        """Read append-only applied-refine history (newest last)."""
        path = self._history_path()
        if not path or not os.path.isfile(path):
            return []
        out: List[dict] = []
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(rec, dict):
                        out.append(rec)
        except Exception:
            return out
        if limit and len(out) > int(limit):
            return out[-int(limit):]
        return out

    def handle_slash(self, raw: str) -> Dict[str, Any]:
        """Slash /refine on this controller — list history or propose."""
        text = (raw or "").strip()
        if text.lower().startswith("/refine"):
            text = text[7:].strip()
        if not text:
            return {
                "ok": True,
                "history": self.list_history(),
                "usage": "/refine [kind] [scope] <text>",
            }
        parts = text.split()
        kind = "memory"
        scope = "global"
        rest = text
        if parts and parts[0].lower() in REFINE_KINDS:
            kind = parts[0].lower()
            rest = " ".join(parts[1:])
            more = rest.split()
            if more and more[0].lower() in REFINE_SCOPES:
                scope = more[0].lower()
                rest = " ".join(more[1:])
        prop = self.propose(kind=kind, text=rest, scope=scope)
        if prop is None:
            return {"ok": False, "error": "could not propose refine"}
        return {"ok": True, "proposed": prop.to_dict()}

    @property
    def pending(self) -> Dict[str, RefineProposal]:
        return self._pending

    def propose(
        self,
        *,
        kind: str,
        text: str,
        scope: str = "global",
        category: str = "general",
        name: str = "",
        body: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[RefineProposal]:
        kind_n = (kind or "").strip().lower()
        if kind_n in FORBIDDEN_KINDS or kind_n == "system_prompt":
            return None
        if kind_n not in REFINE_KINDS:
            return None
        scope_n = (scope or "global").strip().lower()
        if scope_n not in REFINE_SCOPES:
            scope_n = "global"
        cleaned = (text or "").strip()
        if not cleaned and kind_n != "skill":
            return None
        if bool(getattr(self.session, "_auto_mode", False)):
            return None
        from . import seal

        if seal.is_strict(str(getattr(self.session, "harness_session_id", "") or "")):
            # Rules, skills and refine history are plain files every session reads.
            return None
        prop = RefineProposal(
            id="refine_" + uuid.uuid4().hex[:12],
            kind=kind_n,
            scope=scope_n,
            text=cleaned,
            category=(category or "general").strip() or "general",
            name=(name or "").strip(),
            body=(body or "").strip(),
            meta=dict(meta or {}),
            created_at=_now(),
        )
        self._pending[prop.id] = prop
        return prop

    def flush_queued(self, queued: Optional[List[dict]] = None) -> List[dict]:
        """Promote queued refine hints into pending cards (cap 3)."""
        if bool(getattr(self.session, "_auto_mode", False)):
            if queued is not None:
                queued.clear()
            if hasattr(self.session, "_turn_refine_queue"):
                self.session._turn_refine_queue = []
            return []
        items = list(queued or getattr(self.session, "_turn_refine_queue", None) or [])
        if hasattr(self.session, "_turn_refine_queue"):
            self.session._turn_refine_queue = []
        out: List[dict] = []
        for item in items:
            if len(out) >= 3:
                break
            if not isinstance(item, dict):
                continue
            prop = self.propose(
                kind=str(item.get("kind") or "memory"),
                text=str(item.get("text") or ""),
                scope=str(item.get("scope") or "global"),
                category=str(item.get("category") or "general"),
                name=str(item.get("name") or ""),
                body=str(item.get("body") or ""),
                meta=item.get("meta") if isinstance(item.get("meta"), dict) else None,
            )
            if prop is not None:
                out.append(prop.to_dict())
        return out

    def _session_id(self) -> str:
        return str(getattr(self.session, "harness_session_id", "") or "")

    def _persist_undo(self, undo: Dict[str, Any]) -> None:
        self._undo = undo
        if not self._undo_path:
            return
        try:
            os.makedirs(os.path.dirname(self._undo_path) or ".", exist_ok=True)
            tmp = self._undo_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(undo, indent=2, ensure_ascii=False))
            os.replace(tmp, self._undo_path)
        except Exception:
            pass

    def _saved_undo(self) -> Optional[Dict[str, Any]]:
        """The undo record on disk, when this session wrote it.

        Sessions share the file, and an older version kept whole lists in it."""
        if not self._undo_path:
            return None
        try:
            with open(self._undo_path, "r", encoding="utf-8") as fh:
                undo = json.load(fh)
        except (OSError, ValueError):
            return None
        if isinstance(undo, dict) and undo.get("id") and undo.get("session") == self._session_id():
            return undo
        return None

    def accept(self, proposal_id: str) -> Dict[str, Any]:
        prop = self._pending.pop(proposal_id, None)
        if prop is None:
            return {"ok": False, "error": "proposal not found"}
        if prop.kind in FORBIDDEN_KINDS:
            return {"ok": False, "error": "refusing system_prompt mutation"}
        frozen_before = getattr(self.session, "_frozen_system_prompt", None)
        try:
            applied, undo = self._apply(prop)
        except Exception as exc:
            # Nothing was saved, so the card still waits for its answer.
            self._pending[prop.id] = prop
            return {"ok": False, "error": str(exc)}
        self._persist_undo({"id": prop.id, "session": self._session_id(), **undo})
        # Frozen prompt must remain untouched.
        frozen_now = getattr(self.session, "_frozen_system_prompt", None)
        if frozen_before != frozen_now:
            # Restore immediately — refine must never touch frozen prompt.
            try:
                self.session._frozen_system_prompt = frozen_before
            except Exception:
                pass
            return {"ok": False, "error": "refused: would mutate frozen system prompt"}
        applied["ok"] = True
        applied["id"] = prop.id
        applied["kind"] = prop.kind
        applied["scope"] = prop.scope
        self._append_history("accept", {"id": prop.id, "kind": prop.kind, "scope": prop.scope, "text": prop.text})
        return applied

    def dismiss(self, proposal_id: str) -> Dict[str, Any]:
        if proposal_id in self._pending:
            self._pending.pop(proposal_id, None)
            return {"ok": True}
        # Dismiss after accept → take that accept back.
        undo = self._undo or self._saved_undo()
        if undo is not None and undo["id"] == proposal_id:
            return self.rollback()
        return {"ok": False, "error": "proposal not found"}

    def rollback(self) -> Dict[str, Any]:
        undo = self._undo or self._saved_undo()
        if undo is None:
            return {"ok": False, "error": "no snapshot"}
        try:
            self._take_back(undo)
            # Used up: a second rollback must not remove what the user adds later.
            if (self._saved_undo() or {}).get("id") == undo["id"]:
                os.remove(self._undo_path)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self._undo = None
        self._append_history("rollback", {"ok": True})
        return {"ok": True, "rolled_back": True}

    def _apply(self, prop: RefineProposal) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Save the proposal. Returns the reply and the record to take it back."""
        if prop.scope == "local":
            entry = {
                "id": prop.id,
                "text": prop.text,
                "category": prop.category,
                "name": prop.name,
                "body": prop.body,
                "kind": prop.kind,
                "created_at": prop.created_at or _now(),
                "meta": dict(prop.meta or {}),
            }
            self.local.add(prop.kind, entry)
            return {"applied": "local", "entry": entry}, {"store": "local", "kind": prop.kind}

        session = self.session
        if prop.kind == "memory":
            memory = getattr(session, "_memory", None)
            if memory is None:
                return {"applied": "none", "error": "no memory store"}, {}
            known = {e.id for e in memory.list()}
            entry = memory.add(
                text=prop.text,
                category=prop.category,
                source="agent",
            )
            # The store gives back an old entry with the same text. It stays.
            undo = {} if entry.id in known else {"store": "memory", "entry": entry.id}
            return {
                "applied": "global_memory",
                "entry": {
                    "id": entry.id,
                    "text": entry.text,
                    "category": entry.category,
                },
            }, undo
        if prop.kind == "rule":
            from .rule_store import Rule

            rules = getattr(session, "_rules", None)
            if rules is None:
                return {"applied": "none", "error": "no rule store"}, {}
            rule = Rule(
                text=prop.text,
                scope="global",
                state="pending",
                source="refine",
                created_at=_now(),
            )
            replaced = next((asdict(r) for r in rules.list() if r.slug == rule.slug), None)
            rules.add(rule)
            return {
                "applied": "global_rule",
                "entry": {"slug": rule.slug, "text": rule.text, "state": rule.state},
            }, {"store": "rule", "entry": rule.slug, "replaced": replaced}
        if prop.kind == "skill":
            from .skill_store import Skill

            skills = getattr(session, "_skills", None)
            if skills is None:
                return {"applied": "none", "error": "no skill store"}, {}
            skill = Skill(
                name=prop.name or prop.text[:48] or "refined-skill",
                description=prop.text,
                body=prop.body or prop.text,
                state="pending",
                source="refine",
            )
            slug = skill.slug
            old = skills.get(slug)
            replaced = asdict(old) if old is not None and old.slug == slug else None
            skills.save(skill)
            return {
                "applied": "global_skill",
                "entry": {"slug": slug, "name": skill.name, "state": skill.state},
            }, {"store": "skill", "entry": slug, "replaced": replaced}
        if prop.kind == "role":
            # Role specs are session-local supplemental JSON even when scope=global
            # until a dedicated role store exists; never touch system prompt.
            entry = {
                "id": prop.id,
                "text": prop.text,
                "name": prop.name or "role",
                "body": prop.body,
                "created_at": prop.created_at or _now(),
            }
            self.local.add("role", entry)
            return {"applied": "role", "entry": entry}, {"store": "local", "kind": "role"}
        return {"applied": "none", "error": "unknown kind"}, {}

    def _take_back(self, undo: Dict[str, Any]) -> None:
        """Undo one accept. Everything else in the stores stays as it is now."""
        store, key, replaced = undo.get("store"), undo.get("entry"), undo.get("replaced")
        if store == "local":
            self.local.remove(undo["kind"], undo["id"])
        elif store == "memory":
            self.session._memory.remove(key)
        elif store == "rule":
            from .rule_store import Rule

            if replaced:
                self.session._rules.add(Rule(**replaced))
            else:
                self.session._rules.remove(key)
        elif store == "skill":
            from .skill_store import Skill

            skills = self.session._skills
            current = skills.get(key)
            if replaced:
                skills.save(Skill(**replaced))
            elif current is not None and current.slug == key:
                skills.remove(key)


def get_refine_controller(session: Any) -> HarnessRefineController:
    ctrl = getattr(session, "_harness_refine", None)
    if ctrl is None:
        ctrl = HarnessRefineController(session)
        session._harness_refine = ctrl
    return ctrl
