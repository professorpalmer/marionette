/**
 * Wave 3 — authoritative turn terminals, recovery, and live-answer chrome.
 */
import { storeBatchSawTerminal } from "../components/conversation/storeEvents";
import { describe, expect, it } from "vitest";
import type { Item } from "../components/TranscriptList";
import { createApplyStreamEvent } from "../components/conversation/streamEventHandler";
import {
  alreadySettledOnDoneStatus,
  streamOnDoneDecision,
} from "../components/conversation/streamTerminal";
import { mergeTranscriptItems, transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { appendStreamingTextToItems } from "../components/conversation/streamBubbles";
import { flushTypewriterBuffer } from "../components/conversation/streamTypewriter";
import { CONTINUE_PROMPT, hasPartialAssistantAnswer, latestUserAsk, recoveryDispatchAllowed, settleFromAssistantDone, settleFromFramingDone, settleFromStaleLocalAbandon, settleFromTransportEof, terminalCauseCopy, type TerminalCause, type TurnSettle } from "../lib/turnTerminal";

function msg(role: "user" | "assistant", text: string, streaming = false): Item {
  return { kind: "msg", msg: { role, text, streaming } };
}

function makeApplyDeps(opts?: { turnSettled?: boolean; pendingJobIds?: string[]; reconcilePending?: (ids: string[]) => string[] }) {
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
    turnSettledRef: { current: Boolean(opts?.turnSettled) },
    settle: null as TurnSettle | null,
    pendingJobIdsRef: { current: opts?.pendingJobIds ?? [] },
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

  const lastSettleRef: { current: TurnSettle | null } = { current: null };
  const apply = createApplyStreamEvent({
    setCompactingStatus: () => {},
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
    setPendingJobIds: (value) => {
      const next = typeof value === 'function' ? value(state.pendingJobIdsRef.current) : value;
      state.pendingJobIdsRef.current = opts?.reconcilePending?.(next) ?? next;
    },
    pendingJobIdsRef: state.pendingJobIdsRef,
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
    recordTurnSettle: (settle) => {
      state.settle = settle;
      lastSettleRef.current = settle;
    },
    lastSettleRef,
  });

  return { state, apply };
}

function terminalChip(items: Item[]): Extract<Item, { kind: "turn_terminal" }> | undefined {
  return items.find((it) => it.kind === "turn_terminal") as
    | Extract<Item, { kind: "turn_terminal" }>
    | undefined;
}

describe("Wave 3: transport EOF is never a silent success", () => {
  it("message_delta mid-sentence + stream_item_done + EOF is incomplete, never done", () => {
    const { state, apply } = makeApplyDeps();
    apply({ kind: "message_delta", data: { text: "The handler should " } });
    apply({ kind: "stream_item_done", data: { stream_id: "a1" } });
    expect(hasPartialAssistantAnswer(state.items)).toBe(true);
    expect(streamOnDoneDecision({
      turnSettled: state.turnSettledRef.current,
      userStopped: false,
    }).kind).toBe("abort_error");
    apply({ kind: "done", data: {} });
    expect(state.turnSettledRef.current).toBe(true);
    expect(state.turnOpen).toBe(false);
    expect(state.status).toBe("error");
    expect(state.settle?.lifecycle).toBe("settled_incomplete");
    expect(state.settle?.lifecycle).not.toBe("settled_complete");
    const chip = terminalChip(state.items);
    expect(chip?.cause).toBe("provider_eof");
    expect(chip?.text).not.toMatch(/context\s*%/i);
  });

  it("assistant_done natural is complete; non-natural shows the cause", () => {
    const natural = makeApplyDeps();
    natural.apply({ kind: "message_delta", data: { text: "All set." } });
    natural.apply({ kind: "assistant_done", data: { stop_cause: "natural", finish_reason: "stop" } });
    expect(natural.state.settle?.lifecycle).toBe("settled_complete");
    expect(natural.state.status).toBe("done");
    expect(terminalChip(natural.state.items)).toBeUndefined();

    const length = makeApplyDeps();
    length.apply({ kind: "message_delta", data: { text: "Cut off mid" } });
    length.apply({
      kind: "assistant_done",
      data: { stop_cause: "length", finish_reason: "length" },
    });
    expect(length.state.settle?.lifecycle).toBe("settled_incomplete");
    expect(terminalChip(length.state.items)?.cause).toBe("length");
    expect(terminalChip(length.state.items)?.text).toMatch(/length/i);
    expect(terminalChip(length.state.items)?.text).not.toMatch(/context\s*%/i);
  });
});

describe("A backend terminal replaces a client provider-EOF guess", () => {
  it("assistant_done after a framing-only EOF settles complete and drops the chip", () => {
    const { state, apply } = makeApplyDeps();
    apply({ kind: "message_delta", data: { text: "Working on it" } });
    apply({ kind: "done", data: {} });
    expect(terminalChip(state.items)?.cause).toBe("provider_eof");
    apply({ kind: "message_delta", data: { text: ". Done now." } });
    apply({ kind: "assistant_done", data: { stop_cause: "natural", finish_reason: "end_turn" } });
    expect(state.settle?.lifecycle).toBe("settled_complete");
    expect(state.status).toBe("done");
    expect(terminalChip(state.items)).toBeUndefined();
  });
});

describe("Wave 3: abandon / ring replay cannot paint success", () => {

  it("already-settled abandon / framing done stay put", () => {
    expect(settleFromStaleLocalAbandon({
      turnSettled: true,
      userStopped: false,
      hasPartialAnswer: true,
    })).toEqual({ kind: "already_settled" });
    expect(settleFromFramingDone({
      turnSettled: true,
      hasPartialAnswer: true,
    })).toEqual({ kind: "already_settled" });
  });
});

describe("Wave 3: Continue / Retry", () => {

  it("Retry skips the internal Continue prompt and uses the real ask", () => {
    const items: Item[] = [
      msg("user", "please finish the auth patch"),
      msg("assistant", "I started by reading"),
      msg("user", CONTINUE_PROMPT),
    ];
    expect(latestUserAsk(items)).toEqual({ text: "please finish the auth patch", literal: undefined });
  });
});

describe("Wave 3: truthful cause copy", () => {
  const cases: Array<[TerminalCause, RegExp]> = [
    ["length", /length/i],
    ["incomplete", /incomplete/i],
    ["provider_eof", /stream ended|provider/i],
    ["transport_error", /connection lost/i],
    ["turn_budget", /token budget/i],
    ["step_cap", /step limit/i],
    ["stagnation", /no new progress/i],
    ["invalid_tool", /invalid tool/i],
    ["interrupted", /interrupted/i],
  ];
  it("names the real stop cause and never invents context %", () => {
    for (const [cause, re] of cases) {
      const copy = terminalCauseCopy(cause);
      expect(copy).toMatch(re);
      expect(copy).not.toMatch(/context\s*%/i);
    }
    expect(terminalCauseCopy("context_overflow")).toMatch(/context overflow/i);
  });

  it("maps assistant_done causes onto the lifecycle", () => {
    expect(settleFromAssistantDone({ stopCause: "natural" }).lifecycle).toBe("settled_complete");
    expect(settleFromAssistantDone({
      stopCause: "natural",
      incompleteReason: "length",
    }).lifecycle).toBe("settled_incomplete");
    expect(settleFromAssistantDone({
      stopCause: "natural",
      incompleteReason: "length",
    }).cause).toBe("length");
    expect(settleFromAssistantDone({
      stopCause: "natural",
      incompleteReason: "max_output_tokens",
    }).cause).toBe("length");
    expect(settleFromAssistantDone({ stopCause: "turn_budget" }).lifecycle).toBe("settled_incomplete");
    expect(settleFromTransportEof({
      turnSettled: false,
      userStopped: false,
      hasPartialAnswer: false,
    })).toMatchObject({ lifecycle: "aborted" });
  });
});

describe("Wave 3 last-mile: one terminal explanation", () => {

  it("error event with terminal_cause paints one truthful chip", () => {
    const { state, apply } = makeApplyDeps();
    apply({ kind: "message_delta", data: { text: "partial cut" } });
    apply({
      kind: "error",
      data: {
        error: "Provider stopped: output length limit (finish_reason=length).",
        terminal_cause: "length",
        finish_reason: "length",
      },
    });
    const chips = state.items.filter((it) => it.kind === "turn_terminal");
    const errorBubbles = state.items.filter(
      (it) => it.kind === "msg" && /\[error\]|\[aborted\]/.test(it.msg.text || ""),
    );
    expect(chips).toHaveLength(1);
    expect(errorBubbles).toHaveLength(0);
    expect(chips[0]?.cause).toBe("length");
    expect(chips[0]?.text).toMatch(/length/i);
    expect(chips[0]?.text).not.toMatch(/connection lost|closed before/i);
    expect(state.settle?.cause).toBe("length");
  });

  it("error then framing done keeps the error settle (done is not success)", () => {
    const { state, apply } = makeApplyDeps();
    apply({ kind: "message_delta", data: { text: "partial" } });
    apply({
      kind: "error",
      data: { error: "mid-turn boom", terminal_cause: "transport_error" },
    });
    expect(state.status).toBe("error");
    expect(state.turnSettledRef.current).toBe(true);
    apply({ kind: "done" });
    expect(state.status).toBe("error");
    expect(state.settle?.lifecycle).toBe("error");
    const chips = state.items.filter((it) => it.kind === "turn_terminal");
    expect(chips).toHaveLength(1);
  });
});

describe("Wave 3 last-mile: session switch isolates recovery", () => {
  it("refuses Continue/Retry after a session switch", () => {
    expect(recoveryDispatchAllowed({
      composerBusy: false,
      dispatching: false,
      lifecycle: "settled_incomplete",
      boundSessionId: "sess-a",
      activeSessionId: "sess-b",
      boundGeneration: 3,
      activeGeneration: 3,
    })).toBe(false);
    expect(recoveryDispatchAllowed({
      composerBusy: false,
      dispatching: false,
      lifecycle: "settled_incomplete",
      boundSessionId: "sess-a",
      activeSessionId: "sess-a",
      boundGeneration: 3,
      activeGeneration: 7,
    })).toBe(false);
    expect(recoveryDispatchAllowed({
      composerBusy: false,
      dispatching: false,
      lifecycle: "settled_incomplete",
      boundSessionId: "sess-a",
      activeSessionId: "sess-a",
      boundGeneration: 3,
      activeGeneration: 3,
    })).toBe(true);
  });
});

describe("Wave 3 last-mile: turn_terminal hydrate / merge", () => {
  it("maps turn_terminal display rows and does not coerce them to messages", () => {
    const items = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "go" },
        {
          type: "turn_terminal",
          id: "term-hydrate-1",
          cause: "provider_eof",
          state: "settled_incomplete",
          text: "Provider stream ended before a clean finish.",
        },
      ],
    });
    const chip = terminalChip(items);
    expect(chip?.kind).toBe("turn_terminal");
    expect(chip?.id).toBe("term-hydrate-1");
    expect(items.some((it) => it.kind === "msg" && /Provider stream ended/.test(it.msg.text || ""))).toBe(false);
  });

  it("keeps a client-only terminal chip on its owning turn after a later completed turn", () => {
    const firstTerminal: Extract<Item, { kind: "turn_terminal" }> = {
      kind: "turn_terminal",
      id: "term-first",
      cause: "incomplete",
      state: "settled_incomplete",
      text: "Reply incomplete.",
    };
    const local: Item[] = [
      msg("user", "first"),
      msg("assistant", "Halfway"),
      firstTerminal,
      msg("user", "continue"),
      msg("assistant", "Done"),
    ];
    const remote: Item[] = [
      msg("user", "first"),
      msg("assistant", "Halfway"),
      msg("user", "continue"),
      msg("assistant", "Done"),
    ];

    expect(mergeTranscriptItems(local, remote)).toEqual([
      remote[0],
      remote[1],
      firstTerminal,
      remote[2],
      remote[3],
    ]);
  });
});

describe("Wave 3 last-mile: auto_halt and onDone-after-error", () => {

  it("the end of one Autopilot round keeps the turn open until auto_halt", () => {
    const { state, apply } = makeApplyDeps();
    apply({ kind: "message_delta", data: { text: "round one" } });
    apply({ kind: "assistant_done", data: { stop_cause: "natural", terminal: false } });
    expect(state.turnSettledRef.current).toBe(false);
    expect(state.settle).toBeNull();
    apply({ kind: "message_delta", data: { text: "round two" } });
    apply({ kind: "auto_halt", data: { reason: "pilot reports objective met (no further investigation)", snapshot: {} } });
    expect(state.turnSettledRef.current).toBe(true);
    expect(state.settle?.lifecycle).toBe("settled_complete");
    expect(state.settle?.explanation).toBe("");
  });

  it.each([
    ["timed_out", "failed"], ["timeout", "failed"], ["stalled", "failed"], ["degraded", "failed"],
    ["partial", "failed"], ["truncated", "failed"], ["cancelled", "failed"], ["completed", "complete"],
  ])("a step that ran when its %s job ended is %s after a reload", (status, expected) => {
    const items = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "go" },
        {
          type: "card", id: "c1", kind: "tool_call", goal: "g", result: { status },
          actions: [{ action_id: "a1", status: "running" }],
        },
      ],
    } as any);
    expect(items.flatMap((i) => (i.kind === "card" ? (i.card.actions || []).map((x) => x.status) : [])))
      .toEqual([expected]);
  });

  it("a stored end frame draws the note of the live turn", () => {
    const note = (end: string, data: object) => {
      const items = transcriptResponseToItems({
        display: [
          { type: "message", role: "user", text: "go" },
          { type: "message", role: "assistant", text: "half" },
          { type: "turn_terminal", id: "end-2", end, data },
        ],
      } as any);
      return items.flatMap((i) => (i.kind === "turn_terminal" ? [[i.cause, i.text]] : []));
    };
    expect(note("assistant_done", { stop_cause: "cancelled" })).toEqual([["cancelled", "Stopped."]]);
    expect(note("interrupted", {})).toEqual([["interrupted", "Interrupted."]]);
    expect(note("error", { error: "HTTP 500", terminal_cause: "length" }))
      .toEqual([["length", terminalCauseCopy("length")]]);
    expect(note("error", { error: "no key" })).toEqual([["transport_error", "[error] no key"]]);
    expect(note("auto_halt", { reason: "token ceiling" })).toEqual([["incomplete", "Full-auto halted: token ceiling"]]);
    expect(note("auto_halt", { reason: "" })).toEqual([["incomplete", "Reply incomplete."]]);
    expect(note("auto_halt", { reason: "cancelled" })).toEqual([["cancelled", "Stopped."]]);
    expect(note("assistant_done", { stop_cause: "natural" })).toEqual([]);
  });

  it("the end of an older turn does not end the running one", () => {
    const frame = (kind: string, generation: number) => ({ kind: "stream", data: { kind, data: {}, generation } });
    expect(storeBatchSawTerminal([frame("assistant_done", 1), frame("token", 2)] as any)).toBe(false);
    expect(storeBatchSawTerminal([frame("assistant_done", 1), frame("assistant_done", 2)] as any)).toBe(true);
  });

  it("already-settled onDone preserves error and idle chrome", () => {
    expect(alreadySettledOnDoneStatus({
      prev: "error",
      liveJobs: false,
      userStopped: false,
    })).toBe("error");
    expect(alreadySettledOnDoneStatus({
      prev: "idle",
      liveJobs: false,
      userStopped: true,
    })).toBe("idle");
    expect(alreadySettledOnDoneStatus({
      prev: "error",
      liveJobs: true,
      userStopped: false,
    })).toBe("error");
    expect(alreadySettledOnDoneStatus({
      prev: "done",
      liveJobs: false,
      userStopped: false,
    })).toBe("done");
    expect(alreadySettledOnDoneStatus({
      prev: "awaiting_swarm",
      liveJobs: true,
      userStopped: false,
    })).toBe("awaiting_swarm");
  });
});
