import { createElement } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { describe, expect, it, vi, afterEach } from "vitest";
import {
  chatFrameToStreamEvent,
  cursorAfterReplayMiss,
  isChatEventReplayMiss,
  isTerminalStreamKind,
  nextAppliedCursor,
  ringGenerationAfterReplayMiss,
  shouldAdvanceReplayCursor,
  shouldHydrateTranscriptOnReplayMiss,
  shouldArmChatEventsFromRunners,
  shouldPollChatEvents,
  isChatEventsReattachArmed,
  shouldRetryRingAfterReplayMiss,
  shouldApplyReattachFrame,
  createChatEventsReattach,
  mergeTranscriptItems,
  appendActionStartCard,
  applyActionResultCard,
  isDurableTerminalActionResult,
  isUpgradeableActionResult,
  patchCardInItems,
} from "../components/Conversation";
import {
  beginChatStreamGeneration,
  recordPrimaryStreamFrame,
} from "../components/conversation/chatEvents";
import { api, type StoreEventsSince } from "../lib/api";
import type { ChatEventsReattachDeps } from "../components/conversation/chatEventsReattach";
import { createApplyStreamEvent } from "../components/conversation/streamEventHandler";
import { TranscriptList, type Item } from "../components/TranscriptList";
import { chatEventsPath, sessionEventsPath } from "../lib/transport";
import {
  nextStoreCursor,
  shouldApplyStoreEvent,
  shouldApplyStoreStreamAfterLive,
  storeCursorAfterBatch,
  STORE_EVENTS_POLL_MS,
  storePollDelayMs,
} from "../components/conversation/storeEvents";

/**
 * Mid-turn chatEvents reattach contracts (cursor + poll gating), plus the
 * mounted transcript boundary for terminal reconciliation.
 */

describe("chatEvents reattach cursor", () => {
  it("advances from frames and replay cursor", () => {
    expect(nextAppliedCursor(0, [{ cursor: 1 }, { cursor: 3 }], 3)).toBe(3);
    expect(nextAppliedCursor(2, [{ cursor: 3 }, { cursor: 4 }], 5)).toBe(5);
    expect(nextAppliedCursor(4, [], 4)).toBe(4);
    expect(nextAppliedCursor(7, [{ cursor: 5 }], 6)).toBe(7);
  });

  it("maps ring frames to live stream events", () => {
    expect(chatFrameToStreamEvent({
      kind: "message_delta",
      data: { text: "hi" },
    })).toEqual({ kind: "message_delta", data: { text: "hi" } });
  });

  it("keeps the watermark for cursorless primary frames and permits legacy recovery", () => {
    const lastAppliedRingCursorRef = { current: 7 };
    const ringGenerationRef: { current: number | undefined } = { current: 3 };

    recordPrimaryStreamFrame({
      lastAppliedRingCursorRef,
      ringGenerationRef,
    }, {});

    expect(lastAppliedRingCursorRef.current).toBe(7);
    expect(ringGenerationRef.current).toBe(3);
    expect(shouldApplyStoreStreamAfterLive({
      ringCursor: undefined,
      lastAppliedRingCursor: lastAppliedRingCursorRef.current,
    })).toBe(true);
  });
});

describe("chatEvents replay miss vs empty success", () => {
  it("treats ring_miss and generation_mismatch as miss, not catch-up", () => {
    expect(isChatEventReplayMiss({
      ok: false,
      missed: true,
      code: "ring_miss",
      available: false,
    })).toBe(true);
    expect(isChatEventReplayMiss({
      ok: false,
      missed: true,
      code: "generation_mismatch",
      available: false,
    })).toBe(true);
    expect(shouldAdvanceReplayCursor({
      ok: false,
      missed: true,
      code: "ring_miss",
    })).toBe(false);
  });

  it("treats cursor_gap like other misses (no advance, hydrate, keep gen pin)", () => {
    const gap = {
      ok: false,
      missed: true,
      code: "cursor_gap",
      available: false,
      generation: 4,
    };
    expect(isChatEventReplayMiss(gap)).toBe(true);
    expect(shouldAdvanceReplayCursor(gap)).toBe(false);
    expect(shouldHydrateTranscriptOnReplayMiss(gap)).toBe(true);
    expect(cursorAfterReplayMiss({ code: "cursor_gap" }, 12)).toBe(0);
    // Ring still exists — keep generation pin (unlike ring_miss).
    expect(ringGenerationAfterReplayMiss(gap, 4)).toBe(4);
    // Retained tool/activity tail is still in the ring — retry once.
    expect(shouldRetryRingAfterReplayMiss(gap, {
      alreadyRetried: false,
      prevGeneration: 4,
      nextGeneration: 4,
    })).toBe(true);
    expect(shouldRetryRingAfterReplayMiss(gap, {
      alreadyRetried: true,
      prevGeneration: 4,
      nextGeneration: 4,
    })).toBe(false);
  });

  it("does not retry ring_miss (hydrate-only; never fake catch-up)", () => {
    expect(shouldRetryRingAfterReplayMiss(
      { code: "ring_miss" },
      { alreadyRetried: false },
    )).toBe(false);
    expect(shouldRetryRingAfterReplayMiss(
      { code: "generation_mismatch", generation: 5 },
      { alreadyRetried: false, prevGeneration: 3, nextGeneration: 5 },
    )).toBe(true);
    expect(shouldRetryRingAfterReplayMiss(
      { code: "generation_mismatch", generation: 5 },
      { alreadyRetried: false, prevGeneration: 5, nextGeneration: 5 },
    )).toBe(false);
  });

  it("treats ok:true empty replay as successful catch-up", () => {
    expect(isChatEventReplayMiss({
      ok: true,
      missed: false,
      available: true,
    })).toBe(false);
    expect(shouldAdvanceReplayCursor({
      ok: true,
      missed: false,
    })).toBe(true);
    expect(nextAppliedCursor(2, [], 2)).toBe(2);
  });

  it("refreshes generation pin on mismatch and clears on ring_miss", () => {
    expect(ringGenerationAfterReplayMiss(
      { code: "generation_mismatch", generation: 5 },
      3,
    )).toBe(5);
    expect(ringGenerationAfterReplayMiss(
      { code: "ring_miss", generation: 0 },
      3,
    )).toBeUndefined();
    expect(ringGenerationAfterReplayMiss(
      { code: "other", generation: 9 },
      3,
    )).toBe(3);
  });

  it("hydrates disk transcript on miss and resets cursor", () => {
    expect(shouldHydrateTranscriptOnReplayMiss({
      ok: false,
      missed: true,
    })).toBe(true);
    expect(shouldHydrateTranscriptOnReplayMiss({
      ok: true,
      missed: false,
    })).toBe(false);
    expect(cursorAfterReplayMiss({ code: "ring_miss" }, 12)).toBe(0);
    expect(cursorAfterReplayMiss({ code: "generation_mismatch" }, 7)).toBe(0);
    expect(cursorAfterReplayMiss({ code: "cursor_gap" }, 9)).toBe(0);
    expect(cursorAfterReplayMiss({ code: "other" }, 4)).toBe(4);
    // Miss must not advance cursor as if catch-up succeeded.
    expect(shouldAdvanceReplayCursor({
      ok: false,
      missed: true,
      code: "generation_mismatch",
    })).toBe(false);
  });
});

describe("chatEvents reattach poll gate", () => {
  it("recognizes terminal kinds", () => {
    expect(isTerminalStreamKind("assistant_done")).toBe(true);
    expect(isTerminalStreamKind("done")).toBe(true);
    expect(isTerminalStreamKind("error")).toBe(true);
    expect(isTerminalStreamKind("auto_halt")).toBe(true);
    expect(isTerminalStreamKind("interrupted")).toBe(true);
    expect(isTerminalStreamKind("message_delta")).toBe(false);
  });

  it("polls only while detached-busy without local SSE", () => {
    expect(shouldPollChatEvents({
      detachedBusy: true,
      localStreamActive: false,
      userStopped: false,
      sawTerminal: false,
    })).toBe(true);

    expect(shouldPollChatEvents({
      detachedBusy: true,
      localStreamActive: true,
      userStopped: false,
      sawTerminal: false,
    })).toBe(false);

    expect(shouldPollChatEvents({
      detachedBusy: true,
      localStreamActive: false,
      userStopped: true,
      sawTerminal: false,
    })).toBe(false);

    expect(shouldPollChatEvents({
      detachedBusy: true,
      localStreamActive: false,
      userStopped: false,
      sawTerminal: true,
    })).toBe(false);

    expect(shouldPollChatEvents({
      detachedBusy: false,
      localStreamActive: false,
      userStopped: false,
      sawTerminal: false,
    })).toBe(false);
  });

  it("treats live watch cancel as reattach-armed (same as poll timer)", () => {
    expect(isChatEventsReattachArmed({
      pollTimer: null,
      liveCancel: null,
    })).toBe(false);
    expect(isChatEventsReattachArmed({
      pollTimer: 1,
      liveCancel: null,
    })).toBe(true);
    expect(isChatEventsReattachArmed({
      pollTimer: null,
      liveCancel: () => {},
    })).toBe(true);
  });

  it("builds watch=1 chatEvents path for live reattach", () => {
    expect(chatEventsPath({
      session: "sess-a",
      since: 3,
      generation: 2,
      watch: true,
    })).toContain("watch=1");
    expect(chatEventsPath({
      session: "sess-a",
      since: 3,
    })).not.toContain("watch=");
  });

  it("arms chatEvents from runners when a bridge/queue turn starts on an open session", () => {
    expect(shouldArmChatEventsFromRunners({
      runnerBusy: true,
      localStreamActive: false,
      userStopped: false,
      chatEventsPollArmed: false,
    })).toBe(true);

    expect(shouldArmChatEventsFromRunners({
      runnerBusy: true,
      localStreamActive: false,
      userStopped: false,
      chatEventsPollArmed: true,
    })).toBe(false);

    expect(shouldArmChatEventsFromRunners({
      runnerBusy: true,
      localStreamActive: true,
      userStopped: false,
      chatEventsPollArmed: false,
    })).toBe(false);

    expect(shouldArmChatEventsFromRunners({
      runnerBusy: false,
      localStreamActive: false,
      userStopped: false,
      chatEventsPollArmed: false,
    })).toBe(false);
  });
});

describe("detached-busy mid-tool-batch reattach", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("merges durable completed tools with local in-flight cards (no shrink)", () => {
    const local: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "done tool",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          result: { status: "ok" },
        },
      },
      {
        kind: "card",
        card: {
          id: "a2",
          goal: "still running",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
        },
      },
    ];
    const remote: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "done tool",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          result: { message: "ok from disk" },
        },
      },
    ];
    const merged = mergeTranscriptItems(local, remote);
    const cards = merged.filter(
      (i): i is Extract<Item, { kind: "card" }> => i.kind === "card",
    );
    expect(cards.map((c) => c.card.id)).toEqual(["a1", "a2"]);
    expect(cards[0].card.result).toEqual({ message: "ok from disk" });
    expect(cards[1].card.running).toBe(true);
    // Ring replay of the same action_start must stay idempotent.
    const again = appendActionStartCard(merged, {
      id: "a2",
      goal: "still running",
      kind: "run_command",
    });
    expect(
      again.filter((i) => i.kind === "card" && i.card.id === "a2"),
    ).toHaveLength(1);
  });

  it.each([
    ["the same turn", "cursor_gap", 2, 0],
    ["a newer turn", "generation_mismatch", 1, 50],
  ])("on cursor_gap: awaits disk hydrate then retries ring for tool tail (%s)", async (_name, code, generation, ringCursor) => {
    const applied: string[] = [];
    let items: Item[] = [{ kind: "msg", msg: { role: "user", text: "go" } }];
    const itemsRef = { current: items };
    const lastAppliedCursorRef = { current: 1 };
    const ringGenerationRef = { current: generation as number | undefined };
    const detachedBusyRef = { current: true };
    const streamGenRef = { current: 1 };
    const transcriptLoadGenRef = { current: 1 };
    const cachedSessionIdRef = { current: "sess-mid" as string | null };
    const localStreamActiveRef = { current: false };
    const userStoppedRef = { current: false };
    const runnerBusyPollGenRef = { current: 0 };
    const transcriptFpRef = { current: "" };
    const chatEventsPollTimerRef = { current: null as number | null };

    const readEventsSince = vi.spyOn(api, "readEventsSince")
      .mockResolvedValueOnce({
        ok: true,
        session_id: "sess-mid",
        cursor: 2,
        events: [{
          id: 2,
          kind: "ring_miss",
          data: {
            ok: false,
            missed: true,
            available: false,
            code,
            generation: 2,
            cursor: 9,
          },
        }],
      } as any)
      .mockResolvedValueOnce({
        ok: true,
        session_id: "sess-mid",
        cursor: 4,
        events: [
          {
            id: 3,
            kind: "stream",
            data: {
              cursor: 7,
              kind: "action_start",
              data: { id: "a9", goal: "tail tool", kind: "read_file" },
              generation: 2,
            },
          },
          {
            id: 4,
            kind: "stream",
            data: {
              cursor: 8,
              kind: "action_start",
              data: { id: "a10", goal: "batch sibling", kind: "read_file" },
              generation: 2,
            },
          },
        ],
      } as any);

    vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [
        { role: "user", text: "go" },
        {
          type: "card",
          id: "a1",
          goal: "checkpointed",
          kind: "read_file",
          result: "disk",
        },
      ],
    } as any);

    const { pullChatEvents } = createChatEventsReattach({
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef,
      streamGenRef,
      reattachGen: 1,
      reattachSid: "sess-mid",
      cachedSessionIdRef,
      localStreamActiveRef,
      userStoppedRef,
      lastAppliedCursorRef,
      lastAppliedRingCursorRef: { current: ringCursor },
      ringGenerationRef,
      detachedBusyRef,
      runnerBusyPollGenRef,
      itemsRef,
      transcriptFpRef,
      chatEventsPollTimerRef,
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: {
        current: (ev) => {
          applied.push(ev.kind);
          if (ev.kind === "action_start" && ev.data?.id) {
            items = appendActionStartCard(items, ev.data);
            itemsRef.current = items;
          }
        },
      },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: (next) => {
        items = typeof next === "function" ? next(items) : next;
        itemsRef.current = items;
      },
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
    });

    const keepPolling = await pullChatEvents();
    expect(keepPolling).toBe(true);
    expect(readEventsSince).toHaveBeenCalledTimes(2);
    expect(readEventsSince.mock.calls[0][0]).toMatchObject({ since: 1, generation });
    // Retry advances past the ring_miss store id (not ring since=0).
    expect(readEventsSince.mock.calls[1][0]).toMatchObject({ since: 2, generation: 2 });
    expect(applied).toEqual(["action_start", "action_start"]);
    const cardIds = items
      .filter((i): i is Extract<Item, { kind: "card" }> => i.kind === "card")
      .map((c) => c.card.id);
    expect(cardIds).toContain("a1");
    expect(cardIds).toContain("a9");
    expect(cardIds).toContain("a10");
    // Advances to the store high-water cursor.
    expect(lastAppliedCursorRef.current).toBe(4);
    expect(ringGenerationRef.current).toBe(2);
    expect(detachedBusyRef.current).toBe(true);
  });

  it("on long ring_miss: hydrates disk once and does not invent ring frames", async () => {
    const applied: string[] = [];
    let items: Item[] = [];
    const itemsRef = { current: items };
    const lastAppliedCursorRef = { current: 40 };
    const ringGenerationRef = { current: 3 as number | undefined };
    const detachedBusyRef = { current: true };

    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-long",
      cursor: 41,
      events: [{
        id: 41,
        kind: "ring_miss",
        data: {
          ok: false,
          missed: true,
          available: false,
          code: "ring_miss",
          generation: 0,
          cursor: 0,
        },
      }],
    } as any);

    vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [
        { role: "user", text: "long turn" },
        {
          type: "card",
          id: "old-1",
          goal: "survived on disk",
          kind: "read_file",
          result: "yes",
        },
      ],
    } as any);

    const lastAppliedRingCursorRef = { current: 12 };
    const { pullChatEvents } = createChatEventsReattach({
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef: { current: 7 },
      reattachGen: 7,
      reattachSid: "sess-long",
      cachedSessionIdRef: { current: "sess-long" },
      localStreamActiveRef: { current: false },
      userStoppedRef: { current: false },
      lastAppliedCursorRef,
      lastAppliedRingCursorRef,
      ringGenerationRef,
      detachedBusyRef,
      runnerBusyPollGenRef: { current: 0 },
      itemsRef,
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: { current: (ev) => { applied.push(ev.kind); } },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: (next) => {
        items = typeof next === "function" ? next(items) : next;
        itemsRef.current = items;
      },
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
    });

    const keepPolling = await pullChatEvents();
    expect(keepPolling).toBe(true);
    expect(readEventsSince).toHaveBeenCalledTimes(1);
    expect(applied).toEqual([]);
    expect(lastAppliedCursorRef.current).toBe(41);
    expect(lastAppliedRingCursorRef.current).toBe(12);
    expect(ringGenerationRef.current).toBeUndefined();
    expect(detachedBusyRef.current).toBe(true);
    expect(
      items.some((i) => i.kind === "card" && i.card.id === "old-1"),
    ).toBe(true);
  });

  it("on ring_miss equal-card hydrate: keeps a still-pending command approval", async () => {
    const hash = "d".repeat(64);
    let items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "run",
          cwd: null,
          kind: "run_command",
          running: false,
          open: false,
          result: { adapter: "local" },
        },
      },
      {
        kind: "command_approval",
        id: "call-1",
        command: "ssh prod reboot",
        commandHash: hash,
        sessionId: "sess-appr",
        workspaceRoot: "/repo",
        category: "remote",
        reason: "ssh",
        matched: "ssh",
        status: "pending",
      },
    ];
    const itemsRef = { current: items };

    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-appr",
      cursor: 6,
      events: [{
        id: 6,
        kind: "ring_miss",
        data: {
          ok: false,
          missed: true,
          available: false,
          code: "ring_miss",
          generation: 0,
          cursor: 0,
        },
      }],
    } as any);

    // Equal card count, no approval on disk — merge must still preserve pending.
    vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [
        { type: "message", role: "user", text: "go" },
        {
          type: "card",
          id: "a1",
          goal: "run",
          kind: "run_command",
          result: { adapter: "local", duration_ms: 4 },
        },
      ],
    } as any);

    const { pullChatEvents } = createChatEventsReattach({
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef: { current: 1 },
      reattachGen: 1,
      reattachSid: "sess-appr",
      cachedSessionIdRef: { current: "sess-appr" },
      localStreamActiveRef: { current: false },
      userStoppedRef: { current: false },
      lastAppliedCursorRef: { current: 5 },
      lastAppliedRingCursorRef: { current: 0 },
      ringGenerationRef: { current: 1 as number | undefined },
      detachedBusyRef: { current: true },
      runnerBusyPollGenRef: { current: 0 },
      itemsRef,
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: { current: () => {} },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: (next) => {
        items = typeof next === "function" ? next(items) : next;
        itemsRef.current = items;
      },
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
    });

    await pullChatEvents();
    expect(
      items.some(
        (i) => i.kind === "command_approval" && i.commandHash === hash && i.status === "pending",
      ),
    ).toBe(true);
    const card = items.find((i) => i.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(card.card.result?.duration_ms).toBe(4);
  });
});

describe("Wave 4 command-job reattach fences", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("treats pending receipts as upgradeable and terminal receipts as durable", () => {
    expect(isUpgradeableActionResult({ status: "pending", job_id: "local-cmd-1" })).toBe(true);
    expect(isUpgradeableActionResult({ status: "registered" })).toBe(true);
    expect(isUpgradeableActionResult({ status: "running" })).toBe(true);
    expect(isDurableTerminalActionResult({ status: "pending", job_id: "local-cmd-1" })).toBe(false);
    expect(isDurableTerminalActionResult({
      status: "completed",
      job_id: "local-cmd-1",
      terminal_receipt: { status: "completed", summary: "exit 0" },
    })).toBe(true);
    expect(isUpgradeableActionResult({
      status: "completed",
      terminal_receipt: { status: "completed" },
    })).toBe(false);
    // Settled status without terminal_receipt is also not upgradeable.
    expect(isUpgradeableActionResult({ status: "completed" })).toBe(false);
    expect(isUpgradeableActionResult({ status: "failed" })).toBe(false);
    expect(isUpgradeableActionResult(null)).toBe(false);
  });

  it("keeps the first durable terminal action_result (duplicate frames)", () => {
    const running: Item[] = [{
      kind: "card",
      card: {
        id: "a-cmd",
        goal: "echo hi",
        cwd: null,
        kind: "run_command",
        running: true,
        open: false,
      },
    }];
    const first = applyActionResultCard(running, {
      id: "a-cmd",
      kind: "run_command",
      status: "completed",
      job_id: "local-cmd-1",
      message: "first wins",
      terminal_receipt: { status: "completed", summary: "exit 0 · first" },
    });
    const dup = applyActionResultCard(first, {
      id: "a-cmd",
      kind: "run_command",
      status: "failed",
      job_id: "local-cmd-1",
      message: "late overwrite",
      error: "nope",
      terminal_receipt: { status: "failed", summary: "late" },
    });
    const card = dup.find((i) => i.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(card.card.running).toBe(false);
    expect(card.card.result?.message).toBe("first wins");
    expect(card.card.result?.status).toBe("completed");
    expect((card.card.result as any)?.terminal_receipt?.summary).toBe("exit 0 · first");
  });

  it("upgrades a pending background receipt to the later terminal body", () => {
    const pending: Item[] = [{
      kind: "card",
      card: {
        id: "a-bg",
        goal: "echo bg",
        cwd: null,
        kind: "run_command",
        running: false,
        open: false,
        result: {
          status: "pending",
          job_id: "local-cmd-bg",
          message: "registered",
        },
      },
    }];
    const next = applyActionResultCard(pending, {
      id: "a-bg",
      kind: "run_command",
      status: "completed",
      job_id: "local-cmd-bg",
      message: "done",
      terminal_receipt: { status: "completed", summary: "exit 0" },
    });
    const card = next.find((i) => i.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(card.card.result?.status).toBe("completed");
    expect(card.card.result?.message).toBe("done");
  });

  it("fences session-switch isolation for reattach frames", () => {
    expect(shouldApplyReattachFrame({
      streamGen: 2,
      reattachGen: 2,
      cachedSessionId: "sess-a",
      reattachSid: "sess-a",
    })).toBe(true);
    expect(shouldApplyReattachFrame({
      streamGen: 3,
      reattachGen: 2,
      cachedSessionId: "sess-a",
      reattachSid: "sess-a",
    })).toBe(false);
    expect(shouldApplyReattachFrame({
      streamGen: 2,
      reattachGen: 2,
      cachedSessionId: "sess-b",
      reattachSid: "sess-a",
    })).toBe(false);
    expect(shouldApplyStoreEvent({
      streamGen: 2,
      subscriptionGen: 2,
      cachedSessionId: "sess-a",
      subscriptionSid: "sess-a",
    })).toBe(true);
    expect(shouldApplyStoreEvent({
      streamGen: 2,
      subscriptionGen: 2,
      cachedSessionId: "sess-b",
      subscriptionSid: "sess-a",
    })).toBe(false);
    expect(nextStoreCursor(0, [{ id: 1 }, { id: 3 }], 3)).toBe(3);
    expect(storeCursorAfterBatch({
      lastApplied: 2,
      events: [{ id: 8, kind: "stream", data: {} }],
      responseCursor: 8,
      gap: true,
    })).toBe(0);
    expect(storeCursorAfterBatch({
      lastApplied: 2,
      events: [{
        id: 2,
        kind: "ring_miss",
        data: { ok: false, missed: true, code: "cursor_gap", available: true },
      }],
      responseCursor: 8,
    })).toBe(2);
  });

  it("drops late ring frames after a session switch (no cross-session merge)", async () => {
    const applied: Array<{ kind: string; id?: string }> = [];
    const cachedSessionIdRef = { current: "sess-a" as string | null };
    const streamGenRef = { current: 1 };

    vi.spyOn(api, "readEventsSince").mockImplementation(async () => {
      // Session switch lands while the request is in flight.
      cachedSessionIdRef.current = "sess-b";
      streamGenRef.current = 2;
      return {
        ok: true,
        session_id: "sess-a",
        cursor: 4,
        events: [
          {
            id: 3,
            kind: "stream",
            data: {
              cursor: 3,
              kind: "action_result",
              data: {
                id: "a-stale",
                status: "completed",
                job_id: "local-cmd-stale",
                message: "must not apply",
              },
              generation: 1,
            },
          },
          {
            id: 4,
            kind: "stream",
            data: { cursor: 4, kind: "assistant_done", data: { stop_cause: "natural" }, generation: 1 },
          },
        ],
      } as any;
    });

    const { pullChatEvents } = createChatEventsReattach({
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef,
      reattachGen: 1,
      reattachSid: "sess-a",
      cachedSessionIdRef,
      localStreamActiveRef: { current: false },
      userStoppedRef: { current: false },
      lastAppliedCursorRef: { current: 0 },
      lastAppliedRingCursorRef: { current: 0 },
      ringGenerationRef: { current: 1 as number | undefined },
      detachedBusyRef: { current: true },
      runnerBusyPollGenRef: { current: 0 },
      itemsRef: { current: [] },
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: {
        current: (ev) => {
          applied.push({ kind: ev.kind, id: ev.data?.id });
        },
      },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: () => {},
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
    });

    const keep = await pullChatEvents();
    expect(keep).toBe(false);
    expect(applied).toEqual([]);
  });

  it("applies retained action_result frames once after stream loss (idempotent)", async () => {
    let items: Item[] = [{
      kind: "card",
      card: {
        id: "a-cmd",
        goal: "echo hi",
        cwd: null,
        kind: "run_command",
        running: true,
        open: false,
      },
    }];
    const itemsRef = { current: items };
    const frame = {
      cursor: 8,
      kind: "action_result",
      data: {
        id: "a-cmd",
        kind: "run_command",
        status: "completed",
        job_id: "local-cmd-1",
        message: "ok",
        terminal_receipt: { status: "completed", summary: "exit 0" },
      },
    };

    vi.spyOn(api, "readEventsSince")
      .mockResolvedValueOnce({
        ok: true,
        session_id: "sess-dup",
        cursor: 2,
        events: [
          { id: 1, kind: "stream", data: { ...frame, generation: 1 } },
          { id: 2, kind: "stream", data: { ...frame, generation: 1 } },
        ],
      } as any);

    const { pullChatEvents } = createChatEventsReattach({
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef: { current: 1 },
      reattachGen: 1,
      reattachSid: "sess-dup",
      cachedSessionIdRef: { current: "sess-dup" },
      localStreamActiveRef: { current: false },
      userStoppedRef: { current: false },
      lastAppliedCursorRef: { current: 0 },
      lastAppliedRingCursorRef: { current: 0 },
      ringGenerationRef: { current: 1 as number | undefined },
      detachedBusyRef: { current: true },
      runnerBusyPollGenRef: { current: 0 },
      itemsRef,
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: {
        current: (ev) => {
          if (ev.kind === "action_result") {
            items = applyActionResultCard(items, ev.data || {});
            itemsRef.current = items;
          }
        },
      },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: (next) => {
        items = typeof next === "function" ? next(items) : next;
        itemsRef.current = items;
      },
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
    });

    await pullChatEvents();
    const cards = items.filter((i) => i.kind === "card");
    expect(cards).toHaveLength(1);
    expect(cards[0].kind === "card" && cards[0].card.result?.status).toBe("completed");
    expect(cards[0].kind === "card" && cards[0].card.result?.message).toBe("ok");
  });
});

describe("mid-turn store-event cursor reattach", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllTimers();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  function reattachDeps(overrides: Partial<ChatEventsReattachDeps> = {}) {
    const chatEventsLiveCancelRef = { current: null as null | (() => void) };
    const chatEventsPollTimerRef = { current: null as number | null };
    const detachedBusyRef = { current: true };
    const streamGenRef = { current: 1 };
    const cachedSessionIdRef = { current: "sess-live" as string | null };
    const lastAppliedCursorRef = { current: 0 };
    const lastAppliedRingCursorRef = { current: 0 };
    const localStreamActiveRef = { current: false };
    const transcriptLoadGenRef = { current: 1 };
    const applied: string[] = [];
    const base: ChatEventsReattachDeps = {
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef,
      streamGenRef,
      reattachGen: 1,
      reattachSid: "sess-live",
      cachedSessionIdRef,
      localStreamActiveRef,
      userStoppedRef: { current: false },
      lastAppliedCursorRef,
      lastAppliedRingCursorRef,
      ringGenerationRef: { current: 1 as number | undefined },
      detachedBusyRef,
      runnerBusyPollGenRef: { current: 0 },
      itemsRef: { current: [] as Item[] },
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef,
      chatEventsLiveCancelRef,
      applyStreamEventRef: {
        current: (ev: { kind: string }) => { applied.push(ev.kind); },
      },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {
        if (chatEventsPollTimerRef.current != null) {
          window.clearTimeout(chatEventsPollTimerRef.current);
          window.clearInterval(chatEventsPollTimerRef.current);
          chatEventsPollTimerRef.current = null;
        }
        if (chatEventsLiveCancelRef.current) {
          const c = chatEventsLiveCancelRef.current;
          chatEventsLiveCancelRef.current = null;
          c();
        }
      },
      setItems: () => {},
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
      ...overrides,
    };
    return {
      ...base,
      applied,
      chatEventsLiveCancelRef,
      chatEventsPollTimerRef,
      detachedBusyRef,
      streamGenRef,
      cachedSessionIdRef,
      lastAppliedCursorRef,
      lastAppliedRingCursorRef,
    };
  }

  function expectExclusiveChatEventsOwner(deps: {
    chatEventsPollTimerRef: { current: number | null };
    chatEventsLiveCancelRef: { current: null | (() => void) };
  }) {
    const poll = deps.chatEventsPollTimerRef.current != null;
    const live = deps.chatEventsLiveCancelRef.current != null;
    expect(poll && live).toBe(false);
  }

  function mockLiveWatch() {
    const watches: Array<{
      opts: { session?: string; since?: number; generation?: number };
      onEvent: (e: { kind: string; data?: any; cursor?: number }) => void;
      onDone?: () => void;
      onError?: (e: any) => void;
    }> = [];
    const live = vi.spyOn(api, "chatEventsLive").mockImplementation(
      (opts, onEvent, onDone, onError) => {
        watches.push({ opts, onEvent, onDone, onError });
        return () => {};
      },
    );
    return { live, watches };
  }

  it("busy reattach starts exactly one live watch (no primary store pull)", async () => {
    const deps = reattachDeps();
    deps.lastAppliedRingCursorRef.current = 7;
    const { live } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince");
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "running" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();

    expect(live).toHaveBeenCalledTimes(1);
    expect(live.mock.calls[0][0]).toMatchObject({
      session: "sess-live",
      since: 7,
      generation: 1,
    });
    expect(readEventsSince).not.toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).not.toBeNull();
    expect(deps.chatEventsPollTimerRef.current).toBeNull();
    expectExclusiveChatEventsOwner(deps);
  });

  it("store poll delay is 1s while busy or progressing and doubles to 8s idle", () => {
    expect([0, 1, 2, 3, 4, 9].map(storePollDelayMs)).toEqual([1000, 2000, 4000, 8000, 8000, 8000]);
  });

  it("an idle store poll backs off instead of asking every second", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    deps.detachedBusyRef.current = false;
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true, session_id: "sess-live", cursor: 5, events: [],
    });
    // Arm the poll the same way a settled turn hands off to the store.
    const { startChatEventsReattach } = createChatEventsReattach(deps);
    vi.spyOn(api, "getSessionState").mockResolvedValue({ state: "idle", pending_swarms: false, runners: { "sess-live": "idle" } } as never);
    await startChatEventsReattach();
    await vi.advanceTimersByTimeAsync(30_000);
    // 1Hz would be ~30 reads; 1,2,4,8,8,... gives about 6.
    expect(readEventsSince.mock.calls.length).toBeLessThanOrEqual(7);
    expect(readEventsSince.mock.calls.length).toBeGreaterThanOrEqual(4);

    deps.clearChatEventsPoll();
    vi.useRealTimers();
  });

  it("live and poll ownership never overlap across open-miss fallback", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    const { live, watches } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 0,
      events: [],
    });

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    expect(live).toHaveBeenCalledTimes(1);
    expect(deps.chatEventsLiveCancelRef.current).not.toBeNull();
    expect(deps.chatEventsPollTimerRef.current).toBeNull();
    expectExclusiveChatEventsOwner(deps);

    watches[0].onError?.(new Error("stream /api/chat/events?watch=1 -> 409"));
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(live).toHaveBeenCalledTimes(1);
    expect(readEventsSince).toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expectExclusiveChatEventsOwner(deps);
  });

  it("live frame advances ring cursor and applies once under session/generation fence", async () => {
    const deps = reattachDeps();
    deps.lastAppliedRingCursorRef.current = 3;
    const { watches } = mockLiveWatch();

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();

    watches[0].onEvent({ kind: "message_delta", data: { text: "hi" }, cursor: 4 });
    expect(deps.applied).toEqual(["message_delta"]);
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);
    expect(deps.lastAppliedCursorRef.current).toBe(0);

    deps.streamGenRef.current = 99;
    watches[0].onEvent({ kind: "message_delta", data: { text: "stale" }, cursor: 5 });
    expect(deps.applied).toEqual(["message_delta"]);
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);
  });

  it("terminal live frame settles and hands off to store poll without duplicate apply", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    const { live, watches } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 12,
      events: [{
        id: 12,
        kind: "stream",
        data: {
          cursor: 9,
          kind: "assistant_done",
          data: { stop_cause: "natural" },
          generation: 1,
        },
      }],
    });

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    expect(live).toHaveBeenCalledTimes(1);

    watches[0].onEvent({
      kind: "assistant_done",
      data: { stop_cause: "natural" },
      cursor: 9,
    });
    watches[0].onDone?.();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(deps.applied).toEqual(["assistant_done"]);
    expect(deps.lastAppliedRingCursorRef.current).toBe(9);
    expect(deps.lastAppliedCursorRef.current).toBe(12);
    expect(deps.detachedBusyRef.current).toBe(false);
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(readEventsSince).toHaveBeenCalled();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expect(live).toHaveBeenCalledTimes(1);
    expectExclusiveChatEventsOwner(deps);
  });

  it("store fallback skips mirrored live frames and still advances the store cursor", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    const { live, watches } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 11,
      events: [{
        id: 11,
        kind: "stream",
        data: {
          cursor: 4,
          kind: "message_delta",
          data: { text: "hi" },
          generation: 1,
        },
      }],
    });

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    watches[0].onEvent({ kind: "message_delta", data: { text: "hi" }, cursor: 4 });
    expect(deps.applied).toEqual(["message_delta"]);
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);

    watches[0].onError?.(new Error("stream /api/chat/events?watch=1 -> 409"));
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(live).toHaveBeenCalledTimes(1);
    expect(readEventsSince).toHaveBeenCalled();
    expect(deps.applied).toEqual(["message_delta"]);
    expect(deps.lastAppliedCursorRef.current).toBe(11);
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);
    expectExclusiveChatEventsOwner(deps);
  });

  it("first store pull occupies the poll slot so a concurrent live watch cannot install", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    deps.detachedBusyRef.current = false;
    const deferred: Array<(value: StoreEventsSince) => void> = [];
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockImplementation(
      () => new Promise((resolve) => {
        deferred.push(resolve);
      }),
    );
    const { live } = mockLiveWatch();
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "idle" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    await Promise.resolve();

    expect(readEventsSince).toHaveBeenCalledTimes(1);
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expectExclusiveChatEventsOwner(deps);

    deps.detachedBusyRef.current = true;
    await startChatEventsReattach();
    expect(live).not.toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expectExclusiveChatEventsOwner(deps);

    deferred.shift()!({
      ok: true,
      session_id: "sess-live",
      cursor: 3,
      events: [{
        id: 3,
        kind: "stream",
        data: { cursor: 3, kind: "message_delta", data: { text: "late" }, generation: 1 },
      }],
    });
    await Promise.resolve();
    await Promise.resolve();

    expect(deps.applied).toEqual(["message_delta"]);
    expect(live).not.toHaveBeenCalled();
    expect(deps.lastAppliedCursorRef.current).toBe(3);
    expectExclusiveChatEventsOwner(deps);
  });

  it("does not apply a store batch if live watch installed during the await", async () => {
    const deps = reattachDeps();
    vi.spyOn(api, "readEventsSince").mockImplementation(async () => {
      deps.chatEventsLiveCancelRef.current = () => {};
      return {
        ok: true,
        session_id: "sess-live",
        cursor: 4,
        events: [{
          id: 4,
          kind: "stream",
          data: { cursor: 4, kind: "message_delta", data: { text: "dup" }, generation: 1 },
        }],
      };
    });

    const { pullChatEvents } = createChatEventsReattach(deps);
    const keep = await pullChatEvents();
    expect(keep).toBe(false);
    expect(deps.applied).toEqual([]);
  });

  it("mid-watch ring-miss control frame falls back to store without reconnect or apply", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    const { live, watches } = mockLiveWatch();
    vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [{ role: "user", text: "go" }],
    } as Awaited<ReturnType<typeof api.sessionTranscript>>);
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 2,
      events: [],
    });

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    watches[0].onEvent({ kind: "message_delta", data: { text: "hi" }, cursor: 4 });
    watches[0].onEvent({
      kind: "ring_miss",
      data: {
        ok: false,
        missed: true,
        available: false,
        code: "cursor_gap",
        generation: 1,
        cursor: 9,
      },
    });
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(deps.applied).toEqual(["message_delta"]);
    expect(live).toHaveBeenCalledTimes(1);
    expect(readEventsSince).toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);
    expectExclusiveChatEventsOwner(deps);
  });

  it("mid-watch ring-miss hydrates disk before one store fallback and keeps the live watermark", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    const { live, watches } = mockLiveWatch();
    let resolveHydrate: (value: { display: unknown[] }) => void = () => {};
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockImplementation(
      () => new Promise((resolve) => {
        resolveHydrate = resolve;
      }),
    );
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 11,
      events: [{
        id: 11,
        kind: "stream",
        data: {
          cursor: 4,
          kind: "message_delta",
          data: { text: "hi" },
          generation: 1,
        },
      }],
    });

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    watches[0].onEvent({ kind: "message_delta", data: { text: "hi" }, cursor: 4 });
    expect(deps.applied).toEqual(["message_delta"]);
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);

    watches[0].onEvent({
      kind: "ring_miss",
      data: {
        ok: false,
        missed: true,
        available: false,
        code: "cursor_gap",
        generation: 1,
        cursor: 9,
      },
    });
    watches[0].onDone?.();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(deps.applied).toEqual(["message_delta"]);
    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    expect(sessionTranscript).toHaveBeenCalledWith("sess-live");
    expect(readEventsSince).not.toHaveBeenCalled();
    expect(live).toHaveBeenCalledTimes(1);
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);

    resolveHydrate({ display: [{ role: "user", text: "go" }] });
    await Promise.resolve();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(readEventsSince).toHaveBeenCalledTimes(1);
    expect(live).toHaveBeenCalledTimes(1);
    expect(deps.applied).toEqual(["message_delta"]);
    expect(deps.lastAppliedCursorRef.current).toBe(11);
    expect(deps.lastAppliedRingCursorRef.current).toBe(4);
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expectExclusiveChatEventsOwner(deps);
  });

  it("same-session send generation reset opens the next live watch at since 0 without a generation pin", async () => {
    const deps = reattachDeps();
    deps.lastAppliedRingCursorRef.current = 9;
    deps.ringGenerationRef.current = 4;
    const { live } = mockLiveWatch();
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "running" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const nextGen = beginChatStreamGeneration({
      streamGenRef: deps.streamGenRef,
      lastAppliedRingCursorRef: deps.lastAppliedRingCursorRef,
      ringGenerationRef: deps.ringGenerationRef,
    });
    deps.clearChatEventsPoll();
    const { startChatEventsReattach } = createChatEventsReattach({
      ...deps,
      reattachGen: nextGen,
    });
    await startChatEventsReattach();

    expect(live).toHaveBeenCalledTimes(1);
    expect(live.mock.calls[0][0]).toEqual({
      session: "sess-live",
      since: 0,
    });
  });

  it("same-session Stop/abandon generation reset opens the next live watch at since 0 without a generation pin", async () => {
    const deps = reattachDeps();
    deps.lastAppliedRingCursorRef.current = 7;
    deps.ringGenerationRef.current = 3;
    const { live, watches } = mockLiveWatch();
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "running" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const first = createChatEventsReattach(deps);
    await first.startChatEventsReattach();
    watches[0].onEvent({ kind: "message_delta", data: { text: "hi" }, cursor: 7 });
    expect(live.mock.calls[0][0]).toMatchObject({
      session: "sess-live",
      since: 7,
      generation: 3,
    });

    deps.clearChatEventsPoll();
    const nextGen = beginChatStreamGeneration({
      streamGenRef: deps.streamGenRef,
      lastAppliedRingCursorRef: deps.lastAppliedRingCursorRef,
      ringGenerationRef: deps.ringGenerationRef,
    });
    const { startChatEventsReattach } = createChatEventsReattach({
      ...deps,
      reattachGen: nextGen,
    });
    await startChatEventsReattach();

    expect(live).toHaveBeenCalledTimes(2);
    expect(live.mock.calls[1][0]).toEqual({
      session: "sess-live",
      since: 0,
    });
  });

  it("EOF before terminal reconnects once then falls back to store poll", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    const { live, watches } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 0,
      events: [],
    });

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    expect(live).toHaveBeenCalledTimes(1);
    expectExclusiveChatEventsOwner(deps);

    watches[0].onDone?.();
    expect(live).toHaveBeenCalledTimes(2);
    expect(readEventsSince).not.toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).not.toBeNull();
    expect(deps.chatEventsPollTimerRef.current).toBeNull();
    expectExclusiveChatEventsOwner(deps);

    watches[1].onDone?.();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(live).toHaveBeenCalledTimes(2);
    expect(readEventsSince).toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expectExclusiveChatEventsOwner(deps);
  });

  it("Stop cancels the live owner and stale callbacks cannot resurrect polling", async () => {
    const deps = reattachDeps();
    const { watches } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince");

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    expect(deps.chatEventsLiveCancelRef.current).not.toBeNull();

    deps.clearChatEventsPoll();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();

    watches[0].onEvent({ kind: "message_delta", data: { text: "late" }, cursor: 2 });
    watches[0].onDone?.();
    watches[0].onError?.(new Error("late"));
    await Promise.resolve();

    expect(deps.applied).toEqual([]);
    expect(readEventsSince).not.toHaveBeenCalled();
    expect(deps.chatEventsPollTimerRef.current).toBeNull();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
  });

  it("session switch cancels live and stale callbacks cannot resurrect polling", async () => {
    let cancelled = false;
    const deps = reattachDeps({
      cancelled: () => cancelled,
    });
    const { watches } = mockLiveWatch();
    const readEventsSince = vi.spyOn(api, "readEventsSince");

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();

    cancelled = true;
    deps.cachedSessionIdRef.current = "sess-other";
    deps.streamGenRef.current = 2;
    deps.lastAppliedRingCursorRef.current = 0;
    deps.clearChatEventsPoll();

    watches[0].onEvent({ kind: "message_delta", data: { text: "stale" }, cursor: 8 });
    watches[0].onDone?.();
    watches[0].onError?.(new Error("stale"));
    await Promise.resolve();

    expect(deps.applied).toEqual([]);
    expect(readEventsSince).not.toHaveBeenCalled();
    expect(deps.chatEventsPollTimerRef.current).toBeNull();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
  });

  it("idle session uses store polling for runner reconciliation", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    deps.detachedBusyRef.current = false;
    const live = vi.spyOn(api, "chatEventsLive");
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 0,
      events: [],
    });
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "idle" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(live).not.toHaveBeenCalled();
    expect(readEventsSince).toHaveBeenCalled();
    expect(deps.chatEventsLiveCancelRef.current).toBeNull();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
    expectExclusiveChatEventsOwner(deps);
  });

  it("request-driven poll chain: no overlap, next arm only after prior settles", async () => {
    vi.useFakeTimers();
    const deps = reattachDeps();
    deps.detachedBusyRef.current = false;
    let inflight = 0;
    let maxInflight = 0;
    const deferred: Array<(value: StoreEventsSince) => void> = [];
    const readEventsSince = vi.spyOn(api, "readEventsSince").mockImplementation(
      () => new Promise((resolve) => {
        inflight += 1;
        maxInflight = Math.max(maxInflight, inflight);
        deferred.push((value) => {
          inflight -= 1;
          resolve(value);
        });
      }),
    );
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "idle" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const { startChatEventsReattach } = createChatEventsReattach(deps);
    await startChatEventsReattach();
    await Promise.resolve();

    expect(readEventsSince).toHaveBeenCalledTimes(1);
    expect(inflight).toBe(1);
    // While the first pull is deferred, advancing the poll interval must not
    // start a second overlapping read (no setInterval fan-out).
    await vi.advanceTimersByTimeAsync(STORE_EVENTS_POLL_MS * 3);
    expect(readEventsSince).toHaveBeenCalledTimes(1);
    expect(maxInflight).toBe(1);

    deferred.shift()!({
      ok: true,
      session_id: "sess-live",
      cursor: 1,
      events: [],
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();

    await vi.advanceTimersByTimeAsync(STORE_EVENTS_POLL_MS);
    expect(readEventsSince).toHaveBeenCalledTimes(2);
    expect(maxInflight).toBe(1);
    expect(inflight).toBe(1);

    // Settle second pull so afterEach cleanup is clean.
    deferred.shift()!({
      ok: true,
      session_id: "sess-live",
      cursor: 2,
      events: [],
    });
    await Promise.resolve();
    await Promise.resolve();
  });

  it("cancellation stops the chain; restart with new generation re-owns polling", async () => {
    vi.useFakeTimers();
    let cancelled = false;
    const deps = reattachDeps({
      cancelled: () => cancelled,
    });
    deps.detachedBusyRef.current = false;
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 1,
      events: [],
    });
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "idle" },
    } as Awaited<ReturnType<typeof api.getSessionState>>);

    const first = createChatEventsReattach(deps);
    await first.startChatEventsReattach();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();

    cancelled = true;
    deps.clearChatEventsPoll();
    expect(deps.chatEventsPollTimerRef.current).toBeNull();

    // Advancing time after cancel must not resurrect the prior chain.
    await vi.advanceTimersByTimeAsync(STORE_EVENTS_POLL_MS * 3);
    expect(deps.chatEventsPollTimerRef.current).toBeNull();

    // Fresh owner (new generation) can arm again.
    let cancelled2 = false;
    const deps2 = reattachDeps({
      cancelled: () => cancelled2,
      reattachGen: 2,
    });
    deps2.detachedBusyRef.current = false;
    deps2.streamGenRef.current = 2;
    const second = createChatEventsReattach(deps2);
    await second.startChatEventsReattach();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(deps2.chatEventsPollTimerRef.current).not.toBeNull();

    cancelled2 = true;
    deps2.clearChatEventsPoll();
    expect(deps2.chatEventsPollTimerRef.current).toBeNull();
  });

  it("drops store stream events after session switch (no cross-session bleed)", async () => {
    const deps = reattachDeps();
    vi.spyOn(api, "readEventsSince").mockImplementation(async () => {
      deps.cachedSessionIdRef.current = "sess-other";
      deps.streamGenRef.current = 2;
      return {
        ok: true,
        session_id: "sess-live",
        cursor: 9,
        events: [{
          id: 9,
          kind: "stream",
          data: {
            cursor: 9,
            kind: "action_result",
            data: { id: "stale", status: "completed" },
            generation: 1,
          },
        }],
      } as any;
    });
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      runners: { "sess-live": "running" },
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    const keep = await pullChatEvents();
    expect(keep).toBe(false);
    expect(deps.applied).toEqual([]);
  });

  it("settles detached-busy on store terminal while keeping poll armed", async () => {
    const deps = reattachDeps();
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 5,
      events: [{
        id: 5,
        kind: "stream",
        data: { cursor: 5, kind: "assistant_done", data: { stop_cause: "natural" }, generation: 1 },
      }],
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    const keep = await pullChatEvents();
    expect(deps.applied).toEqual(["assistant_done"]);
    expect(deps.detachedBusyRef.current).toBe(false);
    expect(keep).toBe(true);
  });

  it("settles stale Investigating when the store sees the terminal missed by live SSE", async () => {
    const applied: string[] = [];
    const turnSettledRef = { current: false };
    const deps = reattachDeps({
      localStreamActiveRef: { current: true },
      lastAppliedRingCursorRef: { current: 5 },
      turnSettledRef,
      applyStreamEventRef: {
        current: (event: { kind: string }) => {
          applied.push(event.kind);
          if (event.kind === "assistant_done") turnSettledRef.current = true;
        },
      },
    });
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      events: [
        { kind: "runners", data: { state: "idle", runners: { "sess-live": "idle" } } },
        { kind: "stream", data: { kind: "message_delta", data: { text: "already painted" } } },
        {
          kind: "stream",
          data: {
            cursor: 6,
            generation: 1,
            kind: "assistant_done",
            data: { stop_cause: "natural" },
          },
        },
        { kind: "stream", data: { kind: "done", data: {} } },
      ],
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();

    expect(applied).toEqual(["assistant_done"]);
  });

  it("does not re-apply a stored terminal after live SSE already settled the turn", async () => {
    const applied: string[] = [];
    const deps = reattachDeps({
      localStreamActiveRef: { current: true },
      turnSettledRef: { current: true },
      applyStreamEventRef: {
        current: (event: { kind: string }) => {
          applied.push(event.kind);
        },
      },
    });
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      events: [
        { kind: "stream", data: { kind: "assistant_done", data: { stop_cause: "natural" } } },
        { kind: "stream", data: { kind: "done", data: {} } },
      ],
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();

    expect(applied).toEqual([]);
  });

  it("on getSessionState failure arms store poll without fabricating busy", async () => {
    vi.useFakeTimers();
    const turnOpen = vi.fn();
    const setStatus = vi.fn();
    const deps = reattachDeps({
      setTurnOpen: turnOpen,
      setStatus,
    });
    deps.detachedBusyRef.current = false;
    const live = vi.spyOn(api, "chatEventsLive");
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-live",
      cursor: 0,
      events: [],
    });
    const getSessionState = vi.spyOn(api, "getSessionState").mockRejectedValue(
      new Error("network"),
    );

    const { startChatEventsReattach } = createChatEventsReattach(deps as any);
    const done = startChatEventsReattach();
    await vi.advanceTimersByTimeAsync(250);
    await done;
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(getSessionState.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(deps.detachedBusyRef.current).toBe(false);
    expect(turnOpen).not.toHaveBeenCalled();
    expect(setStatus).not.toHaveBeenCalled();
    expect(live).not.toHaveBeenCalled();
    expect(deps.chatEventsPollTimerRef.current).not.toBeNull();
  });

  function liveSwarmPrep(callId: string, goal: string): Extract<Item, { kind: "card" }> {
    return {
      kind: "card",
      card: {
        id: `tool-prep:${callId}`,
        call_id: callId,
        goal,
        cwd: null,
        kind: "run_swarm",
        running: true,
        open: false,
      },
    };
  }

  function assignItemsWithoutRefFlush(setItemsVar: (next: Item[]) => void) {
    return (next: Item[] | ((prev: Item[]) => Item[])) => {
      if (typeof next === "function") {
        throw new Error("setItems updater is not flushed before the same-tick decision");
      }
      setItemsVar(next);
    };
  }

  function mountedTranscriptProps(
    items: Item[],
    chrome: { status?: "idle" | "thinking"; turnOpen?: boolean } = {},
  ) {
    return {
      items,
      status: chrome.status ?? "thinking",
      compactingStatus: null,
      editingIndex: null,
      auto: false,
      plan: false,
      turnOpen: chrome.turnOpen ?? true,
      holdSwarmAwait: false,
      scrollContainerRef: { current: null },
      onEditMessage: vi.fn(),
      onExecuteSend: vi.fn(),
      onImageClick: vi.fn(),
      onSetCard: vi.fn(),
      onExecutePlan: vi.fn(),
      onCommandApproval: vi.fn(),
    };
  }

  it("clears mounted Exploring when tool-prep call_id matches a different durable id", async () => {
    const callId = "call-review";
    let items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "review the claim" } },
      liveSwarmPrep(callId, "review the claim"),
    ];
    const itemsRef = { current: items };
    let turnOpen = false;
    let status: "idle" | "thinking" = "idle";
    const deps = reattachDeps({
      itemsRef,
      transcriptFpRef: { current: "" },
      setItems: assignItemsWithoutRefFlush((next) => { items = next; }),
      setTurnOpen: (next: boolean) => { turnOpen = next; },
      setStatus: (next: any) => {
        status = typeof next === "function" ? next(status) : next;
      },
    });
    deps.detachedBusyRef.current = false;

    const readEventsSince = vi.spyOn(api, "readEventsSince")
      .mockResolvedValueOnce({
        cursor: 1,
        events: [{
          id: 1,
          kind: "runners",
          data: { state: "running", runners: { "sess-live": "running" } },
        }],
      } as any)
      .mockResolvedValue({
        cursor: 2,
        events: [{
          id: 2,
          kind: "runners",
          data: { state: "idle", runners: { "sess-live": "idle" } },
        }],
      } as any);
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [
        { role: "user", text: "review the claim" },
        {
          type: "card",
          id: "a7",
          call_id: callId,
          goal: "review the claim",
          kind: "run_swarm",
          result: { job_id: "job_done", status: "complete" },
        },
        {
          type: "swarm_result",
          job_id: "job_done",
          applied: true,
          files: [],
          summary: "one finding",
          error: null,
          objective: "review the claim",
        },
        { role: "assistant", text: "The review is complete." },
      ],
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();

    const transcriptProps = () => mountedTranscriptProps(items, { status, turnOpen });
    const mounted = render(createElement(TranscriptList, transcriptProps()));
    expect(screen.getByRole("button", { name: /Running 1 swarm/i })).toBeTruthy();

    await pullChatEvents();
    await pullChatEvents();
    mounted.rerender(createElement(TranscriptList, transcriptProps()));

    expect(readEventsSince).toHaveBeenCalledTimes(3);
    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    expect(itemsRef.current.some(
      (item) => item.kind === "card" && item.card.kind === "run_swarm",
    )).toBe(false);
    expect(itemsRef.current.some(
      (item) => item.kind === "swarm_result" && item.job_id === "job_done",
    )).toBe(true);
    expect(screen.getByText("The review is complete.")).toBeTruthy();
    // Live and settled name the swarm the same way.
    expect(screen.getByRole("button", { name: /Ran 1 swarm/i })).toBeTruthy();
    expect(screen.queryByText(/Investigating/i)).toBeNull();
  });

  it("keeps an unrelated active tool-prep swarm when another call_id is terminal", async () => {
    let items: Item[] = [
      liveSwarmPrep("call-done", "finished review"),
      liveSwarmPrep("call-keep", "still active"),
    ];
    const itemsRef = { current: items };
    const deps = reattachDeps({
      itemsRef,
      transcriptFpRef: { current: "" },
      setItems: assignItemsWithoutRefFlush((next) => { items = next; }),
    });
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [{
        type: "card",
        id: "a9",
        call_id: "call-done",
        goal: "finished review",
        kind: "run_swarm",
        result: { job_id: "job_done", status: "complete" },
      }],
    } as any);
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      cursor: 2,
      events: [{
        id: 2,
        kind: "runners",
        data: { state: "idle", runners: { "sess-live": "idle" } },
      }],
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();
    await pullChatEvents();

    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    expect(itemsRef.current.some(
      (item) => item.kind === "card" && item.card.id === "tool-prep:call-done",
    )).toBe(false);
    expect(itemsRef.current.some(
      (item) => item.kind === "card"
        && item.card.id === "tool-prep:call-keep"
        && item.card.call_id === "call-keep"
        && item.card.running,
    )).toBe(true);
    render(createElement(TranscriptList, mountedTranscriptProps(itemsRef.current)));
    expect(screen.getByRole("button", { name: /Running 1 swarm/i })).toBeTruthy();
  });

  it("keeps an unrelated active swarm whose call id only cross-matches a terminal", async () => {
    let items: Item[] = [{
      kind: "card",
      card: {
        id: "active-card",
        call_id: "terminal-card",
        goal: "still active",
        cwd: null,
        kind: "run_swarm",
        running: true,
        open: false,
      },
    }];
    const itemsRef = { current: items };
    const deps = reattachDeps({
      itemsRef,
      transcriptFpRef: { current: "" },
      setItems: assignItemsWithoutRefFlush((next) => { items = next; }),
    });
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockResolvedValue({
      display: [{
        type: "card",
        id: "terminal-card",
        call_id: "different-terminal-call",
        goal: "finished elsewhere",
        kind: "run_swarm",
        result: { job_id: "job_done", status: "complete" },
      }],
    } as any);
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      cursor: 2,
      events: [{
        id: 2,
        kind: "runners",
        data: { state: "idle", runners: { "sess-live": "idle" } },
      }],
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();
    await pullChatEvents();

    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    expect(itemsRef.current.some(
      (item) => item.kind === "card" && item.card.id === "active-card" && item.card.running,
    )).toBe(true);
    render(createElement(TranscriptList, mountedTranscriptProps(itemsRef.current)));
    expect(screen.getByRole("button", { name: /Running 1 swarm/i })).toBeTruthy();
  });

  it("ignores a disk transcript after a new send bumps generation during the await", async () => {
    const snapshot = [liveSwarmPrep("call-stale", "review the claim")];
    const itemsRef = { current: snapshot };
    const deps = reattachDeps({
      itemsRef,
      transcriptFpRef: { current: "" },
      setItems: () => {
        throw new Error("stale transcript must not call setItems");
      },
    });
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      cursor: 2,
      events: [{
        id: 2,
        kind: "runners",
        data: { state: "idle", runners: { "sess-live": "idle" } },
      }],
    } as any);
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockImplementation(async () => {
      deps.streamGenRef.current = 2;
      return {
        display: [
          { role: "user", text: "stale" },
          {
            type: "card",
            id: "a7",
            call_id: "call-stale",
            kind: "run_swarm",
            result: { job_id: "job_stale", status: "complete" },
          },
        ],
      } as any;
    });

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();
    await pullChatEvents();

    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    expect(itemsRef.current).toBe(snapshot);
    expect(itemsRef.current[0]).toMatchObject({
      kind: "card",
      card: { id: "tool-prep:call-stale", call_id: "call-stale", running: true },
    });
  });

  it("ignores a disk transcript after a session switch during the await", async () => {
    const snapshot = [liveSwarmPrep("call-stale", "review the claim")];
    const itemsRef = { current: snapshot };
    const deps = reattachDeps({
      itemsRef,
      transcriptFpRef: { current: "" },
      setItems: () => {
        throw new Error("stale transcript must not call setItems");
      },
    });
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      cursor: 2,
      events: [{
        id: 2,
        kind: "runners",
        data: { state: "idle", runners: { "sess-live": "idle" } },
      }],
    } as any);
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockImplementation(async () => {
      deps.cachedSessionIdRef.current = "sess-other";
      return {
        display: [
          {
            type: "card",
            id: "a7",
            call_id: "call-stale",
            kind: "run_swarm",
            result: { job_id: "job_stale", status: "complete" },
          },
        ],
      } as any;
    });

    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();
    await pullChatEvents();

    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    expect(itemsRef.current).toBe(snapshot);
  });

  function staleCompletedDisplay() {
    return [
      { role: "user", text: "stale" },
      {
        type: "card",
        id: "a7",
        call_id: "call-stale",
        kind: "run_swarm",
        result: { job_id: "job_stale", status: "complete" },
      },
    ];
  }

  async function startDeferredIdleRefresh(deps: ReturnType<typeof reattachDeps>) {
    vi.useRealTimers();
    let resolveTranscript: ((value: { display: unknown[] }) => void) | null = null;
    const sessionTranscript = vi.spyOn(api, "sessionTranscript").mockImplementation(
      async () => {
        throw new Error("sessionTranscript called before confirmed-idle refresh");
      },
    );
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      cursor: 2,
      events: [{
        id: 2,
        kind: "runners",
        data: { state: "idle", runners: { "sess-live": "idle" } },
      }],
    } as any);
    const { pullChatEvents } = createChatEventsReattach(deps as any);
    await pullChatEvents();
    expect(sessionTranscript).not.toHaveBeenCalled();
    sessionTranscript.mockImplementation(
      () => new Promise((resolve) => {
        resolveTranscript = resolve;
      }),
    );
    const inFlight = pullChatEvents();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    expect(sessionTranscript).toHaveBeenCalledTimes(1);
    return {
      inFlight,
      resolveStale: () => {
        if (!resolveTranscript) {
          throw new Error("confirmed-idle refresh is not waiting on sessionTranscript");
        }
        resolveTranscript({ display: staleCompletedDisplay() });
      },
    };
  }

  async function assertConfirmedIdleChromeHolds(
    tripFence: (args: {
      deps: ReturnType<typeof reattachDeps>;
      itemsRef: { current: Item[] };
      subscriptionCancelled: { current: boolean };
    }) => void,
  ) {
    const snapshot = [liveSwarmPrep("call-stale", "review the claim")];
    const itemsRef = { current: snapshot };
    const subscriptionCancelled = { current: false };
    const setTurnOpen = vi.fn();
    const setStatus = vi.fn();
    const deps = reattachDeps({
      cancelled: () => subscriptionCancelled.current,
      itemsRef,
      transcriptFpRef: { current: "" },
      setItems: () => {
        throw new Error("stale transcript must not call setItems");
      },
      setTurnOpen,
      setStatus,
    });
    const { inFlight, resolveStale } = await startDeferredIdleRefresh(deps);

    tripFence({ deps, itemsRef, subscriptionCancelled });
    const itemsAfterFence = itemsRef.current;
    setTurnOpen.mockClear();
    setStatus.mockClear();
    resolveStale();
    await inFlight;

    expect(itemsRef.current).toBe(itemsAfterFence);
    expect(setTurnOpen).not.toHaveBeenCalledWith(false);
    expect(setStatus).not.toHaveBeenCalledWith("idle");
  }

  it.each([
    {
      name: "a new local stream starts",
      tripFence: ({ deps }) => {
        deps.localStreamActiveRef.current = true;
        deps.streamGenRef.current = 2;
      },
    },
    {
      name: "the subscription is cancelled",
      tripFence: ({ itemsRef, subscriptionCancelled }) => {
        subscriptionCancelled.current = true;
        itemsRef.current = [];
      },
    },
    {
      name: "transcript load generation changes",
      tripFence: ({ deps, itemsRef }) => {
        deps.transcriptLoadGenRef.current = 2;
        itemsRef.current = [];
      },
    },
    {
      name: "the session switches",
      tripFence: ({ deps }) => {
        deps.cachedSessionIdRef.current = "sess-other";
      },
    },
  ] satisfies Array<{
    name: string;
    tripFence: Parameters<typeof assertConfirmedIdleChromeHolds>[0];
  }>)("does not settle chrome when $name during confirmed-idle refresh", async ({ tripFence }) => {
    await assertConfirmedIdleChromeHolds(tripFence);
  });

  it("sessionEventsPath builds the store cursor URL", () => {
    expect(sessionEventsPath({ session: "s1", since: 3, generation: 2 })).toContain(
      "/api/session/events",
    );
    expect(sessionEventsPath({ session: "s1", since: 3 })).toContain("since=3");
  });
});

describe("completed local stream durable replay", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps local thought identities and applies only the newer durable receipt", async () => {
    let items: Item[] = [{ kind: "msg", msg: { role: "user", text: "check replay" } }];
    const itemsRef = { current: items };
    const typeBufRef = { current: "" };
    const pendingJobIdsRef = { current: [] as string[] };
    const turnSettledRef = { current: false };
    const setItems = (next: Item[] | ((prev: Item[]) => Item[])) => {
      items = typeof next === "function" ? next(items) : next;
      itemsRef.current = items;
    };
    const apply = createApplyStreamEvent({
      setCompactingStatus: () => {},
      setItems,
      setDistillNotice: () => {},
      setWikiPrepared: () => {},
      setMemoryProposals: () => {},
      setWaitHint: () => {},
      setStatus: () => {},
      setTurnOpen: () => {},
      setPendingJobIds: () => {},
      pendingJobIdsRef,
      setSafeTimeout: () => {},
      itemsRef,
      planTurnRef: { current: false },
      turnSettledRef,
      resumeQueuedRef: { current: false },
      typeBufRef,
      flushTypewriter: () => {},
      startTypewriter: () => {},
      appendStreamingText: () => {},
      setCard: (id, patch) => setItems((prev) => patchCardInItems(prev, id, patch)),
      onArtifacts: () => {},
      onJobChange: () => {},
      handleSwarmResult: () => {},
      refreshQueue: () => {},
      fetchContextUsage: () => {},
    });
    const repeatedThoughtText = "Checking the durable replay boundary.";
    const localFrames = [
      {
        kind: "thinking",
        data: { text: repeatedThoughtText, delta: true, stream_id: "thought-initial" },
        cursor: 1,
        generation: 1,
      },
      {
        kind: "stream_item_done",
        data: { stream_id: "thought-initial" },
        cursor: 2,
        generation: 1,
      },
      {
        kind: "action_start",
        data: { id: "cmd-replay-1", kind: "run_command", goal: "Inspect replay source", command: "printf replay" },
        cursor: 3,
        generation: 1,
      },
      {
        kind: "action_result",
        data: {
          id: "cmd-replay-1",
          kind: "run_command",
          command: "printf replay",
          status: "pending",
          job_id: "local-cmd-replay-1",
          terminal_receipt: null,
        },
        cursor: 4,
        generation: 1,
      },
      {
        kind: "thinking",
        data: { text: repeatedThoughtText, delta: true, stream_id: "thought-final" },
        cursor: 5,
        generation: 1,
      },
      {
        kind: "stream_item_done",
        data: { stream_id: "thought-final" },
        cursor: 6,
        generation: 1,
      },
      { kind: "message", data: { text: "Replay is fixed." }, cursor: 7, generation: 1 },
      { kind: "assistant_done", data: { stop_cause: "natural" }, cursor: 8, generation: 1 },
    ];
    const lastAppliedRingCursorRef = { current: 0 };
    const ringGenerationRef: { current: number | undefined } = { current: undefined };
    localFrames.forEach((frame) => {
      recordPrimaryStreamFrame({
        lastAppliedRingCursorRef,
        ringGenerationRef,
      }, frame);
      apply(frame);
    });
    const initialThoughtIds = items
      .filter((item): item is Extract<Item, { kind: "thinking" }> => item.kind === "thinking")
      .map((item) => item.id);
    expect(initialThoughtIds).toHaveLength(2);
    expect(new Set(initialThoughtIds).size).toBe(2);
    expect(lastAppliedRingCursorRef.current).toBe(8);
    expect(ringGenerationRef.current).toBe(1);

    const terminalResult = {
      id: "cmd-replay-1",
      kind: "run_command",
      command: "printf replay",
      status: "completed",
      job_id: "local-cmd-replay-1",
      message: "replay checked",
      terminal_receipt: {
        status: "completed",
        exit_code: 0,
        summary: "exit 0 - replay checked",
      },
    };

    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true,
      session_id: "sess-thought-replay",
      cursor: 9,
      events: [
        ...localFrames.map((frame, index) => ({ id: index + 1, kind: "stream", data: frame })),
        {
          id: 9,
          kind: "stream",
          data: {
            kind: "action_result",
            data: terminalResult,
            cursor: 9,
            generation: 1,
          },
        },
      ],
    } satisfies StoreEventsSince);

    const reappliedKinds: string[] = [];
    const { pullChatEvents } = createChatEventsReattach({
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef: { current: 1 },
      reattachGen: 1,
      reattachSid: "sess-thought-replay",
      cachedSessionIdRef: { current: "sess-thought-replay" },
      localStreamActiveRef: { current: false },
      userStoppedRef: { current: false },
      lastAppliedCursorRef: { current: 0 },
      lastAppliedRingCursorRef,
      ringGenerationRef,
      detachedBusyRef: { current: false },
      runnerBusyPollGenRef: { current: 0 },
      itemsRef,
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: {
        current: (event) => {
          reappliedKinds.push(event.kind);
          apply(event);
        },
      },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems,
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
      turnSettledRef,
    });
    await pullChatEvents();

    const thoughts = items.filter(
      (item): item is Extract<Item, { kind: "thinking" }> => item.kind === "thinking",
    );
    const cards = items.filter(
      (item): item is Extract<Item, { kind: "card" }> => item.kind === "card",
    );
    const answers = items.filter(
      (item) => item.kind === "msg" && item.msg.role === "assistant",
    );
    expect(thoughts.map((item) => item.id)).toEqual(initialThoughtIds);
    expect(thoughts.map((item) => item.text)).toEqual([
      repeatedThoughtText,
      repeatedThoughtText,
    ]);
    expect(reappliedKinds).toEqual(["action_result"]);
    expect(thoughts).toHaveLength(2);
    expect(cards).toHaveLength(1);
    expect(cards[0].card.result).toEqual(terminalResult);
    expect(answers).toHaveLength(1);
    expect(answers[0].kind === "msg" && answers[0].msg.text).toBe("Replay is fixed.");
  });
});

describe("idle confirmation when the backend sends idle once", () => {
  // The session event store appends a `runners` event only when session
  // state changes, so a finished turn produces exactly one idle event. The
  // two-sighting idle confirmation used to wait for a second event that
  // never came, leaving Investigating / Still working up after the turn.
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("confirms idle by sampling session state and closes the reattached turn", async () => {
    vi.useFakeTimers();
    let turnOpen = true;
    let status: string = "thinking";
    const detachedBusyRef = { current: true };
    const deps = {
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef: { current: 1 },
      reattachGen: 1,
      reattachSid: "sess-idle",
      cachedSessionIdRef: { current: "sess-idle" },
      localStreamActiveRef: { current: false },
      userStoppedRef: { current: false },
      lastAppliedCursorRef: { current: 0 },
      lastAppliedRingCursorRef: { current: 0 },
      ringGenerationRef: { current: 1 },
      detachedBusyRef,
      runnerBusyPollGenRef: { current: 0 },
      itemsRef: { current: [] as Item[] },
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: { current: () => {} },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: () => {},
      setTranscriptStale: () => {},
      setTurnOpen: (next: boolean) => { turnOpen = next; },
      setStatus: (next: any) => { status = typeof next === "function" ? next(status) : next; },
    } as unknown as ChatEventsReattachDeps;
    vi.spyOn(api, "readEventsSince")
      .mockResolvedValueOnce({
        cursor: 1,
        events: [{ id: 1, kind: "runners", data: { state: "idle", runners: { "sess-idle": "idle" } } }],
      } as any)
      .mockResolvedValue({ cursor: 1, events: [] } as any);
    const state = vi.spyOn(api, "getSessionState").mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: { "sess-idle": "idle" },
    } as any);
    vi.spyOn(api, "sessionTranscript").mockResolvedValue({ display: [] } as any);

    const { pullChatEvents } = createChatEventsReattach(deps);
    await pullChatEvents();
    expect(turnOpen).toBe(true); // one idle sighting is not enough

    await pullChatEvents(); // no new events: the store never repeats idle
    await vi.advanceTimersByTimeAsync(5000);

    expect(state).toHaveBeenCalled();
    expect(turnOpen).toBe(false);
    expect(status).toBe("idle");
    expect(detachedBusyRef.current).toBe(false);
  });

  it("abandons a live stream that missed assistant_done once idle is confirmed", async () => {
    vi.useFakeTimers();
    const abandoned: number[] = [];
    const deps = {
      cancelled: () => false,
      loadGen: 1,
      transcriptLoadGenRef: { current: 1 },
      streamGenRef: { current: 1 },
      reattachGen: 1,
      reattachSid: "sess-zombie",
      cachedSessionIdRef: { current: "sess-zombie" },
      localStreamActiveRef: { current: true },
      userStoppedRef: { current: false },
      lastAppliedCursorRef: { current: 0 },
      lastAppliedRingCursorRef: { current: 0 },
      ringGenerationRef: { current: 1 },
      detachedBusyRef: { current: false },
      runnerBusyPollGenRef: { current: 0 },
      itemsRef: { current: [] as Item[] },
      transcriptFpRef: { current: "" },
      chatEventsPollTimerRef: { current: null },
      chatEventsLiveCancelRef: { current: null },
      applyStreamEventRef: { current: () => {} },
      flushTypewriterRef: { current: () => {} },
      maybeRunQueuedResumeRef: { current: () => {} },
      maybeDrainQueueRef: { current: () => {} },
      clearChatEventsPoll: () => {},
      setItems: () => {},
      setTranscriptStale: () => {},
      setTurnOpen: () => {},
      setStatus: () => {},
      turnSettledRef: { current: false },
      abandonStaleLocalStreamRef: { current: () => { abandoned.push(1); } },
    } as unknown as ChatEventsReattachDeps;
    vi.spyOn(api, "readEventsSince")
      .mockResolvedValueOnce({
        cursor: 2,
        events: [
          { id: 1, kind: "runners", data: { state: "running", runners: { "sess-zombie": "running" } } },
          { id: 2, kind: "runners", data: { state: "idle", runners: { "sess-zombie": "idle" } } },
        ],
      } as any)
      .mockResolvedValue({ cursor: 2, events: [] } as any);
    vi.spyOn(api, "getSessionState").mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: { "sess-zombie": "idle" },
    } as any);

    const { pullChatEvents } = createChatEventsReattach(deps);
    await pullChatEvents();
    expect(abandoned).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(5000);
    expect(abandoned).toHaveLength(1);
  });
});
