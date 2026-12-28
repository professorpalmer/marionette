import { describe, expect, it, afterEach, vi } from "vitest";
import { transcriptFingerprint, transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { clearToolPrepPlaceholders, coalesceThinkingChunk, sanitizeThinkingStatusGlue, hoistCardsBeforeTrailingFinals, upsertStreamingThinking, upsertToolPrep } from "../components/conversation/thinkingToolPrep";
import { isChatEventsLiveOpenMiss, liveWatchCloseDecision, nextAppliedCursor } from "../components/conversation/chatEvents";
import {
  formatWorkspaceOpenLeaseExhaustedMessage,
  isWorkspaceOpenLeaseExhausted,
} from "../components/conversation/leaseExhausted";
import { composerStatusFromRunner } from "../components/conversation/composerStatus";
import { formatMentionListingCapMessage, isBuiltInSlashCommand } from "../components/conversation/slashCommands";
import { filterTabsAfterDelete, remapActiveTabAfterRename, remapTabsAfterRename } from "../components/conversation/tabPaths";
import { appendStreamingTextToItems, findStreamingBubbleIdx } from "../components/conversation/streamBubbles";
import { derivePillStatus } from "../components/conversation/pillStatus";
import { workspaceLeafName } from "../components/conversation/workspaceDisplay";
import {
  statusPillClickable,
  statusPillDotClass,
  statusPillHoverText,
  statusPillLabel,
  statusPillTextClass,
} from "../components/conversation/StatusPill";
import { appendActionStartCard, appendAuthFailure, appendAutoHalt, appendAutoStatus, appendCommandApproval, appendCommandBlocked, appendPendingReview, appendSwarmPending, applySwarmResultToItems, focusReviewTabAndRefresh, swarmResultOutcome, ensureAssistantStreamingBubble, ensureWorkerStreamingBubble, finalizeOrphanSwarmPills, finalizePilotMessage, finalizeStreamingBubbleOnActionResult, formatDistilledNotice, formatWikiAutoIngestNotice, foldSwarmLiveJobsAfterReload, mergeJobActionsIntoItems, reconcileOrphanInvestigationCards, sealOpenStreamSurfaces, appendCompaction, appendStopHonestyNotice, appendVaultCite, compactionAbortLabel, compactionSuccessLabel, vaultCiteChipLabel, noticeIsHonestyTranscript, noticeIsStopHonesty, noticeShowsWaitHint, patchCardInItems, shouldPaintThinking, truncateWaitHint, updateCommandApproval, workspaceRootFromActionResult } from "../components/conversation/streamApply";
import {
  clearComposerAttachmentCache,
  peekComposerAttachments,
  releaseDroppedComposerAttachmentPreviews,
  resolveComposerAttachmentsOnSwitch,
  writeComposerAttachments,
} from "../components/conversation/composerAttachmentCache";
import { classifyLocalSlashCommand, composerEnterAction, executeSendGate, pilotSetupBlocksDispatch, appendCompactResult, appendCompactFailure, compactFailureIsNoop, formatCompactErrorMessage, formatHelpSlashReply, localSlashPaletteAction, runEditMessageFlow, shouldBlockEmptySend, shouldSteerWhileBusy } from "../components/conversation/composerSend";
import { runCommandPaletteAction } from "../lib/commandPalette";
import {
  appendMentionsToInput,
  buildCodebaseInsert,
  buildFolderInsert,
  buildMentionInsert,
  buildSymbolInsert,
  clampSelectIndex,
  codebaseMentionMatches,
  codebaseQueryFromMentionSearch,
  cycleSelectIndex,
  detectComposerTrigger,
  filterMentionPaths,
  collectFilesFromDirectoryEntry,
  DROP_FOLDER_FILE_CAP,
  droppedDirectoryPlan,
  droppedPathIsDirectory,
  mentionTokenForDroppedPath,
  normalizeOsPath,
  pathIsInsideRepo,
  pathReferenceForLargeDrop,
  resolveDroppedOsPath,
  UPLOAD_MAX_BYTES,
  uploadErrorMessage,
  type DirectoryEntryLike,
} from "../components/conversation/composerInput";
import { reorderByDrag } from "../components/conversation/queueOps";
import {
  notifyPrefEnabled,
  shouldShowCompletionNotification,
  soundPrefEnabled,
} from "../components/conversation/completionNotify";
import {
  chooseResolvedFilePath,
  closeTabResult,
  otherTabsHaveDirty,
  setTabDirty,
  tabHasDirty,
  upsertOpenTab,
} from "../components/conversation/openFileTabs";
import { preserveOrThinking, runnersBusyTickDecision, staleLocalStreamTickDecision, userStoppedBusyChrome } from "../components/conversation/runnersBusy";
import {
  contextUsagePercent,
  formatTokenK,
  normalizeContextUsage,
} from "../components/conversation/contextUsageColors";
import { FEED_REPIN_THRESHOLD_PX, FEED_SETTLE_STABLE_FRAMES, FEED_SETTLE_TIMEOUT_MS, isPinnedToBottom, nextFeedPinState, pinStateFromScrollGeometry, settleFrameResult, shouldUnpinOnTouchMove, shouldUnpinOnWheel } from "../components/conversation/feedScroll";
import {
  STREAM_ABORT_MESSAGE,
  streamOnDoneDecision,
  streamOnErrorDecision,
} from "../components/conversation/streamTerminal";
import {
  appendMemoryProposal,
  classifySwarmPollEvent,
} from "../components/conversation/swarmPoll";
import type { Item } from "../components/TranscriptList";

function msg(role: "user" | "assistant", text: string, streaming = false): Item {
  return { kind: "msg", msg: { role, text, streaming } };
}

describe("transcriptItems module", () => {

  it("finalizePilotMessage merges a sealed finale while a prior bubble is still streaming", () => {
    const finale =
      "Catalog scrape finished. 48 pages indexed, 3 timeouts, no auth failures.";
    const items: Item[] = [
      msg("user", "scrape the catalog"),
      msg("assistant", finale, true),
      {
        kind: "card",
        card: {
          id: "c1",
          goal: "catalog.html",
          cwd: null,
          kind: "web_fetch",
          running: false,
          open: false,
        },
      },
    ];
    const out = finalizePilotMessage(items, finale, { streamed: true });
    const assistants = out.filter((i) => i.kind === "msg" && i.msg.role === "assistant");
    expect(assistants).toHaveLength(1);
    if (assistants[0].kind === "msg") {
      expect(assistants[0].msg.text).toBe(finale);
      expect(assistants[0].msg.streaming).toBeFalsy();
    }
  });

  it("transcriptFingerprint distinguishes thinking and tool_prep", () => {
    const base: Item[] = [msg("user", "hi")];
    const withThink: Item[] = [
      ...base,
      { kind: "thinking", text: "reason", streaming: true, id: "t1" },
    ];
    const withPrep: Item[] = [...base, { kind: "tool_prep", name: "read_file" }];
    expect(transcriptFingerprint(withThink)).not.toBe(transcriptFingerprint(base));
    expect(transcriptFingerprint(withPrep)).not.toBe(transcriptFingerprint(base));
    expect(transcriptFingerprint(withThink)).not.toBe(transcriptFingerprint(withPrep));
  });

  it("drops run_swarm ActionCards and hydrates the SwarmResult owner", () => {
    const items = transcriptResponseToItems({
      display: [
        {
          type: "card",
          id: "call-swarm",
          kind: "run_swarm",
          goal: "audit",
          cwd: "/repo",
          result: { job_id: "job_abcdef012345", status: "complete" },
        },
        {
          type: "swarm_result",
          job_id: "job_abcdef012345",
          applied: true,
          files: [],
          summary: "one finding",
          error: null,
          objective: "audit",
          cwd: "/repo",
          artifacts: [{ id: "artifact-a", type: "finding", headline: "Evidence" }],
          artifact_delivery: {
            pm_artifacts: 1,
            available_to_inspect: 1,
            complete: true,
            missing: [],
          },
        },
      ],
    });

    expect(items.filter((item) => item.kind === "card")).toHaveLength(0);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      kind: "swarm_result",
      job_id: "job_abcdef012345",
      objective: "audit",
      cwd: "/repo",
      artifact_delivery: { pm_artifacts: 1, available_to_inspect: 1, complete: true },
    });
  });
});

describe("thinkingToolPrep module", () => {
  it("upsertToolPrep accumulates distinct call ids and clear removes placeholders", () => {
    let items: Item[] = [msg("user", "go")];
    items = upsertToolPrep(items, "Read", { id: "call-1", goal: "a.ts" });
    items = upsertToolPrep(items, "Read", { id: "call-2", goal: "b.ts" });
    const cards = items.filter((i) => i.kind === "card");
    expect(cards).toHaveLength(2);
    expect(clearToolPrepPlaceholders(items).every((i) => i.kind !== "tool_prep")).toBe(true);
    expect(clearToolPrepPlaceholders(items).every((i) => i.kind !== "card")).toBe(true);
  });

  it("coalesceThinkingChunk keeps identical/stale/extension and merges partial overlap", () => {
    expect(coalesceThinkingChunk("hello", "")).toBe("hello");
    expect(coalesceThinkingChunk("", "hello")).toBe("hello");
    expect(coalesceThinkingChunk("hello", "hello")).toBe("hello");
    // Stale prefix snapshot — keep the longer existing text.
    expect(coalesceThinkingChunk("hello world", "hello")).toBe("hello world");
    // Strict extension snapshot — replace with the longer chunk.
    expect(coalesceThinkingChunk("hello", "hello world")).toBe("hello world");
    // Partial overlap — merge at the longest shared boundary.
    expect(coalesceThinkingChunk("hello world", "world foo")).toBe("hello world foo");
    expect(coalesceThinkingChunk("abcXYZdef", "XYZdefGHI")).toBe("abcXYZdefGHI");
    // No overlap — append.
    expect(coalesceThinkingChunk("alpha", "beta")).toBe("alphabeta");
  });

  it("coalesceThinkingChunk never glues status headlines with ****", () => {
    expect(
      coalesceThinkingChunk(
        "Investigating branch list UI issue",
        "****Searching CodeGraph for branch logic",
      ),
    ).toBe("Searching CodeGraph for branch logic");
    expect(coalesceThinkingChunk("Planning…", "Validating…")).toBe("Validating…");
    expect(coalesceThinkingChunk("redesign", "****")).toBe("redesign");
    expect(coalesceThinkingChunk("redesign", "****Finalizing...")).toBe("Finalizing...");
    expect(coalesceThinkingChunk("Diagnosing…", "****Inspecting…")).toBe("Inspecting…");
    expect(sanitizeThinkingStatusGlue("Diagnosing…****Inspecting…")).toBe("Inspecting…");
    expect(sanitizeThinkingStatusGlue("hello****Inspecting…")).toBe("Inspecting…");
  });
});

describe("chatEvents module", () => {

  it("nextAppliedCursor prefers the highest frame or replay cursor", () => {
    expect(nextAppliedCursor(1, [{ cursor: 2 }, { cursor: 4 }], 3)).toBe(4);
    expect(nextAppliedCursor(5, [{ cursor: 2 }], 6)).toBe(6);
  });

  it("classifies live-watch close as settle, one reconnect, or store fallback", () => {
    expect(liveWatchCloseDecision({
      sawTerminal: true,
      openMiss: false,
      reconnectUsed: false,
    })).toBe("settle");
    expect(liveWatchCloseDecision({
      sawTerminal: false,
      openMiss: true,
      reconnectUsed: false,
    })).toBe("fallback");
    expect(liveWatchCloseDecision({
      sawTerminal: false,
      openMiss: false,
      reconnectUsed: false,
    })).toBe("reconnect");
    expect(liveWatchCloseDecision({
      sawTerminal: false,
      openMiss: false,
      reconnectUsed: true,
    })).toBe("fallback");
    expect(isChatEventsLiveOpenMiss(new Error("stream /api/chat/events -> 409"))).toBe(true);
    expect(isChatEventsLiveOpenMiss({ status: 409, code: "http_error" })).toBe(true);
    expect(isChatEventsLiveOpenMiss(new Error("network"))).toBe(false);
    expect(isChatEventsLiveOpenMiss({ status: 500, code: "backend_error" })).toBe(false);
  });
});

describe("leaseExhausted + composerStatus modules", () => {
  it("formats capacity-only lease copy", () => {
    expect(
      formatWorkspaceOpenLeaseExhaustedMessage({
        code: "lease_exhausted",
        max_concurrent: 2,
        active_count: 2,
      }),
    ).toMatch(/2\/2/);
    expect(isWorkspaceOpenLeaseExhausted({ code: "lease_exhausted" })).toBe(true);
  });

  it("composerStatusFromRunner ignores attaching cold builds", () => {
    expect(composerStatusFromRunner("s", { s: "attaching" }, false)).toBe("idle");
    expect(composerStatusFromRunner(null, { s: "running" }, false)).toBeNull();
  });
});

describe("slashCommands + mention listing", () => {

  it("formats mention listing caps", () => {
    expect(formatMentionListingCapMessage({ total: 5000, capped: 1000 })).toMatch(/Showing .+ of .+/);
    expect(formatMentionListingCapMessage({ capped: 2000 })).toMatch(/capped at/i);
    expect(formatMentionListingCapMessage({})).toMatch(/capped/i);
    expect(
      formatMentionListingCapMessage({ folders_total: 40, folders_capped: 10 }),
    ).toMatch(/10.+of.+40.+folders/i);
  });
});

describe("tabPaths module", () => {

  it("filters deletes and remaps renames including nested paths", () => {
    const tabs = [
      { path: "src/a.ts", isDirty: false },
      { path: "src/nested/b.ts", isDirty: true },
      { path: "keep.ts", isDirty: false },
    ];
    expect(filterTabsAfterDelete(tabs, "src").map((t) => t.path)).toEqual(["keep.ts"]);
    const renamed = remapTabsAfterRename(tabs, "src", "lib");
    expect(renamed.map((t) => t.path)).toEqual(["lib/a.ts", "lib/nested/b.ts", "keep.ts"]);
    expect(remapActiveTabAfterRename("src/nested/b.ts", "src", "lib")).toBe("lib/nested/b.ts");
    expect(remapActiveTabAfterRename("src", "src", "lib")).toBe("lib");
    expect(remapActiveTabAfterRename("chat", "src", "lib")).toBe("chat");
  });
});

describe("streamBubbles module", () => {

  it("keys workerStream bubbles by worker_id so parallel workers do not collide", () => {
    let items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "swarm" } },
    ];
    items = ensureWorkerStreamingBubble(items, { workerId: "local-aa" });
    items = appendStreamingTextToItems(items, "a1", {
      workerStream: true,
      workerId: "local-aa",
    });
    items = ensureWorkerStreamingBubble(items, { workerId: "local-bb" });
    items = appendStreamingTextToItems(items, "b1", {
      workerStream: true,
      workerId: "local-bb",
    });
    items = appendStreamingTextToItems(items, "a2", {
      workerStream: true,
      workerId: "local-aa",
    });

    const workers = items.filter(
      (i): i is Extract<Item, { kind: "msg" }> =>
        i.kind === "msg" && i.msg.workerStream === true,
    );
    expect(workers).toHaveLength(2);
    expect(workers[0].msg.worker_id).toBe("local-aa");
    expect(workers[0].msg.text).toBe("a1a2");
    expect(workers[1].msg.worker_id).toBe("local-bb");
    expect(workers[1].msg.text).toBe("b1");

    expect(
      findStreamingBubbleIdx(items, {
        workerStreamOnly: true,
        workerId: "local-aa",
      }),
    ).toBe(1);
    expect(
      findStreamingBubbleIdx(items, {
        workerStreamOnly: true,
        workerId: "local-bb",
      }),
    ).toBe(2);

    const dropped = finalizeStreamingBubbleOnActionResult(items);
    expect(
      dropped.some(
        (i) => i.kind === "msg" && i.msg.workerStream === true,
      ),
    ).toBe(false);
  });
});

describe("pillStatus + workspaceDisplay + StatusPill chrome", () => {

  it("workspaceLeafName and StatusPill helpers stay calm Cursor chrome", () => {
    expect(workspaceLeafName("C:\\Users\\me\\proj", undefined)).toBe("proj");
    expect(workspaceLeafName("C:\\Users\\me\\.pmharness\\home", "C:\\Users\\me\\.pmharness\\home")).toBe("Home");
    expect(statusPillLabel("thinking", "Investigating · read_file")).toBe("Investigating · read_file");
    expect(statusPillLabel("investigating")).toBe("Investigating…");
    expect(statusPillLabel("executing")).toBe("Investigating…");
    expect(statusPillLabel("thinking")).toBe("Still working…");
    expect(statusPillLabel("streaming")).toBe("Still working…");
    expect(statusPillLabel("awaiting_swarm")).toBe("Still working…");
    expect(statusPillLabel("idle", "x")).toBe("Ready");
    expect(statusPillLabel("idle")).toBe("Ready");
    expect(statusPillLabel("done")).toBe("Done");
    expect(statusPillLabel("interrupted")).toBe("Stopped");
    expect(statusPillLabel("error")).toBe("Error");
    expect(
      derivePillStatus({
        transcriptStale: false,
        answerChromeIdle: false,
        liveInvestigation: false,
        turnOpen: false,
        status: "idle",
        turnLifecycle: "interrupted",
      }),
    ).toBe("interrupted");
    expect(statusPillLabel("error", "Desktop bridge is missing")).toBe("Error");
    expect(statusPillHoverText("error", "Desktop bridge is missing")).toBe("Desktop bridge is missing");
    expect(statusPillHoverText("idle")).toBe("idle");
    expect(statusPillTextClass("error")).toContain("risk");
    expect(statusPillDotClass("streaming")).toContain("animate-pulse");
    expect(statusPillDotClass("investigating")).toContain("animate-pulse");
    expect(statusPillClickable("awaiting_swarm", undefined, () => {})).toBe(true);
    expect(statusPillClickable("investigating", "Investigating…", () => {})).toBe(true);
    expect(statusPillClickable("thinking", undefined, () => {})).toBe(false);
    expect(statusPillClickable("idle", "x", () => {})).toBe(false);
  });
});

describe("streamApply module", () => {
  it("patches cards and dedupes auth_failure banners", () => {
    const items: Item[] = [
      {
        kind: "card",
        card: {
          id: "c1",
          goal: "read",
          cwd: null,
          kind: "read_file",
          running: true,
          open: false,
        },
      },
    ];
    const patched = patchCardInItems(items, "c1", { running: false, open: false });
    expect((patched[0] as Extract<Item, { kind: "card" }>).card.running).toBe(false);
    const once = appendAuthFailure(items, "bad key", "c1");
    const twice = appendAuthFailure(once, "bad key", "c1");
    expect(twice.filter((i) => i.kind === "auth_failure")).toHaveLength(1);
  });

  it("held_for_review / analysis_ok are not failed applies", () => {
    expect(swarmResultOutcome({
      applied: false,
      error: null,
      held_for_review: true,
    })).toBe("held_for_review");
    expect(swarmResultOutcome({
      applied: false,
      error: null,
      analysis_ok: true,
    })).toBe("analysis_ok");
    expect(swarmResultOutcome({
      applied: false,
      error: null,
    })).toBe("failed");
    expect(swarmResultOutcome({
      applied: true,
      error: null,
    })).toBe("applied");

    let items: Item[] = [
      {
        kind: "swarm_pending",
        job_ids: ["job_held12345678"],
        objective: "ship patch",
        status: "running",
        terminal_job_ids: [],
      },
    ];
    items = applySwarmResultToItems(items, {
      job_id: "job_held12345678",
      objective: "ship patch",
      result: {
        applied: false,
        files: ["a.ts"],
        summary: "Patch held for review",
        error: null,
        held_for_review: true,
      },
    });
    expect(items[0]).toMatchObject({
      kind: "swarm_pending",
      status: "done",
      resolved: true,
    });
    expect(items[1]).toMatchObject({
      kind: "swarm_result",
      applied: false,
      held_for_review: true,
      error: null,
    });

    items = applySwarmResultToItems([], {
      job_id: "job_analysisok001",
      objective: "audit auth",
      result: {
        applied: false,
        files: [],
        summary: "FINDING: race",
        error: null,
        analysis_ok: true,
      },
    });
    expect(items[0]).toMatchObject({
      kind: "swarm_result",
      applied: false,
      analysis_ok: true,
      error: null,
    });
  });

  it("pending_review receipt is idempotent and focuses Review tab", () => {
    const kinds: string[] = [];
    const onEvt = (e: Event) => kinds.push(e.type);
    window.addEventListener("harness-focus-tab", onEvt);
    window.addEventListener("harness-reviews-refresh", onEvt);
    try {
      let items = appendPendingReview([], {
        id: "rev-abc12345",
        summary: "Held 2 files for review",
      });
      expect(items).toEqual([{
        kind: "pending_review",
        id: "rev-abc12345",
        summary: "Held 2 files for review",
      }]);
      items = appendPendingReview(items, {
        id: "rev-abc12345",
        summary: "Held 2 files for review",
      });
      expect(items).toHaveLength(1);
      focusReviewTabAndRefresh();
      expect(kinds).toEqual(["harness-focus-tab", "harness-reviews-refresh"]);
    } finally {
      window.removeEventListener("harness-focus-tab", onEvt);
      window.removeEventListener("harness-reviews-refresh", onEvt);
    }
  });

  it("run_parallel pill waits for all jobs and marks mixed waves partial", () => {
    let items: Item[] = [
      {
        kind: "swarm_pending",
        job_ids: ["local-a", "local-b"],
        objective: "Parallel wave",
        status: "running",
        terminal_job_ids: [],
      },
    ];
    items = applySwarmResultToItems(items, {
      job_id: "local-a",
      applied: true,
      files: [],
      summary: "ok",
      error: null,
    });
    expect(items[0]).toMatchObject({
      kind: "swarm_pending",
      status: "running",
      terminal_job_ids: ["local-a"],
    });

    items = applySwarmResultToItems(items, {
      job_id: "local-b",
      applied: false,
      files: [],
      summary: "boom",
      error: "PATCH DID NOT APPLY",
    });
    expect(items[0]).toMatchObject({
      kind: "swarm_pending",
      status: "partial",
      resolved: true,
    });
  });

  it("stop-path seal closes streaming surfaces then settles orphan cards", () => {
    // Mirrors Conversation.stop / assistant_done: seal → hoist late Cursor CLI
    // tools → finalizeOrphanSwarmPills → reconcileOrphanInvestigationCards.
    let items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
    ];
    items = ensureAssistantStreamingBubble(items);
    items = appendStreamingTextToItems(items, "Still drafting…");
    items = upsertStreamingThinking(items, "reasoning in flight");
    items = [
      ...items,
      {
        kind: "swarm_pending",
        job_ids: ["local-swarm-stop"],
        objective: "orphan on stop",
        status: "running",
        terminal_job_ids: [],
      },
      {
        kind: "card",
        card: {
          id: "orphan-stop-card",
          kind: "run_command",
          goal: "pytest",
          running: true,
          open: false,
        },
      },
    ];
    const liveIds: string[] = [];
    const next = reconcileOrphanInvestigationCards(
      finalizeOrphanSwarmPills(
        hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(items)),
        liveIds,
      ),
      liveIds,
    );

    const streamingMsgs = next.filter(
      (it) => it.kind === "msg" && it.msg.role === "assistant" && it.msg.streaming,
    );
    expect(streamingMsgs).toHaveLength(0);
    const openThinking = next.filter(
      (it) => it.kind === "thinking" && (it as { streaming?: boolean }).streaming,
    );
    expect(openThinking).toHaveLength(0);
    expect(next.find((it) => it.kind === "swarm_pending")).toMatchObject({
      status: "ended",
      resolved: true,
    });
    const card = next.find((it) => it.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(card.card.running).toBe(false);
  });

  it("running → done → pending replay stays one done row", () => {
    let items = appendSwarmPending([], ["local-swarm-a1"], "fix auth");
    items = applySwarmResultToItems(items, {
      job_id: "local-swarm-a1",
      objective: "fix auth",
      applied: true,
      files: [],
      summary: "ok",
      error: null,
    });
    expect(items.filter((it) => it.kind === "swarm_pending")).toHaveLength(1);
    expect(items[0]).toMatchObject({ status: "done", resolved: true });

    const lenBefore = items.length;
    items = appendSwarmPending(items, ["local-swarm-a1"], "fix auth");
    expect(items).toHaveLength(lenBefore);
    expect(items.filter((it) => it.kind === "swarm_pending")).toHaveLength(1);
    expect(items[0]).toMatchObject({ status: "done", resolved: true });
  });

  it("result alias updates the local-swarm pill in place (idempotent rehydrate)", () => {
    let items = appendSwarmPending([], ["local-swarm-a1"], "audit auth");
    items = applySwarmResultToItems(items, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      applied: true,
      files: ["a.ts"],
      summary: "done",
      error: null,
    });
    expect(items.filter((it) => it.kind === "swarm_pending")).toHaveLength(1);
    expect(items[0]).toMatchObject({ status: "done", resolved: true });
    expect(items.filter((it) => it.kind === "swarm_result")).toHaveLength(1);

    // Session-switch clears processed-job refs; re-applying must not grow the feed.
    const again = applySwarmResultToItems(items, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      applied: true,
      files: ["a.ts"],
      summary: "done",
      error: null,
    });
    expect(again).toBe(items);
    expect(again.filter((it) => it.kind === "swarm_result")).toHaveLength(1);

    // Reattach with richer reuse provenance must patch in place, not first-wins.
    const enriched = applySwarmResultToItems(items, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      applied: true,
      files: ["a.ts"],
      summary: "done",
      error: null,
      result: {
        applied: true,
        files: ["a.ts"],
        summary: "done",
        error: null,
        reuse_status: "partial",
        source_job_id: "local-src",
        reuse_reason: "subset_invalidated",
        invalidated_paths: ["harness/auth.py"],
        artifacts: [{
          id: "artifact-a",
          task_id: "task-a",
          sha256: "sha-a",
          type: "finding",
          headline: "Evidence A",
        }],
        artifact_delivery: {
          pm_artifacts: 1,
          available_to_inspect: 1,
          complete: true,
          missing: [],
        },
      },
    });
    expect(enriched.filter((it) => it.kind === "swarm_result")).toHaveLength(1);
    expect(enriched.find((it) => it.kind === "swarm_result")).toMatchObject({
      reuse_status: "partial",
      source_job_id: "local-src",
      invalidated_paths: ["harness/auth.py"],
      artifact_delivery: { pm_artifacts: 1, available_to_inspect: 1, complete: true },
    });

    // Later SSE correction: explicit false / fresh / [] must replace prior fields.
    const corrected = applySwarmResultToItems(enriched, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      result: {
        applied: false,
        files: ["a.ts"],
        summary: "corrected",
        error: "failed",
        reuse_status: "fresh",
        source_job_id: "",
        reuse_reason: "",
        invalidated_paths: [],
      },
    });
    expect(corrected.filter((it) => it.kind === "swarm_result")).toHaveLength(1);
    expect(corrected.find((it) => it.kind === "swarm_result")).toMatchObject({
      applied: false,
      reuse_status: "fresh",
      source_job_id: "",
      invalidated_paths: [],
      error: "failed",
    });

    // Error-only SSE correction must patch (not drop) when other fields omitted.
    const errorOnly = applySwarmResultToItems(corrected, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      result: {
        error: "timeout after retry",
      },
    });
    expect(errorOnly.find((it) => it.kind === "swarm_result")).toMatchObject({
      error: "timeout after retry",
      applied: false,
      reuse_status: "fresh",
      source_job_id: "",
      files: ["a.ts"],
      artifact_delivery: { pm_artifacts: 1, available_to_inspect: 1, complete: true },
    });

    // Files-only SSE correction; explicit [] clears, omitted files inherit.
    const filesOnly = applySwarmResultToItems(errorOnly, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      result: {
        files: ["b.ts", "c.ts"],
      },
    });
    expect(filesOnly.find((it) => it.kind === "swarm_result")).toMatchObject({
      files: ["b.ts", "c.ts"],
      error: "timeout after retry",
      applied: false,
    });
    const filesCleared = applySwarmResultToItems(filesOnly, {
      job_id: "job_deadbeef1234",
      objective: "audit auth",
      result: {
        files: [],
      },
    });
    expect(filesCleared.find((it) => it.kind === "swarm_result")).toMatchObject({
      files: [],
      error: "timeout after retry",
    });
  });

  it("swarm_result stream payload keeps environment_fingerprint and acceptance_criteria", () => {
    let items = appendSwarmPending([], ["local-swarm-a1"], "audit auth");
    items = applySwarmResultToItems(items, {
      job_id: "job_envdrift1234",
      objective: "audit auth",
      result: {
        applied: false,
        files: [],
        summary: "full swarm",
        error: null,
        reuse_status: "fresh",
        reuse_reason: "environment_changed",
        environment_fingerprint: "env-fp-stream",
        acceptance_criteria: ["  keep env stamp  ", "", "tests pass"],
        validation_fingerprint: "fp-stream",
      },
    });
    expect(items.find((it) => it.kind === "swarm_result")).toMatchObject({
      kind: "swarm_result",
      reuse_status: "fresh",
      reuse_reason: "environment_changed",
      environment_fingerprint: "env-fp-stream",
      acceptance_criteria: ["keep env stamp", "tests pass"],
      validation_fingerprint: "fp-stream",
    });

    // Corrective SSE: enrich then clear environment provenance in place.
    const enriched = applySwarmResultToItems(items, {
      job_id: "job_envdrift1234",
      objective: "audit auth",
      result: {
        applied: true,
        files: ["a.ts"],
        summary: "reused",
        error: null,
        reuse_status: "reused",
        source_job_id: "local-src",
        reuse_reason: "fingerprint_match",
        environment_fingerprint: "env-fp-enriched",
        acceptance_criteria: ["docs updated"],
      },
    });
    expect(enriched.find((it) => it.kind === "swarm_result")).toMatchObject({
      reuse_status: "reused",
      environment_fingerprint: "env-fp-enriched",
      acceptance_criteria: ["docs updated"],
      source_job_id: "local-src",
    });

    const cleared = applySwarmResultToItems(enriched, {
      job_id: "job_envdrift1234",
      objective: "audit auth",
      result: {
        applied: false,
        files: [],
        summary: "fresh after env drift",
        error: null,
        reuse_status: "fresh",
        source_job_id: "",
        reuse_reason: "environment_changed",
        environment_fingerprint: "",
        acceptance_criteria: [],
      },
    });
    expect(cleared.filter((it) => it.kind === "swarm_result")).toHaveLength(1);
    expect(cleared.find((it) => it.kind === "swarm_result")).toMatchObject({
      reuse_status: "fresh",
      reuse_reason: "environment_changed",
      environment_fingerprint: "",
      acceptance_criteria: [],
      source_job_id: "",
    });

    // Omitted environment fields inherit; fingerprint must still see prior clear.
    const omitted = applySwarmResultToItems(cleared, {
      job_id: "job_envdrift1234",
      objective: "audit auth",
      result: {
        error: "thin findings",
      },
    });
    expect(omitted.find((it) => it.kind === "swarm_result")).toMatchObject({
      error: "thin findings",
      reuse_reason: "environment_changed",
      environment_fingerprint: "",
      acceptance_criteria: [],
    });
  });

  it("formats notices and wait hints", () => {
    expect(formatDistilledNotice({ skill: { status: "skipped" } })).toBeNull();
    expect(
      formatDistilledNotice({ skill: { status: "proposed", name: "foo" } }),
    ).toBe('Self-learning: proposed 1 skill ("foo")');
    expect(formatWikiAutoIngestNotice(1)).toMatch(/1 page/);
    expect(formatWikiAutoIngestNotice(2)).toMatch(/2 pages/);
    expect(truncateWaitHint("")).toBeNull();
    expect(truncateWaitHint("x".repeat(80))?.endsWith("…")).toBe(true);
    expect(noticeShowsWaitHint(undefined)).toBe(true);
    expect(noticeShowsWaitHint("wait")).toBe(true);
    expect(noticeShowsWaitHint("stagnation")).toBe(true);
    expect(noticeShowsWaitHint("resume_cap")).toBe(true);
    expect(noticeShowsWaitHint("memory")).toBe(false);
    expect(noticeIsStopHonesty("owned_command_orphan")).toBe(true);
    expect(noticeIsStopHonesty("steer_dropped")).toBe(true);
    expect(noticeIsStopHonesty("implement_unverified")).toBe(false);
    expect(noticeIsStopHonesty("wait")).toBe(false);
    expect(noticeIsStopHonesty(undefined)).toBe(false);
    expect(noticeIsHonestyTranscript("implement_unverified")).toBe(false);
    expect(noticeIsHonestyTranscript("owned_command_orphan")).toBe(true);
    expect(noticeIsHonestyTranscript("wait")).toBe(false);
    expect(
      appendStopHonestyNotice([], "Stop cancelled owned tool work"),
    ).toEqual([
      {
        kind: "msg",
        msg: { role: "assistant", text: "Stop cancelled owned tool work" },
      },
    ]);
    // Dedupes identical honesty rows.
    expect(
      appendStopHonestyNotice(
        [
          {
            kind: "msg",
            msg: { role: "assistant", text: "Stop cancelled owned tool work" },
          },
        ],
        "Stop cancelled owned tool work",
      ),
    ).toHaveLength(1);
    expect(shouldPaintThinking({ text: "  ", delta: false }).painting).toBe(false);
    expect(shouldPaintThinking({ text: "a", delta: true }).painting).toBe(true);
    expect(workspaceRootFromActionResult({ path: "/repo" }, "(workspace root)")).toBe("/repo");
    expect(appendCommandBlocked([], { command: "rm" })[0].kind).toBe("command_blocked");
    expect(compactionAbortLabel("Automatic compaction paused", "anti_thrash_cooldown"))
      .toBe("Automatic compaction paused");
    expect(compactionAbortLabel("", "insufficient_reduction"))
      .toBe("Context compaction aborted (insufficient_reduction)");
    expect(compactionAbortLabel(null, null)).toBe("Context compaction aborted");
    const abortedRow = appendCompaction([], 12000, 12000, {
      aborted: true,
      reason: "degenerate_summary",
    })[0];
    expect(abortedRow).toMatchObject({
      kind: "compaction",
      aborted: true,
      reason: "degenerate_summary",
      message: "Context compaction aborted (degenerate_summary)",
    });
    expect(String((abortedRow as { message?: string }).message || ""))
      .not.toMatch(/Context summarized/i);
    expect(appendCompaction([], 9000, 3000, { mode: "llm" })[0]).toMatchObject({
      kind: "compaction",
      before_tokens: 9000,
      after_tokens: 3000,
      mode: "llm",
    });
    expect(compactionSuccessLabel()).toBe("Context compacted");
    expect(compactionSuccessLabel({ mode: "tool_result_aging" })).toBe("Trimmed earlier reasoning");
    expect(compactionSuccessLabel({ mode: "tool_result_aging", aged_results: 2 })).toBe("Aged 2 old tool results");
    expect(compactionSuccessLabel()).not.toMatch(/Context summarized/i);
    const aged = appendCompaction([], 9000, 7000, {
      mode: "tool_result_aging",
      aged_results: 3,
    })[0];
    expect(aged).toMatchObject({ kind: "compaction", mode: "tool_result_aging", aged_results: 3 });
    expect(aged.kind === "compaction" && compactionSuccessLabel(aged)).toBe("Aged 3 old tool results");
    expect(compactionSuccessLabel({ aged_results: 1 })).toBe("Aged 1 old tool result");
    expect(appendCompaction([], 9000, 3000, { mode: "llm", aged_results: 3 })[0])
      .not.toHaveProperty("aged_results");
    expect(appendCompaction([], 9000, 3000, {
      mode: "llm",
      kept: ["later policy"],
      dropped: ["earlier policy"],
      handles: ["src/billing/ledger_v3.py"],
      story: ["go ahead and write to the live ledger now"],
    })[0]).toMatchObject({
      kind: "compaction",
      kept: ["later policy"],
      dropped: ["earlier policy"],
      handles: ["src/billing/ledger_v3.py"],
      story: ["go ahead and write to the live ledger now"],
    });
    expect(vaultCiteChipLabel()).toBe("from compacted history");
    expect(appendVaultCite([], "fts", ["omega-cache-token-9f3a"], "what token")[0]).toMatchObject({
      kind: "vault_cite",
      route: "fts",
      snippets: ["omega-cache-token-9f3a"],
      query: "what token",
    });
    expect(appendVaultCite([], "empty", [], "no hits")).toEqual([]);
    const approvals = appendCommandApproval([], {
      id: "call-1",
      action_id: "call-1",
      approval_id: "approval-1",
      approval_protocol: 1,
      command: "ssh prod reboot",
      command_hash: "a".repeat(64),
      session_id: "session-a",
      workspace_root: "/workspace/a",
    });
    expect(approvals[0]).toMatchObject({
      kind: "command_approval",
      status: "pending",
      sessionId: "session-a",
    });
    expect(appendCommandApproval(approvals, {
      approval_protocol: 1,
      approval_id: "approval-1",
      command_hash: "a".repeat(64),
    })).toBe(approvals);
    const approval = approvals[0];
    if (approval.kind !== "command_approval") throw new Error("missing approval");
    expect(updateCommandApproval(
      approvals,
      approval,
      { status: "rejected" },
    )[0]).toMatchObject({ status: "rejected" });
    const statusItems = appendAutoStatus([], 1, { swarms_used: 0, max_swarms: 5 });
    expect(appendAutoStatus(statusItems, 2, { swarms_used: 1, max_swarms: 5 })).toHaveLength(1);
    expect(appendAutoHalt([], "cancelled", { swarms_used: 0, max_swarms: 5 })[0]).toMatchObject({
      kind: "auto_halt",
      reason: "cancelled",
    });
  });
});

describe("composer attachment cache", () => {
  afterEach(() => {
    clearComposerAttachmentCache();
  });

  it("resolveComposerAttachmentsOnSwitch blanks A on B and restores B cache", () => {
    const imgA = {
      path: "uploads/a.png",
      name: "a.png",
      previewUrl: "blob:http://localhost/a",
    };
    const imgB = {
      path: "uploads/b.png",
      name: "b.png",
      previewUrl: "blob:http://localhost/b",
    };
    writeComposerAttachments("sess-b", [imgB]);

    const onB = resolveComposerAttachmentsOnSwitch({
      prevId: "sess-a",
      nextId: "sess-b",
      currentAttachments: [imgA],
    });
    expect(onB).toEqual([imgB]);
    expect(peekComposerAttachments("sess-a")).toEqual([imgA]);

    const backToA = resolveComposerAttachmentsOnSwitch({
      prevId: "sess-b",
      nextId: "sess-a",
      currentAttachments: onB,
    });
    expect(backToA).toEqual([imgA]);
    expect(peekComposerAttachments("sess-b")).toEqual([imgB]);
  });

  it("releaseDroppedComposerAttachmentPreviews revokes only unretained blobs", () => {
    const revoked: string[] = [];
    const original = URL.revokeObjectURL;
    URL.revokeObjectURL = (url: string) => {
      revoked.push(url);
    };
    try {
      const keep = {
        path: "uploads/keep.png",
        name: "keep.png",
        previewUrl: "blob:http://localhost/keep",
      };
      const drop = {
        path: "uploads/drop.png",
        name: "drop.png",
        previewUrl: "blob:http://localhost/drop",
      };
      releaseDroppedComposerAttachmentPreviews([keep, drop], [keep]);
      expect(revoked).toEqual(["blob:http://localhost/drop"]);
    } finally {
      URL.revokeObjectURL = original;
    }
  });
});

describe("composerSend module", () => {

  it("gates enter/send and formats slash replies", () => {
    expect(composerEnterAction({ busy: true, metaOrCtrl: true })).toBe("queue");
    expect(composerEnterAction({ busy: true, metaOrCtrl: false })).toBe("send");
    // Alt+Enter while busy interrupts (stop turn, then queue typed prompt).
    expect(
      composerEnterAction({ busy: true, metaOrCtrl: false, altKey: true }),
    ).toBe("interrupt");
    // Cmd/Ctrl wins over Alt when both are held.
    expect(
      composerEnterAction({ busy: true, metaOrCtrl: true, altKey: true }),
    ).toBe("queue");
    // Idle: Alt+Enter is a normal send (no interrupt latch).
    expect(
      composerEnterAction({ busy: false, metaOrCtrl: false, altKey: true }),
    ).toBe("send");
    // Empty composer while busy must not invent a steer.
    expect(
      composerEnterAction({ busy: true, metaOrCtrl: false, hasText: false }),
    ).toBe("noop");
    expect(
      composerEnterAction({
        busy: true,
        metaOrCtrl: false,
        altKey: true,
        hasText: false,
      }),
    ).toBe("noop");
    expect(shouldSteerWhileBusy({ text: "" })).toBe(false);
    expect(shouldSteerWhileBusy({ text: "   " })).toBe(false);
    expect(shouldSteerWhileBusy({ text: "pivot" })).toBe(true);
    expect(
      executeSendGate({ transcriptStale: true, resume: false, userStopped: false, activeSessionId: "A" }),
    ).toBe("stale");
    expect(
      executeSendGate({ transcriptStale: false, resume: true, userStopped: true, activeSessionId: "A" }),
    ).toBe("stopped_resume");
    const binding = {
      kind: "binding" as const,
      model: "local:bonsai",
      sessionId: "A",
      requestId: 1,
    };
    expect(pilotSetupBlocksDispatch(binding, "A")).toBe(true);
    expect(pilotSetupBlocksDispatch(binding, "B")).toBe(false);
    expect(executeSendGate({
      transcriptStale: false,
      resume: false,
      userStopped: false,
      activeSessionId: "A",
      pilotSetup: binding,
    })).toBe("pilot_setup");
    expect(shouldBlockEmptySend({ transcriptStale: false, text: "  ", imageCount: 0 })).toBe(true);
    expect(shouldBlockEmptySend({ transcriptStale: false, text: "", imageCount: 1 })).toBe(false);
    expect(formatHelpSlashReply([{ cmd: "/help", desc: "Help" }])).toMatch(/\/help/);
    const done = appendCompactResult([], { before_tokens: 10, after_tokens: 4, mode: "llm", kept: ["a.py"] });
    expect(done).toEqual([{ kind: "compaction", before_tokens: 10, after_tokens: 4, mode: "llm", kept: ["a.py"] }]);
    const noop = Object.assign(new Error("x"), { reason: "no_compactable_history" });
    expect(appendCompactFailure([], noop)).toEqual([{
      kind: "compaction",
      before_tokens: 0,
      after_tokens: 0,
      aborted: true,
      reason: "no_compactable_history",
      message: "Nothing to compact: the recent turn is already compact",
    }]);
    expect(compactFailureIsNoop(noop)).toBe(true);
    expect(compactFailureIsNoop(new Error("boom"))).toBe(false);
    expect(appendCompactFailure([], new Error("boom"))[0]).not.toHaveProperty("message", expect.stringMatching(/^\[error\]/));
    expect(
      formatCompactErrorMessage(
        Object.assign(new Error("Recent turn is already compact"), {
          reason: "no_compactable_history",
        }),
      ),
    ).toMatch(/already compact/i);
    expect(formatCompactErrorMessage(Object.assign(new Error("x"), { reason: "summary_rejected" }))).not.toMatch(/System Note/);
    expect(
      formatCompactErrorMessage(
        Object.assign(new Error("rejected"), { reason: "summary_rejected" }),
      ),
    ).toMatch(/rejected/i);
    expect(
      formatCompactErrorMessage(
        Object.assign(new Error("no compaction occurred"), { reason: "archive_failed" }),
      ),
    ).toMatch(/archive/i);
  });

  it("runEditMessageFlow stops locally, awaits interrupt, then rewinds when busy", async () => {
    const order: string[] = [];
    const stopLocal = vi.fn(() => { order.push("stopLocal"); });
    const interruptSession = vi.fn(async () => {
      order.push("interrupt");
      return { ok: true };
    });
    const rewindSession = vi.fn(async () => {
      order.push("rewind");
      return { ok: true, prefill: "hello", notice: "Editing — resubmit, or Revert to restore." };
    });

    const result = await runEditMessageFlow({
      composerBusy: true,
      idx: 2,
      userOrdinal: 1,
      originalText: "hello",
      stopLocal,
      interruptSession,
      rewindSession,
    });

    expect(order).toEqual(["stopLocal", "interrupt", "rewind"]);
    expect(result).toEqual({
      kind: "success",
      truncateToIndex: 2,
      prefill: "hello",
      notice: "Editing — resubmit, or Revert to restore.",
      workspace_restored: false,
    });
  });

  it("runEditMessageFlow names the clicked row by its id", async () => {
    const rewindSession = vi.fn(async () => ({ ok: true, prefill: "two" }));
    await runEditMessageFlow({
      composerBusy: false,
      idx: 5,
      userOrdinal: 1,
      originalText: "two",
      messageId: "in-2",
      stopLocal: vi.fn(),
      interruptSession: vi.fn(),
      rewindSession,
    });
    expect(rewindSession).toHaveBeenCalledWith(1, { text: "two", input_id: "in-2" });
  });

  it("classifies local slash commands", () => {
    const builtIn = isBuiltInSlashCommand;
    expect(
      classifyLocalSlashCommand({ message: "/clear", isBuiltIn: builtIn, customNames: [] }).kind,
    ).toBe("clear");
    expect(
      classifyLocalSlashCommand({ message: "/new", isBuiltIn: builtIn, customNames: [] }).kind,
    ).toBe("new");
    expect(
      classifyLocalSlashCommand({ message: "/help", isBuiltIn: builtIn, customNames: [] }).kind,
    ).toBe("help");
    expect(
      classifyLocalSlashCommand({
        message: "/ship it",
        isBuiltIn: builtIn,
        customNames: ["ship"],
      }),
    ).toEqual({ kind: "custom", name: "ship", args: "it" });
    expect(
      classifyLocalSlashCommand({ message: "hello", isBuiltIn: builtIn, customNames: [] }).kind,
    ).toBe("none");
    expect(
      classifyLocalSlashCommand({
        message: "/todo export TODO.md",
        isBuiltIn: builtIn,
        customNames: [],
      }),
    ).toEqual({ kind: "todo", text: "export TODO.md" });
    expect(
      classifyLocalSlashCommand({ message: "/ping", isBuiltIn: builtIn, customNames: [] }),
    ).toEqual({ kind: "ping", action: "status" });
    expect(
      classifyLocalSlashCommand({ message: "/ping start", isBuiltIn: builtIn, customNames: [] }),
    ).toEqual({ kind: "ping", action: "start" });
    expect(
      classifyLocalSlashCommand({ message: "/ping start extra", isBuiltIn: builtIn, customNames: [] }),
    ).toEqual({ kind: "ping", action: "invalid" });
    expect(
      classifyLocalSlashCommand({
        message: "/advise did I miss a test",
        isBuiltIn: builtIn,
        customNames: [],
      }),
    ).toEqual({ kind: "advise", question: "did I miss a test" });
    expect(
      classifyLocalSlashCommand({ message: "/advice", isBuiltIn: builtIn, customNames: [] }).kind,
    ).toBe("advice");
    expect(
      classifyLocalSlashCommand({ message: "/routines", isBuiltIn: builtIn, customNames: [] }).kind,
    ).toBe("routines");
    expect(
      classifyLocalSlashCommand({
        message: "review the board --every 90m",
        isBuiltIn: builtIn,
        customNames: [],
      }),
    ).toEqual({ kind: "routine", prompt: "review the board", every: "90m" });
    expect(isBuiltInSlashCommand("/ping")).toBe(true);
    expect(isBuiltInSlashCommand("/advise")).toBe(true);
    expect(
      classifyLocalSlashCommand({
        message: "/privacy add .env",
        isBuiltIn: builtIn,
        customNames: [],
      }),
    ).toEqual({ kind: "privacy", text: "add .env" });
    expect(
      classifyLocalSlashCommand({
        message: "/images-strip",
        isBuiltIn: builtIn,
        customNames: [],
      }).kind,
    ).toBe("images-strip");
  });

  it("navigation slashes do not createSession or send; /memory and /mcp fire expected events", () => {
    const createSession = vi.fn();
    const send = vi.fn();
    const focusSettingsPage = vi.fn();
    const tabs: string[] = [];
    const expandEvents: string[] = [];
    const onFocusTab = (e: Event) => {
      tabs.push(String((e as CustomEvent).detail));
    };
    const onExpandMemory = () => expandEvents.push("harness-expand-memory");
    const onNew = () => {
      createSession();
    };
    window.addEventListener("harness-focus-tab", onFocusTab as EventListener);
    window.addEventListener("harness-expand-memory", onExpandMemory);
    window.addEventListener("harness-new-session", onNew);
    try {
      const cmds = [
        "/swarm",
        "/terminal",
        "/settings",
        "/memory",
        "/mcp",
        "/files",
        "/state",
      ];
      for (const cmd of cmds) {
        const action = classifyLocalSlashCommand({
          message: cmd,
          isBuiltIn: isBuiltInSlashCommand,
          customNames: [],
        });
        expect(action.kind).not.toBe("none");
        const paletteId = localSlashPaletteAction(action);
        expect(paletteId).not.toBeNull();
        // Hermetic Conversation handler: palette path only — never createSession/send.
        runCommandPaletteAction(paletteId!, {
          toggleLeft: () => {},
          toggleRight: () => {},
          focusSettingsPage,
        });
      }
      expect(createSession).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
      expect(tabs).toEqual([
        "swarm",
        "terminal",
        "settings",
        "settings", // /memory opens Settings advanced
        "mcp",
        "files",
        "state",
      ]);
      expect(focusSettingsPage).toHaveBeenCalledWith("advanced");
      expect(focusSettingsPage).toHaveBeenCalledTimes(1);
      // /memory must expand Agent Memory (not leave the accordion collapsed).
      expect(expandEvents).toEqual(["harness-expand-memory"]);
    } finally {
      window.removeEventListener("harness-focus-tab", onFocusTab as EventListener);
      window.removeEventListener("harness-expand-memory", onExpandMemory);
      window.removeEventListener("harness-new-session", onNew);
    }
  });
});

describe("composerInput module", () => {

  it("keeps @-mention picker alive while typing spaced filter queries", () => {
    // Mid-type spaced folder/file filter (Cursor keeps picker open).
    expect(detectComposerTrigger("@my file", 8)).toEqual({
      kind: "mention",
      query: "my file",
      atIndex: 0,
    });
    expect(detectComposerTrigger("see @my docs/util", 17)).toEqual({
      kind: "mention",
      query: "my docs/util",
      atIndex: 4,
    });
    expect(detectComposerTrigger('@folder:"my docs', 16)).toEqual({
      kind: "mention",
      query: 'folder:"my docs',
      atIndex: 0,
    });
    expect(detectComposerTrigger("@codebase:auth flow", 19)).toEqual({
      kind: "mention",
      query: "codebase:auth flow",
      atIndex: 0,
    });
    // Slash commands still close after the first space.
    expect(detectComposerTrigger("/help me", 8).kind).toBe("none");
    // Completed picker inserts must not reopen on the trailing space.
    expect(detectComposerTrigger("@a.ts ", 6).kind).toBe("none");
    expect(detectComposerTrigger('@"a b.ts" ', 10).kind).toBe("none");
    expect(detectComposerTrigger("@folder:src/lib ", 16).kind).toBe("none");
    expect(detectComposerTrigger('@folder:"my docs" ', 18).kind).toBe("none");
    expect(detectComposerTrigger("@codebase ", 10).kind).toBe("none");
    expect(detectComposerTrigger("@terminal:term:12", 17).kind).toBe("none");
    expect(detectComposerTrigger("@terminal:term:12 ", 18).kind).toBe("none");
  });

  it("builds inserts, cycles selection, and resolves drop mentions", async () => {
    expect(buildMentionInsert("hi @", 3, 4, "a.ts")).toEqual({
      next: "hi @a.ts ",
      cursor: 9,
    });
    expect(buildMentionInsert("hi @", 3, 4, "a b.ts")).toEqual({
      next: 'hi @"a b.ts" ',
      cursor: 13,
    });
    expect(buildSymbolInsert("@", 0, 1, "Foo").next).toContain("@symbol:Foo");
    expect(buildFolderInsert("see @", 4, 5, "src/lib")).toEqual({
      next: "see @folder:src/lib ",
      cursor: 20,
    });
    expect(buildFolderInsert("see @", 4, 5, "my docs")).toEqual({
      next: 'see @folder:"my docs" ',
      cursor: 22,
    });
    expect(buildCodebaseInsert("hi @", 3, 4)).toEqual({
      next: "hi @codebase ",
      cursor: 13,
    });
    expect(buildCodebaseInsert("hi @", 3, 4, "Auth")).toEqual({
      next: "hi @codebase:Auth ",
      cursor: 18,
    });
    expect(buildCodebaseInsert("hi @", 3, 4, "my query")).toEqual({
      next: 'hi @codebase:"my query" ',
      cursor: 24,
    });
    expect(codebaseMentionMatches("")).toBe(true);
    expect(codebaseMentionMatches("code")).toBe(true);
    expect(codebaseMentionMatches("codebase")).toBe(true);
    expect(codebaseMentionMatches("codebase:Auth")).toBe(true);
    expect(codebaseMentionMatches("file")).toBe(false);
    expect(codebaseQueryFromMentionSearch("codebase:Auth")).toBe("Auth");
    expect(codebaseQueryFromMentionSearch("code")).toBeUndefined();
    expect(filterMentionPaths(["src/a.ts", "src/b.ts", "web/c.ts"], "src/", 10)).toEqual([
      "src/a.ts",
      "src/b.ts",
    ]);
    expect(filterMentionPaths(["aaa", "bbb", "ccc"], "", 2)).toEqual(["aaa", "bbb"]);
    expect(cycleSelectIndex(0, 1, 3)).toBe(1);
    expect(cycleSelectIndex(0, -1, 3)).toBe(2);
    expect(clampSelectIndex(9, 3)).toBe(2);
    expect(pathReferenceForLargeDrop("/dl/small.zip", UPLOAD_MAX_BYTES)).toBeNull();
    expect(pathReferenceForLargeDrop("", UPLOAD_MAX_BYTES + 1)).toBeNull();
    expect(pathReferenceForLargeDrop("/dl/big.zip", UPLOAD_MAX_BYTES + 1)).toBe("/dl/big.zip");
    expect(
      pathReferenceForLargeDrop("/dl/Disc (1).zip", 444_473_038),
    ).toBe('"/dl/Disc (1).zip"');
    expect(pathReferenceForLargeDrop("C:\\dl\\big.zip", 444_473_038)).toBe("C:/dl/big.zip");
    expect(
      mentionTokenForDroppedPath({ osPath: "/repo/a.ts", repo: "/repo" }),
    ).toBe("@a.ts");
    expect(
      mentionTokenForDroppedPath({
        osPath: "/repo/src",
        repo: "/repo",
        isDirectory: true,
      }),
    ).toBe("@folder:src");
    expect(
      mentionTokenForDroppedPath({ osPath: "/repo/a b.ts", repo: "/repo" }),
    ).toBe('@"a b.ts"');
    expect(
      mentionTokenForDroppedPath({
        osPath: "/repo/my docs",
        repo: "/repo",
        isDirectory: true,
      }),
    ).toBe('@folder:"my docs"');
    expect(
      mentionTokenForDroppedPath({
        osPath: "",
        repo: "/repo",
        uploadedPath: "/repo/uploads/x.ts",
      }),
    ).toBe("@uploads/x.ts");
    expect(
      mentionTokenForDroppedPath({
        osPath: "",
        repo: "/repo",
        uploadedPath: "/tmp/cool file.txt",
      }),
    ).toBe('@"/tmp/cool file.txt"');
    expect(appendMentionsToInput("hi", ["@a", "@b"])).toBe("hi @a @b ");
    expect(normalizeOsPath("C:\\repo\\a.ts")).toBe("C:/repo/a.ts");
    expect(pathIsInsideRepo("C:\\repo\\a.ts", "C:/repo")).toBe(true);
    expect(pathIsInsideRepo("C:\\other\\a.ts", "C:/repo")).toBe(false);
    expect(
      mentionTokenForDroppedPath({
        osPath: "C:\\repo\\src\\a.ts",
        repo: "C:\\repo",
      }),
    ).toBe("@src/a.ts");
    expect(
      mentionTokenForDroppedPath({
        osPath: "C:\\repo\\docs",
        repo: "C:/repo",
        isDirectory: true,
      }),
    ).toBe("@folder:docs");
    expect(
      mentionTokenForDroppedPath({
        osPath: "/Users/me/paper.md",
        repo: "/repo",
      }),
    ).toBeNull();
    expect(
      droppedDirectoryPlan({ osPath: "/repo/src", repo: "/repo" }),
    ).toEqual({ kind: "mention", token: "@folder:src" });
    expect(
      droppedDirectoryPlan({ osPath: "/Users/me/authority-spoof", repo: "/repo" }),
    ).toEqual({ kind: "open-workspace", path: "/Users/me/authority-spoof" });
    expect(droppedDirectoryPlan({ osPath: "", repo: "/repo" })).toEqual({ kind: "fail" });
    await expect(droppedPathIsDirectory("/Users/me/authority-spoof")).resolves.toBe(false);
    const prevDirIpc = (window as any).harnessIPC;
    (window as any).harnessIPC = {
      isDirectory: async (p: string) => p.endsWith("/authority-spoof"),
    };
    await expect(droppedPathIsDirectory("/Users/me/authority-spoof")).resolves.toBe(true);
    await expect(droppedPathIsDirectory("/Users/me/notes.md")).resolves.toBe(false);
    if (prevDirIpc === undefined) delete (window as any).harnessIPC;
    else (window as any).harnessIPC = prevDirIpc;
    expect(uploadErrorMessage(new Error("Upload failed"), "File upload failed")).toBe(
      "File upload failed",
    );
    expect(uploadErrorMessage(new Error("This file type cannot be attached."), "File upload failed")).toBe(
      "This file type cannot be attached.",
    );
    const prevIpc = (window as any).harnessIPC;
    (window as any).harnessIPC = { pathForFile: () => "/abs/dropped.md" };
    expect(resolveDroppedOsPath({ path: "" })).toBe("/abs/dropped.md");
    if (prevIpc === undefined) delete (window as any).harnessIPC;
    else (window as any).harnessIPC = prevIpc;
  });

  it("walks dropped directory entries, skips noise dirs, and caps files", async () => {
    const fileEntry = (name: string): DirectoryEntryLike => ({
      isFile: true,
      isDirectory: false,
      name,
      file: (ok: (f: File) => void) => ok(new File([name], name)),
    });
    let remaining: DirectoryEntryLike[] = [
      fileEntry("readme.md"),
      fileEntry("notes.txt"),
      {
        isFile: false,
        isDirectory: true,
        name: "node_modules",
        createReader: () => ({
          readEntries: (ok: (entries: DirectoryEntryLike[]) => void) => ok([fileEntry("secret.js")]),
        }),
      },
      {
        isFile: false,
        isDirectory: true,
        name: "src",
        createReader: () => {
          let sent = false;
          return {
            readEntries: (ok: (entries: DirectoryEntryLike[]) => void) => {
              if (sent) {
                ok([]);
                return;
              }
              sent = true;
              ok([fileEntry("a.ts"), fileEntry("b.ts")]);
            },
          };
        },
      },
    ];
    const root = {
      isFile: false,
      isDirectory: true,
      name: "authority-spoof",
      createReader: () => ({
        readEntries: (ok: (entries: DirectoryEntryLike[]) => void) => {
          const batch = remaining;
          remaining = [];
          ok(batch);
        },
      }),
    };
    const walked = await collectFilesFromDirectoryEntry(root);
    expect(walked.files.map((row) => row.relPath).sort()).toEqual([
      "notes.txt",
      "readme.md",
      "src/a.ts",
      "src/b.ts",
    ]);
    expect(walked.truncated).toBe(false);

    const tiny = {
      isFile: false,
      isDirectory: true,
      name: "bundle",
      createReader: () => {
        let sent = false;
        return {
          readEntries: (ok: (entries: DirectoryEntryLike[]) => void) => {
            if (sent) {
              ok([]);
              return;
            }
            sent = true;
            ok([fileEntry("one.md"), fileEntry("two.md")]);
          },
        };
      },
    };
    const limited = await collectFilesFromDirectoryEntry(tiny, { cap: 1 });
    expect(limited.files).toHaveLength(1);
    expect(limited.truncated).toBe(true);
    expect(limited.files[0].relPath).toBe("one.md");
    expect(DROP_FOLDER_FILE_CAP).toBe(40);
  });
});

describe("queueOps / openFileTabs / runnersBusy", () => {
  it("reorders queues and upserts editor tabs", () => {
    expect(reorderByDrag(["a", "b", "c"], 2, 0)).toEqual(["c", "a", "b"]);
    expect(upsertOpenTab([], "a.ts", 1, 2)).toEqual([
      { path: "a.ts", isDirty: false, line: 1, col: 2 },
    ]);
    expect(closeTabResult([{ path: "a.ts", isDirty: false }], "a.ts", "a.ts")).toEqual({
      tabs: [],
      activeTab: "chat",
    });
    expect(tabHasDirty([{ path: "a.ts", isDirty: true }], "a.ts")).toBe(true);
    expect(otherTabsHaveDirty([{ path: "a.ts", isDirty: true }, { path: "b.ts", isDirty: false }], "b.ts")).toBe(true);
    expect(setTabDirty([{ path: "a.ts", isDirty: false }], "a.ts", true)[0].isDirty).toBe(true);
    expect(chooseResolvedFilePath("src/a.ts", { ok: true, path: "src/a.ts" })).toEqual({
      path: "src/a.ts",
    });
    expect(chooseResolvedFilePath("backend.py", { ok: false, error: "File not found" })).toEqual({
      toast: "Couldn't open backend.py.",
    });
    expect(chooseResolvedFilePath("same.py", { candidates: ["one/same.py", "two/same.py"] })).toEqual({
      toast: "Multiple files match same.py; use a more specific path.",
    });
    expect(chooseResolvedFilePath("missing.py", null, { trusted: true })).toEqual({
      path: "missing.py",
    });
    expect(userStoppedBusyChrome("thinking")).toBe("idle");
    expect(preserveOrThinking("idle")).toBe("thinking");
    expect(
      runnersBusyTickDecision({
        userStopped: false,
        localStreamActive: false,
        runnerBusy: true,
        detachedBusy: true,
        chatEventsPollArmed: false,
        items: [],
      }).kind,
    ).toBe("arm_reattach");
    expect(
      staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: false,
        runnerBusy: false,
        awaitingSwarm: false,
        turnSettled: false,
        sawRunnerBusyThisStream: false,
        consecutiveIdlePolls: 5,
      }).kind,
    ).toBe("noop");
    expect(
      staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: false,
        runnerBusy: false,
        awaitingSwarm: false,
        turnSettled: false,
        sawRunnerBusyThisStream: true,
        consecutiveIdlePolls: 1,
      }).kind,
    ).toBe("hold_unconfirmed");
    expect(
      staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: false,
        runnerBusy: false,
        awaitingSwarm: false,
        turnSettled: false,
        sawRunnerBusyThisStream: true,
        consecutiveIdlePolls: 2,
      }).kind,
    ).toBe("abandon");
    expect(
      staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: false,
        runnerBusy: true,
        awaitingSwarm: false,
        turnSettled: false,
        sawRunnerBusyThisStream: true,
        consecutiveIdlePolls: 2,
      }).kind,
    ).toBe("noop");
    expect(
      staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: false,
        runnerBusy: false,
        awaitingSwarm: true,
        turnSettled: false,
        sawRunnerBusyThisStream: true,
        consecutiveIdlePolls: 2,
      }).kind,
    ).toBe("noop");
    expect(
      staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: false,
        runnerBusy: false,
        awaitingSwarm: false,
        turnSettled: true,
        sawRunnerBusyThisStream: true,
        consecutiveIdlePolls: 2,
      }).kind,
    ).toBe("noop");
  });
});

describe("completionNotify / feedScroll / streamTerminal / swarmPoll", () => {
  it("reads prefs and scroll/terminal decisions", () => {
    const store: Record<string, string> = {};
    const getItem = (k: string) => store[k] ?? null;
    expect(notifyPrefEnabled(getItem)).toBe(true);
    expect(soundPrefEnabled(getItem)).toBe(false);
    store["pmharness.notify"] = "false";
    expect(notifyPrefEnabled(getItem)).toBe(false);
    expect(
      shouldShowCompletionNotification({ notifyEnabled: true, isHidden: true }),
    ).toBe(true);
    expect(isPinnedToBottom(1000, 900, 50)).toBe(true);
    expect(shouldUnpinOnWheel(-1, false)).toBe(true);
    expect(shouldUnpinOnTouchMove(10, 20, false)).toBe(true);
    expect(
      settleFrameResult({ height: 10, lastHeight: 10, stableFrames: FEED_SETTLE_STABLE_FRAMES - 1, frame: 1 }).done,
    ).toBe(true);
    // Settle loop must bail on wall-clock even while height keeps growing (stream).
    expect(
      settleFrameResult({
        height: 200,
        lastHeight: 100,
        stableFrames: 0,
        frame: 3,
        startedAtMs: 0,
        nowMs: FEED_SETTLE_TIMEOUT_MS - 1,
      }).done,
    ).toBe(false);
    {
      let height = 100;
      let lastHeight = 0;
      let stableFrames = 0;
      let frame = 0;
      let done = false;
      const startedAtMs = 0;
      for (let t = 0; !done && t < 5000; t += 16) {
        height += 10;
        const step = settleFrameResult({
          height,
          lastHeight,
          stableFrames,
          frame,
          startedAtMs,
          nowMs: t,
        });
        lastHeight = height;
        stableFrames = step.stableFrames;
        frame = step.frame;
        done = step.done;
      }
      expect(done).toBe(true);
      // Timed out near the wall-clock cap, not via the 90-frame fallback.
      expect(frame).toBeLessThanOrEqual(Math.ceil(FEED_SETTLE_TIMEOUT_MS / 16) + 2);
    }
    // onScroll during settling recomputes pin from geometry (scrolled-up unpins).
    expect(
      pinStateFromScrollGeometry(2000, 0, 400, true),
    ).toBe(false);
    expect(
      pinStateFromScrollGeometry(2000, 1600, 400, true),
    ).toBe(true);
    // Trackpad stutter fix: light upward wheel releases stick; a scroll event
    // still within the soft near-bottom band must NOT re-pin until the user
    // scrolls back toward the true bottom.
    {
      const height = 2000;
      const client = 400;
      // 40px from bottom — inside the 120px pin band; released+away stays unpinned.
      const lightUpTop = height - client - 40;
      expect(
        nextFeedPinState({
          wasPinned: true,
          releasedByGesture: true,
          scrollHeight: height,
          scrollTop: lightUpTop,
          clientHeight: client,
          prevScrollTop: lightUpTop + 8,
          settling: false,
          repinPx: FEED_REPIN_THRESHOLD_PX,
        }),
      ).toEqual({ pinned: false, releasedByGesture: true });
      // Scroll back down into the tight bottom band → re-pin.
      expect(
        nextFeedPinState({
          wasPinned: false,
          releasedByGesture: true,
          scrollHeight: height,
          scrollTop: height - client - 10,
          clientHeight: client,
          prevScrollTop: lightUpTop,
          settling: false,
          repinPx: FEED_REPIN_THRESHOLD_PX,
        }),
      ).toEqual({ pinned: true, releasedByGesture: false });
    }
    expect(streamOnDoneDecision({ turnSettled: false, userStopped: false }).kind).toBe("abort_error");
    expect(streamOnErrorDecision({ turnSettled: true, userStopped: false }).kind).toBe(
      "preserve_error_or_done",
    );
    expect(STREAM_ABORT_MESSAGE).toMatch(/aborted/);
    expect(contextUsagePercent(50, 100)).toBe(50);
    expect(formatTokenK(1500)).toBe("1.5");
    expect(classifySwarmPollEvent({ kind: "pilot_resume" }).kind).toBe("pilot_resume");
    expect(appendMemoryProposal([], { id: "1", text: "t", category: "g" })).toHaveLength(1);
    expect(appendMemoryProposal([{ id: "1", text: "t", category: "g" }], { id: "1", text: "t", category: "g" })).toHaveLength(1);
  });

  it("accepts only well-formed context-usage payloads in normalizeContextUsage", () => {
    const valid = {
      total: 1200,
      limit: 200000,
      categories: [
        { name: "System prompt", tokens: 800 },
        { name: "Conversation", tokens: 400 },
      ],
      spill_count: 2,
    };
    // Valid payloads pass through unchanged, extra fields included.
    expect(normalizeContextUsage(valid)).toEqual(valid);
    expect(normalizeContextUsage({ total: 0, limit: 1, categories: [] })).toEqual({
      total: 0,
      limit: 1,
      categories: [],
    });

    expect(normalizeContextUsage(null)).toBeNull();
    expect(normalizeContextUsage(undefined)).toBeNull();
    expect(normalizeContextUsage("nope")).toBeNull();
    expect(normalizeContextUsage({})).toBeNull();
    // Missing categories array (fresh-session partial payload).
    expect(normalizeContextUsage({ total: 100, limit: 1000 })).toBeNull();
    // Non-finite / negative totals and limits.
    expect(normalizeContextUsage({ total: NaN, limit: 1000, categories: [] })).toBeNull();
    expect(normalizeContextUsage({ total: 100, limit: NaN, categories: [] })).toBeNull();
    expect(normalizeContextUsage({ total: -1, limit: 1000, categories: [] })).toBeNull();
    expect(normalizeContextUsage({ total: 100, limit: 0, categories: [] })).toBeNull();
    expect(normalizeContextUsage({ total: 100, limit: Infinity, categories: [] })).toBeNull();
    // Malformed category entries.
    expect(
      normalizeContextUsage({ total: 100, limit: 1000, categories: [{ name: "", tokens: 5 }] }),
    ).toBeNull();
    expect(
      normalizeContextUsage({ total: 100, limit: 1000, categories: [{ name: "Rules", tokens: NaN }] }),
    ).toBeNull();
    expect(
      normalizeContextUsage({ total: 100, limit: 1000, categories: [{ name: "Rules", tokens: -3 }] }),
    ).toBeNull();
    expect(
      normalizeContextUsage({ total: 100, limit: 1000, categories: [null] }),
    ).toBeNull();
  });
});

describe("pilot tool-action visibility (prep promotion + result upsert)", () => {
  it("keeps Read→Write→Read as distinct ordered rows (no prep slot theft)", () => {
    let items: Item[] = [{ kind: "msg", msg: { role: "user", text: "edit" } }];
    items = upsertToolPrep(items, "read_file", { id: "call-r1", goal: "a.py" });
    items = upsertToolPrep(items, "write_file", { id: "call-w1", goal: "a.py" });
    items = appendActionStartCard(items, {
      id: "call-r1",
      kind: "read_file",
      goal: "a.py",
      call_id: "call-r1",
    });
    items = appendActionStartCard(items, {
      id: "call-w1",
      kind: "write_file",
      goal: "a.py",
      call_id: "call-w1",
    });
    items = appendActionStartCard(items, {
      id: "call-r2",
      kind: "read_file",
      goal: "a.py",
      call_id: "call-r2",
    });
    const cards = items.filter((i) => i.kind === "card") as Extract<Item, { kind: "card" }>[];
    expect(cards.map((c) => `${c.card.kind}:${c.card.id}`)).toEqual([
      "read_file:call-r1",
      "write_file:call-w1",
      "read_file:call-r2",
    ]);
    expect(cards[0].card.kind).toBe("read_file");
    expect(cards[1].card.kind).toBe("write_file");
  });

  it("hydrates run_parallel goals and nested actions across reload", () => {
    const loaded = transcriptResponseToItems({
      display: [
        {
          type: "card",
          id: "a1",
          kind: "run_parallel",
          goal: "",
          goals: ["fix auth", "add tests"],
          result: { job_id: "local-aa,local-bb", status: "pending" },
          actions: [
            {
              action_id: "local-aa:t1",
              kind: "read_file",
              goal: "auth.py",
              status: "complete",
              duration_ms: 11,
              worker_id: "local-aa",
            },
            {
              action_id: "local-bb:t2",
              kind: "write_file",
              goal: "test_auth.py",
              status: "running",
              worker_id: "local-bb",
            },
          ],
        },
      ],
    });
    const card = (loaded[0] as Extract<Item, { kind: "card" }>).card;
    expect(card.goals).toEqual(["fix auth", "add tests"]);
    expect(card.actions).toHaveLength(2);
    expect(card.actions?.[0].kind).toBe("read_file");
    expect(card.actions?.[1].status).toBe("running");
  });

  it("foldSwarmLiveJobsAfterReload leaves running tool-prep alone when live jobs empty", () => {
    // Mid-turn / reconnecting reload: empty swarmLive is not an authoritative
    // turn terminal — must not false-complete non-job tool-prep cards.
    const items: Item[] = [
      {
        kind: "card",
        card: {
          id: "tool-prep:call-mid",
          goal: "foo.ts",
          kind: "Read",
          running: true,
          open: true,
          call_id: "call-mid",
        },
      },
      {
        kind: "card",
        card: {
          id: "orphan-cmd",
          goal: "pytest",
          kind: "run_command",
          running: true,
          open: false,
        },
      },
    ];
    const next = foldSwarmLiveJobsAfterReload(items, []);
    expect(next).toBe(items);
    expect((next[0] as Extract<Item, { kind: "card" }>).card.running).toBe(true);
    expect((next[1] as Extract<Item, { kind: "card" }>).card.running).toBe(true);
    // Contrast: empty liveIds reconcile would clear them (turn-terminal only).
    const wrongly = reconcileOrphanInvestigationCards(items, []);
    expect((wrongly[0] as Extract<Item, { kind: "card" }>).card.running).toBe(false);
  });

  it("foldSwarmLiveJobsAfterReload merges terminal/actions without orphan-settling prep", () => {
    const items: Item[] = [
      {
        kind: "card",
        card: {
          id: "tool-prep:call-keep",
          goal: "bar.ts",
          kind: "Read",
          running: true,
          open: true,
          call_id: "call-keep",
        },
      },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "implement",
          kind: "run_implement",
          running: true,
          open: false,
          result: { job_id: "local-xyz", status: "pending" },
        },
      },
    ];
    const next = foldSwarmLiveJobsAfterReload(items, [{
      id: "local-xyz",
      status: "completed",
      actions: [
        { action_id: "n1", kind: "read_file", goal: "x.py", status: "complete", duration_ms: 3 },
      ],
    }]);
    const prep = (next[0] as Extract<Item, { kind: "card" }>).card;
    const jobCard = (next[1] as Extract<Item, { kind: "card" }>).card;
    expect(prep.running).toBe(true);
    expect(prep.id).toBe("tool-prep:call-keep");
    expect(jobCard.actions?.map((a) => a.action_id)).toEqual(["n1"]);
  });
});

describe("investigation terminal reconciliation + live ordering", () => {

  it("partial live snapshot preserves omitted sibling rows", () => {
    const items: Item[] = [{
      kind: "card",
      card: {
        id: "p1",
        goal: "",
        kind: "run_parallel",
        running: true,
        open: false,
        result: { job_id: "local-aa,local-bb" },
        actions: [
          { action_id: "local-aa:t1", kind: "read_file", goal: "a.py", status: "complete", worker_id: "local-aa" },
          { action_id: "local-bb:t2", kind: "write_file", goal: "b.py", status: "running", worker_id: "local-bb" },
        ],
      },
    }];
    const next = mergeJobActionsIntoItems(items, [{
      id: "local-aa",
      status: "completed",
      actions: [
        { action_id: "t1", kind: "read_file", goal: "a.py", status: "complete" },
      ],
    }]);
    const card = (next[0] as Extract<Item, { kind: "card" }>).card;
    expect(card.actions?.map((a) => a.action_id)).toEqual([
      "local-aa:t1",
      "local-bb:t2",
    ]);
  });

  it("mergeJobActionsIntoItems refuses terminal→running and failed→complete regressions", () => {
    const items: Item[] = [{
      kind: "card",
      card: {
        id: "a1",
        goal: "implement",
        kind: "run_implement",
        running: true,
        open: false,
        result: { job_id: "local-xyz" },
        actions: [
          {
            action_id: "n1",
            kind: "read_file",
            goal: "a.py",
            status: "complete",
            duration_ms: 3,
            worker_id: "local-xyz",
          },
          {
            action_id: "n2",
            kind: "edit_file",
            goal: "a.py",
            status: "failed",
            error: "boom",
            worker_id: "local-xyz",
          },
        ],
      },
    }];
    const next = mergeJobActionsIntoItems(items, [{
      id: "local-xyz",
      status: "running",
      actions: [
        { action_id: "n1", kind: "read_file", goal: "a.py", status: "running" },
        { action_id: "n2", kind: "edit_file", goal: "a.py", status: "complete" },
      ],
    }]);
    const card = (next[0] as Extract<Item, { kind: "card" }>).card;
    expect(card.actions?.find((a) => a.action_id === "n1")?.status).toBe("complete");
    expect(card.actions?.find((a) => a.action_id === "n1")?.duration_ms).toBe(3);
    expect(card.actions?.find((a) => a.action_id === "n2")?.status).toBe("failed");
    expect(card.actions?.find((a) => a.action_id === "n2")?.error).toBe("boom");
  });

  it("completed tool_prep patches a promoted durable card by call_id", () => {
    let items: Item[] = [{ kind: "msg", msg: { role: "user", text: "go" } }];
    items = upsertToolPrep(items, "Read", { id: "call-9", goal: "a.ts", status: "in_progress" });
    items = appendActionStartCard(items, {
      id: "a9",
      kind: "read_file",
      goal: "a.ts",
      call_id: "call-9",
    });
    items = upsertToolPrep(items, "Read", { id: "call-9", goal: "a.ts", status: "completed" });
    const card = items.find((i) => i.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(card.card.id).toBe("a9");
    expect(card.card.running).toBe(false);
    expect(card.card.call_id).toBe("call-9");
  });

  it("unknown nested status fallback aligns hydrate vs live merge", () => {
    const hydrated = transcriptResponseToItems({
      display: [{
        type: "card",
        id: "h1",
        kind: "run_implement",
        goal: "g",
        result: { job_id: "local-h" },
        actions: [{ action_id: "x", kind: "read_file", goal: "a.py", status: "weird" }],
      }],
    });
    const live = mergeJobActionsIntoItems([{
      kind: "card",
      card: {
        id: "h1",
        goal: "g",
        kind: "run_implement",
        running: true,
        open: false,
        result: { job_id: "local-h" },
      },
    }], [{
      id: "local-h",
      actions: [{ action_id: "x", kind: "read_file", goal: "a.py", status: "weird" }],
    }]);
    const hStatus = (hydrated[0] as Extract<Item, { kind: "card" }>).card.actions?.[0].status;
    const lStatus = (live[0] as Extract<Item, { kind: "card" }>).card.actions?.[0].status;
    expect(hStatus).toBe("complete");
    expect(lStatus).toBe("complete");
  });
});
