import type {
  Card,
  CommandApprovalItem,
  CompactionItem,
  Item,
  Msg,
  SwarmPendingItem,
  SwarmPendingStatus,
} from "../TranscriptList";
import type { AutoBudgetSnapshot } from "../../lib/autoReceipts";
import {
  finalizeStreamingThinking,
  isTrivialAssistantCrumb,
  upsertStreamingThinking,
} from "./thinkingToolPrep";
import {
  findStreamingBubbleIdx,
  sealedAssistantCoversDelta,
} from "./streamBubbles";
import {
  deduplicateConsecutiveAssistantMessages,
  mergeSwarmResultReuse,
} from "./transcriptItems";
import {
  findCanonicalSwarmPendingIndex,
  isSwarmPendingTerminal,
  mergeSwarmPendingReplay,
  normalizeSwarmJobIds,
  swarmPendingStatusOf,
  swarmPendingStatusRank,
} from "./swarmPendingIdentity";
import { localSwarmJobId } from "../../lib/localJobMetadata";
import {
  boundActionField,
  isTerminalJobStatus,
  MAX_ACTION_ERROR_CHARS,
  MAX_ACTION_GOAL_CHARS,
  MAX_ACTION_NOTE_CHARS,
  MAX_ACTION_ID_CHARS,
  MAX_ACTION_KIND_CHARS,
  MAX_JOB_ACTIONS,
  monotonicNestedActionStatus,
  normalizeNestedActionStatus,
} from "./nestedActionBounds";
import { normalizeToolKind } from "../../lib/turnProgress";
import { sessionNoteKey, type SessionNoteItem } from "./SessionNoteRow";
import { CAUSE_PROVIDER_EOF, suppressUnspecifiedDirtyFinish } from "../../lib/turnTerminal";
import { hasLayoutMarks } from "../../lib/quotedInput";

export {
  boundActionField,
  isTerminalJobStatus,
  MAX_ACTION_ERROR_CHARS,
  MAX_ACTION_GOAL_CHARS,
  MAX_ACTION_NOTE_CHARS,
  MAX_ACTION_ID_CHARS,
  MAX_ACTION_KIND_CHARS,
  MAX_JOB_ACTIONS,
  monotonicNestedActionStatus,
  normalizeNestedActionStatus,
} from "./nestedActionBounds";

/**
 * Close every open pilot/reasoning surface before a new phase or turn terminal
 * (assistant_done, Stop, action_start prep). Later events may only APPEND.
 * Unlike finalizeOpenPilotBubble alone — which stops at tool-card fences so
 * later deltas open a post-card bubble — this clears streaming chrome even when
 * swarm pills or cards trail the bubble. Worker-stream previews are left alone
 * (ephemeral; action_result drops them).
 */
export function sealOpenStreamSurfaces(items: Item[]): Item[] {
  const withThinking = finalizeStreamingThinking(dropWorkerStreamBubbles(items));
  let changed = false;
  const next: Item[] = [];
  for (const it of withThinking) {
    if (
      it.kind === "msg"
      && it.msg.role === "assistant"
      && it.msg.streaming
      && !it.msg.workerStream
    ) {
      changed = true;
      // Drop empty / markdown-punctuation crumbs — same as finalizeOpenPilotBubble.
      if (isTrivialAssistantCrumb(it.msg.text || "")) continue;
      next.push({ kind: "msg", msg: { ...it.msg, streaming: false } });
      continue;
    }
    next.push(it);
  }
  // Seal in place only — never reorder. Live streaming is append-only;
  // hoistCardsBeforeTrailingFinals is hydrate/end-of-turn cleanup only.
  // Dedupe after seal so a leftover streaming:true + sealed finale (or two
  // newly sealed copies of the same answer) collapse in the live feed the
  // same way hydrate does after reload.
  return deduplicateConsecutiveAssistantMessages(changed ? next : withThinking);
}

export function swarmPendingStatus(item: SwarmPendingItem): SwarmPendingStatus {
  return swarmPendingStatusOf(item);
}

/** Operator-honest terminal outcome for a swarm/implement result row. */
export type SwarmResultOutcome =
  | "applied"
  | "held_for_review"
  | "analysis_ok"
  | "failed";

/**
 * Classify a swarm_result payload for badges / pending-pill terminalization.
 * held_for_review and analysis_ok are successful non-applies — never paint them
 * as "swarm failed" just because applied=false.
 */
export function swarmResultOutcome(resObj: {
  applied?: boolean;
  error?: string | null;
  held_for_review?: boolean;
  analysis_ok?: boolean;
}): SwarmResultOutcome {
  if (resObj.error) return "failed";
  if (resObj.held_for_review) return "held_for_review";
  if (resObj.analysis_ok) return "analysis_ok";
  if (resObj.applied === false) return "failed";
  return "applied";
}

function swarmResultLooksFailed(resObj: {
  applied?: boolean;
  error?: string | null;
  held_for_review?: boolean;
  analysis_ok?: boolean;
}): boolean {
  return swarmResultOutcome(resObj) === "failed";
}

function withPendingTerminal(
  item: SwarmPendingItem,
  status: SwarmPendingStatus,
  terminalJobIds: string[],
): SwarmPendingItem {
  return {
    ...item,
    status,
    resolved: true,
    terminal_job_ids: terminalJobIds,
  };
}

/** Patch a tool card by id (investigation / action_result path). */
export function patchCardInItems(
  items: Item[],
  id: string,
  patch: Partial<Card>,
): Item[] {
  return items.map((it) => {
    if (it.kind === "card" && it.card.id === id) {
      return { kind: "card", card: { ...it.card, ...patch } };
    }
    return it;
  });
}

/**
 * Update-or-insert a durable investigation card from action_result.
 * Ring-miss / reload can deliver a result without a prior action_start; still
 * paint a card when kind/goal/status/duration/error are present.
 */
/**
 * Action-result bodies may carry durable command/batch fields (terminal_receipt)
 * that are not yet on the narrow Card.result display type. Keep the fence
 * helpers open to that wire shape without widening TranscriptList Card.
 */
export type ActionResultBody = {
  job_id?: string | null;
  status?: string | null;
  error?: string | null;
  terminal_receipt?: unknown;
  [key: string]: unknown;
} | null | undefined;

/**
 * Wave 4: pending/registered/running receipts may upgrade to a later terminal
 * body. Settled terminal results (first durable outcome) must not be overwritten
 * by duplicate SSE frames or late worker callbacks.
 */
export function isUpgradeableActionResult(result: ActionResultBody): boolean {
  if (result == null || typeof result !== "object") return false;
  const status = String(result.status || "").trim().toLowerCase();
  if (status === "pending" || status === "registered" || status === "running") {
    return true;
  }
  // Settled / terminal bodies (including explicit terminal_receipt) are not upgradeable.
  return false;
}

export function isDurableTerminalActionResult(result: ActionResultBody): boolean {
  if (result == null || typeof result !== "object") return false;
  if (isUpgradeableActionResult(result)) return false;
  // Command-job / batch receipts: first terminal_receipt wins.
  if (result.terminal_receipt) return true;
  const status = String(result.status || "").trim().toLowerCase();
  if (
    status === "ok"
    || status === "completed"
    || status === "failed"
    || status === "cancelled"
    || status === "canceled"
    || status === "timeout"
    || status === "truncated"
    || status === "error"
    || status === "success"
  ) {
    return true;
  }
  // Background command cards stamp job_id even before terminal_receipt lands;
  // once non-pending, treat as durable so late/duplicate frames cannot reopen.
  if (result.job_id && status !== "") {
    return true;
  }
  if (result.error) return true;
  // Classic read/search cards without an explicit status keep prior merge
  // behavior (allow a richer late body) — Wave 4 fences target command jobs.
  return false;
}

export function applyActionResultCard(
  items: Item[],
  d: {
    id?: string;
    kind?: string;
    goal?: string;
    goals?: string[];
    cwd?: string | null;
    call_id?: string;
    error?: string;
    duration_ms?: number;
    status?: string;
    message?: string;
    job_id?: string;
    num?: number;
    types?: string[];
    adapter?: string;
    artifacts?: { type: string; headline: string }[];
    chars?: number;
    auth_failure?: string;
    /** Wire may send a number or numeric string. */
    exit_code?: number | string;
    output?: string;
    command?: string;
    spill_uri?: string;
    output_spilled?: boolean;
    output_chars?: number;
    output_preview?: string;
    [key: string]: unknown;
  },
): Item[] {
  const id = String(d.id || "").trim();
  const callId = d.call_id ? String(d.call_id).trim() : "";
  if (!id && !callId) return items;
  const sealed = finalizeStreamingBubbleOnActionResult(items);
  // The action id is unique per session, so it wins wherever the card is (a
  // background job can settle a card from an earlier turn). Providers reuse
  // call ids across turns, so a call-id match only counts in the current turn.
  const byId = id ? sealed.findIndex((it) => it.kind === "card" && it.card.id === id) : -1;
  const turnStart = sealed.findLastIndex((it) => it.kind === "msg" && it.msg.role === "user") + 1;
  const matchIdx = byId >= 0 || !callId ? byId : sealed.findIndex((it, i) => (
    i >= turnStart
    && it.kind === "card"
    && (it.card.call_id === callId || it.card.id === callId || it.card.id === `tool-prep:${callId}`)
  ));
  const outcome: TerminalJobOutcome = d.error
    || String(d.status || "").toLowerCase() === "failed"
    ? "failed"
    : String(d.status || "").toLowerCase() === "cancelled"
      || String(d.status || "").toLowerCase() === "canceled"
      ? "cancelled"
      : "complete";
  if (matchIdx >= 0) {
    const prev = sealed[matchIdx];
    if (prev.kind !== "card") return sealed;
    // First durable terminal wins — duplicate/late frames settle nested rows
    // only and must not reopen or overwrite the stored receipt.
    if (
      !prev.card.running
      && prev.card.result != null
      && isDurableTerminalActionResult(prev.card.result)
      && !isUpgradeableActionResult(prev.card.result)
    ) {
      const settledActions = settleNestedRunning(prev.card.actions, outcome);
      if (settledActions === prev.card.actions) return sealed;
      return sealed.map((it, i) => {
        if (i !== matchIdx || it.kind !== "card") return it;
        return {
          kind: "card" as const,
          card: { ...it.card, running: false, actions: settledActions },
        };
      });
    }
    const settledActions = settleNestedRunning(prev.card.actions, outcome);
    return sealed.map((it, i) => {
      if (i !== matchIdx || it.kind !== "card") return it;
      return {
        kind: "card" as const,
        card: {
          ...it.card,
          running: false,
          open: it.card.open,
          result: d as Card["result"],
          ...(d.kind ? { kind: String(d.kind) } : {}),
          ...(d.goal != null && String(d.goal).trim() ? { goal: String(d.goal) } : {}),
          ...(Array.isArray(d.goals) ? { goals: d.goals.map(String) } : {}),
          ...(callId || it.card.call_id
            ? { call_id: callId || it.card.call_id }
            : {}),
          ...(settledActions !== it.card.actions ? { actions: settledActions } : {}),
        },
      };
    });
  }
  const kind = String(d.kind || "").trim();
  const goal = String(d.goal || "").trim();
  const hasBody =
    Boolean(kind || goal || d.error || d.duration_ms != null || d.status || d.message || d.job_id);
  if (!hasBody) return sealed;
  return [
    ...sealed,
    {
      kind: "card" as const,
      card: {
        id: id || callId,
        goal: goal || (Array.isArray(d.goals) ? d.goals.map(String).join(", ") : ""),
        cwd: d.cwd ?? null,
        kind: kind || undefined,
        call_id: callId || undefined,
        goals: Array.isArray(d.goals) ? d.goals.map(String) : undefined,
        running: false,
        open: false,
        result: d as Card["result"],
      },
    },
  ];
}

export type TerminalJobOutcome = "complete" | "failed" | "cancelled";

function cardMatchesJobId(card: Card, jobId: string): boolean {
  const raw = String(card.result?.job_id || "").trim();
  if (!raw || !jobId) return false;
  if (raw === jobId) return true;
  return raw.split(",").map((p) => p.trim()).filter(Boolean).includes(jobId);
}

function settleNestedRunning(
  actions: NonNullable<Card["actions"]> | undefined,
  outcome: TerminalJobOutcome,
): NonNullable<Card["actions"]> | undefined {
  if (!actions || actions.length === 0) return actions;
  const nextStatus: "complete" | "failed" =
    outcome === "complete" ? "complete" : "failed";
  const err =
    outcome === "cancelled"
      ? "cancelled"
      : outcome === "failed"
        ? "failed"
        : "";
  let changed = false;
  const next = actions.map((row) => {
    if (row.status !== "running") return row;
    changed = true;
    return {
      ...row,
      status: nextStatus,
      error: row.error || err,
    };
  });
  return changed ? next : actions;
}

/**
 * Idempotent scoped terminal reconciler: only cards whose result.job_id matches
 * (including comma-separated run_parallel child ids) clear card.running and
 * settle nested running rows. Unrelated live jobs/cards stay untouched.
 */
export function reconcileTerminalJobCards(
  items: Item[],
  jobId: string,
  outcome: TerminalJobOutcome = "complete",
): Item[] {
  const jid = String(jobId || "").trim();
  if (!jid) return items;
  let changed = false;
  const next = items.map((it) => {
    if (it.kind !== "card") return it;
    if (!cardMatchesJobId(it.card, jid)) return it;
    const settledActions = settleNestedRunning(it.card.actions, outcome);
    const actionsChanged = settledActions !== it.card.actions;
    if (!it.card.running && !actionsChanged) return it;
    changed = true;
    return {
      kind: "card" as const,
      card: {
        ...it.card,
        running: false,
        ...(actionsChanged ? { actions: settledActions } : {}),
      },
    };
  });
  return changed ? next : items;
}

export function terminalOutcomeFromSwarmResult(resObj: {
  applied?: boolean;
  error?: string | null;
  held_for_review?: boolean;
  analysis_ok?: boolean;
}): TerminalJobOutcome {
  return swarmResultLooksFailed(resObj) ? "failed" : "complete";
}

export function terminalOutcomeFromJobStatus(
  status: string | undefined | null,
): TerminalJobOutcome {
  const s = String(status || "").trim().toLowerCase();
  if (s === "cancelled" || s === "canceled" || s === "interrupted") return "cancelled";
  // A step that still ran when its job ended this way did not finish.
  if (["failed", "error", "timeout", "timed_out", "stalled", "degraded", "partial", "truncated"].includes(s)) return "failed";
  return "complete";
}

/**
 * At assistant_done / turn boundary: settle orphan result:null and tool-prep
 * cards only when they are not owned by a still-live job id. Never globally
 * clear real background workers.
 *
 * Also clears stale ``running`` when a result body already landed (the common
 * "spinner forever on Read/Search" case) and settles nested rows once the
 * parent is no longer live.
 */
export function reconcileOrphanInvestigationCards(
  items: Item[],
  liveJobIds: ReadonlySet<string> | readonly string[],
): Item[] {
  const live = liveJobIds instanceof Set ? liveJobIds : new Set(liveJobIds);
  let changed = false;
  const next: Item[] = [];
  for (const it of items) {
    if (it.kind === "tool_prep") {
      changed = true;
      continue;
    }
    if (it.kind !== "card") {
      next.push(it);
      continue;
    }
    const card = it.card;
    const jobId = String(card.result?.job_id || "").trim();
    const parts = jobId
      ? jobId.split(",").map((p) => p.trim()).filter(Boolean)
      : [];
    if (parts.some((p) => live.has(p))) {
      next.push(it);
      continue;
    }

    const nestedRunning = (card.actions || []).some((a) => a.status === "running");
    const hasResult = Boolean(card.result);
    const isPrep =
      typeof card.id === "string" && card.id.startsWith("tool-prep:");
    const orphanPending = card.running && !hasResult && !jobId;
    const hasTerminalReceipt = Boolean(
      card.result
      && typeof card.result === "object"
      && (card.result as { terminal_receipt?: unknown }).terminal_receipt,
    );
    // Non-dispatch cards (no job_id) settle once any result body lands.
    // Dispatch cards settle on durable terminal statuses / receipts only.
    const resultTerminal =
      !jobId
      || hasTerminalReceipt
      || isTerminalJobStatus(card.result?.status);

    // Provisional tool_prep shells (especially name-only Codex hints like
    // tool-prep:run_command) are not real dispatches. Drop anonymous ones and
    // soft-complete call_id-bearing prep — never invent red "missing
    // action_result" for a hint that action_start already replaced.
    if (isPrep && !jobId && (!hasResult || orphanPending)) {
      changed = true;
      if (!card.call_id) {
        continue; // drop anonymous kind-keyed prep
      }
      next.push({
        kind: "card" as const,
        card: {
          ...card,
          running: false,
          actions: settleNestedRunning(card.actions, "complete"),
          result: card.result || { status: "complete" },
        },
      });
      continue;
    }

    // Result already present (read/search/… or terminal job ack) but parent
    // still flagged running — clear the stale spinner without inventing errors.
    // Leave non-terminal job acks alone when the tracker momentarily omits them.
    if (card.running && hasResult && resultTerminal) {
      changed = true;
      next.push({
        kind: "card" as const,
        card: {
          ...card,
          running: false,
          actions: nestedRunning
            ? settleNestedRunning(card.actions, "complete")
            : card.actions,
        },
      });
      continue;
    }

    // Nested-only stale after parent settled / never had a live job.
    if (!orphanPending) {
      if (nestedRunning && !jobId) {
        changed = true;
        next.push({
          kind: "card" as const,
          card: {
            ...card,
            actions: settleNestedRunning(card.actions, "complete"),
          },
        });
        continue;
      }
      next.push(it);
      continue;
    }
    if (!card.running && !nestedRunning) {
      next.push(it);
      continue;
    }
    changed = true;
    next.push({
      kind: "card" as const,
      card: {
        ...card,
        running: false,
        actions: settleNestedRunning(card.actions, "complete"),
        result: card.result || { status: "interrupted", error: "missing action_result" },
      },
    });
  }
  return changed ? next : items;
}

/** True when a late swarmLive / runners-busy poll still belongs to the active session. */
export function shouldApplySwarmLiveMerge(opts: {
  pollGen: number;
  currentGen: number;
  pollSessionId: string | null;
  cachedSessionId: string | null;
  activeSessionId: string | null;
}): boolean {
  const sid = opts.pollSessionId;
  if (!sid) return false;
  if (opts.pollGen !== opts.currentGen) return false;
  if (opts.cachedSessionId !== sid) return false;
  if (opts.activeSessionId !== sid) return false;
  return true;
}

export type SwarmLiveReloadJob = {
  id?: string;
  status?: string;
  actions?: unknown;
};

/**
 * Fold swarmLive jobs into items after sessionTranscript reload.
 *
 * Empty local-job snapshots are not proof that non-job tool cards are orphaned —
 * mid-turn reload can race chatEvents reattach. Orphan settlement belongs only
 * at authoritative turn terminals (assistant_done / error / Stop). Returns the
 * prior items unchanged when there is nothing authoritative to merge.
 */
export function foldSwarmLiveJobsAfterReload(
  prev: Item[],
  jobs: readonly SwarmLiveReloadJob[],
): Item[] {
  const list = Array.isArray(jobs) ? jobs : [];
  const hasActions = list.some(
    (j) => Array.isArray(j.actions) && j.actions.length > 0,
  );
  const hasTerminal = list.some((j) => isTerminalJobStatus(j?.status));
  if (!hasActions && !hasTerminal) {
    return prev;
  }
  return mergeJobActionsIntoItems(prev, list as Array<{
    id?: string;
    actions?: unknown;
    status?: string;
  }>);
}

function nestedRowsEqual(
  a: NonNullable<Card["actions"]>,
  b: NonNullable<Card["actions"]>,
): boolean {
  if (a.length !== b.length) return false;
  return a.every((p, i) =>
    p.action_id === b[i].action_id
    && p.status === b[i].status
    && p.kind === b[i].kind
    && (p.goal || "") === (b[i].goal || "")
    && (p.note || "") === (b[i].note || "")
    && (p.error || "") === (b[i].error || "")
    && (p.duration_ms ?? null) === (b[i].duration_ms ?? null)
    && (p.worker_id || "") === (b[i].worker_id || "")
  );
}

function prevRowsForWorker(
  prev: NonNullable<Card["actions"]>,
  workerId: string,
): NonNullable<Card["actions"]> {
  return prev.filter((row) =>
    row.worker_id === workerId
    || row.action_id.startsWith(`${workerId}:`)
  );
}

type NestedActionRow = NonNullable<Card["actions"]>[number];

/** Merge one live row onto a known row with harness-aligned status fencing. */
function mergeNestedActionRow(
  prev: NestedActionRow,
  incoming: NestedActionRow,
): NestedActionRow {
  const status = monotonicNestedActionStatus(prev.status, incoming.status);
  // Refused terminal→running (or failed→complete): keep the settled row intact.
  if (status === prev.status && status !== incoming.status) {
    return {
      ...prev,
      // Allow non-status enrichment that does not reopen the row.
      kind: incoming.kind || prev.kind,
      goal: incoming.goal || prev.goal,
      worker_id: incoming.worker_id || prev.worker_id,
      duration_ms: prev.duration_ms ?? incoming.duration_ms ?? null,
      error: prev.error || incoming.error || "",
    };
  }
  return {
    ...prev,
    ...incoming,
    status,
    kind: incoming.kind || prev.kind,
    goal: incoming.goal || prev.goal,
    worker_id: incoming.worker_id || prev.worker_id,
    duration_ms: incoming.duration_ms ?? prev.duration_ms ?? null,
    error: incoming.error || prev.error || "",
  };
}

/**
 * Per-action_id live merge: update known ids monotonically, append new ids,
 * and retain prev ids missing from a shorter/partial snapshot.
 */
function mergeNestedActionRows(
  prev: NonNullable<Card["actions"]>,
  incoming: NonNullable<Card["actions"]>,
): NonNullable<Card["actions"]> {
  if (!prev.length) return incoming.slice();
  if (!incoming.length) return prev.slice();
  const incomingById = new Map(incoming.map((row) => [row.action_id, row]));
  const seen = new Set<string>();
  const out: NonNullable<Card["actions"]> = [];
  for (const old of prev) {
    const neu = incomingById.get(old.action_id);
    if (neu) {
      seen.add(old.action_id);
      out.push(mergeNestedActionRow(old, neu));
    } else {
      out.push(old);
    }
  }
  for (const neu of incoming) {
    if (seen.has(neu.action_id)) continue;
    out.push(neu);
  }
  return out;
}

/** Merge sanitized local-job actions[] onto investigation cards by job_id. */
export function mergeJobActionsIntoItems(
  items: Item[],
  jobs: Array<{ id?: string; actions?: unknown; status?: string }>,
): Item[] {
  if (!jobs.length) return items;
  const byJob = new Map<string, NonNullable<Card["actions"]>>();
  const statusByJob = new Map<string, string>();
  for (const job of jobs) {
    const jid = String(job.id || "").trim();
    if (!jid) continue;
    if (job.status != null && String(job.status).trim()) {
      statusByJob.set(jid, String(job.status).trim().toLowerCase());
    }
    if (!Array.isArray(job.actions)) continue;
    const rows: NonNullable<Card["actions"]> = [];
    for (const raw of job.actions) {
      if (!raw || typeof raw !== "object") continue;
      const r = raw as Record<string, unknown>;
      const actionId = String(r.action_id || "").trim();
      if (!actionId) continue;
      rows.push({
        action_id: boundActionField(actionId, MAX_ACTION_ID_CHARS),
        kind: boundActionField(r.kind || "tool_call", MAX_ACTION_KIND_CHARS) || "tool_call",
        goal: boundActionField(r.goal || "", MAX_ACTION_GOAL_CHARS),
        ...(r.note ? { note: boundActionField(r.note, MAX_ACTION_NOTE_CHARS) } : {}),
        status: normalizeNestedActionStatus(r.status, r.error),
        duration_ms: typeof r.duration_ms === "number" ? r.duration_ms : null,
        error: r.error ? boundActionField(r.error, MAX_ACTION_ERROR_CHARS) : "",
        worker_id: jid,
      });
    }
    byJob.set(jid, rows);
  }
  if (byJob.size === 0 && statusByJob.size === 0) return items;
  let changed = false;
  let next = items.map((it) => {
    if (it.kind !== "card") return it;
    const jobId = String(it.card.result?.job_id || "").trim();
    if (!jobId) return it;
    const parts = jobId.split(",").map((p) => p.trim()).filter(Boolean);
    const prev = it.card.actions || [];
    let merged: NonNullable<Card["actions"]> = [];
    let sawSnapshot = false;

    if (parts.length <= 1) {
      const rows = byJob.get(jobId);
      if (rows) {
        sawSnapshot = true;
        merged = mergeNestedActionRows(prev, rows);
      } else if (!statusByJob.has(jobId)) {
        return it;
      } else {
        merged = prev;
      }
    } else {
      for (const part of parts) {
        const rows = byJob.get(part);
        if (rows) {
          sawSnapshot = true;
          const prefixed = rows.map((row) => ({
            ...row,
            action_id: row.action_id.startsWith(`${part}:`)
              ? row.action_id
              : `${part}:${row.action_id}`,
            worker_id: part,
          }));
          for (const row of mergeNestedActionRows(prevRowsForWorker(prev, part), prefixed)) {
            merged.push(row);
          }
        } else {
          // Partial live snapshot omitted this sibling — keep already-known rows.
          for (const row of prevRowsForWorker(prev, part)) {
            merged.push(row);
          }
        }
      }
      if (!sawSnapshot && !parts.some((p) => statusByJob.has(p))) {
        return it;
      }
    }

    if (merged.length > MAX_JOB_ACTIONS) {
      merged = merged.slice(-MAX_JOB_ACTIONS);
    }

    const terminalParts = parts.filter((p) => isTerminalJobStatus(statusByJob.get(p)));
    const allPartsTerminal =
      parts.length > 0 && parts.every((p) => isTerminalJobStatus(statusByJob.get(p)));
    // Single-id card: terminal when that job is terminal. Multi-id: only clear
    // parent running when every sibling is terminal; still settle nested rows
    // belonging to terminal parts.
    let actionsOut = merged;
    if (terminalParts.length > 0) {
      const outcomeFor = (workerId: string): TerminalJobOutcome =>
        terminalOutcomeFromJobStatus(statusByJob.get(workerId));
      actionsOut = merged.map((row) => {
        const wid = String(row.worker_id || "").trim();
        const owner =
          wid
          || parts.find((p) => row.action_id.startsWith(`${p}:`))
          || (parts.length === 1 ? parts[0] : "");
        if (!owner || !terminalParts.includes(owner)) return row;
        if (row.status !== "running") return row;
        const outcome = outcomeFor(owner);
        return {
          ...row,
          status: outcome === "complete" ? "complete" as const : "failed" as const,
          error: row.error || (
            outcome === "cancelled" ? "cancelled" : outcome === "failed" ? "failed" : ""
          ),
        };
      });
    }

    const clearRunning = allPartsTerminal
      || (parts.length <= 1 && isTerminalJobStatus(statusByJob.get(jobId)));
    const runningOut = clearRunning ? false : it.card.running;
    if (
      nestedRowsEqual(prev, actionsOut)
      && runningOut === it.card.running
      && (parts.length === 1 ? parts[0] : it.card.worker_id) === it.card.worker_id
    ) {
      return it;
    }
    changed = true;
    return {
      kind: "card" as const,
      card: {
        ...it.card,
        running: runningOut,
        actions: actionsOut,
        worker_id: parts.length === 1 ? parts[0] : it.card.worker_id,
      },
    };
  });

  // Status-only terminal jobs (no actions array in this snapshot) still need
  // scoped card.running / nested settle via the reconciler.
  for (const [jid, status] of statusByJob) {
    if (!isTerminalJobStatus(status)) continue;
    if (byJob.has(jid) && (byJob.get(jid) || []).length > 0) continue;
    // The map above settled a card with several jobs: one job that ends does not end the card.
    const reconciled = reconcileTerminalJobCards(next, jid, terminalOutcomeFromJobStatus(status))
      .map((it, i) => (it.kind === "card" && String(it.card.result?.job_id || "").includes(",") ? next[i] : it));
    if (reconciled.some((it, i) => it !== next[i])) {
      changed = true;
      next = reconciled;
    }
  }
  return changed ? next : items;
}

/** Deduped auth_failure banner (swarm_auth_failure or action_result fallback). */
export function appendAuthFailure(
  items: Item[],
  message: string,
  id?: string,
): Item[] {
  if (items.some((it) => it.kind === "auth_failure" && it.id === id)) {
    return items;
  }
  return [...items, { kind: "auth_failure" as const, message, id }];
}

export function appendCommandBlocked(
  items: Item[],
  d: { command?: string; category?: string; reason?: string; matched?: string },
): Item[] {
  return [
    ...items,
    {
      kind: "command_blocked" as const,
      command: d.command || "",
      category: d.category || "",
      reason: d.reason || "",
      matched: d.matched || "",
    },
  ];
}

const COMMAND_HASH_HEX = /^[0-9a-f]{64}$/;

export function appendCommandApproval(
  items: Item[],
  data: {
    id?: string;
    action_id?: string;
    approval_id?: string;
    approval_protocol?: number;
    command?: string;
    command_hash?: string;
    session_id?: string;
    workspace_root?: string;
    category?: string;
    reason?: string;
    matched?: string;
    suggested_amendment?: string;
  },
): Item[] {
  const commandHash = (data.command_hash || "").trim().toLowerCase();
  if (!COMMAND_HASH_HEX.test(commandHash)) return items;
  const approvalId = data.approval_protocol === 1 ? data.approval_id : undefined;
  const existing = items.findIndex((item) => item.kind === "command_approval"
    && item.commandHash === commandHash);
  const previous = items[existing];
  if (previous?.kind === "command_approval" && previous.approvalId === approvalId) return items;
  const suggestedAmendment = (data.suggested_amendment || "").trim();
  const card: CommandApprovalItem = {
    kind: "command_approval",
    id: approvalId || data.id || commandHash,
    actionId: data.action_id || data.id,
    approvalId,
    command: data.command || "",
    commandHash,
    sessionId: data.session_id || "",
    workspaceRoot: data.workspace_root || "",
    category: data.category || "",
    reason: data.reason || "",
    matched: data.matched || "",
    ...(suggestedAmendment ? { suggestedAmendment } : {}),
    status: "pending",
  };
  if (existing < 0) return [...items, card];
  return items.map((item, index) => index === existing ? card : item);
}

export function sameCommandApproval(item: Item, expected: CommandApprovalItem): boolean {
  return item.kind === "command_approval"
    && !!expected.approvalId && !!expected.actionId
    && item.approvalId === expected.approvalId && item.actionId === expected.actionId
    && item.commandHash === expected.commandHash && item.sessionId === expected.sessionId
    && item.workspaceRoot === expected.workspaceRoot;
}

export function updateCommandApproval(
  items: Item[],
  expected: CommandApprovalItem,
  patch: Pick<Partial<CommandApprovalItem>, "status" | "error" | "refreshRequired">,
): Item[] {
  return items.map((item) => (
    item.kind === "command_approval" && sameCommandApproval(item, expected)
      ? { ...item, ...patch }
      : item
  ));
}

export function appendCodegraphContext(
  items: Item[],
  symbols: number,
  query: string,
): Item[] {
  return [...items, { kind: "codegraph_context" as const, symbols, query }];
}

export const VAULT_CITE_CHIP_LABEL = "from compacted history";

export function vaultCiteChipLabel(): string {
  return VAULT_CITE_CHIP_LABEL;
}

export function appendVaultCite(
  items: Item[],
  route: string,
  snippets: string[],
  query?: string,
): Item[] {
  const cleaned = (snippets || []).map((s) => String(s || "").trim()).filter(Boolean);
  if (!cleaned.length) return items;
  const q = String(query || "").trim();
  return [
    ...items,
    {
      kind: "vault_cite" as const,
      route: String(route || ""),
      snippets: cleaned,
      ...(q ? { query: q } : {}),
    },
  ];
}

/** Operator-facing label for an aborted compaction SSE (never a success row). */
export function compactionAbortLabel(message?: string | null, reason?: string | null): string {
  const msg = String(message || "").trim();
  if (msg) return msg;
  const r = String(reason || "").trim();
  if (r) return `Context compaction aborted (${r})`;
  return "Context compaction aborted";
}

/** Operator-facing label for a successful compaction SSE. */
export function compactionSuccessLabel(it?: Pick<CompactionItem, "aged_results" | "mode">): string {
  const aged = it?.aged_results ?? 0;
  if (aged > 0) return `Aged ${aged} old tool result${aged === 1 ? "" : "s"}`;
  // A cold-cache aging pass that only blanked earlier-turn reasoning.
  if (it?.mode === "tool_result_aging") return "Trimmed earlier reasoning";
  return "Context compacted";
}

function optionalStringList(value?: string[] | null): string[] | undefined {
  if (!Array.isArray(value) || value.length === 0) return undefined;
  return value.map((item) => String(item));
}

export function compactionKeptDroppedLine(
  kept?: string[] | null,
  dropped?: string[] | null,
): string | undefined {
  const keptN = Array.isArray(kept) ? kept.length : 0;
  const droppedN = Array.isArray(dropped) ? dropped.length : 0;
  if (!keptN && !droppedN) return undefined;
  return `kept ${keptN} · dropped ${droppedN}`;
}

export type CompactionAppendOpts = {
  aborted?: boolean;
  reason?: string | null;
  message?: string | null;
  mode?: "extractive" | "llm" | "tool_result_aging" | string | null;
  aged_results?: number | null;
  kept?: string[] | null;
  dropped?: string[] | null;
  handles?: string[] | null;
  story?: string[] | null;
};

export function appendCompaction(
  items: Item[],
  beforeTokens: number,
  afterTokens: number,
  opts?: CompactionAppendOpts,
): Item[] {
  const aborted = Boolean(opts?.aborted);
  const modeRaw = String(opts?.mode || "").trim();
  const mode = modeRaw === "extractive" || modeRaw === "llm" || modeRaw === "tool_result_aging"
    ? modeRaw
    : undefined;
  const agedRaw = Number(opts?.aged_results);
  const agedResults = mode === "tool_result_aging" && agedRaw > 0 ? Math.floor(agedRaw) : undefined;
  const reason = String(opts?.reason || "").trim() || undefined;
  const message = aborted
    ? compactionAbortLabel(opts?.message, opts?.reason)
    : (String(opts?.message || "").trim() || undefined);
  const kept = optionalStringList(opts?.kept);
  const dropped = optionalStringList(opts?.dropped);
  const handles = optionalStringList(opts?.handles);
  const story = optionalStringList(opts?.story);
  return [
    ...items,
    {
      kind: "compaction" as const,
      before_tokens: beforeTokens,
      after_tokens: afterTokens,
      ...(aborted ? { aborted: true as const } : {}),
      ...(reason ? { reason } : {}),
      ...(message ? { message } : {}),
      ...(mode ? { mode } : {}),
      ...(agedResults ? { aged_results: agedResults } : {}),
      ...(kept ? { kept } : {}),
      ...(dropped ? { dropped } : {}),
      ...(handles ? { handles } : {}),
      ...(story ? { story } : {}),
    },
  ];
}

/** Truncate wait/notice hints for the composer footer (72 → "70…"). */
export function truncateWaitHint(message: string): string | null {
  const msg = String(message || "").trim();
  if (!msg) return null;
  return msg.length > 72 ? `${msg.slice(0, 70)}…` : msg;
}

/** User-visible notice kinds that paint in the composer wait-hint chrome. */
export function noticeShowsWaitHint(kind?: string | null): boolean {
  return !kind || kind === "wait" || kind === "stagnation" || kind === "resume_cap";
}

/** Stop-boundary honesty notices that must land as durable transcript rows. */
export function noticeIsStopHonesty(reason?: string | null): boolean {
  return reason === "owned_command_orphan" || reason === "steer_dropped";
}

/** User-visible honesty rows: Stop only. Unverified land is not an apology. */
export function noticeIsHonestyTranscript(reason?: string | null): boolean {
  return noticeIsStopHonesty(reason);
}

/** Append a Stop honesty assistant row when the message text is non-empty. */
export function appendStopHonestyNotice(
  items: Item[],
  message?: string | null,
): Item[] {
  const text = String(message || "").trim();
  if (!text) return items;
  if (
    items.some(
      (it) => it.kind === "msg" && it.msg?.role === "assistant" && it.msg?.text === text,
    )
  ) {
    return items;
  }
  return [...items, { kind: "msg", msg: { role: "assistant", text } }];
}

/** Whether a thinking SSE frame should paint (live delta vs post-answer dump). */
export function shouldPaintThinking(d: {
  text?: unknown;
  delta?: unknown;
}): { painting: boolean; chunk: string } {
  const chunk = String(d.text || "");
  const painting = Boolean(d.delta) ? Boolean(chunk) : Boolean(chunk.trim());
  return { painting, chunk };
}

/** Ensure an open pilot streaming bubble exists (message_delta path). */
export function ensureAssistantStreamingBubble(
  items: Item[],
  opts?: { isPlan?: boolean; streamId?: string; channel?: string; chunk?: string },
): Item[] {
  const streamId = (opts?.streamId || "").trim();
  // Identity-bearing deltas must NOT seal thinking — dual-channel Sol keeps
  // progress + reasoning open together until an explicit lifecycle barrier.
  const base = streamId ? items : finalizeStreamingThinking(items);
  // Never reuse an open worker preview as the pilot message_delta target.
  if (
    findStreamingBubbleIdx(base, {
      streamId: streamId || undefined,
      excludeWorkerStream: true,
    }) >= 0
  ) {
    return base;
  }
  // Late message_delta after stream_item_done: findStreamingBubbleIdx only
  // matches streaming:true, so a sealed finale would otherwise mint an empty
  // open bubble that absorbOpenPilotDelta then fills — a live duplicate.
  const chunk = (opts?.chunk || "").trim();
  if (chunk && sealedAssistantCoversDelta(base, chunk)) {
    return base;
  }
  return [
    ...base,
    {
      kind: "msg",
      msg: {
        role: "assistant",
        text: "",
        streaming: true,
        isPlan: opts?.isPlan,
        ...(streamId ? { stream_id: streamId } : {}),
        ...(opts?.channel ? { channel: opts.channel } : {}),
      },
    },
  ];
}

/** Drop ephemeral workerStream previews (one or many parallel workers). */
export function dropWorkerStreamBubbles(items: Item[]): Item[] {
  const next = items.filter((it) => !(
    it.kind === "msg"
    && it.msg.role === "assistant"
    && it.msg.workerStream
  ));
  return next.length === items.length ? items : next;
}

/** Drop trailing ephemeral workerStream previews (one or many parallel workers). */
function dropTrailingWorkerStreamBubbles(items: Item[]): Item[] {
  let end = items.length;
  while (end > 0) {
    const it = items[end - 1];
    if (
      it.kind === "msg"
      && it.msg.role === "assistant"
      && it.msg.workerStream
    ) {
      end -= 1;
      continue;
    }
    break;
  }
  return end === items.length ? items : items.slice(0, end);
}

/**
 * Ensure a workerStream preview bubble exists for this worker. Never merges
 * into the pilot bubble; reuses only an open workerStream msg with matching
 * worker_id affinity (untagged legacy bubbles match until stamped).
 */
export function ensureWorkerStreamingBubble(
  items: Item[],
  opts?: { isPlan?: boolean; workerId?: string },
): Item[] {
  const workerId = (opts?.workerId || "").trim();
  const idx = findStreamingBubbleIdx(items, {
    workerStreamOnly: true,
    workerId: workerId || undefined,
  });
  if (idx >= 0) {
    const bubble = items[idx] as { kind: "msg"; msg: Msg };
    if (workerId && !(bubble.msg.worker_id || "").trim()) {
      const updated = [...items];
      updated[idx] = {
        kind: "msg",
        msg: { ...bubble.msg, worker_id: workerId },
      };
      return updated;
    }
    return items;
  }
  return [
    ...items,
    {
      kind: "msg",
      msg: {
        role: "assistant",
        text: "",
        streaming: true,
        workerStream: true,
        isPlan: opts?.isPlan,
        ...(workerId ? { worker_id: workerId } : {}),
      },
    },
  ];
}

/** Finalize pilot `message` event into transcript items. */
export function finalizePilotMessage(
  items: Item[],
  text: string | undefined,
  opts?: { isPlan?: boolean; streamed?: boolean; ts?: number },
): Item[] {
  // The time the server saved the row: a sealed turn's Worked for ends there.
  const stamped = (msg: Msg): Msg => (opts?.ts != null ? { ...msg, ts: opts.ts } : msg);
  // Drop trailing worker-stream previews before finalizing the pilot's own text.
  const p = finalizeStreamingThinking(dropTrailingWorkerStreamBubbles(items));
  const streamIdx = findStreamingBubbleIdx(p, { excludeWorkerStream: true });
  if (streamIdx >= 0) {
    const lastMsg = p[streamIdx] as Extract<Item, { kind: "msg" }>;
    const finalText = text || lastMsg.msg.text || "";
    // Drop empty / markdown-marker finals so they cannot fence later reasoning.
    if (isTrivialAssistantCrumb(finalText)) {
      return [
        ...p.slice(0, streamIdx),
        ...p.slice(streamIdx + 1),
      ];
    }
    const updatedItems = [...p];
    updatedItems[streamIdx] = {
      kind: "msg",
      msg: stamped({ ...lastMsg.msg, text: finalText, streaming: false }),
    };
    return deduplicateConsecutiveAssistantMessages(updatedItems);
  }
  if (!text) return p;
  // Standalone final with only markdown markers — omit entirely.
  if (isTrivialAssistantCrumb(text)) return p;
  const incoming = text.trim();
  if (!incoming) return p;

  // Idempotent finals: exact identity always no-ops. A streamed final OWNS the
  // trailing sealed bubble (the backend's `done` seals it via stream_item_done
  // before `message` lands): replace its text with the authoritative cleaned
  // final whenever nothing (card/tool/thinking/msg) follows it — never rewrite
  // a pre-tool bubble above a later card (that reorders narration).
  for (let j = p.length - 1; j >= 0; j--) {
    const it = p[j];
    if (it.kind === "msg" && it.msg.role === "user") break;
    if (it.kind !== "msg" || it.msg.role !== "assistant") continue;
    if (it.msg.streaming || it.msg.workerStream) continue;
    const prior = (it.msg.text || "").trim();
    if (!prior) continue;
    if (prior === incoming) {
      if (opts?.ts == null || it.msg.ts != null) return p;
      const updated = [...p];
      updated[j] = { kind: "msg", msg: stamped(it.msg) };
      return updated;
    }

    if (!opts?.streamed) continue;
    const hasLaterSurface = p.slice(j + 1).some((later) => (
      later.kind === "card"
      || later.kind === "tool_prep"
      || later.kind === "thinking"
      || (
        later.kind === "msg"
        && later.msg.role === "assistant"
      )
    ));
    // Card (or any later surface) after this bubble → append a new answer.
    if (hasLaterSurface) continue;
    const updated = [...p];
    updated[j] = {
      kind: "msg",
      msg: stamped({
        ...it.msg,
        text,
        streaming: false,
        isPlan: opts?.isPlan ?? it.msg.isPlan,
      }),
    };
    return deduplicateConsecutiveAssistantMessages(updated);
  }

  return deduplicateConsecutiveAssistantMessages([
    ...p,
    {
      kind: "msg",
      msg: stamped({ role: "assistant", text: text || "", isPlan: opts?.isPlan }),
    },
  ]);
}

/** Idempotent action_start card append (session-switch SSE race safe). */
/** Drop anonymous name-only tool_prep shells for ``kind`` once a real
 * action_start owns the row. Keeps call_id-bearing Cursor-native prep. */
function dropAnonymousKindPrep(items: Item[], kind: string): Item[] {
  const raw = String(kind || "").trim();
  if (!raw) return items;
  const norm = normalizeToolKind(raw) || raw;
  const anonIds = new Set([
    `tool-prep:${raw}`,
    `tool-prep:${norm}`,
  ]);
  return items.filter((it) => {
    if (it.kind !== "card") return true;
    const id = String(it.card.id || "");
    if (!anonIds.has(id)) return true;
    // Identity-bearing prep is not anonymous.
    if (String(it.card.call_id || "").trim()) return true;
    return false;
  });
}

/**
 * A run_swarm action shows as its swarm pill live and as its result after a
 * reload, so its tool prep row goes when the action starts. Left in place,
 * the fold counted the one swarm twice ("Running 2 swarms").
 */
export function dropSwarmToolPrep(items: Item[], d: { id: string; kind?: string }): Item[] {
  const id = String(d.id || "").trim();
  const next = dropAnonymousKindPrep(items, String(d.kind || "run_swarm")).filter((it) => !(
    id
    && it.kind === "card"
    && String(it.card.id || "").startsWith("tool-prep:")
    && (it.card.id === `tool-prep:${id}` || it.card.call_id === id)
  ));
  return next.length === items.length ? items : next;
}

export function appendActionStartCard(
  items: Item[],
  d: {
    id: string;
    goal?: string;
    goals?: string[];
    cwd?: string | null;
    kind?: string;
    note?: string;
    call_id?: string;
  },
): Item[] {
  // Seal thinking + pilot bubbles first so tool cards never absorb prior text.
  const sealed = sealOpenStreamSurfaces(items);
  if (sealed.some((it) => it.kind === "card" && it.card.id === d.id)) {
    return dropAnonymousKindPrep(
      sealed.filter((it) => it.kind !== "tool_prep"),
      String(d.kind || ""),
    );
  }

  // Promote a provisional tool-prep hint IN PLACE when correlation is safe.
  // Never steal by kind-only or oldest-prep fallback — that mutated Read rows
  // into Write and collapsed Read→Write→Read into fewer cards.
  const prepIndexes: number[] = [];
  for (let i = 0; i < sealed.length; i++) {
    const it = sealed[i];
    if (
      it.kind === "card"
      && typeof it.card.id === "string"
      && it.card.id.startsWith("tool-prep:")
    ) {
      prepIndexes.push(i);
    }
  }
  const goal = String(d.goal || "").trim();
  const kind = String(d.kind || "").trim();
  const callId = String(d.call_id || "").trim() || (
    // Provider-stable action ids are themselves call ids (not a{n} fallbacks).
    /^a\d+$/.test(String(d.id || "")) ? "" : String(d.id || "").trim()
  );
  const prepIdx =
    (callId
      ? prepIndexes.find((i) => {
          const card = (sealed[i] as Extract<Item, { kind: "card" }>).card;
          return card.id === `tool-prep:${callId}`
            || card.call_id === callId
            || card.id === callId;
        })
      : undefined)
    ?? prepIndexes.find((i) => {
      const card = (sealed[i] as Extract<Item, { kind: "card" }>).card;
      const cardGoal = String(card.goal || "").trim();
      const cardKind = String(card.kind || "").trim();
      return Boolean(goal) && Boolean(kind)
        && cardGoal === goal
        && cardKind === kind;
    })
    // Name-only Codex hints land as tool-prep:<kind> with empty goal. Promote
    // that shell when this action_start is the first real owner of the kind.
    ?? prepIndexes.find((i) => {
      const card = (sealed[i] as Extract<Item, { kind: "card" }>).card;
      if (String(card.call_id || "").trim()) return false;
      if (String(card.goal || "").trim()) return false;
      const cardKind = String(card.kind || "").trim();
      const norm = normalizeToolKind(kind) || kind;
      return Boolean(kind)
        && (cardKind === kind || cardKind === norm
          || card.id === `tool-prep:${kind}`
          || card.id === `tool-prep:${norm}`);
    });
  if (prepIdx != null) {
    return dropAnonymousKindPrep(
      sealed
        .map((it, i) => (
          i === prepIdx
            ? {
                kind: "card" as const,
                card: {
                  id: d.id,
                  goal: (d.goal as string) || goal,
                  goals: Array.isArray(d.goals) ? d.goals.map(String) : undefined,
                  cwd: d.cwd,
                  running: true,
                  open: false,
                  kind: d.kind,
                  ...(d.note ? { note: d.note } : {}),
                  call_id: callId || undefined,
                },
              }
            : it
        ))
        .filter((it) => it.kind !== "tool_prep"),
      kind,
    );
  }

  // No safe prep match: append a distinct durable card, and drop the anonymous
  // kind-keyed prep shell so it cannot settle as a red missing action_result.
  return [
    ...dropAnonymousKindPrep(
      sealed.filter((it) => it.kind !== "tool_prep"),
      kind,
    ),
    {
      kind: "card",
      card: {
        id: d.id,
        // Match prior Conversation wiring: goal may be undefined on the wire.
        goal: d.goal as string,
        goals: Array.isArray(d.goals) ? d.goals.map(String) : undefined,
        cwd: d.cwd,
        running: true,
        open: false,
        kind: d.kind,
        ...(d.note ? { note: d.note } : {}),
        call_id: callId || undefined,
      },
    },
  ];
}

/**
 * On action_result: drop ephemeral worker previews (all trailing parallel
 * workerStream bubbles), or finalize a non-empty pilot streaming bubble in
 * place. Empty / markdown-punctuation crumbs are dropped — same as
 * finalizeOpenPilotBubble / sealOpenStreamSurfaces / finalizePilotMessage —
 * so they cannot fence later Sol word deltas.
 */
export function finalizeStreamingBubbleOnActionResult(items: Item[]): Item[] {
  const trimmed = dropTrailingWorkerStreamBubbles(items);
  const lastIdx = trimmed.length - 1;
  if (lastIdx >= 0 && trimmed[lastIdx].kind === "msg") {
    const lastMsg = trimmed[lastIdx] as { kind: "msg"; msg: Msg };
    if (lastMsg.msg.role === "assistant" && lastMsg.msg.streaming) {
      // Drop empty / markdown-marker crumbs; seal only substantive narration.
      if (isTrivialAssistantCrumb(lastMsg.msg.text || "")) {
        return trimmed.slice(0, lastIdx);
      }
      const updated = [...trimmed];
      updated[lastIdx] = {
        kind: "msg",
        msg: { ...lastMsg.msg, streaming: false },
      };
      return updated;
    }
  }
  return trimmed;
}

/** Prefer resolved path from action_result over card.goal for relocate events. */
export function workspaceRootFromActionResult(
  d: { workspace_root?: unknown; path?: unknown; repo?: unknown },
  cardGoal?: string,
): string {
  return String(d.workspace_root || d.path || d.repo || cardGoal || "").trim();
}

/**
 * Job ids from ``jobIds`` that already have a swarm_result row in ``items``.
 * Used when swarm_result(reused) arrives before swarm_pending for mixed waves.
 */
function terminalJobIdsCoveredByResults(
  items: Item[],
  jobIds: readonly string[],
): string[] {
  const want = new Set(normalizeSwarmJobIds(jobIds));
  if (want.size === 0) return [];
  const covered: string[] = [];
  for (const it of items) {
    if (it.kind !== "swarm_result") continue;
    if (want.has(it.job_id)) covered.push(it.job_id);
  }
  return normalizeSwarmJobIds(covered);
}

function pendingStatusFromCoveredResults(
  items: Item[],
  jobIds: readonly string[],
  terminalJobIds: readonly string[],
): { status: SwarmPendingStatus; resolved: boolean; terminal_job_ids: string[] } {
  const ids = normalizeSwarmJobIds(jobIds);
  const terminals = normalizeSwarmJobIds(terminalJobIds);
  const allTerminal = ids.length > 0 && ids.every((id) => terminals.includes(id));
  if (!allTerminal) {
    return { status: "running", resolved: false, terminal_job_ids: terminals };
  }
  const members = items.filter(
    (it): it is Extract<Item, { kind: "swarm_result" }> =>
      it.kind === "swarm_result" && ids.includes(it.job_id),
  );
  const anyFailed = members.some((it) => swarmResultLooksFailed(it));
  const anyOk = members.some((it) => !swarmResultLooksFailed(it));
  const status: SwarmPendingStatus = anyFailed && anyOk
    ? "partial"
    : anyFailed
      ? "failed"
      : "done";
  return {
    status,
    resolved: true,
    terminal_job_ids: terminals,
  };
}

/**
 * Upsert a swarm lifecycle pill by canonical job-id identity. Replay / SSE
 * echoes update the existing row in place and never resurrect running over a
 * terminal status (done / failed / ended).
 *
 * Out-of-order / reattach: when a reused ``swarm_result`` arrived before this
 * pending frame, seed ``terminal_job_ids`` from existing result rows so a later
 * fresh sibling can flip the multi-job pill to terminal.
 *
 * An explicit ``status`` (a flow run going to or leaving a gate) sets a
 * non-terminal pill's status; it never reopens a terminal one.
 */
export function appendSwarmPending(
  items: Item[],
  jobIds: string[],
  objective: string,
  status?: "running" | "waiting",
): Item[] {
  const normalizedIds = normalizeSwarmJobIds(jobIds);
  const obj = objective || "";
  if (normalizedIds.length === 0 && !obj.trim()) return items;

  const existingIdx = findCanonicalSwarmPendingIndex(
    items,
    normalizedIds,
    obj,
    // Pending replay must not collapse distinct jobs that merely share a goal.
    { allowObjectiveAlias: false },
  );
  if (existingIdx >= 0 && items[existingIdx].kind === "swarm_pending") {
    const existing = items[existingIdx] as SwarmPendingItem;
    const mergeIds = normalizeSwarmJobIds([...existing.job_ids, ...normalizedIds]);
    const seeded = terminalJobIdsCoveredByResults(items, mergeIds);
    const seededExisting: SwarmPendingItem = {
      ...existing,
      terminal_job_ids: normalizeSwarmJobIds([
        ...(existing.terminal_job_ids || []),
        ...seeded,
      ]),
    };
    let merged = mergeSwarmPendingReplay(seededExisting, normalizedIds, obj);
    const covered = pendingStatusFromCoveredResults(
      items,
      merged.job_ids,
      [
        ...(merged.terminal_job_ids || []),
        ...seeded,
      ],
    );
    if (!isSwarmPendingTerminal(merged) && covered.resolved) {
      merged = withPendingTerminal(merged, covered.status, covered.terminal_job_ids);
    } else {
      merged = { ...merged, terminal_job_ids: covered.terminal_job_ids };
    }
    if (status && !isSwarmPendingTerminal(merged)) {
      merged = { ...merged, status, resolved: false };
    }
    if (
      merged.status === existing.status
      && merged.resolved === existing.resolved
      && merged.objective === existing.objective
      && merged.job_ids.length === existing.job_ids.length
      && merged.job_ids.every((id, i) => id === existing.job_ids[i])
      && (merged.terminal_job_ids || []).length === (existing.terminal_job_ids || []).length
      && (merged.terminal_job_ids || []).every(
        (id, i) => id === (existing.terminal_job_ids || [])[i],
      )
    ) {
      return items;
    }
    const updated = items.slice();
    updated[existingIdx] = merged;
    return updated;
  }

  const seededTerminal = terminalJobIdsCoveredByResults(items, normalizedIds);
  const covered = pendingStatusFromCoveredResults(
    items,
    normalizedIds,
    seededTerminal,
  );
  return [
    ...items,
    {
      kind: "swarm_pending" as const,
      job_ids: normalizedIds,
      objective: obj,
      resolved: covered.resolved,
      status: status && !covered.resolved ? status : covered.status,
      terminal_job_ids: covered.terminal_job_ids,
    },
  ];
}

export function appendCheckpoint(
  items: Item[],
  d: { id?: string; label?: string; trigger?: string },
): Item[] {
  if (d.id) {
    for (let i = items.length - 1; i >= 0; i--) {
      const item = items[i];
      if (item.kind === "msg" && item.msg.role === "user") break;
      if (item.kind === "checkpoint" && item.id === d.id) return items;
    }
  }
  return [
    ...items,
    {
      kind: "checkpoint" as const,
      id: d.id as string,
      label: d.label as string,
      trigger: d.trigger as string,
    },
  ];
}

/** Live nested-session report: one row per child report, keyed by child and time. */
export function appendSessionNote(items: Item[], note: SessionNoteItem): Item[] {
  const key = sessionNoteKey(note);
  if (items.some((it) => it.kind === "session_note" && sessionNoteKey(it) === key)) return items;
  return [...items, note];
}

/** Live DiffReview hold receipt — idempotent by review id. */
export function appendPendingReview(
  items: Item[],
  d: { id?: string; summary?: string },
): Item[] {
  const id = String(d.id || "").trim();
  if (!id) return items;
  const summary = String(d.summary || "").trim() || "Patch held for review";
  if (items.some((it) => it.kind === "pending_review" && it.id === id)) {
    return items.map((it) =>
      it.kind === "pending_review" && it.id === id
        ? { ...it, summary: summary || it.summary }
        : it,
    );
  }
  return [
    ...items,
    {
      kind: "pending_review" as const,
      id,
      summary,
    },
  ];
}

/** Focus Review tab and force an immediate reviews poll (R1 pop-on-success). */
export function focusReviewTabAndRefresh(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "review" }));
  window.dispatchEvent(new Event("harness-reviews-refresh"));
}

export function appendQueuedPromptUserBubble(
  items: Item[],
  text: string,
  images: string[] = [],
  literal = "",
): Item[] {
  const bubbleImgs = images.map((p: string) => ({
    path: p,
    name: (p.split(/[\\/]/).pop() || p),
    previewUrl: p,
  }));
  return [
    ...items,
    { kind: "msg", msg: { role: "user", text, ...(hasLayoutMarks(literal) ? { literal } : {}), images: bubbleImgs } },
  ];
}

/** Quiet AutoBudget progress chip — replaces a trailing auto_status to avoid spam. */
export function appendAutoStatus(
  items: Item[],
  cycle: number,
  snapshot?: AutoBudgetSnapshot | null,
): Item[] {
  const next = {
    kind: "auto_status" as const,
    cycle: Number.isFinite(cycle) ? Math.max(0, Math.round(cycle)) : 0,
    snapshot: (snapshot && typeof snapshot === "object") ? snapshot : {},
  };
  const last = items[items.length - 1];
  if (last?.kind === "auto_status") {
    return [...items.slice(0, -1), next];
  }
  return [...items, next];
}

export type QualityGateAppendData = {
  outcome?: string | null;
  passed?: boolean;
  cmd?: string | null;
  attempts?: number | null;
  block_finish?: boolean;
  output?: string | null;
};

/** Compact quality_gate ConvEvent receipt (fail/skip/budget-halt/pass). */
export function appendQualityGate(
  items: Item[],
  data: QualityGateAppendData = {},
): Item[] {
  const outcome = String(data.outcome || "").trim() || (data.passed ? "passed" : "failed");
  // disabled gates never emit; still guard so UI stays quiet if they do.
  if (outcome === "disabled") return items;
  const cmd = String(data.cmd || "").trim() || undefined;
  const output = String(data.output || "").trim() || undefined;
  const attemptsRaw = Number(data.attempts);
  const attempts =
    Number.isFinite(attemptsRaw) && attemptsRaw > 0 ? Math.round(attemptsRaw) : undefined;
  return [
    ...items,
    {
      kind: "quality_gate" as const,
      outcome,
      passed: Boolean(data.passed),
      ...(cmd ? { cmd } : {}),
      ...(attempts != null ? { attempts } : {}),
      ...(data.block_finish ? { block_finish: true as const } : {}),
      ...(output ? { output } : {}),
    },
  ];
}

/** In-progress verify chip — replaces a trailing verifying row. */
export function appendVerifying(
  items: Item[],
  data: { cmd?: string | null; auto?: boolean } = {},
): Item[] {
  const cmd = String(data.cmd || "").trim() || undefined;
  const next = {
    kind: "verifying" as const,
    ...(cmd ? { cmd } : {}),
    ...(data.auto ? { auto: true as const } : {}),
  };
  const last = items[items.length - 1];
  if (last?.kind === "verifying") {
    return [...items.slice(0, -1), next];
  }
  return [...items, next];
}

function replaceTrailingVerifying(items: Item[], next: Item): Item[] {
  const last = items[items.length - 1];
  if (last?.kind === "verifying") {
    return [...items.slice(0, -1), next];
  }
  return [...items, next];
}

/** Terminal autopilot verification receipt — replaces trailing verifying. */
export function appendVerification(
  items: Item[],
  data: { passed?: boolean; output?: string | null; cmd?: string | null } = {},
): Item[] {
  const output = String(data.output || "").trim() || undefined;
  const cmd = String(data.cmd || "").trim() || undefined;
  return replaceTrailingVerifying(items, {
    kind: "verification" as const,
    passed: Boolean(data.passed),
    ...(output ? { output } : {}),
    ...(cmd ? { cmd } : {}),
  });
}

/** Terminal auto_verify receipt — replaces trailing verifying. */
export function appendAutoVerify(
  items: Item[],
  data: {
    passed?: boolean;
    command?: string | null;
    output_excerpt?: string | null;
  } = {},
): Item[] {
  const command = String(data.command || "").trim() || undefined;
  const output_excerpt = String(data.output_excerpt || "").trim() || undefined;
  return replaceTrailingVerifying(items, {
    kind: "auto_verify" as const,
    passed: Boolean(data.passed),
    ...(command ? { command } : {}),
    ...(output_excerpt ? { output_excerpt } : {}),
  });
}

/** Terminal full-auto receipt — not an assistant chat bubble. */
export function appendAutoHalt(
  items: Item[],
  reason: string,
  snapshot?: AutoBudgetSnapshot | null,
): Item[] {
  return [
    ...items,
    {
      kind: "auto_halt" as const,
      reason: reason || "",
      snapshot: (snapshot && typeof snapshot === "object") ? snapshot : {},
    },
  ];
}

export function appendStreamError(items: Item[], error: string): Item[] {
  return [
    ...items,
    {
      kind: "msg",
      msg: { role: "assistant", text: "[error] " + (error || "") },
    },
  ];
}

let turnTerminalSeq = 0;

function nextTurnTerminalId(preferred?: string, existing?: string): string {
  const chosen = String(preferred || existing || "").trim();
  if (chosen) return chosen;
  turnTerminalSeq += 1;
  return `turn-term-${turnTerminalSeq}`;
}

/** Durable terminal chip. Replaces a trailing chip so EOF + framing cannot stack. */
export function appendTurnTerminal(
  items: Item[],
  data: {
    id?: string;
    cause: string;
    state: string;
    text: string;
  },
): Item[] {
  const text = String(data.text || "").trim();
  if (!text) return items;
  if (suppressUnspecifiedDirtyFinish(data.cause, text)) return items;
  const last = items[items.length - 1];
  const next: Extract<Item, { kind: "turn_terminal" }> = {
    kind: "turn_terminal",
    id: nextTurnTerminalId(
      data.id,
      last?.kind === "turn_terminal" ? last.id : undefined,
    ),
    cause: String(data.cause || "unspecified"),
    state: String(data.state || "settled_incomplete"),
    text,
  };
  if (last?.kind === "turn_terminal") {
    return [...items.slice(0, -1), next];
  }
  return [...items, next];
}

/**
 * Remove the provider-EOF chip of the open turn. The client paints that chip
 * when its stream closed without a terminal; a later backend terminal for the
 * same turn replaces it.
 */
export function dropProviderEofChip(items: Item[]): Item[] {
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i];
    if (item.kind === "msg" && item.msg.role === "user") return items;
    if (item.kind === "turn_terminal" && item.cause === CAUSE_PROVIDER_EOF) {
      return [...items.slice(0, i), ...items.slice(i + 1)];
    }
  }
  return items;
}

export function appendNonStreamingThinking(items: Item[], text: string): Item[] {
  // Ring/replay often delivers thinking without delta:true — sometimes as
  // cumulative snapshots. Opt into snapshot de-duplication here only; live
  // delta:true upserts keep strict append so repeated/prefix chunks are kept.
  return finalizeStreamingThinking(
    upsertStreamingThinking(items, text, { coalesceSnapshots: true }),
  );
}

/**
 * Resolve a swarm_result into transcript items: advance matching pending chips
 * toward a terminal state (done/failed) and append the result row (idempotent
 * by job_id). For run_parallel pills that list several ids, the chip stays
 * running until every constituent job has a terminal result.
 */
function findSwarmPendingForResult(
  items: Item[],
  jobId: string,
  objective?: string,
): number {
  // Prefer the most advanced row that already lists this job id (handles
  // historical duplicate pills before display dedupe collapses them).
  let bestIdx = -1;
  let bestRank = -1;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    if (it.kind !== "swarm_pending" || !it.job_ids.includes(jobId)) continue;
    const rank = swarmPendingStatusRank(swarmPendingStatus(it));
    if (bestIdx < 0 || rank > bestRank) {
      bestIdx = i;
      bestRank = rank;
    }
  }
  if (bestIdx >= 0) return bestIdx;

  // Sync run_swarm emits pending as local-swarm-{aid} but swarm_result may
  // carry the substrate job id — conservative single-id objective alias only
  // when at least one side is a local-swarm placeholder (never collapse two
  // distinct substrate jobs that share a goal).
  if (!objective) return -1;
  let aliasIdx = -1;
  let aliasRank = -1;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    if (it.kind !== "swarm_pending") continue;
    if (it.job_ids.length !== 1) continue;
    if (it.objective !== objective) continue;
    const existingId = it.job_ids[0];
    if (
      existingId !== jobId
      && !existingId.startsWith("local-swarm-")
      && !jobId.startsWith("local-swarm-")
    ) {
      continue;
    }
    const rank = swarmPendingStatusRank(swarmPendingStatus(it));
    // Prefer still-running so a spinner clears; otherwise keep most advanced.
    const prefer = !isSwarmPendingTerminal(it) ? 10 : rank;
    if (aliasIdx < 0 || prefer > aliasRank) {
      aliasIdx = i;
      aliasRank = prefer;
    }
  }
  return aliasIdx;
}

function swarmResultItemFromPayload(
  jobId: string,
  resObj: any,
  objective: string,
): Extract<Item, { kind: "swarm_result" }> {
  const invalidated = Array.isArray(resObj?.invalidated_paths)
    ? resObj.invalidated_paths.map((p: unknown) => String(p || "")).filter(Boolean)
    : undefined;
  // Explicit wire fields (including [] / null / "") are authoritative; absent
  // fields stay undefined so mergeSwarmResultReuse can inherit prior values.
  const hasFiles = Array.isArray(resObj?.files);
  const hasError = resObj != null && Object.prototype.hasOwnProperty.call(resObj, "error");
  const hasApplied = resObj != null && Object.prototype.hasOwnProperty.call(resObj, "applied");
  const hasHeld = resObj != null
    && Object.prototype.hasOwnProperty.call(resObj, "held_for_review");
  const hasAnalysisOk = resObj != null
    && Object.prototype.hasOwnProperty.call(resObj, "analysis_ok");
  return {
    kind: "swarm_result" as const,
    job_id: jobId,
    applied: hasApplied ? !!resObj.applied : (undefined as unknown as boolean),
    files: hasFiles ? resObj.files : (undefined as unknown as string[]),
    summary: resObj?.summary || "",
    error: hasError ? (resObj.error ?? null) : (undefined as unknown as null),
    objective,
    cwd: resObj?.cwd !== undefined && resObj?.cwd !== null ? String(resObj.cwd) : undefined,
    held_for_review: hasHeld ? Boolean(resObj.held_for_review) : undefined,
    analysis_ok: hasAnalysisOk ? Boolean(resObj.analysis_ok) : undefined,
    // Preserve explicit empty-string / present fields so corrections can clear
    // prior provenance; omit only when the wire field is absent.
    reuse_status: resObj?.reuse_status !== undefined && resObj?.reuse_status !== null
      ? String(resObj.reuse_status)
      : undefined,
    source_job_id: resObj?.source_job_id !== undefined && resObj?.source_job_id !== null
      ? String(resObj.source_job_id)
      : undefined,
    reuse_reason: resObj?.reuse_reason !== undefined && resObj?.reuse_reason !== null
      ? String(resObj.reuse_reason)
      : undefined,
    validation_fingerprint:
      resObj?.validation_fingerprint !== undefined && resObj?.validation_fingerprint !== null
        ? String(resObj.validation_fingerprint)
        : undefined,
    environment_fingerprint:
      resObj?.environment_fingerprint !== undefined && resObj?.environment_fingerprint !== null
        ? String(resObj.environment_fingerprint)
        : undefined,
    invalidated_paths: invalidated,
    acceptance_criteria: Array.isArray(resObj?.acceptance_criteria)
      ? resObj.acceptance_criteria.map((c: unknown) => String(c || "").trim()).filter(Boolean)
      : undefined,
    artifacts: Array.isArray(resObj?.artifacts) ? resObj.artifacts : undefined,
    artifact_delivery:
      resObj?.artifact_delivery && typeof resObj.artifact_delivery === "object"
        ? resObj.artifact_delivery
        : undefined,
  };
}

export function applySwarmResultToItems(
  items: Item[],
  d: {
    job_id?: string;
    objective?: string;
    result?: any;
    applied?: boolean;
    files?: string[];
    summary?: string;
    error?: string | null;
  },
): Item[] {
  const jobId = String(d.job_id || "").trim();
  if (!jobId) return items;
  if (items.some((it) => (
    it.kind === "card"
    && it.card.kind === "run_swarm"
    && String(it.card.result?.job_id || "").trim() === jobId
  ))) {
    items = items.filter((it) => !(
      it.kind === "card"
      && it.card.kind === "run_swarm"
      && String(it.card.result?.job_id || "").trim() === jobId
    ));
  }

  const resObj = d.result || d;
  const resultFailed = swarmResultLooksFailed(resObj);
  const alreadyHasResult = items.some(
    (it) => it.kind === "swarm_result" && it.job_id === jobId,
  );

  const pendingIdx = findSwarmPendingForResult(items, jobId, d.objective);

  const pendingItem =
    pendingIdx >= 0 && items[pendingIdx].kind === "swarm_pending"
      ? (items[pendingIdx] as SwarmPendingItem)
      : null;
  const finalObjective = d.objective || pendingItem?.objective || "";
  const incomingResult = swarmResultItemFromPayload(jobId, resObj, finalObjective);

  const patchExistingResult = (rows: Item[]): Item[] => {
    let changed = false;
    const next = rows.map((it) => {
      if (it.kind !== "swarm_result" || it.job_id !== jobId) return it;
      const merged = mergeSwarmResultReuse(it, incomingResult);
      const same =
        merged.reuse_status === it.reuse_status
        && merged.source_job_id === it.source_job_id
        && merged.reuse_reason === it.reuse_reason
        && merged.validation_fingerprint === it.validation_fingerprint
        && merged.environment_fingerprint === it.environment_fingerprint
        && merged.summary === it.summary
        && merged.cwd === it.cwd
        && merged.applied === it.applied
        && merged.error === it.error
        && merged.held_for_review === it.held_for_review
        && merged.analysis_ok === it.analysis_ok
        && JSON.stringify(merged.files || [])
          === JSON.stringify(it.files || [])
        && JSON.stringify(merged.invalidated_paths || [])
          === JSON.stringify(it.invalidated_paths || [])
        && JSON.stringify(merged.acceptance_criteria || [])
          === JSON.stringify(it.acceptance_criteria || [])
        && JSON.stringify(merged.artifacts || []) === JSON.stringify(it.artifacts || [])
        && JSON.stringify(merged.artifact_delivery || null)
          === JSON.stringify(it.artifact_delivery || null);
      if (same) return it;
      changed = true;
      return merged;
    });
    return changed ? next : rows;
  };

  // Idempotent across poll/SSE/rehydrate even when session-switch clears the
  // processed-job ref: terminal pill + existing result row → still reconcile
  // matching investigation cards (spinner settle), then merge richer reuse.
  if (
    alreadyHasResult
    && pendingItem
    && isSwarmPendingTerminal(pendingItem)
    && (
      (pendingItem.terminal_job_ids || []).includes(jobId)
      || pendingItem.job_ids.includes(jobId)
      || (
        pendingItem.job_ids.length === 1
        && Boolean(d.objective)
        && pendingItem.objective === d.objective
      )
    )
  ) {
    return dropWorkerStreamBubbles(patchExistingResult(
      reconcileTerminalJobCards(
        items,
        jobId,
        terminalOutcomeFromSwarmResult(resObj),
      ),
    ));
  }

  const updated = items.map((item, idx) => {
    if (idx !== pendingIdx || item.kind !== "swarm_pending") return item;

    // A one-job pill (local-swarm-<call id>) also records the real job id,
    // so its result counts as the same swarm in any fold.
    const creditedIds = item.job_ids.includes(jobId)
      ? [jobId]
      : item.job_ids.length === 1
        ? [...item.job_ids, jobId]
        : [jobId];
    // Union prior terminal credits, this result, and any sibling swarm_result
    // rows already in the transcript (out-of-order reused-before-pending).
    const siblingResultIds = terminalJobIdsCoveredByResults(items, item.job_ids);
    const terminalJobIds = normalizeSwarmJobIds([
      ...(item.terminal_job_ids || []),
      ...creditedIds,
      ...siblingResultIds,
    ]);
    const allTerminal = item.job_ids.every((id) => terminalJobIds.includes(id));
    if (!allTerminal) {
      if (isSwarmPendingTerminal(item)) {
        return { ...item, terminal_job_ids: terminalJobIds };
      }
      return {
        ...item,
        terminal_job_ids: terminalJobIds,
        status: "running" as const,
        resolved: false,
      };
    }

    const siblingFailed = items.some(
      (it) =>
        it.kind === "swarm_result"
        && item.job_ids.includes(it.job_id)
        && swarmResultLooksFailed(it),
    );
    const siblingOk = items.some(
      (it) =>
        it.kind === "swarm_result"
        && item.job_ids.includes(it.job_id)
        && !swarmResultLooksFailed(it),
    );
    const anyFailed = siblingFailed || resultFailed || swarmPendingStatus(item) === "failed";
    const anyOk = siblingOk || !resultFailed;
    const status: SwarmPendingStatus = anyFailed && anyOk
      ? "partial"
      : anyFailed
        ? "failed"
        : "done";
    return withPendingTerminal(item, status, terminalJobIds);
  });

  // Swarm pill terminalization alone leaves card.running / nested action.status
  // spinning — reconcile matching investigation cards even when polling stops.
  const outcome = terminalOutcomeFromSwarmResult(resObj);
  const reconciled = reconcileTerminalJobCards(updated, jobId, outcome);

  if (alreadyHasResult) {
    return dropWorkerStreamBubbles(patchExistingResult(reconciled));
  }
  if (reconciled.some((it) => it.kind === "swarm_result" && it.job_id === jobId)) {
    return dropWorkerStreamBubbles(patchExistingResult(reconciled));
  }

  // First insert: coerce absent wire fields to durable defaults (merge path
  // above keeps undefined so prior values can inherit).
  return dropWorkerStreamBubbles([
    ...reconciled,
    {
      ...incomingResult,
      applied: incomingResult.applied ?? false,
      files: incomingResult.files ?? [],
      error: incomingResult.error !== undefined ? incomingResult.error : null,
    },
  ]);
}

/**
 * When a sync swarm dies with only action_result(error) (no swarm_result),
 * flip the matching local-swarm-{actionId} pill to failed.
 */
export function failSwarmPendingForActionError(
  items: Item[],
  actionId: string | undefined,
): Item[] {
  if (!actionId) return items;
  const localId = localSwarmJobId(actionId);
  return items.map((item) => {
    if (item.kind !== "swarm_pending" || isSwarmPendingTerminal(item)) return item;
    if (!item.job_ids.includes(localId)) return item;
    return withPendingTerminal(item, "failed", [...item.job_ids]);
  });
}

/**
 * Turn-close safety net: still-spinning pills whose job ids are not live in
 * the tracker flip to a neutral "ended" state (no spinner). Also reconciles
 * pills that already have covering swarm_result rows but never flipped
 * (e.g. job_id alias mismatch).
 */
export function finalizeOrphanSwarmPills(
  items: Item[],
  liveJobIds: ReadonlySet<string> | readonly string[],
): Item[] {
  const live = liveJobIds instanceof Set ? liveJobIds : new Set(liveJobIds);

  const resultByJob = new Map<string, { failed: boolean; objective: string }>();
  for (const it of items) {
    if (it.kind !== "swarm_result") continue;
    resultByJob.set(it.job_id, {
      failed: swarmResultLooksFailed(it),
      objective: it.objective || "",
    });
  }

  return items.map((item) => {
    if (item.kind !== "swarm_pending" || isSwarmPendingTerminal(item)) return item;
    // A flow paused at a gate or interrupted is not in flight, yet not over:
    // it waits for the pilot, so a turn closing must not seal it as ended.
    if (item.status === "waiting") return item;

    const terminalFromResults = new Set(item.terminal_job_ids || []);
    for (const jid of item.job_ids) {
      if (resultByJob.has(jid)) terminalFromResults.add(jid);
    }

    // Objective cover for single-id local-swarm ↔ substrate id mismatch.
    let objectiveFailed = false;
    let objectiveCovered = false;
    if (item.job_ids.length === 1 && item.objective) {
      for (const res of resultByJob.values()) {
        if (res.objective !== item.objective) continue;
        objectiveCovered = true;
        if (res.failed) objectiveFailed = true;
      }
    }

    const allTerminal =
      item.job_ids.every((id) => terminalFromResults.has(id)) || objectiveCovered;
    if (allTerminal) {
      const failedIds = [...terminalFromResults].filter((id) => resultByJob.get(id)?.failed);
      const okIds = [...terminalFromResults].filter((id) => {
        const row = resultByJob.get(id);
        return row != null && !row.failed;
      });
      const anyFailed = objectiveFailed || failedIds.length > 0;
      const anyOk = okIds.length > 0 && !objectiveFailed;
      const status: SwarmPendingStatus = anyFailed && anyOk
        ? "partial"
        : anyFailed
          ? "failed"
          : "done";
      return withPendingTerminal(
        item,
        status,
        [...terminalFromResults],
      );
    }

    const anyLive = item.job_ids.some((id) => live.has(id));
    if (!anyLive) {
      return withPendingTerminal(item, "ended", [...(item.terminal_job_ids || [])]);
    }
    return item;
  });
}

/** Lead of a self-learning notice; the composer footer links it to Skills. */
export const SELF_LEARNING_PREFIX = "Self-learning:";

/** Self-learning footnote copy; null when nothing actionable was proposed. */
export function formatDistilledNotice(d: {
  skill?: { status?: string; name?: string };
  rules?: { proposed?: unknown[] };
}): string | null {
  const parts: string[] = [];
  if (d.skill && d.skill.status === "proposed") {
    const { name } = d.skill;
    parts.push(`proposed 1 skill${name ? ` ("${name}")` : ""}`);
  }
  if (d.rules) {
    const pCount = d.rules.proposed?.length || 0;
    if (pCount > 0) {
      parts.push(`proposed ${pCount} rule${pCount === 1 ? "" : "s"}`);
    }
  }
  if (parts.length === 0) return null;
  return `${SELF_LEARNING_PREFIX} ${parts.join(", ")}`;
}

export function formatWikiAutoIngestNotice(pageCount: number): string {
  return `Wiki: ${pageCount} page${pageCount === 1 ? "" : "s"} auto-ingested (local orchestration)`;
}


export type SecretRequestPatch = {
  status?: "pending" | "saving" | "saved" | "declined" | "error";
  error?: string;
};

export function appendSecretRequest(
  items: Item[],
  data: {
    id?: string;
    label?: string;
    connector?: string;
    field?: string;
    description?: string;
    session_id?: string;
  },
): Item[] {
  const connector = (data.connector || "").trim().toLowerCase();
  const field = (data.field || "").trim();
  if (!connector || !field) return items;
  if (items.some((item) => item.kind === "secret_request" && item.connector === connector && item.field === field && item.status === "pending")) {
    return items;
  }
  return [
    ...items,
    {
      kind: "secret_request",
      id: data.id || `${connector}::${field}`,
      label: data.label || field,
      connector,
      field,
      description: data.description || "",
      sessionId: data.session_id || "",
      status: "pending",
    },
  ];
}

export function updateSecretRequest(
  items: Item[],
  connector: string,
  field: string,
  patch: SecretRequestPatch,
): Item[] {
  const conn = connector.trim().toLowerCase();
  const name = field.trim();
  return items.map((item) => (
    item.kind === "secret_request" && item.connector === conn && item.field === name
      ? { ...item, ...patch, kind: "secret_request" }
      : item
  ));
}
