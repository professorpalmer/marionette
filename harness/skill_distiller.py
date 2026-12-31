from __future__ import annotations

"""Skill distiller: the self-learning brain. Turns a completed investigation
(objective + the findings/decisions the pilot produced) into a candidate skill,
saved as PENDING for human approval.

Design discipline (stated in the roadmap): auto-generated skills that are wrong
are WORSE than none. So:
  - candidates are always PENDING (never auto-active);
  - a dedup guard skips proposing when a near-duplicate skill already exists;
  - distillation only fires when there's real signal (>= MIN_FINDINGS);
  - a candidate must name its cue and cite evidence found in the run input.

The distiller asks a model for a tight {name, description, cue, evidence, body}
envelope. Body is a numbered, reusable procedure -- not a transcript dump.
"""

import json
import re
from dataclasses import dataclass, field
from typing import List, Optional

from .skill_store import SkillStore, Skill, _slug
from pmharness.drivers.metering import attribution

MIN_FINDINGS = 2

DISTILL_SYSTEM = (
    "You distill a completed investigation into a REUSABLE skill: a procedure a "
    "future agent can follow for similar tasks. Output ONE JSON object only, no "
    "prose around it:\n"
    '{"name": "<short imperative title>", "description": "<one line: when to use '
    'this>", "cue": "<one line: the situation that must trigger this skill>", '
    '"evidence": ["<short concrete fact copied from the findings or decisions '
    'above: a path, command, error text or finding id>"], "body": "<numbered, '
    'concrete steps; include exact commands/paths/pitfalls discovered; no '
    'narrative, no transcript>"}\n'
    "Every evidence item must come from the findings or decisions given. "
    "If there is no durable, reusable lesson here, output {\"name\": \"\"} to skip."
)

# A candidate that cites nothing from the run is a guess. Cap the list so a
# model cannot flood the frontmatter.
MAX_EVIDENCE = 8
MAX_EVIDENCE_CHARS = 200
GROUNDED_TOKEN_SHARE = 0.6


@dataclass
class Candidate:
    name: str
    description: str
    body: str
    cue: str = ""
    evidence: List[str] = field(default_factory=list)


def _tokens(text: str) -> set:
    return set(re.findall(r"[a-z0-9]{3,}", (text or "").lower()))


def _normalize(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9_./:-]+", (text or "").lower()))


def _coerce_evidence(raw) -> List[str]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split())[:MAX_EVIDENCE_CHARS]
        if text:
            out.append(text)
    return out[:MAX_EVIDENCE]


def _is_grounded(item: str, source: str, source_tokens: set) -> bool:
    """True when an evidence item appears in the run input: as a normalized
    substring, or when most of its words appear there."""
    norm = _normalize(item)
    # A very short string matches almost any text by chance.
    if len(norm) >= 4 and norm in source:
        return True
    toks = _tokens(item)
    if len(toks) < 2:
        return False
    return len(toks & source_tokens) / len(toks) >= GROUNDED_TOKEN_SHARE


def _grounded_evidence(evidence: List[str], digest: str) -> List[str]:
    source = _normalize(digest)
    source_tokens = _tokens(digest)
    return [e for e in evidence if _is_grounded(e, source, source_tokens)]


PREFILTER_FLOOR = 0.25


def _build_shortlist(cand: Candidate, store: SkillStore) -> List[Skill]:
    """Return up to 5 existing skills with Jaccard overlap score >= PREFILTER_FLOOR, sorted by score descending."""
    ctoks = _tokens(cand.name + " " + cand.description)
    if not ctoks:
        return []
    scored = []
    for sk in store.list():
        stoks = _tokens(sk.name + " " + sk.description)
        if not stoks:
            continue
        union = len(ctoks | stoks)
        score = (len(ctoks & stoks) / union) if union else 0.0
        if score >= PREFILTER_FLOOR:
            scored.append((score, sk))
    # sort by score descending
    scored.sort(key=lambda x: x[0], reverse=True)
    return [sk for score, sk in scored[:5]]


CLASSIFY_SYSTEM = (
    "You classify a new candidate skill against a shortlist of potentially related existing skills. "
    "Analyze if the candidate is a genuinely new skill, a duplicate of an existing skill, "
    "or an update/improvement that should be merged into an existing skill. "
    "Output ONE JSON object matching this schema exactly, with no surrounding prose:\n"
    "{\n"
    '  "verdict": "new", "duplicate", or "update",\n'
    '  "slug": "<existing slug if duplicate or update, else empty string>",\n'
    '  "merged_body": "<for update only: the merged and improved full procedure body>",\n'
    '  "merged_name": "<optional for update: improved title>",\n'
    '  "merged_description": "<optional for update: improved description>"\n'
    "}\n"
    "Guidelines:\n"
    "- 'new': Use if the candidate is fundamentally different from all shortlisted skills.\n"
    "- 'duplicate': Use if the candidate is practically identical to a shortlisted skill and adds no new useful information.\n"
    "- 'update': Use if the candidate covers the same core procedure as a shortlisted skill but provides better instructions, newer commands, or corrections. In this case, merge their steps cleanly into 'merged_body' to form a single, complete, cohesive procedure."
)


def _parse_classify_response(text: str) -> Optional[dict]:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    raw = text[start:end + 1]
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        try:
            obj = json.loads(_escape_ctrl_in_strings(raw))
        except json.JSONDecodeError:
            return None
    if not isinstance(obj, dict):
        return None
    return obj


def _classify_candidate(pilot, cand: Candidate, shortlist: List[Skill]) -> dict:
    """Ask pilot to classify candidate against the shortlist of existing skills.
    Returns the parsed classification dict or a fallback dict."""
    shortlist_formatted = []
    shortlist_slugs = set()
    for sk in shortlist:
        shortlist_slugs.add(sk.slug)
        body = sk.body
        if len(body) > 3000:
            body = body[:3000] + "\n... [truncated]"
        shortlist_formatted.append(
            f"Slug: {sk.slug}\n"
            f"Name: {sk.name}\n"
            f"Description: {sk.description}\n"
            f"Body:\n{body}"
        )
    
    prompt = (
        f"NEW CANDIDATE SKILL TO CLASSIFY:\n"
        f"Name: {cand.name}\n"
        f"Description: {cand.description}\n"
        f"Body:\n{cand.body}\n\n"
        f"SHORTLIST OF EXISTING SKILLS:\n\n"
        + "\n\n---\n\n".join(shortlist_formatted)
        + "\n\nClassify the candidate skill now."
    )
    
    with attribution(purpose="skill_distill"):
        resp = pilot.complete(prompt, system=CLASSIFY_SYSTEM)
    text = getattr(resp, "text", "") or ""
    
    parsed = _parse_classify_response(text)
    if not parsed:
        return {"verdict": "new", "slug": ""}
        
    verdict = parsed.get("verdict")
    if verdict not in ("new", "duplicate", "update"):
        return {"verdict": "new", "slug": ""}
        
    if verdict in ("duplicate", "update"):
        slug = parsed.get("slug")
        if not slug or slug not in shortlist_slugs:
            return {"verdict": "new", "slug": ""}
            
    return parsed


def _escape_ctrl_in_strings(s: str) -> str:
    """Escape raw newlines/tabs that appear inside JSON string literals so a
    lenient model envelope still parses."""
    out = []
    in_str = False
    esc = False
    for ch in s:
        if esc:
            out.append(ch); esc = False; continue
        if ch == "\\":
            out.append(ch); esc = True; continue
        if ch == '"':
            in_str = not in_str; out.append(ch); continue
        if in_str and ch == "\n":
            out.append("\\n"); continue
        if in_str and ch == "\t":
            out.append("\\t"); continue
        if in_str and ch == "\r":
            out.append("\\r"); continue
        out.append(ch)
    return "".join(out)


def _parse_envelope(text: str) -> Optional[Candidate]:
    # find the first {...} JSON object
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    raw = text[start:end + 1]
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        # models often emit literal newlines/tabs inside JSON string values,
        # which strict JSON rejects. Escape control chars inside strings and retry.
        try:
            obj = json.loads(_escape_ctrl_in_strings(raw))
        except json.JSONDecodeError:
            return None
    name = str(obj.get("name") or "").strip()
    if not name:
        return None
    return Candidate(
        name=name,
        description=str(obj.get("description") or "").strip(),
        body=str(obj.get("body") or "").strip(),
        cue=" ".join(str(obj.get("cue") or "").split()),
        evidence=_coerce_evidence(obj.get("evidence")),
    )


def distill_session(pilot, objective: str, findings: List[dict],
                    store: SkillStore, source: str = "distilled:session",
                    extra_context: str = "") -> dict:
    """Propose a PENDING candidate skill from a finished investigation.

    Returns a status dict: {status: skipped|duplicate|proposed|patch_proposed, slug?, reason?}.
    `pilot` is any object with .complete(prompt, system=...) -> obj with .text.
    """

    def _provenance_fields() -> dict:
        sid = (
            getattr(pilot, "harness_session_id", None)
            or getattr(pilot, "session_id", None)
            or ""
        )
        job = ""
        for attr in ("last_job_id", "job_id"):
            raw = getattr(pilot, attr, None)
            if raw:
                job = str(raw)
                break
        return {
            "provenance_session": str(sid or ""),
            "provenance_job": job,
        }

    non_verification_findings = [f for f in findings if f.get("type") != "verification"]
    if len(non_verification_findings) < MIN_FINDINGS:
        if not extra_context:
            return {"status": "skipped", "reason": "insufficient findings"}
        digest = extra_context
    else:
        digest = "\n".join(
            f"- [{f.get('type','finding')}] {f.get('headline','')}"
            for f in non_verification_findings)

    prompt = (f"Objective: {objective}\n\nWhat was learned (findings/decisions):\n"
              f"{digest}\n\nDistill the reusable skill now.")

    with attribution(purpose="skill_distill"):
        resp = pilot.complete(prompt, system=DISTILL_SYSTEM)
    cand = _parse_envelope(getattr(resp, "text", "") or "")
    if not cand:
        return {"status": "skipped", "reason": "no reusable lesson"}
    if not cand.body:
        return {"status": "skipped", "reason": "no body"}
    if not cand.cue:
        return {"status": "skipped", "reason": "no cue"}
    if not cand.evidence:
        return {"status": "skipped", "reason": "no evidence"}
    # Keep only the items the run input supports, so the approval surface
    # shows real facts and not model guesses.
    cand.evidence = _grounded_evidence(cand.evidence, digest)
    if not cand.evidence:
        return {"status": "skipped", "reason": "evidence not grounded in findings"}

    def _propose_new() -> dict:
        same_name = store.get(Skill(name=cand.name).slug)
        if same_name is not None and same_name.state == "active":
            # A new file would take the place of the skill that the user approved.
            if same_name.body.strip() == cand.body.strip():
                return {"status": "duplicate", "slug": same_name.slug}
            patch = store.propose_update(slug=same_name.slug, new_body=cand.body, new_name=cand.name,
                                         new_description=cand.description, source=source, cue=cand.cue,
                                         evidence=list(cand.evidence))
            return {"status": "proposed", "slug": patch.slug, "name": patch.name}
        if same_name is not None and same_name.state == "archived":
            # The user put it away, and a save under its name would delete it.
            return {"status": "skipped", "reason": "a skill with this name is archived", "slug": same_name.slug}
        skill = Skill(name=cand.name, description=cand.description, body=cand.body,
                      state="pending", source=source, cue=cand.cue,
                      evidence=list(cand.evidence), **_provenance_fields())
        store.save(skill)
        return {"status": "proposed", "slug": skill.slug, "name": skill.name}

    shortlist = _build_shortlist(cand, store)
    if not shortlist:
        return _propose_new()

    classification = _classify_candidate(pilot, cand, shortlist)
    verdict = classification.get("verdict", "new")

    if verdict == "duplicate":
        slug = classification.get("slug")
        if not isinstance(slug, str):
            slug = ""
        return {"status": "duplicate", "slug": slug}

    elif verdict == "update":
        slug = classification.get("slug")
        if not isinstance(slug, str):
            slug = ""
        slug = slug.strip()

        merged_body = classification.get("merged_body")
        if not isinstance(merged_body, str):
            merged_body = ""
        merged_body = merged_body.strip()
        if not merged_body:
            merged_body = cand.body

        merged_name = classification.get("merged_name")
        if not isinstance(merged_name, str):
            merged_name = ""
        merged_name = merged_name.strip() or cand.name

        merged_desc = classification.get("merged_description")
        if not isinstance(merged_desc, str):
            merged_desc = ""
        merged_desc = merged_desc.strip() or cand.description

        existing = store.get(slug) if slug else None
        if existing:
            if merged_body != existing.body:
                patch_skill = store.propose_update(
                    slug=slug,
                    new_body=merged_body,
                    new_name=merged_name,
                    new_description=merged_desc,
                    source=source,
                    cue=cand.cue,
                    evidence=cand.evidence,
                )
                return {
                    "status": "patch_proposed",
                    "slug": patch_skill.slug,
                    "supersedes": slug,
                    "name": patch_skill.name
                }
            else:
                return {"status": "duplicate", "slug": slug}
        else:
            return _propose_new()

    else:
        return _propose_new()


# ---- Rules distillation -----------------------------------------------------
from .rule_store import RuleStore, Rule

RULES_SYSTEM = (
    "You extract standing CONVENTIONS from a finished session: terse always/never "
    "constraints a future agent must honor for this project (e.g. 'never use "
    "emojis in output', 'always run tests before claiming done'). These are NOT "
    "task procedures -- they are rules. Output ONE JSON object only:\n"
    '{"rules": [{"text": "<imperative constraint>", "scope": "global"}]}\n'
    "Output {\"rules\": []} if no durable convention emerged. Max 3 rules; only "
    "genuinely reusable constraints, not task-specific notes."
)


def distill_rules(pilot, objective: str, findings: List[dict],
                  store: "RuleStore", source: str = "distilled:session",
                  corrections: Optional[List[str]] = None) -> dict:
    """Propose PENDING candidate rules from a finished session. Returns
    {status, proposed: [slugs], duplicates: [slugs]}."""
    if corrections is None:
        corrections = []

    findings_digest = "\n".join(f"- {f.get('headline','')}" for f in findings
                                if f.get("type") != "verification")

    corrections_digest = ""
    if corrections:
        corrections_digest = "User Corrections/Feedback:\n" + "\n".join(f"- {c}" for c in corrections)

    if not findings_digest.strip() and not corrections_digest.strip():
        return {"status": "skipped", "reason": "no signal"}

    digest_parts = []
    if findings_digest.strip():
        digest_parts.append(findings_digest)
    if corrections_digest.strip():
        digest_parts.append(corrections_digest)

    digest = "\n\n".join(digest_parts)

    prompt = (f"Objective: {objective}\n\nWhat happened:\n{digest}\n\n"
              f"Extract standing conventions now.")
    with attribution(purpose="skill_distill"):
        resp = pilot.complete(prompt, system=RULES_SYSTEM)
    text = getattr(resp, "text", "") or ""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return {"status": "skipped", "reason": "no envelope"}
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        try:
            obj = json.loads(_escape_ctrl_in_strings(text[start:end + 1]))
        except json.JSONDecodeError:
            return {"status": "skipped", "reason": "parse failed"}
    proposed, dups = [], []
    for r in (obj.get("rules") or [])[:3]:
        rtext = (r.get("text") or "").strip()
        if not rtext:
            continue
        dup = store.exists_similar(rtext)
        if dup:
            dups.append(dup); continue
        rule = Rule(text=rtext, scope=(r.get("scope") or "global").strip(),
                    state="pending", source=source)
        store.add(rule)
        proposed.append(rule.slug)
    return {"status": "proposed" if proposed else ("duplicate" if dups else "skipped"),
            "proposed": proposed, "duplicates": dups}
