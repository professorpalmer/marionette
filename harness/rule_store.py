from __future__ import annotations

"""Rules store: standing project CONVENTIONS the pilot must always honor
(distinct from skills, which are task procedures). A rule is a terse constraint
-- "always X", "never Y" -- like the AGENTS.md "no emojis" rule.

Rules load into the pilot context as an always-on block (not task-triggered like
skills). Same human-in-loop gate: auto-extracted rules are PENDING until
approved. JSON-backed (rules are short; no need for markdown files).
"""

import json
import os
import time
import threading
import re
import unicodedata
from dataclasses import dataclass, asdict, fields
from pathlib import Path
from typing import List, Optional

from .secure_files import keep_unreadable
from .skill_store import _ascii_words, _digest, _slug as _filename_slug
from .text_clean import COMMON_PROSE_WORDS, replace_lone_surrogates_in_json

RULES_PATH = Path(os.path.expanduser("~/.pmharness/rules.json"))
STATES = ("pending", "active", "archived")


def _plain(text: str) -> str:
    """The text without the case, the spacing and the characters that nobody sees."""
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return " ".join(unicodedata.normalize("NFC", unicodedata.normalize("NFD", text).casefold()).split())


def _slug(text: str) -> str:
    # From the plain text: rules that the store reads as one get one slug.
    plain = _plain(text).rstrip(".!") or _plain(text)
    slug = _filename_slug(plain, fallback="rule", symbols=False)
    if plain.replace(" ", "-") != _ascii_words(plain):
        # The slug lost a symbol: "use C++" and "use C#" are two rules.
        slug = f"{slug}-{_digest(plain)}"
    return slug


def _words(text: str) -> tuple[set[str], set[str]]:
    """The long words of a rule in any script, and the short ones that can name
    a thing, such as "C++" and "Go". Words such as "to" and "the" are not in the short ones."""
    text = re.sub("['\u2019]", "", _plain(text))  # "don't" is one word.
    words = set("".join(
        c if c in "+#" or unicodedata.category(c)[0] in "LMN" else " " for c in text).split())
    words = {word for word in words if word.strip("+#")}
    short = {word for word in words if len(word.rstrip("+#")) < 3}
    return words - short, short - (COMMON_PROSE_WORDS - {"go"})


@dataclass
class Rule:
    text: str                 # the constraint, terse and imperative
    scope: str = "global"     # global | repo path | language | etc.
    state: str = "pending"
    source: str = ""
    created_at: float = 0.0

    @property
    def slug(self) -> str:
        return _slug(self.text)


_FIELDS = frozenset(f.name for f in fields(Rule))


def _row_slug(row: object) -> Optional[str]:
    """The slug of a row of the file, or None for a row that is no rule."""
    text = row.get("text") if isinstance(row, dict) else None
    return _slug(text) if isinstance(text, str) else None


def _rule(row: dict) -> Rule:
    """The rule of a row. A field of a later version stays in the file only."""
    return Rule(**{key: value for key, value in row.items() if key in _FIELDS})


class RuleStore:
    def __init__(self, path: Optional[str] = None):
        self.path = Path(path) if path else RULES_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _load(self) -> List[dict]:
        if not self.path.exists():
            return []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8-sig"))
            return replace_lone_surrogates_in_json(rows) if isinstance(rows, list) else []
        except Exception:
            return []

    def _save(self, rules: List[dict]) -> None:
        # atomic: temp + os.replace so a concurrent reader never sees a truncated
        # file (which _load would swallow and return [], dropping all rules).
        keep_unreadable(str(self.path), list)
        tmp = self.path.with_suffix(".json.tmp")
        # open() rather than Path.write_text: newline= lands there in 3.10+,
        # and we still support the 3.9 floor.
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rules, indent=2, ensure_ascii=False))
        os.replace(tmp, self.path)

    def list(self, state: Optional[str] = None) -> List[Rule]:
        out = [_rule(r) for r in self._load() if _row_slug(r)]
        return [r for r in out if (state is None or r.state == state)]

    def add(self, rule: Rule) -> Rule:
        with self._lock:
            return self._add_locked(rule)

    def _add_locked(self, rule: Rule) -> Rule:
        rules = self._load()
        if not rule.created_at:
            rule.created_at = time.time()
        # replace by slug if present
        old = next((r for r in rules if _row_slug(r) == rule.slug), {})
        rules = [r for r in rules if _row_slug(r) != rule.slug]
        rules.append({**old, **asdict(rule)})
        self._save(rules)
        return rule

    def set_state(self, slug: str, state: str) -> bool:
        if state not in STATES:
            raise ValueError(f"bad state: {state}")
        with self._lock:
            return self._set_state_locked(slug, state)

    def _set_state_locked(self, slug: str, state: str) -> bool:
        rules = self._load()
        hit = False
        for r in rules:
            if _row_slug(r) == slug:
                r["state"] = state
                hit = True
        if hit:
            self._save(rules)
        return hit

    def exists_similar(self, text: str, threshold: float = 0.6) -> Optional[str]:
        plain = _plain(text)
        if not plain:
            return None
        ctoks, cshort = _words(text)
        slug = _slug(text)
        for r in self.list():
            # A rule with the same slug would take its place, and its state.
            if _plain(r.text) == plain or r.slug == slug:
                return r.slug
            stoks, sshort = _words(r.text)
            if cshort - sshort and sshort - cshort:
                # Each names another thing: "use C" and "use Go".
                continue
            inter = len(ctoks & stoks); union = len(ctoks | stoks)
            if union and inter / union >= threshold:
                return r.slug
        return None

    def remove(self, slug: str) -> bool:
        with self._lock:
            rules = self._load()
            kept = [r for r in rules if _row_slug(r) != slug]
            if len(kept) == len(rules):
                return False
            self._save(kept)
            return True

    def update(self, slug: str, *, text: Optional[str] = None,
               scope: Optional[str] = None) -> Optional[Rule]:
        with self._lock:
            rules = self._load()
            hit = None
            for r in rules:
                if _row_slug(r) == slug:
                    if text is not None:
                        r["text"] = text.strip() or r.get("text", "")
                    if scope is not None:
                        r["scope"] = scope.strip() or r.get("scope", "global")
                    new_slug = _slug(r["text"])
                    if new_slug != slug:
                        # Slug changed due to text update. Remove any other rule
                        # that already occupies the new slug to prevent collisions.
                        rules = [
                            rr for rr in rules
                            if not (
                                _row_slug(rr) == new_slug and rr is not r
                            )
                        ]
                    hit = _rule(r)
                    break
            if not hit:
                return None
            self._save(rules)
            return hit
