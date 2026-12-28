import type { Item, Msg, SteerItem } from "../TranscriptList";
import { stampTranscriptMessageIds } from "./transcriptRowIdentity";
import { parseSessionNote } from "./SessionNoteRow";
import {
  isSwarmPendingTerminal,
  isSwarmPendingTerminalStatus,
  mergeSwarmPendingItems,
  normalizeSwarmJobIds,
  swarmPendingIdentityKey,
  swarmPendingStatusOf,
} from "./swarmPendingIdentity";
import {
  boundActionField,
  isTerminalJobStatus,
  MAX_ACTION_ERROR_CHARS,
  MAX_ACTION_GOAL_CHARS,
  MAX_ACTION_NOTE_CHARS,
  MAX_ACTION_ID_CHARS,
  MAX_ACTION_KIND_CHARS,
  normalizeNestedActionStatus,
  terminalOutcomeFromJobStatus,
} from "./nestedActionBounds";
import { hoistCardsBeforeTrailingFinals } from "./thinkingToolPrep";
import { settleFromStoredEnd, suppressUnspecifiedDirtyFinish } from "../../lib/turnTerminal";
import { hasLayoutMarks } from "../../lib/quotedInput";

/** Same SHA-256 hex gate as SSE ``appendCommandApproval`` (streamApply). */
const COMMAND_HASH_HEX = /^[0-9a-f]{64}$/;

const TURN_CONTEXT_MARKER = "[context for this turn]";
const CODEGRAPH_INJECTION_PREFIX = "CODEGRAPH HAS ALREADY BEEN QUERIED";

type SwarmResultItem = Extract<Item, { kind: "swarm_result" }>;

/**
 * Latest-authoritative merge for swarm_result reuse provenance.
 * Explicit next fields (including applied=false, reuse_status='fresh',
 * invalidated_paths=[]) replace prior values; only undefined next fields
 * inherit prior provenance.
 */
export function mergeSwarmResultReuse(
  prev: SwarmResultItem,
  next: SwarmResultItem,
): SwarmResultItem {
  return {
    ...prev,
    ...next,
    applied: typeof next.applied === "boolean" ? next.applied : prev.applied,
    files: next.files !== undefined ? (next.files || []) : (prev.files || []),
    summary: next.summary || prev.summary,
    error: next.error !== undefined ? next.error : prev.error,
    objective: next.objective || prev.objective,
    cwd: next.cwd !== undefined ? next.cwd : prev.cwd,
    held_for_review: next.held_for_review !== undefined
      ? next.held_for_review
      : prev.held_for_review,
    analysis_ok: next.analysis_ok !== undefined ? next.analysis_ok : prev.analysis_ok,
    reuse_status: next.reuse_status !== undefined ? next.reuse_status : prev.reuse_status,
    source_job_id: next.source_job_id !== undefined ? next.source_job_id : prev.source_job_id,
    reuse_reason: next.reuse_reason !== undefined ? next.reuse_reason : prev.reuse_reason,
    validation_fingerprint: next.validation_fingerprint !== undefined
      ? next.validation_fingerprint
      : prev.validation_fingerprint,
    environment_fingerprint: next.environment_fingerprint !== undefined
      ? next.environment_fingerprint
      : prev.environment_fingerprint,
    invalidated_paths: next.invalidated_paths !== undefined
      ? next.invalidated_paths
      : prev.invalidated_paths,
    acceptance_criteria: next.acceptance_criteria !== undefined
      ? next.acceptance_criteria
      : prev.acceptance_criteria,
    artifacts: next.artifacts !== undefined ? next.artifacts : prev.artifacts,
    artifact_delivery: next.artifact_delivery !== undefined
      ? next.artifact_delivery
      : prev.artifact_delivery,
  };
}

/**
 * Strip append-only turn-context trailers from user-visible message text.
 * Mirrors harness.conversation.strip_turn_context_trailer — history may keep
 * the injection for the pilot; display/UI must never show it.
 */
export function stripUserVisibleText(text: string): string {
  if (!text) return text;
  const markers = [
    `\n\n${TURN_CONTEXT_MARKER}\n`,
    `\n\n${TURN_CONTEXT_MARKER}`,
    `${TURN_CONTEXT_MARKER}\n`,
    TURN_CONTEXT_MARKER,
  ];
  let cut: number | null = null;
  for (const marker of markers) {
    const idx = text.indexOf(marker);
    if (idx !== -1 && (cut === null || idx < cut)) {
      cut = idx;
    }
  }
  let out = cut !== null ? text.slice(0, cut).replace(/\s+$/, "") : text;
  if (out.trimStart().startsWith(CODEGRAPH_INJECTION_PREFIX)) {
    return "";
  }
  return out;
}

export function deduplicateParagraphs(text: string): string {
  if (!text) return "";
  const paras = text.split("\n\n");
  if (paras.length <= 1) return text;
  const deduped: string[] = [];
  for (const p of paras) {
    const pTrim = p.trim();
    if (deduped.length > 0 && pTrim && pTrim === deduped[deduped.length - 1].trim()) {
      continue;
    }
    deduped.push(p);
  }
  return deduped.join("\n\n");
}

type SimilaritySig = { norm: string; words: Set<string>; bigrams: Set<string> };

function similaritySig(text: string): SimilaritySig {
  const norm = text.toLowerCase().replace(/[^\p{L}\p{M}\p{N}]/gu, "");
  const words = new Set(text.toLowerCase().replace(/[^\p{L}\p{M}\p{N}\s]/gu, "").split(/\s+/).filter(Boolean));
  const bigrams = new Set<string>();
  const letters = Array.from(norm);
  for (let i = 0; i < letters.length - 1; i++) {
    bigrams.add(letters[i] + letters[i + 1]);
  }
  return { norm, words, bigrams };
}

function jaccard(a: Set<string>, b: Set<string>): number {
  let intersect = 0;
  a.forEach(x => {
    if (b.has(x)) intersect++;
  });
  return intersect / Math.max(1, a.size + b.size - intersect);
}

function sigSimilarity(a: SimilaritySig, b: SimilaritySig): number {
  if (!a.norm || !b.norm) return 0;
  if (a.norm === b.norm) return 1.0;
  if (a.norm.startsWith(b.norm) || b.norm.startsWith(a.norm)) return 1.0;
  const wordJaccard = jaccard(a.words, b.words);
  if (a.bigrams.size > 0 && b.bigrams.size > 0) {
    return Math.max(wordJaccard, jaccard(a.bigrams, b.bigrams));
  }
  return wordJaccard;
}

/** Jaccard of two sets is at most min size / max size. */
function sizeBound(a: Set<string>, b: Set<string>): number {
  return Math.min(a.size, b.size) / Math.max(a.size, b.size);
}

/** Same verdict as `sigSimilarity(a, b) > threshold`. Skips the set walks
 *  when the set sizes alone keep both scores at or below the threshold. */
function sigSimilarAbove(a: SimilaritySig, b: SimilaritySig, threshold: number): boolean {
  if (a.norm && b.norm && a.norm !== b.norm && !a.norm.startsWith(b.norm) && !b.norm.startsWith(a.norm)
      && a.words.size > 0 && b.words.size > 0 && a.bigrams.size > 0 && b.bigrams.size > 0
      && sizeBound(a.words, b.words) <= threshold && sizeBound(a.bigrams, b.bigrams) <= threshold) {
    return false;
  }
  return sigSimilarity(a, b) > threshold;
}

export function getSimilarity(s1: string, s2: string): number {
  return sigSimilarity(similaritySig(s1), similaritySig(s2));
}

/**
 * Drop near-duplicate assistant narration within a turn.
 *
 * Pilots often restate the same diagnosis after each tool ("Found the root
 * causes…") with cards between the bubbles -- consecutive-only dedupe missed
 * that and left the user reading the same paragraph twice while tokens burned.
 * Scan back past cards/thinking within the current user turn; keep the longer
 * copy when similarity is high.
 */
export function deduplicateAssistantNarration(items: Item[]): Item[] {
  const result: Item[] = [];
  // Each text's signature once: a long turn compares every bubble with each
  // earlier one, and rebuilding both bigram sets per pair cost about 60 ms on
  // a 2,000-row session switch.
  const sigs = new Map<string, SimilaritySig>();
  const sigOf = (text: string): SimilaritySig => {
    let sig = sigs.get(text);
    if (!sig) {
      sig = similaritySig(text);
      sigs.set(text, sig);
    }
    return sig;
  };
  // Indices into `result` of assistant msgs since the last user msg.
  let turnAssistantIdx: number[] = [];

  for (const item of items) {
    if (item.kind === "msg" && item.msg.role === "user") {
      turnAssistantIdx = [];
      result.push(item);
      continue;
    }

    if (item.kind === "msg" && item.msg.role === "assistant") {
      // Incoming open streams still belong to the typewriter -- a new answer
      // can start with similar words, so do not collapse them into a prior
      // sealed bubble. Two live streams stay distinct for the same reason.
      if (item.msg.streaming) {
        result.push(item);
        turnAssistantIdx.push(result.length - 1);
        continue;
      }

      const newText = deduplicateParagraphs(item.msg.text || "");
      let dupIdx = -1;
      for (let i = turnAssistantIdx.length - 1; i >= 0; i--) {
        const prev = result[turnAssistantIdx[i]];
        if (!prev || prev.kind !== "msg") continue;
        // Worker previews are ephemeral and never the spoken finale.
        if (prev.msg.workerStream) continue;
        // A sealed finale MUST absorb a still-open prior with the same
        // (or near-same) text. Skipping streaming priors left both rows
        // visible until reload hydrated them as sealed and this pass merged.
        if (sigSimilarAbove(sigOf(prev.msg.text || ""), sigOf(newText), 0.85)) {
          dupIdx = turnAssistantIdx[i];
          break;
        }
      }

      if (dupIdx >= 0) {
        const prev = result[dupIdx] as { kind: "msg"; msg: Msg };
        const prevText = deduplicateParagraphs(prev.msg.text || "");
        if (newText.length > prevText.length || prevText.trim() === `${newText.trim()}\n\n${newText.trim()}`) {
          result[dupIdx] = {
            ...item,
            msg: {
              ...item.msg,
              text: newText,
              streaming: false,
              id: prev.msg.id || item.msg.id,
            },
          };
        } else if (prev.msg.streaming) {
          result[dupIdx] = {
            ...prev,
            msg: {
              ...prev.msg,
              text: prevText,
              streaming: false,
              id: prev.msg.id || item.msg.id,
            },
          };
        }
        continue;
      }

      result.push({
        ...item,
        msg: {
          ...item.msg,
          text: newText,
        },
      });
      turnAssistantIdx.push(result.length - 1);
      continue;
    }

    result.push(item);
  }
  return result;
}

/** @deprecated use deduplicateAssistantNarration -- kept as alias for callers. */
export function deduplicateConsecutiveAssistantMessages(items: Item[]): Item[] {
  return deduplicateAssistantNarration(items);
}

function preferCardOver(prev: Extract<Item, { kind: "card" }>["card"], next: Extract<Item, { kind: "card" }>["card"]): boolean {
  // Poll/SSE interleave: keep the completed / result-bearing row over in-flight.
  if (prev.running && !next.running) return true;
  if (!prev.result && !!next.result) return true;
  return false;
}

/**
 * Collapse tool cards / swarm badges by stable identity (tool call id / job id),
 * regardless of arrival order. Session-switch SSE races and poll/SSE interleave
 * can otherwise leave duplicate Investigated rows forever.
 */
export function dedupeDisplayItems(items: Item[]): Item[] {
  const out: Item[] = [];
  const cardIndexById = new Map<string, number>();
  const swarmIndexById = new Map<string, number>();
  const swarmPendingIndexByKey = new Map<string, number>();
  const approvalIndexByHash = new Map<string, number>();
  const checkpointIds = new Set<string>();
  for (const item of items) {
    if (item.kind === "msg" && item.msg.role === "user") checkpointIds.clear();
    if (item.kind === "checkpoint" && item.id) {
      if (checkpointIds.has(item.id)) continue;
      checkpointIds.add(item.id);
    }
    if (item.kind === "card" && item.card?.id) {
      const id = String(item.card.id);
      const prevIdx = cardIndexById.get(id);
      if (prevIdx != null) {
        const prev = out[prevIdx];
        if (prev.kind === "card" && preferCardOver(prev.card, item.card)) {
          out[prevIdx] = item;
        }
        continue;
      }
      cardIndexById.set(id, out.length);
      out.push(item);
      continue;
    }
    if (item.kind === "swarm_pending") {
      // Collapse historical duplicate lifecycle pills by normalized job ids.
      // Objective alone is never a key — distinct jobs sharing a goal stay distinct.
      const key = swarmPendingIdentityKey(item.job_ids);
      if (key) {
        const prevIdx = swarmPendingIndexByKey.get(key);
        if (prevIdx != null) {
          const prev = out[prevIdx];
          if (prev.kind === "swarm_pending") {
            out[prevIdx] = mergeSwarmPendingItems(prev, item);
          }
          continue;
        }
        swarmPendingIndexByKey.set(key, out.length);
      }
      out.push(item);
      continue;
    }
    if (item.kind === "swarm_result" && item.job_id) {
      const id = String(item.job_id);
      const prevIdx = swarmIndexById.get(id);
      if (prevIdx != null) {
        const prev = out[prevIdx];
        if (prev.kind === "swarm_result") {
          // Replace/merge with richer reuse provenance instead of first-wins.
          // Later row is authoritative; merge only fills undefined next fields.
          out[prevIdx] = mergeSwarmResultReuse(prev, item);
        }
        continue;
      }
      swarmIndexById.set(id, out.length);
      out.push(item);
      continue;
    }
    if (item.kind === "command_approval" && item.commandHash) {
      const hash = String(item.commandHash);
      const prevIdx = approvalIndexByHash.get(hash);
      if (prevIdx != null) {
        const prev = out[prevIdx];
        // Keep a terminal decision over a still-pending SSE/poll duplicate.
        if (
          prev.kind === "command_approval"
          && (prev.approvalId !== item.approvalId
            || (prev.status === "pending" && item.status !== "pending"))
        ) {
          out[prevIdx] = item;
        }
        continue;
      }
      approvalIndexByHash.set(hash, out.length);
      out.push(item);
      continue;
    }
    out.push(item);
  }
  return out;
}

/** Persisted attachment metadata -> image thumbnails (input: refs) and file chips. */
export function displayAttachments(raw: unknown): {
  images?: { path: string; name: string; previewUrl: string }[];
  documents?: { name: string }[];
} {
  if (!Array.isArray(raw)) return {};
  const images: { path: string; name: string; previewUrl: string }[] = [];
  const documents: { name: string }[] = [];
  for (const a of raw) {
    if (!a || typeof a !== "object") continue;
    const name = typeof a.name === "string" ? a.name : "";
    if (a.kind === "image" && typeof a.ref === "string" && a.ref) {
      images.push({ path: a.ref, name: name || "image", previewUrl: "" });
    } else if (a.kind === "document" && name) {
      documents.push({ name });
    }
  }
  return {
    ...(images.length ? { images } : {}),
    ...(documents.length ? { documents } : {}),
  };
}

/** Map /api/sessions/transcript payload into transcript Item rows. */
export function transcriptResponseToItems(res: {
  history?: any[];
  display?: any[];
  session_id?: string;
}, sessionId?: string): Item[] {
  const scope = sessionId || res.session_id;
  let loadedItems: Item[] = [];
  if (res.display && res.display.length > 0) {
    let turnTs: number | undefined;
    loadedItems = res.display.flatMap((m: any): Item[] => {
      const ts = typeof m.ts === "number" && Number.isFinite(m.ts) ? m.ts : undefined;
      // A steer is a user message inside the turn: the turn still started
      // at the message that opened it.
      if ((m.type ?? "message") === "message" && m.role === "user" && m.steer !== true) turnTs = ts;
      // A nested-session report starts the parent's wake turn, unless it
      // joined a turn that was running.
      if (m.type === "session_note" && m.in_turn !== true) turnTs = ts;
      if (m.type === "card") {
        if (m.kind === "run_swarm") return [];
        // result == null means still in flight (persisted at action_start).
        const pending = m.result == null;
        const goals = Array.isArray(m.goals)
          ? m.goals.map((g: unknown) => String(g || "")).filter(Boolean)
          : undefined;
        const parentStatus = m.result && typeof m.result === "object"
          ? String((m.result as { status?: unknown }).status || "")
          : "";
        const parentTerminal =
          !pending
          && (
            isTerminalJobStatus(parentStatus)
            || parentStatus === "complete"
            || parentStatus === "interrupted"
            || Boolean((m.result as { error?: unknown } | null)?.error)
          );
        const settleOutcome: "complete" | "failed" =
          terminalOutcomeFromJobStatus(parentStatus) !== "complete"
          || Boolean((m.result as { error?: unknown } | null)?.error)
            ? "failed"
            : "complete";
        const actions = Array.isArray(m.actions)
          ? m.actions
            .filter((a: any) => a && typeof a === "object" && a.action_id)
            .map((a: any) => {
              let status = normalizeNestedActionStatus(a.status, a.error);
              // Durable reload: a finished parent must not resurrect nested spinners.
              if (parentTerminal && status === "running") {
                status = settleOutcome;
              }
              return {
                action_id: boundActionField(a.action_id, MAX_ACTION_ID_CHARS),
                kind: boundActionField(a.kind || "tool_call", MAX_ACTION_KIND_CHARS) || "tool_call",
                goal: boundActionField(a.goal || "", MAX_ACTION_GOAL_CHARS),
                ...(a.note ? { note: boundActionField(a.note, MAX_ACTION_NOTE_CHARS) } : {}),
                status,
                duration_ms: typeof a.duration_ms === "number" ? a.duration_ms : null,
                error: a.error ? boundActionField(a.error, MAX_ACTION_ERROR_CHARS) : "",
                worker_id: a.worker_id ? String(a.worker_id) : undefined,
              };
            })
          : undefined;
        return [{
          kind: "card" as const,
          card: {
            id: m.id,
            goal: m.goal || (goals ? goals.join(", ") : ""),
            cwd: m.cwd || null,
            kind: m.kind,
            ...(m.note ? { note: String(m.note) } : {}),
            call_id: m.call_id ? String(m.call_id) : undefined,
            ...(m.native_tool === true ? { native_tool: true as const } : {}),
            goals,
            actions,
            worker_id: m.worker_id ? String(m.worker_id) : undefined,
            ts,
            turn_ts: ts != null ? turnTs : undefined,
            running: pending,
            open: false,
            result: pending ? undefined : (m.result || undefined)
          }
        }];
      } else if (m.type === "swarm_result") {
        return [{
          kind: "swarm_result" as const,
          job_id: m.job_id || "",
          applied: !!m.applied,
          files: Array.isArray(m.files) ? m.files : [],
          summary: m.summary || "",
          error: m.error || null,
          objective: m.objective || "",
          cwd: m.cwd !== undefined && m.cwd !== null ? String(m.cwd) : undefined,
          held_for_review: m.held_for_review !== undefined && m.held_for_review !== null
            ? Boolean(m.held_for_review)
            : undefined,
          analysis_ok: m.analysis_ok !== undefined && m.analysis_ok !== null
            ? Boolean(m.analysis_ok)
            : undefined,
          // Explicit empty string is an authoritative clear; only absent/null
          // means "field not present" (merge may inherit prior provenance).
          reuse_status: m.reuse_status !== undefined && m.reuse_status !== null
            ? String(m.reuse_status)
            : undefined,
          source_job_id: m.source_job_id !== undefined && m.source_job_id !== null
            ? String(m.source_job_id)
            : undefined,
          reuse_reason: m.reuse_reason !== undefined && m.reuse_reason !== null
            ? String(m.reuse_reason)
            : undefined,
          validation_fingerprint:
            m.validation_fingerprint !== undefined && m.validation_fingerprint !== null
              ? String(m.validation_fingerprint)
              : undefined,
          environment_fingerprint:
            m.environment_fingerprint !== undefined && m.environment_fingerprint !== null
              ? String(m.environment_fingerprint)
              : undefined,
          invalidated_paths: Array.isArray(m.invalidated_paths)
            ? m.invalidated_paths.map((p: unknown) => String(p || "")).filter(Boolean)
            : undefined,
          acceptance_criteria: Array.isArray(m.acceptance_criteria)
            ? m.acceptance_criteria.map((c: unknown) => String(c || "").trim()).filter(Boolean)
            : undefined,
          artifacts: Array.isArray(m.artifacts) ? m.artifacts : undefined,
          artifact_delivery: m.artifact_delivery && typeof m.artifact_delivery === "object"
            ? m.artifact_delivery
            : undefined,
        }];
      } else if (m.type === "secret_request") {
        const connector = String(m.connector || "").trim().toLowerCase();
        const field = String(m.field || "").trim();
        if (!connector || !field) return [];
        const status = (
          m.status === "saved"
          || m.status === "declined"
          || m.status === "saving"
          || m.status === "error"
        ) ? m.status : "pending";
        return [{
          kind: "secret_request" as const,
          id: m.id || `${connector}::${field}`,
          label: m.label || field,
          connector,
          field,
          description: m.description || "",
          sessionId: m.session_id || "",
          status,
        }];
      } else if (m.type === "command_approval") {
        // Reject empty/malformed hashes so hydrate cannot create colliding
        // keys or invalid cards that suppress a later valid approval.
        const commandHash = (m.command_hash || "").trim().toLowerCase();
        if (!COMMAND_HASH_HEX.test(commandHash)) {
          return [];
        }
        const status = (
          m.status === "approved"
          || m.status === "rejected"
          || m.status === "approving"
          || m.status === "error"
        ) ? m.status : "pending";
        return [{
          kind: "command_approval" as const,
          id: m.approval_id || m.id || m.action_id || commandHash,
          actionId: m.action_id || m.id,
          approvalId: m.approval_protocol === 1 ? m.approval_id : undefined,
          command: m.command || "",
          commandHash,
          sessionId: m.session_id || "",
          workspaceRoot: m.workspace_root || "",
          category: m.category || "",
          reason: m.reason || "",
          matched: m.matched || "",
          ...(typeof m.suggested_amendment === "string" && m.suggested_amendment.trim()
            ? { suggestedAmendment: m.suggested_amendment.trim() }
            : {}),
          status,
          ...(typeof m.error === "string" && m.error ? { error: m.error } : {}),
        }];
      } else if (m.type === "swarm_pending") {
        const jobIds = normalizeSwarmJobIds(
          Array.isArray(m.job_ids) ? m.job_ids.map((id: unknown) => String(id || "")) : [],
        );
        if (jobIds.length === 0) return [];
        const rawStatus = String(m.status || "").trim();
        const status = (
          rawStatus === "done"
          || rawStatus === "failed"
          || rawStatus === "ended"
          || rawStatus === "running"
          || rawStatus === "waiting"
          || rawStatus === "partial"
        ) ? rawStatus
          : (m.resolved ? "done" : "running");
        return [{
          kind: "swarm_pending" as const,
          job_ids: jobIds,
          objective: String(m.objective || ""),
          status,
          resolved: isSwarmPendingTerminalStatus(status),
          terminal_job_ids: normalizeSwarmJobIds(
            Array.isArray(m.terminal_job_ids)
              ? m.terminal_job_ids.map((id: unknown) => String(id || ""))
              : [],
          ),
        }];
      } else if (m.type === "session_note") {
        const note = parseSessionNote(m);
        return note ? [note] : [];
      } else if (m.type === "checkpoint") {
        return [{ kind: "checkpoint", id: String(m.id || ""),
          label: String(m.label || ""), trigger: String(m.trigger || "") }];
      } else if (m.type === "thinking") {
        const text = String(m.text || "");
        if (!text.trim()) return [];
        return [{
          kind: "thinking" as const,
          text,
          duration_ms: typeof m.duration_ms === "number" ? m.duration_ms : null,
        }];
      } else if (m.type === "turn_terminal" && m.end) {
        const settle = settleFromStoredEnd(String(m.end), m.data);
        const text = String(settle.explanation || "").trim();
        if (!text || suppressUnspecifiedDirtyFinish(settle.cause, text)) return [];
        return [{
          kind: "turn_terminal" as const,
          id: String(m.id || "end"),
          cause: settle.cause,
          state: settle.lifecycle,
          text,
        }];
      } else if (m.type === "turn_terminal") {
        const text = String(m.text || "").trim();
        if (!text) return [];
        if (suppressUnspecifiedDirtyFinish(m.cause, text)) return [];
        const id = String(m.id || "").trim();
        return [{
          kind: "turn_terminal" as const,
          id: id || `turn-term-${String(m.cause || "unspecified")}-${String(m.state || "settled_incomplete")}-${text.length}`,
          cause: String(m.cause || "unspecified"),
          state: String(m.state || "settled_incomplete"),
          text,
        }];
      } else {
        const rawText = m.text || "";
        const role = m.role as "user" | "assistant";
        const { images, documents } = displayAttachments(m.attachments);
        const literal = role === "user" && typeof m.literal === "string" && hasLayoutMarks(m.literal) ? m.literal : "";
        if (role === "user" && m.steer === true) return [steerRow(m)];
        const persistedId = String(m.id || m.input_id || "").trim();
        const channel = typeof m.channel === "string" && m.channel.trim()
          ? m.channel.trim()
          : undefined;
        return [{
          kind: "msg" as const,
          msg: {
            role,
            text: role === "user" ? stripUserVisibleText(rawText) : rawText,
            ...(literal ? { literal } : {}),
            ...(persistedId ? { id: persistedId } : {}),
            ...(channel ? { channel } : {}),
            ...(m.is_plan === true || m.isPlan === true ? { isPlan: true } : {}),
            ...(role === "user" && images ? { images } : {}),
            ...(role === "user" && documents ? { documents } : {}),
            ...(role === "user" && typeof m.model === "string" && m.model ? { model: m.model } : {}),
            ...(typeof m.ts === "number" && Number.isFinite(m.ts) ? { ts: m.ts } : {}),
          }
        }];
      }
    });
  } else {
    loadedItems = (res.history || [])
      .filter((m: any) => m.role === "assistant" || (m.role === "user" && m.content && !m.content.startsWith("(")))
      .map((m: any) => {
        const role = m.role as "user" | "assistant";
        const rawText = m.content || "";
        const persistedId = String(m.id || m.input_id || "").trim();
        return {
          kind: "msg" as const,
          msg: {
            role,
            text: role === "user" ? stripUserVisibleText(rawText) : rawText,
            ...(persistedId ? { id: persistedId } : {}),
          }
        };
      });
  }
  // Cursor CLI may persist tool cards after a flushed finale; hoist on hydrate
  // so Explored sits above the answer after reload (same as assistant_done).
  return stampTranscriptMessageIds(
    hoistCardsBeforeTrailingFinals(
      deduplicateConsecutiveAssistantMessages(dedupeDisplayItems(loadedItems)),
    ),
    scope,
  );
}

function cardCount(items: Item[]): number {
  let n = 0;
  for (const it of items) if (it.kind === "card") n += 1;
  return n;
}

function runningCardIds(items: Item[]): Set<string> {
  const ids = new Set<string>();
  for (const it of items) {
    if (it.kind === "card" && it.card.running && it.card.id) {
      ids.add(String(it.card.id));
    }
  }
  return ids;
}

/** Keep still-pending local approval cards when remote hydrate omits them. */
function appendMissingPendingApprovals(base: Item[], local: Item[]): Item[] {
  const have = new Set(
    base
      .filter((it): it is Extract<Item, { kind: "command_approval" }> => (
        it.kind === "command_approval"
      ))
      .map((it) => String(it.commandHash || ""))
      .filter(Boolean),
  );
  const out = [...base];
  for (const it of local) {
    if (
      it.kind === "command_approval"
      && it.status === "pending"
      && it.commandHash
      && !have.has(String(it.commandHash))
    ) {
      out.push(it);
      have.add(String(it.commandHash));
    }
  }
  return out;
}

/**
 * True when applying `remote` (sessionTranscript poll) would erase live tool
 * rows the SSE stream already painted -- the Investigating blink / disappear
 * bug while run_command is still going.
 */
export function shouldPreferLocalTranscript(local: Item[], remote: Item[]): boolean {
  const localRunning = runningCardIds(local);
  if (localRunning.size > 0) {
    for (const id of localRunning) {
      const rem = remote.find((it) => it.kind === "card" && it.card.id === id);
      if (!rem) return true;
      // Remote still pending (result null → running) or completed: ok to take remote.
    }
  }
  // Never shrink the tool timeline mid-session; poll payloads can lag saves.
  if (cardCount(local) > cardCount(remote)) return true;
  return false;
}

function isAssistantSurface(it: Item): boolean {
  return (it.kind === "msg" && it.msg.role === "assistant") || it.kind === "thinking";
}

/**
 * 0-based ordinal of the user-turn that owns `index` — the last user message
 * strictly before that index (not the count of users before it).
 */
function owningUserTurnOrdinal(items: Item[], index: number): number {
  let ordinal = -1;
  let n = 0;
  for (let i = 0; i < index && i < items.length; i++) {
    const row = items[i];
    if (row.kind === "msg" && row.msg.role === "user") {
      ordinal = n;
      n += 1;
    }
  }
  return ordinal;
}

/** Bounds of the local turn for the Nth user message (0-based ordinal). */
function localTurnBounds(items: Item[], turnOrdinal: number): { start: number; end: number } {
  let seen = 0;
  let start = 0;
  let found = false;
  for (let i = 0; i < items.length; i++) {
    const row = items[i];
    if (row.kind !== "msg" || row.msg.role !== "user") continue;
    if (seen === turnOrdinal) {
      start = i + 1;
      found = true;
      break;
    }
    seen += 1;
  }
  if (!found) {
    return { start: items.length, end: items.length };
  }
  let end = items.length;
  for (let i = start; i < items.length; i++) {
    const row = items[i];
    if (row.kind === "msg" && row.msg.role === "user") {
      end = i;
      break;
    }
  }
  return { start, end };
}

/** Assistant/thinking surfaces before `cardIndex` inside its remote user-turn. */
function assistantSurfacesBeforeInTurn(items: Item[], cardIndex: number): number {
  let turnStart = 0;
  for (let i = cardIndex - 1; i >= 0; i--) {
    const row = items[i];
    if (row.kind === "msg" && row.msg.role === "user") {
      turnStart = i + 1;
      break;
    }
  }
  let count = 0;
  for (let i = turnStart; i < cardIndex; i++) {
    if (isAssistantSurface(items[i])) count += 1;
  }
  return count;
}

/**
 * Splice index for a missing remote call_id card: same user-turn ordinal and
 * assistant-surface offset as remote, before trailing final assistant prose.
 * Uses call_id chronology — never kind-only matching.
 */
function insertIndexForRemoteCard(
  local: Item[],
  remote: Item[],
  remoteCardIndex: number,
): number {
  const turnOrdinal = owningUserTurnOrdinal(remote, remoteCardIndex);
  if (turnOrdinal < 0) return local.length;
  const surfacesBefore = assistantSurfacesBeforeInTurn(remote, remoteCardIndex);
  const { start: turnStart, end: turnEnd } = localTurnBounds(local, turnOrdinal);
  let cursor = turnStart;
  let seen = 0;
  while (cursor < turnEnd && seen < surfacesBefore) {
    if (isAssistantSurface(local[cursor])) seen += 1;
    cursor += 1;
  }
  // Advance past the cards of this slot that come before it in the remote order.
  const later = new Set(remote.slice(remoteCardIndex + 1).flatMap((it) => (it.kind === "card" && it.card.id ? [it.card.id] : [])));
  while (cursor < turnEnd) {
    const row = local[cursor];
    if (row.kind !== "card" && row.kind !== "tool_prep") break;
    if (row.kind === "card" && later.has(row.card.id)) break;
    cursor += 1;
  }
  return cursor;
}

/** Restore client-only terminal chips at their owning user-turn boundary. */
export function mergeLocalTurnTerminals(remote: Item[], local: Item[]): Item[] {
  const merged = [...remote];
  const remoteUserCount = remote.filter(
    (it) => it.kind === "msg" && it.msg.role === "user",
  ).length;
  const occupiedTurns = new Set<number>();
  remote.forEach((it, index) => {
    if (it.kind === "turn_terminal") {
      occupiedTurns.add(owningUserTurnOrdinal(remote, index));
    }
  });
  local.forEach((it, index) => {
    if (it.kind !== "turn_terminal") return;
    const turnOrdinal = owningUserTurnOrdinal(local, index);
    if (turnOrdinal < 0 || turnOrdinal >= remoteUserCount || occupiedTurns.has(turnOrdinal)) return;
    const { end } = localTurnBounds(merged, turnOrdinal);
    merged.splice(end, 0, it);
    occupiedTurns.add(turnOrdinal);
  });
  return merged;
}

/**
 * Merge a disk/API transcript into the live feed without dropping in-flight
 * cards. Prefer remote message text when ids match; keep local-only cards
 * and still-pending command approval cards. When local cards win the prefer
 * path, remote swarm_result / swarm_pending rows still reconcile by stable
 * identity (latest-explicit reuse merge + terminal pending merge).
 */
/** A message that the running turn read: the stored row, and the `steer` stream event. */
export function steerRow(m: { text?: string; literal?: unknown; attachments?: unknown; input_id?: unknown }): SteerItem {
  const { images, documents } = displayAttachments(m.attachments as Parameters<typeof displayAttachments>[0]);
  const id = String(m.input_id || "").trim();
  return {
    kind: "steer",
    ...(id ? { id } : {}),
    text: stripUserVisibleText(m.text || ""),
    ...(typeof m.literal === "string" && hasLayoutMarks(m.literal) ? { literal: m.literal } : {}),
    ...(images ? { images } : {}),
    ...(documents ? { documents } : {}),
  };
}

/** The turn read a steer. A stream that attaches again can send the event twice.
 * It comes between two steps, so a call that still waits for its start was cut with its step. */
export function appendSteer(items: Item[], row: SteerItem): Item[] {
  if (row.id && items.some((it) => it.kind === "steer" && it.id === row.id)) return items;
  return [
    ...items.filter((it) => it.kind !== "tool_prep" && !(
      it.kind === "card" && it.card.running && !it.card.result && String(it.card.id || "").startsWith("tool-prep:")
    )),
    row,
  ];
}

export function mergeTranscriptItems(local: Item[], remote: Item[]): Item[] {
  if (!shouldPreferLocalTranscript(local, remote)) {
    // Equal card counts take remote, but never drop a still-pending approval
    // the SSE stream already painted (ring_miss / cursor_gap hydrate).
    return dedupeDisplayItems(appendMissingPendingApprovals(
      mergeLocalTurnTerminals(remote, local),
      local,
    ));
  }
  const remoteByCardId = new Map<string, Extract<Item, { kind: "card" }>>();
  const remoteTextById = new Map<string, string>();
  for (const it of remote) {
    if (it.kind === "msg" && it.msg.id) remoteTextById.set(it.msg.id, it.msg.text);
    if (it.kind === "card" && it.card.id) {
      remoteByCardId.set(String(it.card.id), it);
    }
  }
  const merged = local.map((it) => {
    if (it.kind === "msg" && it.msg.id && !it.msg.streaming) {
      const text = remoteTextById.get(it.msg.id) || "";
      return text.length > it.msg.text.length ? { ...it, msg: { ...it.msg, text } } : it;
    }
    if (it.kind !== "card" || !it.card.id) return it;
    const rem = remoteByCardId.get(String(it.card.id));
    if (!rem) return it;
    // Remote finished the tool -- take its result, drop running.
    if (!rem.card.running && rem.card.result) {
      return {
        kind: "card" as const,
        card: {
          ...it.card,
          running: false,
          result: rem.card.result,
          goal: rem.card.goal || it.card.goal,
          note: rem.card.note || it.card.note,
          kind: rem.card.kind || it.card.kind,
          call_id: rem.card.call_id || it.card.call_id,
          actions: rem.card.actions || it.card.actions,
        },
      };
    }
    return it;
  });
  // Promote remote durable cards into local tool-prep:{call_id} slots in place
  // so reload/hydrate never appends the action beneath later reasoning.
  const consumedRemoteIds = new Set<string>();
  const withSlots = merged.map((it) => {
    if (it.kind !== "card" || !it.card.id) return it;
    const id = String(it.card.id);
    if (!id.startsWith("tool-prep:")) return it;
    const callKey = id.slice("tool-prep:".length);
    if (!callKey) return it;
    for (const rem of remote) {
      if (rem.kind !== "card" || !rem.card.id) continue;
      const remId = String(rem.card.id);
      if (consumedRemoteIds.has(remId)) continue;
      const remCall = String(rem.card.call_id || rem.card.id || "").trim();
      if (remCall !== callKey && remId !== callKey) continue;
      consumedRemoteIds.add(remId);
      return {
        kind: "card" as const,
        card: {
          ...rem.card,
          // Keep the provisional slot's visible metadata when remote is sparse.
          goal: rem.card.goal || it.card.goal,
          note: rem.card.note || it.card.note,
          kind: rem.card.kind || it.card.kind,
          call_id: rem.card.call_id || callKey,
        },
      };
    }
    return it;
  });
  // Insert remote cards the local feed never saw (reattach gap) using remote
  // turn chronology — never kind-only matching, never after final prose.
  const localIds = new Set(
    withSlots
      .filter((it) => it.kind === "card" && it.card.id)
      .map((it) => String((it as Extract<Item, { kind: "card" }>).card.id)),
  );
  // A local card that the remote knows by its id is not another remote card
  // with the same call id: some models give one call id to several calls.
  const localCallIds = new Set(
    withSlots
      .filter((it) => it.kind === "card" && !remoteByCardId.has(String(it.card.id)))
      .map((it) => String((it as Extract<Item, { kind: "card" }>).card.call_id || "").trim())
      .filter(Boolean),
  );
  for (let remIdx = 0; remIdx < remote.length; remIdx++) {
    const it = remote[remIdx];
    if (it.kind !== "card" || !it.card.id) continue;
    const remId = String(it.card.id);
    const remCall = String(it.card.call_id || "").trim();
    if (consumedRemoteIds.has(remId) || localIds.has(remId)) continue;
    if (remCall && localCallIds.has(remCall)) continue;
    const insertAt = insertIndexForRemoteCard(withSlots, remote, remIdx);
    withSlots.splice(insertAt, 0, it);
    localIds.add(remId);
  }

  // Prefer-local keeps extra tool cards, but remote swarm_result / swarm_pending
  // rows remain authoritative by stable identity (job_id / normalized job ids).
  const remoteResultsById = new Map<string, SwarmResultItem>();
  for (const it of remote) {
    if (it.kind === "swarm_result" && it.job_id) {
      remoteResultsById.set(String(it.job_id), it);
    }
  }
  const withResults = withSlots.map((it) => {
    if (it.kind !== "swarm_result" || !it.job_id) return it;
    const rem = remoteResultsById.get(String(it.job_id));
    if (!rem) return it;
    return mergeSwarmResultReuse(it, rem);
  });
  const localResultIds = new Set(
    withResults
      .filter((it): it is SwarmResultItem => it.kind === "swarm_result" && !!it.job_id)
      .map((it) => String(it.job_id)),
  );
  for (const rem of remote) {
    if (rem.kind !== "swarm_result" || !rem.job_id) continue;
    const id = String(rem.job_id);
    if (localResultIds.has(id)) continue;
    withResults.push(rem);
    localResultIds.add(id);
  }

  type SwarmPendingRow = Extract<Item, { kind: "swarm_pending" }>;
  const remotePendingByKey = new Map<string, SwarmPendingRow>();
  for (const it of remote) {
    if (it.kind !== "swarm_pending") continue;
    const key = swarmPendingIdentityKey(it.job_ids);
    if (key) remotePendingByKey.set(key, it);
  }
  const withPending = withResults.map((it) => {
    if (it.kind !== "swarm_pending") return it;
    const key = swarmPendingIdentityKey(it.job_ids);
    if (!key) return it;
    const rem = remotePendingByKey.get(key);
    if (!rem) return it;
    const merged = mergeSwarmPendingItems(it, rem);
    // Both live: the server's running / waiting is authoritative.
    return isSwarmPendingTerminal(merged) ? merged : { ...merged, status: swarmPendingStatusOf(rem) };
  });
  const localPendingKeys = new Set<string>();
  for (const it of withPending) {
    if (it.kind !== "swarm_pending") continue;
    const key = swarmPendingIdentityKey(it.job_ids);
    if (key) localPendingKeys.add(key);
  }
  for (const rem of remote) {
    if (rem.kind !== "swarm_pending") continue;
    const key = swarmPendingIdentityKey(rem.job_ids);
    if (!key || localPendingKeys.has(key)) continue;
    withPending.push(rem);
    localPendingKeys.add(key);
  }

  const withApprovals = [...withPending];
  for (const rem of remote) {
    if (rem.kind !== "command_approval") continue;
    const index = withApprovals.findIndex((it) => it.kind === "command_approval"
      && it.commandHash === rem.commandHash);
    if (index < 0) withApprovals.push(rem);
    else {
      const previous = withApprovals[index];
      if (previous.kind === "command_approval"
        && (previous.approvalId !== rem.approvalId || previous.status === "pending")) {
        withApprovals[index] = rem;
      }
    }
  }
  // Harden against poll/SSE interleave leaving duplicate tool-call ids in local.
  return dedupeDisplayItems(appendMissingPendingApprovals(withApprovals, local));
}

/** Bound path/id lists so fingerprints stay cheap and order-stable. */
function fingerprintPathList(paths: readonly string[] | undefined, limit = 8): string {
  if (!Array.isArray(paths) || paths.length === 0) return "";
  return [...paths].map(String).sort().slice(0, limit).join(",");
}

/** Cheap content fingerprint so busy-poll refresh can skip identical payloads. */
export function transcriptFingerprint(items: Item[]): string {
  let fp = `n=${items.length}`;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    if (it.kind === "msg") {
      fp += `|m:${it.msg.role}:${it.msg.text.length}:${it.msg.streaming ? 1 : 0}`;
    } else if (it.kind === "card") {
      const r = it.card.result;
      fp += `|c:${it.card.id}:${it.card.running ? 1 : 0}:${r ? 1 : 0}`;
    } else if (it.kind === "swarm_result") {
      // Include every reuse/correction field merge+hydrate must paint so a
      // validation_fingerprint-only clear (or error/reason update) cannot be
      // skipped by busy-poll / reattach fingerprint equality.
      const paths = fingerprintPathList(it.invalidated_paths);
      const files = fingerprintPathList(it.files);
      const criteria = Array.isArray(it.acceptance_criteria)
        ? it.acceptance_criteria.join("\u001f")
        : "";
      fp += `|s:${it.job_id}:${it.applied ? 1 : 0}:${it.held_for_review ? 1 : 0}:${it.analysis_ok ? 1 : 0}:${it.reuse_status || ""}:${it.source_job_id || ""}:${it.reuse_reason || ""}:${it.validation_fingerprint || ""}:${it.environment_fingerprint || ""}:${it.error || ""}:${files}:${paths}:${criteria}`;
    } else if (it.kind === "pending_review") {
      fp += `|pr:${it.id}:${(it.summary || "").length}`;
    } else if (it.kind === "session_note") {
      fp += `|sn:${it.child_id}:${it.ts}:${it.status}`;
    } else if (it.kind === "swarm_pending") {
      // Remote running→terminal (and terminal_job_ids union) must change the
      // fingerprint so prefer-local merge paints the settled pill.
      const status = swarmPendingStatusOf(it);
      const ids = normalizeSwarmJobIds(it.job_ids || []).slice(0, 16).join(",");
      const terminals = normalizeSwarmJobIds(it.terminal_job_ids || []).slice(0, 16).join(",");
      fp += `|sp:${ids}:${status}:${status === "running" ? 1 : 0}:${terminals}`;
    } else if (it.kind === "command_approval") {
      fp += `|ca:${it.commandHash}:${it.approvalId || ""}:${it.actionId || ""}:${it.status}`;
    } else if (it.kind === "secret_request") {
      fp += `|sr:${it.connector}:${it.field}:${it.status}`;
    } else if (it.kind === "thinking") {
      fp += `|t:${(it.text || "").length}:${(it as { streaming?: boolean }).streaming ? 1 : 0}`;
    } else if (it.kind === "tool_prep") {
      fp += `|p:${String((it as { name?: string }).name || "")}`;
    } else if (it.kind === "turn_terminal") {
      fp += `|tt:${it.id || ""}:${it.cause}:${it.state}:${(it.text || "").length}`;
    } else {
      fp += `|o:${it.kind}`;
    }
  }
  return fp;
}
