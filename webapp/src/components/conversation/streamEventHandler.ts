/**
 * Shared live-SSE + mid-turn chatEvents reattach applicator.
 * Conversation.tsx supplies chrome setters / refs; item transforms live in streamApply.
 */

import { requestUsageRefresh } from "../../lib/usageRefresh";
import type { Dispatch, SetStateAction } from "react";
import { localSwarmJobId } from "../../lib/localJobMetadata";
import { publishTaskProfile } from "../../lib/taskProfileChrome";
import type { Card, Item } from "../TranscriptList";
import {
  hoistCardsBeforeTrailingFinals,
  sealStreamById,
  upsertStreamingThinking,
  upsertToolPrep,
} from "./thinkingToolPrep";
import {
  appendActionStartCard,
  dropProviderEofChip,
  dropSwarmToolPrep,
  applyActionResultCard,
  appendAuthFailure,
  appendAutoHalt,
  appendAutoStatus,
  appendAutoVerify,
  appendCheckpoint,
  appendCodegraphContext,
  appendCommandApproval,
  appendSecretRequest,
  appendCommandBlocked,
  appendCompaction,
  appendVaultCite,
  appendNonStreamingThinking,
  appendPendingReview,
  appendSessionNote,
  appendQualityGate,
  appendQueuedPromptUserBubble,
  appendTurnTerminal,
  appendSwarmPending,
  appendVerification,
  appendVerifying,
  dropWorkerStreamBubbles,
  focusReviewTabAndRefresh,
  ensureAssistantStreamingBubble,
  ensureWorkerStreamingBubble,
  failSwarmPendingForActionError,
  finalizeOrphanSwarmPills,
  finalizePilotMessage,
  formatDistilledNotice,
  formatWikiAutoIngestNotice,
  appendStopHonestyNotice,
  noticeIsHonestyTranscript,
  noticeShowsWaitHint,
  reconcileOrphanInvestigationCards,
  sealOpenStreamSurfaces,
  shouldPaintThinking,
  truncateWaitHint,
  workspaceRootFromActionResult,
} from "./streamApply";
import {
  appendStreamingTextToItems,
  finalizeOpenPilotBubble,
  sealedAssistantCoversDelta,
} from "./streamBubbles";
import {
  clearProviderFailureWaitHint,
  isProviderFailureWaitHint,
  noticeShouldLatchWaitHint,
} from "../../lib/composerWaitHint";
import { turnHasLiveInvestigation, turnHasLiveProgressSignal } from "../../lib/turnProgress";
import { clearDiagnostic } from "../../lib/operationalDiagnosticBus";
import { notifyWorkspaceMutated } from "../../lib/workspaceMutationEvents";
import { getActiveMemoryProposalSession, isResolvedMemoryProposal } from "../../lib/memoryProposalResolution";
import { shouldRefreshBusyChrome } from "./streamTerminal";
import {
  pendingJobIdsAfterCommandResult,
  pendingJobIdsAfterSwarmPending,
  swarmPendingWireStatus,
  waitHintForAssistantDone,
} from "./swarmPoll";
import { refreshSessionStateFeed } from "../../lib/sessionStateFeed";
import { parseSessionNote } from "./SessionNoteRow";
import { appendSteer, steerRow } from "./transcriptItems";
import { publishSessionTodos } from "../../lib/sessionTodos";
import {
  hasPartialAssistantAnswer,
  settleFromAssistantDone,
  settleFromAutoHalt,
  settleFromFramingDone,
  settleFromInterrupted,
  settleFromStreamError,
  assistantDoneSupersedes,
  type TurnSettle,
} from "../../lib/turnTerminal";

export type StreamEvent = {
  kind: string;
  data?: any;
  turn?: number;
  cursor?: number;
  generation?: number;
};

export type MemoryProposal = {
  id: string;
  text: string;
  category: string;
  refine?: { kind: string; scope: string };
};

export type ApplyStreamEventDeps = {
  setCompactingStatus: (v: string | null) => void;
  setItems: Dispatch<SetStateAction<Item[]>>;
  setDistillNotice: Dispatch<SetStateAction<string | null>>;
  setWikiPrepared: Dispatch<
    SetStateAction<{ pages: any[]; autoIngested: boolean } | null>
  >;
  setMemoryProposals: Dispatch<SetStateAction<MemoryProposal[]>>;
  setWaitHint: Dispatch<SetStateAction<string | null>>;
  setStatus: Dispatch<
    SetStateAction<"idle" | "thinking" | "executing" | "done" | "error" | "streaming" | "awaiting_swarm">
  >;
  setTurnOpen: Dispatch<SetStateAction<boolean>>;
  setPendingJobIds: Dispatch<SetStateAction<string[]>>;
  /** The setter must update this ref synchronously, before the next event. */
  pendingJobIdsRef: { current: string[] };
  setSafeTimeout: (fn: () => void, ms: number) => void;
  itemsRef: { current: Item[] };
  planTurnRef: { current: boolean };
  turnSettledRef: { current: boolean };
  /** Stop hold — blocks busy-chrome refresh after user interrupt. */
  userStoppedRef?: { current: boolean };
  resumeQueuedRef: { current: boolean };
  typeBufRef: { current: string };
  flushTypewriter: () => void;
  startTypewriter: () => void;
  appendStreamingText: (chunk: string) => void;
  setCard: (id: string, patch: Partial<Card>) => void;
  onArtifacts: (a: { type: string; headline: string }[]) => void;
  onJobChange: () => void;
  handleSwarmResult: (d: any) => void;
  refreshQueue: () => void;
  fetchContextUsage: () => void;
  /** Optional Wave 3 lifecycle hook — tests may omit it. */
  recordTurnSettle?: (settle: TurnSettle) => void;
  /** Last settle this view painted (see recordTurnSettle). */
  lastSettleRef?: { current: TurnSettle | null };
};

export function createApplyStreamEvent(deps: ApplyStreamEventDeps) {
  const {
    setCompactingStatus,
    setItems,
    setDistillNotice,
    setWikiPrepared,
    setMemoryProposals,
    setWaitHint,
    setStatus,
    setTurnOpen,
    setPendingJobIds,
    pendingJobIdsRef,
    setSafeTimeout,
    itemsRef,
    planTurnRef,
    turnSettledRef,
    userStoppedRef,
    resumeQueuedRef,
    typeBufRef,
    flushTypewriter,
    startTypewriter,
    appendStreamingText,
    setCard: _setCard,
    onArtifacts,
    onJobChange,
    handleSwarmResult,
    refreshQueue,
    fetchContextUsage,
    recordTurnSettle,
    lastSettleRef,
  } = deps;

  const clearWaitHintOnProgress = () =>
    setWaitHint((prev) => {
      if (!prev) return prev;
      if (isProviderFailureWaitHint(prev)) return clearProviderFailureWaitHint(prev);
      return null;
    });
  const refreshBusyChrome = () =>
    shouldRefreshBusyChrome({
      turnSettled: turnSettledRef.current,
      userStopped: userStoppedRef?.current,
    });
  const paintTurnSettle = (settle: TurnSettle, awaitHint?: string | null) => {
    turnSettledRef.current = true;
    setTurnOpen(settle.turnOpen);
    if (settle.lifecycle === "awaiting_swarm") {
      setStatus("awaiting_swarm");
      setWaitHint(awaitHint || "Still working…");
    } else {
      setStatus(settle.status);
      if (settle.status === "error") {
        setWaitHint((prev) => (isProviderFailureWaitHint(prev) ? prev : null));
      } else {
        setWaitHint(null);
        clearDiagnostic();
      }
    }
    recordTurnSettle?.(settle);
  };
  const withTerminalChip = (items: Item[], settle: TurnSettle): Item[] => {
    if (!settle.explanation) return items;
    return appendTurnTerminal(items, {
      cause: settle.cause,
      state: settle.lifecycle,
      text: settle.explanation,
    });
  };

  return (ev: StreamEvent) => {
    const d = ev.data || {};
    if (ev.kind === "task_profile") {
      publishTaskProfile({
        profile: d.profile,
        source: d.source,
        escalated_from: d.escalated_from,
      });
    } else if (ev.kind === "compacting") {
      setCompactingStatus(d.message || "Summarizing chat context");
    } else if (ev.kind === "command_blocked") {
      setItems((p) => appendCommandBlocked(p, d));
    } else if (ev.kind === "command_approval_pending") {
      setItems((p) => appendCommandApproval(p, d));
    } else if (ev.kind === "secret_request") {
      setItems((p) => appendSecretRequest(p, d));
    } else if (ev.kind === "swarm_auth_failure") {
      // A provider rejected the API key. Surface it as a loud, persistent
      // banner so a dead/revoked key is never silently read as a generic
      // "completed without findings" degrade. Deduped by action id.
      setItems((p) => appendAuthFailure(p, d.message || "", d.id));
    } else if (ev.kind === "wiki_prepared") {
      const pages = d.pages || [];
      if (pages.length > 0) {
        if (d.auto_ingested) {
          // Silent-auto mode already ingested -- just a quiet confirmation footnote.
          const notice = formatWikiAutoIngestNotice(pages.length);
          setDistillNotice(notice);
          setSafeTimeout(() => setDistillNotice((cur) => (cur === notice ? null : cur)), 8000);
        } else {
          // Prepare-and-approve: surface the pages for one-click ingest.
          setWikiPrepared({ pages, autoIngested: false });
        }
      }
    } else if (ev.kind === "memory_propose" || ev.kind === "refine_propose") {
      // Non-blocking Save/Skip after the final answer. Does not affect
      // composer busy state; ignore/dismiss is fine. refine_propose reuses the
      // same card chrome with accept/dismiss routed to /api/refine/propose/*.
      const id = d.id || "";
      const text = (d.text || "").trim();
      if (id && text) {
        const refine =
          ev.kind === "refine_propose"
            ? {
                kind: String(d.kind || "memory"),
                scope: String(d.scope || "global"),
              }
            : undefined;
        setMemoryProposals((prev) => (
          prev.some((p) => p.id === id) || isResolvedMemoryProposal(getActiveMemoryProposalSession(), id)
            ? prev
            : [...prev, { id, text, category: d.category || "general", refine }]
        ));
      }
    } else if (ev.kind === "codegraph_context") {
      setItems((p) => appendCodegraphContext(p, d.symbols || 0, d.query || ""));
    } else if (ev.kind === "vault_cite") {
      const snippets = Array.isArray(d.snippets) ? d.snippets : [];
      if (snippets.length) {
        setItems((p) => appendVaultCite(p, d.route || "", snippets, d.query || ""));
      }
    } else if (ev.kind === "compaction") {
      fetchContextUsage();
      // Always clear "Summarizing chat context". Aborted compactions (rejected
      // summary / insufficient reduction) still emit this event so the UI
      // does not stick on compacting / Waiting on provider with no resume.
      // Append a durable aborted notice (message/reason) — never a fake
      // "Context summarized" success row.
      setCompactingStatus(null);
      setItems((p) => appendCompaction(p, d.before_tokens, d.after_tokens, {
        aborted: Boolean(d.aborted),
        reason: d.reason,
        message: d.message,
        mode: d.mode,
        aged_results: d.aged_results,
        kept: d.kept,
        dropped: d.dropped,
        handles: d.handles,
        story: d.story,
      }));
      if (!d.aborted) {
        window.dispatchEvent(new Event("harness-context-changed"));
      }
    } else if (ev.kind === "notice" && d.reason === "implement_unverified") {
      // Intentionally dropped: do not paint or latch a wait hint.
    } else if (ev.kind === "notice" && noticeIsHonestyTranscript(d.reason)) {
      // Stop honesty: durable transcript row.
      // Omit wait-hint — the operator must still see the sentence after idle.
      setItems((p) => appendStopHonestyNotice(p, d.message));
    } else if (ev.kind === "notice" && noticeShowsWaitHint(d.kind)) {
      // wait / stagnation / resume_cap notices are user-visible chrome; other
      // notice kinds stay silent unless they omit kind (legacy wait path).
      // After the pilot has closed, a late wait notice must not resurrect the
      // permanent "Waiting on provider" footer.
      if (!refreshBusyChrome()) return;
      const hint = truncateWaitHint(d.message || "");
      if (
        !hint
        || !noticeShouldLatchWaitHint(hint, {
          hasLiveProgress:
            Boolean(typeBufRef.current)
            || hasPartialAssistantAnswer(itemsRef.current)
            || turnHasLiveProgressSignal(itemsRef.current),
          turnSettled: turnSettledRef.current,
        })
      ) {
        return;
      }
      setWaitHint(hint);
    } else if (ev.kind === "thinking") {
      // Live reasoning deltas (delta:true) paint mid-turn so GLM/OR token
      // climbs are visible. Full post-answer reasoning dumps (no delta) stay
      // suppressed -- the answer is already on screen.
      //
      // Do NOT flush/seal on every reasoning token — that made dual-channel
      // Sol mint one REASONING row per word. Append by stream_id; seal only
      // on stream_item_done / tool_prep / action_start / terminal.
      setCompactingStatus(null);
      const { painting, chunk } = shouldPaintThinking(d);
      if (!painting) return;
      clearWaitHintOnProgress();
      if (refreshBusyChrome()) {
        setStatus((prev) =>
          prev === "streaming" || prev === "executing" ? prev : "thinking"
        );
      }
      const streamId = d.stream_id != null ? String(d.stream_id) : "";
      if (d.delta && chunk) {
        setItems((p) =>
          upsertStreamingThinking(p, chunk, {
            streamId: streamId || undefined,
          })
        );
      } else if (chunk.trim()) {
        // Non-delta dumps still seal open pilot prose (legacy ring frames).
        setItems((p) => appendNonStreamingThinking(finalizeOpenPilotBubble(p), chunk));
      }
    } else if (ev.kind === "stream_item_done") {
      const streamId = d.stream_id != null ? String(d.stream_id) : "";
      clearWaitHintOnProgress();
      flushTypewriter();
      // Missing/empty stream_id: seal every open stream surface for this turn
      // (mirror tool_prep) so nothing is left with streaming:true forever.
      if (!streamId) {
        setItems((p) => sealOpenStreamSurfaces(p));
        return;
      }
      setItems((p) => sealStreamById(p, streamId));
    } else if (ev.kind === "tool_prep") {
      const name = String(d.name || "").trim();
      const callId = String(d.id || "").trim();
      if (!name && !callId) return;
      clearWaitHintOnProgress();
      setCompactingStatus(null);
      if (refreshBusyChrome()) {
        setStatus((prev) =>
          prev === "streaming" || prev === "executing" ? prev : "thinking"
        );
      }
      // Flush buffered typewriter text into the open bubble BEFORE sealing so
      // pre-tool narration stays above the tool card (never orphans after it).
      flushTypewriter();
      // Seal thinking + assistant surfaces; tool cards only ever hold tool data.
      setItems((p) =>
        upsertToolPrep(sealOpenStreamSurfaces(p), name || "tool_call", {
          goal: d.goal != null ? String(d.goal) : undefined,
          note: d.note != null ? String(d.note) : undefined,
          id: callId || undefined,
          status: d.status != null ? String(d.status) : undefined,
        })
      );
    } else if (ev.kind === "message_delta") {
      clearWaitHintOnProgress();
      setCompactingStatus(null);
      if (refreshBusyChrome()) setStatus("streaming");
      // Ensure a streaming bubble exists. When the turn already has tool
      // cards (Cursor CLI / investigation), paint deltas instantly — the
      // typewriter over an open Investigating fold reads as chat "loading
      // from top to bottom" after hard commands. Bare prose turns still
      // use the cadence typewriter.
      //
      // Identity-bearing deltas (Codex/Sol) append to the matching stream_id
      // surface without sealing thinking — dual channels stay open together.
      const chunk = d.text || "";
      if (!chunk) return;
      const streamId = d.stream_id != null ? String(d.stream_id) : "";
      const channel = d.channel != null ? String(d.channel) : "";
      if (streamId) {
        flushTypewriter();
        setItems((p) => {
          let next = p;
          // Final-answer item start seals open progress surfaces.
          if (channel === "answer") {
            for (const it of p) {
              if (
                it.kind === "msg"
                && it.msg.role === "assistant"
                && it.msg.streaming
                && it.msg.channel === "progress"
                && it.msg.stream_id
                && it.msg.stream_id !== streamId
              ) {
                next = sealStreamById(next, it.msg.stream_id);
              }
            }
          }
          // Cover BEFORE ensure. After stream_item_done the matching bubble
          // is streaming:false, so ensure would append an empty open row and
          // appendStreamingTextToItems would fill it (cover is skipped while
          // any pilot stream is open).
          if (sealedAssistantCoversDelta(next, chunk)) {
            itemsRef.current = next;
            return next;
          }
          next = ensureAssistantStreamingBubble(next, {
            isPlan: planTurnRef.current,
            streamId,
            channel: channel || undefined,
            chunk,
          });
          next = appendStreamingTextToItems(next, chunk, {
            isPlan: planTurnRef.current,
            streamId,
            channel: channel || undefined,
          });
          itemsRef.current = next;
          return next;
        });
        return;
      }
      // React 19 may defer setState updaters (especially after setStatus /
      // setCompactingStatus above schedule lanes), so locals written inside
      // the updater are not readable at the call site. Gate against the
      // synchronous itemsRef mirror first; re-check inside the updater so
      // back-to-back SSE still sees React's true prev when the mirror lags.
      const snapshot = itemsRef.current;
      if (sealedAssistantCoversDelta(snapshot, chunk)) {
        return;
      }
      const investigating = turnHasLiveInvestigation(snapshot, true);
      setItems((p) => {
        if (sealedAssistantCoversDelta(p, chunk)) {
          itemsRef.current = p;
          return p;
        }
        const next = ensureAssistantStreamingBubble(p, { isPlan: planTurnRef.current });
        itemsRef.current = next;
        return next;
      });
      if (investigating) {
        flushTypewriter();
        appendStreamingText(chunk);
      } else {
        typeBufRef.current += chunk;
        startTypewriter();
      }
    } else if (ev.kind === "worker_delta") {
      // Live token stream from an inline swarm worker (the agentic adapter).
      // This is an EPHEMERAL preview: it renders in a height-capped, auto-
      // scrolling window (see Bubble) and is dropped when the action finalizes,
      // because the worker's real output arrives as swarm artifacts/summary.
      // Key each preview by worker_id so parallel implement/swarm workers keep
      // separate capped bubbles — never merge worker tokens into the pilot's
      // own message bubble, and never let several workers pile into one.
      // Commit any pending pilot typewriter buffer first, then append worker
      // text directly (never via the shared typeBuf) so channels cannot merge.
      if (d.kind === "text" && d.text) {
        clearWaitHintOnProgress();
        setCompactingStatus(null);
        if (refreshBusyChrome()) setStatus("streaming");
        flushTypewriter();
        const chunk = d.text || "";
        const workerId = String(d.worker_id || "").trim();
        setItems((p) => {
          let next = ensureWorkerStreamingBubble(p, {
            isPlan: planTurnRef.current,
            workerId: workerId || undefined,
          });
          next = appendStreamingTextToItems(next, chunk, {
            workerStream: true,
            isPlan: planTurnRef.current,
            workerId: workerId || undefined,
          });
          itemsRef.current = next;
          return next;
        });
      }
    } else if (ev.kind === "message") {
      setCompactingStatus(null);
      if (refreshBusyChrome()) setStatus("thinking");
      // Drain any queued typed text before finalizing, so the bubble is whole.
      flushTypewriter();
      setItems((p0) => finalizePilotMessage(p0, d.text, {
        isPlan: planTurnRef.current,
        // Backend flags prose already painted via message_delta so we merge
        // into the sealed bubble instead of appending a duplicate after tools.
        streamed: Boolean(d.streamed),
        ts: typeof d.ts === "number" && Number.isFinite(d.ts) ? d.ts : undefined,
      }));
    } else if (ev.kind === "action_start") {
      clearWaitHintOnProgress();
      setCompactingStatus(null);
      if (refreshBusyChrome()) setStatus("executing");
      // Flush typewriter before seal inside appendActionStartCard so buffered
      // prose cannot land after the tool card.
      flushTypewriter();
      // Idempotent: a late/replayed action_start with the same id must not
      // stack another card (session-switch SSE race → infinite Investigated).
      // Default tool cards to collapsed always: they used to mount open while
      // running and snap shut on action_result, which read as a flicker.
      setItems((p) => (d.kind === "run_swarm" ? dropSwarmToolPrep(p, d) : appendActionStartCard(p, d)));
    } else if (ev.kind === "action_result") {
      if (d.todos && Array.isArray(d.todos.phases)) {
        const todoSid = String(d.session_id || "").trim();
        if (todoSid) publishSessionTodos(d.todos, todoSid);
      }
      // A nested session started or changed: show its chip and rail row now.
      if (d.kind === "nested_session") void refreshSessionStateFeed(true);
      clearWaitHintOnProgress();
      setCompactingStatus(null);
      // Late command/batch terminal receipts after assistant_done must update
      // cards without reopening thinking / Stop / Steer chrome.
      if (refreshBusyChrome()) setStatus("thinking");
      // The swarm is done: its structured artifacts/summary land below. Drop
      // the ephemeral worker-stream PREVIEW entirely -- do not convert it into
      // a trailing "reasoning" row (that duplicated the answer and burned
      // scroll/attention). A non-worker streaming bubble (the pilot's own
      // narration) is still finalized in place.
      flushTypewriter();
      setItems((p) => {
        let next = d.kind === "run_swarm" ? dropWorkerStreamBubbles(p) : applyActionResultCard(p, d);
        // Sync run_swarm early failures emit action_result(error) without a
        // swarm_result — flip the matching local-swarm pill off the spinner.
        if (d.error) next = failSwarmPendingForActionError(next, d.id);
        return next;
      });
      if (d.kind === "run_command" && d.job_id) {
        setPendingJobIds(ids => pendingJobIdsAfterCommandResult(ids, d));
      }
      if (d.error && d.id) {
        const localId = localSwarmJobId(d.id);
        setPendingJobIds((ids) => ids.filter((id) => id !== localId));
      }
      // Fallback: if the card carries an auth_failure but the dedicated
      // swarm_auth_failure event was missed, still raise the loud banner so a
      // dead key is never buried in a quiet "completed" card. Deduped by id.
      if (d.auth_failure) {
        setItems((p) => appendAuthFailure(p, d.auth_failure, d.id));
      }
      if (d.artifacts && !d.error) onArtifacts(d.artifacts);
      onJobChange();
      // Host-tool turns meter per step — refresh StatusBar without waiting
      // for the 10s idle poll (Cursor CLI still lands meters at stream end).
      requestUsageRefresh();
      // Path-bearing file mutations (write_file / edit_file / hash_edit): fan out
      // even when the pre-write checkpoint was skipped or failed, so Files / SCM
      // / open editors stay fresh without waiting for a later checkpoint SSE.
      const resultTypes = Array.isArray(d.types) ? d.types.map(String) : [];
      if (
        !d.error
        && resultTypes.includes("file")
        && typeof d.path === "string"
        && d.path.trim()
      ) {
        notifyWorkspaceMutated(d.path.trim());
      }
      setItems((prev) => {
        const cardItem = prev.find((it) => it.kind === "card" && it.card.id === d.id);
        if (
          cardItem
          && cardItem.kind === "card"
          && (cardItem.card.kind === "open_project" || cardItem.card.kind === "relocate_session")
          && !d.error
        ) {
          window.dispatchEvent(new Event("harness-config-changed"));
          // Prefer the resolved path from action_result (workspace_root/path).
          // Card.goal can be "(workspace root)" when relocate used
          // workspace_root without path — that used to skip the left-rail
          // expand/refresh and leave the project invisible until a tab flip.
          const root = workspaceRootFromActionResult(d, cardItem.card.goal);
          if (root && root !== "(workspace root)") {
            window.dispatchEvent(new CustomEvent("harness-session-relocated", {
              detail: {
                workspace_root: root,
                session_id: String(d.session_id || "").trim(),
              },
            }));
          }
        }
        return prev;
      });
    } else if (ev.kind === "auto_status") {
      // Progress receipt only — keep turnOpen sticky until auto_halt / Stop.
      if (refreshBusyChrome()) setStatus("executing");
      setItems((p) => appendAutoStatus(p, d.cycle || 0, d.snapshot));
    } else if (ev.kind === "quality_gate") {
      // Host quality GATE receipt (fail/skip/budget-halt/pass) — thin chrome.
      setItems((p) => appendQualityGate(p, d));
    } else if (ev.kind === "verifying") {
      setItems((p) => appendVerifying(p, { cmd: d.cmd, auto: Boolean(d.auto) }));
    } else if (ev.kind === "auto_verify") {
      setItems((p) => appendAutoVerify(p, {
        passed: Boolean(d.passed),
        command: d.command,
        output_excerpt: d.output_excerpt,
      }));
    } else if (ev.kind === "verification") {
      setItems((p) => appendVerification(p, {
        passed: Boolean(d.passed),
        output: d.output,
        cmd: d.cmd,
      }));
    } else if (ev.kind === "distilled") {
      // Only surface self-learning when it produced something WORTH the user's
      // attention -- a newly PROPOSED skill or rule(s). Skips, duplicates, and
      // "insufficient findings" are the 99% case and stay silent (they are not
      // actionable; announcing them is pure noise).
      const notice = formatDistilledNotice(d);
      if (notice) {
        setDistillNotice(notice);
        // Quiet footnote: auto-fade after 8s so it never lingers like a push notif.
        setSafeTimeout(() => setDistillNotice((cur) => (cur === notice ? null : cur)), 8000);
      }
    } else if (ev.kind === "auto_halt") {
      const settle = settleFromAutoHalt(d.reason);
      paintTurnSettle(settle);
      setItems((p) => withTerminalChip(appendAutoHalt(p, d.reason || "", d.snapshot), settle));
    } else if (ev.kind === "swarm_pending") {
      const job_ids = d.job_ids || [];
      const status = swarmPendingWireStatus(d.status);
      setPendingJobIds((p) => pendingJobIdsAfterSwarmPending(p, job_ids, status));
      setItems((p) => appendSwarmPending(p, job_ids, d.objective || "", status));
    } else if (ev.kind === "checkpoint") {
      setItems((p) => appendCheckpoint(p, d));
      // Checkpoint proves the workspace changed; fan out to Files + SCM too.
      notifyWorkspaceMutated(
        typeof d.path === "string" && d.path.trim() ? d.path.trim() : undefined,
      );
    } else if (ev.kind === "swarm_result") {
      handleSwarmResult(d);
    } else if (ev.kind === "session_note") {
      const note = parseSessionNote(d);
      if (note) setItems((p) => appendSessionNote(p, note));
    } else if (ev.kind === "steer") {
      // The turn read a waiting message: it leaves the queue box and joins the chat here.
      flushTypewriter();
      setItems((p) => appendSteer(p, steerRow(d)));
      refreshQueue();
    } else if (ev.kind === "pending_review") {
      // DiffReview hold: transcript receipt + pop Review tab (R1 parity).
      setItems((p) => appendPendingReview(p, d));
      focusReviewTabAndRefresh();
    } else if (ev.kind === "pilot_resume") {
      // A background job finished and the backend injected a continuation into
      // history. Queue a keep-alive turn; it fires from this turn's onDone.
      resumeQueuedRef.current = true;
    } else if (ev.kind === "queued_prompt") {
      // The backend drained one item off the server-side prompt queue and
      // started running it as the next turn IN THE SAME STREAM. It already
      // appended the prompt to history, but the transcript UI never saw a
      // user message for it -- so the queued turn ran invisibly (no "you
      // said X" bubble). Render the user bubble here so the auto-run queued
      // prompt shows up in chat exactly like a normally-sent turn. Then
      // refetch so the chip list drops it and promotes the next item.
      if (d.text) {
        const qImgs: string[] = Array.isArray(d.images) ? d.images : [];
        setItems((p) => appendQueuedPromptUserBubble(p, d.text, qImgs, typeof d.literal === "string" ? d.literal : ""));
      }
      refreshQueue();
    } else if (ev.kind === "assistant_done" && d.terminal === false) {
      // The end of one Autopilot round. The run goes on until auto_halt, so
      // the turn and its Stop button stay.
      flushTypewriter();
      setItems((p) => hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(p)));
      fetchContextUsage();
      requestUsageRefresh();
    } else if (ev.kind === "assistant_done") {
      // Interrupt/error already sealed this turn. A later assistant_done
      // (often stop_cause=natural) must not flip Done over Stopped/Continue.
      // A provider-EOF settle is different: the client made it because its
      // stream closed with no terminal, so the backend record replaces it.
      const replacesEof = turnSettledRef.current
        && assistantDoneSupersedes(lastSettleRef?.current);
      if (turnSettledRef.current && !replacesEof) {
        flushTypewriter();
        setCompactingStatus(null);
        setPendingJobIds(ids => ids.filter(id => !id.startsWith("local-swarm-")));
        const sealedIds = pendingJobIdsRef.current;
        setItems((p) =>
          reconcileOrphanInvestigationCards(
            finalizeOrphanSwarmPills(
              hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(p)),
              sealedIds,
            ),
            sealedIds,
          ),
        );
        return;
      }
      // Sync local-swarm-* ids finish inside the turn; anything still spinning
      // for those is an orphan. Background job_*/local-* stay live so their
      // pills keep spinning until swarm_result arrives.
      setPendingJobIds(ids => ids.filter(id => !id.startsWith("local-swarm-")));
      const liveIds = pendingJobIdsRef.current;
      const awaitHint = waitHintForAssistantDone(liveIds);
      const settle = settleFromAssistantDone({
        stopCause: d.stop_cause,
        finishReason: d.finish_reason,
        incompleteReason: d.incomplete_reason,
        liveJobs: Boolean(awaitHint),
      });
      paintTurnSettle(settle, awaitHint);
      // Drain + seal any remaining live surfaces so a turn cannot close with an
      // open typewriter / streaming bubble still painted as in-flight.
      flushTypewriter();
      setItems((p) =>
        withTerminalChip(
          reconcileOrphanInvestigationCards(
            finalizeOrphanSwarmPills(
              // Cursor CLI often paints the finale before buffered tool_call
              // events; hoist late cards/thinking under that readout into the fold.
              hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(
                replacesEof ? dropProviderEofChip(p) : p,
              ), { stopped: Boolean(settle.explanation) }),
              liveIds,
            ),
            liveIds,
          ),
          settle,
        ),
      );
      fetchContextUsage();
      // StatusBar tok/$ polls /api/usage on a slow cadence — nudge it at turn
      // end so Cursor CLI (single long stream, meters land at done) updates now.
      requestUsageRefresh();
      // Backend may also set_title_if_default; refresh meters/title if the
      // optimistic first-send rename missed or the server derived a different slug.
      window.dispatchEvent(new Event("harness-config-changed"));
    } else if (ev.kind === "error") {
      const errText = String(d.error || d.message || "");
      // Route fallbacks arrive as `notice` kind=wait. An `error` is terminal
      // unless the backend explicitly marks it `terminal: false`.
      if (d.terminal === false && isProviderFailureWaitHint(errText)) {
        const recovered =
          turnSettledRef.current
          || Boolean(typeBufRef.current)
          || hasPartialAssistantAnswer(itemsRef.current)
          || turnHasLiveProgressSignal(itemsRef.current);
        if (recovered) {
          clearWaitHintOnProgress();
          return;
        }
        const hint = truncateWaitHint(errText);
        if (
          hint
          && noticeShouldLatchWaitHint(hint, {
            hasLiveProgress: false,
            turnSettled: turnSettledRef.current,
          })
        ) {
          setWaitHint(hint);
        }
        return;
      }
      const settle = settleFromStreamError(d, d.terminal_cause);
      paintTurnSettle(settle);
      setCompactingStatus(null);
      setPendingJobIds(ids => ids.filter(id => !id.startsWith("local-swarm-")));
      const liveIds = pendingJobIdsRef.current;
      setItems((p) =>
        withTerminalChip(
          reconcileOrphanInvestigationCards(
            finalizeOrphanSwarmPills(
              hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(p), { stopped: Boolean(settle.explanation) }),
              liveIds,
            ),
            liveIds,
          ),
          settle,
        ),
      );
    } else if (ev.kind === "interrupted") {
      // Harness cancel/steer interrupt — settle like Stop (no false abort bubble).
      const settle = settleFromInterrupted();
      paintTurnSettle(settle);
      setCompactingStatus(null);
      setPendingJobIds(ids => ids.filter(id => !id.startsWith("local-swarm-")));
      const liveIds = pendingJobIdsRef.current;
      flushTypewriter();
      setItems((p) =>
        withTerminalChip(
          reconcileOrphanInvestigationCards(
            finalizeOrphanSwarmPills(
              hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(p), { stopped: Boolean(settle.explanation) }),
              liveIds,
            ),
            liveIds,
          ),
          settle,
        ),
      );
    } else if (ev.kind === "done") {
      // Framing-only sentinel: transport, never proof of a completed turn.
      if (turnSettledRef.current) return;
      flushTypewriter();
      setPendingJobIds(ids => ids.filter(id => !id.startsWith("local-swarm-")));
      const liveIds = pendingJobIdsRef.current;
      const settle = settleFromFramingDone({
        turnSettled: false,
        hasPartialAnswer: hasPartialAssistantAnswer(itemsRef.current),
      });
      if (settle.kind === "already_settled") return;
      paintTurnSettle(settle);
      setCompactingStatus(null);
      setItems((p) =>
        withTerminalChip(
          reconcileOrphanInvestigationCards(
            finalizeOrphanSwarmPills(
              hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(p), { stopped: Boolean(settle.explanation) }),
              liveIds,
            ),
            liveIds,
          ),
          settle,
        ),
      );
    }
  };
}
