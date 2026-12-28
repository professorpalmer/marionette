/**
 * Wave 5 — busy UI terminal-state honesty.
 *
 * Covers: long reasoning, provider idle then progress, stream EOF without
 * assistant_done, command timeout, Stop during command, and completed swarm
 * plus idle pilot. Pure helpers + createApplyStreamEvent only — no React mount.
 */
import { describe, expect, it } from "vitest";
import type { Item } from "../components/TranscriptList";
import { createApplyStreamEvent } from "../components/conversation/streamEventHandler";
import { STREAM_ABORT_MESSAGE, streamOnDoneDecision } from "../components/conversation/streamTerminal";
import { derivePillStatus } from "../components/conversation/pillStatus";
import { flushTypewriterBuffer } from "../components/conversation/streamTypewriter";
import { appendStreamingTextToItems } from "../components/conversation/streamBubbles";
import { cardEffectivelyRunning, deriveBusyProgress, turnHasLiveInvestigation } from "../lib/turnProgress";

function msg(role: "user" | "assistant", text: string, streaming = false): Item {
  return { kind: "msg", msg: { role, text, streaming } };
}

function makeApplyDeps(opts?: {
  turnSettled?: boolean;
}) {
  const state = {
    items: [msg("user", "go")] as Item[],
    itemsRef: { current: [] as Item[] },
    typeBufRef: { current: "" },
    waitHint: null as string | null,
    status: "thinking" as
      | "idle"
      | "thinking"
      | "executing"
      | "done"
      | "error"
      | "streaming"
      | "awaiting_swarm",
    turnOpen: true,
    pendingJobIds: [] as string[],
    turnSettledRef: { current: Boolean(opts?.turnSettled) },
  };
  state.itemsRef.current = state.items;

  const setItems = (updater: Item[] | ((prev: Item[]) => Item[])) => {
    const next = typeof updater === "function" ? updater(state.items) : updater;
    state.items = next;
    state.itemsRef.current = next;
  };
  const appendStreamingText = (chunk: string) => {
    if (!chunk) return;
    setItems((p: Item[]) => appendStreamingTextToItems(p, chunk));
  };
  const flushTypewriter = () => {
    flushTypewriterBuffer(
      {
        typeBufRef: state.typeBufRef,
        typeRafRef: { current: null },
        typeDoneRef: { current: false },
      },
      appendStreamingText,
      () => {},
    );
  };

  const deps = {
    setCompactingStatus: (_v?: string | null) => {},
    setItems,
    setDistillNotice: () => {},
    setWikiPrepared: () => {},
    setMemoryProposals: () => {},
    setWaitHint: (value: string | null | ((prev: string | null) => string | null)) => {
      state.waitHint = typeof value === "function" ? value(state.waitHint) : value;
    },
    setStatus: (
      value:
        | typeof state.status
        | ((prev: typeof state.status) => typeof state.status),
    ) => {
      state.status = typeof value === "function" ? value(state.status) : value;
    },
    setTurnOpen: (value: boolean | ((prev: boolean) => boolean)) => {
      state.turnOpen = typeof value === "function" ? value(state.turnOpen) : value;
    },
    setPendingJobIds: (
      value: string[] | ((prev: string[]) => string[]),
    ) => {
      state.pendingJobIds = typeof value === "function"
        ? value(state.pendingJobIds)
        : value;
      deps.pendingJobIdsRef.current = state.pendingJobIds;
    },
    pendingJobIdsRef: { current: state.pendingJobIds },
    setSafeTimeout: () => {},
    itemsRef: state.itemsRef,
    planTurnRef: { current: false },
    turnSettledRef: state.turnSettledRef,
    resumeQueuedRef: { current: false },
    typeBufRef: state.typeBufRef,
    flushTypewriter,
    startTypewriter: () => {},
    appendStreamingText,
    setCard: () => {},
    onArtifacts: () => {},
    onJobChange: () => {},
    handleSwarmResult: () => {},
    refreshQueue: () => {},
    fetchContextUsage: () => {},
  };

  return { state, apply: createApplyStreamEvent(deps) };
}

describe("Wave 5: provider idle then progress", () => {
  it("shows waitHint during genuine silence, then clears on reasoning progress", () => {
    const { state, apply } = makeApplyDeps();
    apply({
      kind: "notice",
      data: { kind: "wait", message: "Provider still working — stream idle" },
    });
    expect(state.waitHint).toBe("Provider still working — stream idle");
    const waiting = deriveBusyProgress(state.items, state.status, 12_000, {
      waitHint: state.waitHint,
    });
    expect(waiting.phase).toBe("waiting");
    expect(waiting.label).toContain("Provider still working");

    apply({
      kind: "thinking",
      data: { text: "Resumed after idle", delta: true, stream_id: "r1" },
    });
    expect(state.waitHint).toBeNull();
    const resumed = deriveBusyProgress(state.items, state.status, 14_000, {
      waitHint: state.waitHint,
    });
    expect(resumed.phase).toBe("thinking");
    expect(resumed.label.toLowerCase()).not.toContain("waiting on provider");
  });
});

describe("Wave 5: stream EOF without assistant_done stays honest", () => {
  it("aborts when the stream ends before any terminal settle", () => {
    expect(
      streamOnDoneDecision({ turnSettled: false, userStopped: false }).kind,
    ).toBe("abort_error");
    expect(STREAM_ABORT_MESSAGE).toMatch(/aborted|retry/i);
  });
});

describe("Wave 5: interrupted / done framing settle turn chrome", () => {

  it("does not let later assistant_done paint Done over Stop", () => {
    const { state, apply } = makeApplyDeps();
    apply({ kind: "interrupted", data: { reason: "session interrupted" } });
    expect(state.turnSettledRef.current).toBe(true);
    expect(state.status).toBe("idle");
    apply({ kind: "assistant_done", data: { stop_cause: "natural" } });
    expect(state.status).toBe("idle");
    expect(state.status).not.toBe("done");
    expect(state.turnSettledRef.current).toBe(true);
  });
});

describe("Wave 5: command timeout settles the card and chrome", () => {

  it("applies a timeout action_result without leaving a permanent running pill", () => {
    const { state, apply } = makeApplyDeps();
    apply({
      kind: "action_start",
      data: { id: "a1", kind: "run_command", goal: "sleep 999" },
    });
    expect(state.status).toBe("executing");
    apply({
      kind: "action_result",
      data: {
        id: "a1",
        kind: "run_command",
        status: "timeout",
        error: "command timed out",
        job_id: "local-cmd-timeout",
        terminal_receipt: { status: "timeout", summary: "timed out" },
      },
    });
    const cardItem = state.items.find((i) => i.kind === "card") as Extract<
      Item,
      { kind: "card" }
    >;
    expect(cardItem.card.running).toBe(false);
    expect(cardEffectivelyRunning(cardItem.card)).toBe(false);
    expect(state.status).toBe("thinking");

    apply({ kind: "assistant_done", data: { stop_cause: "natural" } });
    expect(state.turnOpen).toBe(false);
    expect(state.status).toBe("done");
    expect(state.waitHint).toBeNull();
    expect(turnHasLiveInvestigation(state.items, false)).toBe(false);
    expect(
      derivePillStatus({
        transcriptStale: false,
        answerChromeIdle: false,
        liveInvestigation: turnHasLiveInvestigation(state.items, false),
        turnOpen: state.turnOpen,
        status: state.status,
      }),
    ).toBe("done");
  });
});

describe("Wave 5: completed swarm plus idle pilot", () => {

  it("late action_result after turn settle updates the card without reopening busy", () => {
    const { state, apply } = makeApplyDeps({ turnSettled: true });
    state.status = "done";
    state.turnOpen = false;
    state.items = [
      msg("user", "dispatch"),
      {
        kind: "card",
        card: {
          id: "bg1",
          goal: "pytest -q",
          cwd: null,
          kind: "run_command",
          running: false,
          open: false,
          result: { job_id: "local-cmd-bg", status: "pending" },
        },
      },
    ];
    state.itemsRef.current = state.items;

    apply({
      kind: "action_result",
      data: {
        id: "bg1",
        kind: "run_command",
        status: "ok",
        job_id: "local-cmd-bg",
        terminal_receipt: { status: "completed", summary: "exit 0" },
      },
    });
    expect(state.status).toBe("done");
    expect(state.turnOpen).toBe(false);
    const cardItem = state.items.find((i) => i.kind === "card") as Extract<
      Item,
      { kind: "card" }
    >;
    expect(cardItem.card.result?.status).toBe("ok");
    expect(cardEffectivelyRunning(cardItem.card)).toBe(false);

    // Late wait notices after settle must not resurrect provider-idle chrome.
    apply({
      kind: "notice",
      data: { kind: "wait", message: "Provider still working — stream idle" },
    });
    expect(state.waitHint).toBeNull();
  });
});
