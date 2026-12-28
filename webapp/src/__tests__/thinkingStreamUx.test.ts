import { describe, expect, it } from "vitest";
import { appendStreamingTextToItems, finalizePilotMessage } from "../components/Conversation";
import { activityFoldInvestigating, groupAgentActivity, liveActivityGroupIndex } from "../components/TranscriptList";
import { joinThoughtFoldText } from "../lib/turnProgress";
import type { Item } from "../components/TranscriptList";
import { createApplyStreamEvent } from "../components/conversation/streamEventHandler";
import { flushTypewriterBuffer } from "../components/conversation/streamTypewriter";

function makeApplyDeps(opts: {
  items: Item[];
  itemsRef: { current: Item[] };
  typeBufRef: { current: string };
}) {
  const pendingJobIdsRef = { current: [] as string[] };
  const setItems = (updater: Item[] | ((prev: Item[]) => Item[])) => {
    const next = typeof updater === "function" ? updater(opts.items) : updater;
    opts.items = next;
    opts.itemsRef.current = next;
  };
  const appendStreamingText = (chunk: string) => {
    if (!chunk) return;
    setItems((p) => appendStreamingTextToItems(p, chunk));
  };
  const flushTypewriter = () => {
    flushTypewriterBuffer(
      {
        typeBufRef: opts.typeBufRef,
        typeRafRef: { current: null },
        typeDoneRef: { current: false },
      },
      appendStreamingText,
      () => {},
    );
  };
  return {
    setCompactingStatus: ((_v?: string | null) => {}) as (v: string | null) => void,
    setItems,
    setDistillNotice: () => {},
    setWikiPrepared: () => {},
    setMemoryProposals: () => {},
    setWaitHint: (_value: string | null | ((prev: string | null) => string | null)) => {},
    setStatus: () => {},
    setTurnOpen: () => {},
    setPendingJobIds: () => {},
    pendingJobIdsRef,
    setSafeTimeout: () => {},
    itemsRef: opts.itemsRef,
    planTurnRef: { current: false },
    turnSettledRef: { current: false },
    resumeQueuedRef: { current: false },
    typeBufRef: opts.typeBufRef,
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
}

function thinkingRows(items: Item[]) {
  return items.filter((i): i is Extract<Item, { kind: "thinking" }> => i.kind === "thinking");
}

describe("createApplyStreamEvent Sol reasoning coalescing", () => {
  it("keeps one durable thinking id/text across word-sized delta:true frames", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    for (const word of ["Release", " mechanics", " are", " now", " verified"]) {
      apply({ kind: "thinking", data: { text: word, delta: true } });
    }
    const thinking = thinkingRows(state.items);
    expect(thinking).toHaveLength(1);
    expect(thinking[0].id).toBeTruthy();
    expect(thinking[0].text).toBe("Release mechanics are now verified");
    expect(thinking[0].streaming).toBe(true);
  });

  it("appends two identical streaming deltas instead of snapshot-deduping them", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    apply({ kind: "thinking", data: { text: "ha", delta: true } });
    apply({ kind: "thinking", data: { text: "ha", delta: true } });
    const thinking = thinkingRows(state.items);
    expect(thinking).toHaveLength(1);
    expect(thinking[0].text).toBe("haha");
    expect(thinking[0].streaming).toBe(true);
  });

  it("does not keep a replayed thought paragraph after the answer starts", () => {
    const phrase =
      "The user is greeting me again. This is a simple greeting — no tool calls needed. I'll respond briefly and warmly.";
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "Hey, Bonsai!" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    apply({ kind: "thinking", data: { text: phrase, delta: true } });
    apply({ kind: "message_delta", data: { text: "Hey! What's on your mind?" } });
    apply({ kind: "thinking", data: { text: phrase, delta: true } });
    expect(joinThoughtFoldText(thinkingRows(state.items).map((t) => t.text))).toBe(
      phrase,
    );
  });

  it("drops markdown-marker finals so they cannot fence later reasoning", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    apply({ kind: "thinking", data: { text: "Planning ", delta: true } });
    apply({ kind: "message", data: { text: "**" } });
    apply({ kind: "thinking", data: { text: "archive", delta: true } });
    const thinking = thinkingRows(state.items);
    expect(thinking).toHaveLength(1);
    expect(thinking[0].text).toBe("Planning archive");
    const assistants = state.items.filter(
      (it) => it.kind === "msg" && it.msg.role === "assistant",
    );
    expect(assistants).toHaveLength(0);

    // Standalone finalizePilotMessage path (no open streaming bubble).
    const sealed = finalizePilotMessage(
      [{ kind: "msg", msg: { role: "user", text: "go" } }],
      "****",
    );
    expect(sealed.filter((it) => it.kind === "msg" && it.msg.role === "assistant")).toHaveLength(0);

    // Open streaming bubble containing only a markdown marker.
    const fromBubble = finalizePilotMessage(
      [
        { kind: "msg", msg: { role: "user", text: "go" } },
        { kind: "msg", msg: { role: "assistant", text: "**", streaming: true } },
      ],
      undefined,
    );
    expect(
      fromBubble.filter((it) => it.kind === "msg" && it.msg.role === "assistant"),
    ).toHaveLength(0);
  });

  it("keeps one thinking fold across Codex/Luna Responses item-id rotation", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    apply({
      kind: "thinking",
      data: { text: "Planning the audit. ", delta: true, stream_id: "rs_a" },
    });
    apply({ kind: "stream_item_done", data: { stream_id: "rs_a" } });
    apply({
      kind: "thinking",
      data: { text: "Prioritizing P0 fixes. ", delta: true, stream_id: "rs_b" },
    });
    apply({ kind: "stream_item_done", data: { stream_id: "rs_b" } });
    apply({
      kind: "thinking",
      data: { text: "Designing tests.", delta: true, stream_id: "rs_c" },
    });
    const beforeTool = thinkingRows(state.items);
    expect(beforeTool).toHaveLength(1);
    expect(beforeTool[0].text).toBe(
      "Planning the audit. Prioritizing P0 fixes. Designing tests.",
    );

    apply({
      kind: "tool_prep",
      data: { name: "run_swarm", id: "call-1", goal: "audit" },
    });
    apply({
      kind: "thinking",
      data: { text: "Synthesizing evidence. ", delta: true, stream_id: "rs_d" },
    });
    apply({ kind: "stream_item_done", data: { stream_id: "rs_d" } });
    apply({
      kind: "thinking",
      data: { text: "Planning the rollout.", delta: true, stream_id: "rs_e" },
    });
    const afterTool = thinkingRows(state.items);
    expect(afterTool).toHaveLength(2);
    expect(afterTool[0].text).toBe(
      "Planning the audit. Prioritizing P0 fixes. Designing tests.",
    );
    expect(afterTool[1].text).toBe("Synthesizing evidence. Planning the rollout.");
    expect(afterTool[1].id).not.toBe(afterTool[0].id);
  });

  it("late message_delta with stream_id after stream_item_done does not reopen a covered finale", () => {
    // Live 8cc8a1c2281d: seal → late identity-bearing delta → ensure saw no
    // streaming:true match → empty open bubble → absorb filled a second copy.
    const finale =
      "Catalog scrape finished. 48 pages indexed, 3 timeouts, no auth failures.";
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "scrape the catalog" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    apply({
      kind: "message_delta",
      data: { text: finale, stream_id: "msg_1", channel: "answer" },
    });
    apply({ kind: "stream_item_done", data: { stream_id: "msg_1" } });
    const afterSeal = state.items.filter(
      (it): it is Extract<Item, { kind: "msg" }> =>
        it.kind === "msg" && it.msg.role === "assistant",
    );
    expect(afterSeal).toHaveLength(1);
    expect(afterSeal[0].msg.streaming).toBeFalsy();
    expect(afterSeal[0].msg.text).toBe(finale);

    apply({
      kind: "message_delta",
      data: { text: finale, stream_id: "msg_1", channel: "answer" },
    });
    apply({
      kind: "message_delta",
      data: { text: "no auth failures.", stream_id: "msg_1", channel: "answer" },
    });
    const afterLate = state.items.filter(
      (it): it is Extract<Item, { kind: "msg" }> =>
        it.kind === "msg" && it.msg.role === "assistant",
    );
    expect(afterLate).toHaveLength(1);
    expect(afterLate[0].msg.text).toBe(finale);
    expect(afterLate[0].msg.streaming).toBeFalsy();
  });

  it("coalesces non-delta thinking frames through the same upsert path", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    apply({ kind: "thinking", data: { text: "Ring ", delta: false } });
    apply({ kind: "thinking", data: { text: "fragment ", delta: false } });
    apply({ kind: "thinking", data: { text: "replay" } });
    const thinking = thinkingRows(state.items);
    expect(thinking).toHaveLength(1);
    expect(thinking[0].text).toBe("Ring fragment replay");
    expect(thinking[0].streaming).toBeFalsy();
  });
});

describe("activityFoldInvestigating fences prior folds", () => {
  const liveInputs = {
    anyRunning: true,
    liveThinking: false,
    pausePoint: false,
    swarmPendingRunning: true,
    loopOpen: true,
    hasFoldContent: true,
  };

  it("steer flush: prior group with stale swarm, live group is the only Investigating fold", () => {
    const staleSwarm: Item = {
      kind: "swarm_pending",
      job_ids: ["job_stale"],
      objective: "audit auth",
      status: "running",
    };
    const staleCard: Item = {
      kind: "card",
      card: {
        id: "stale-card",
        goal: "auth.ts",
        cwd: null,
        kind: "read_file",
        running: true,
        open: false,
      },
    };
    const liveCard: Item = {
      kind: "card",
      card: {
        id: "live-card",
        goal: "billing.ts",
        cwd: null,
        kind: "read_file",
        running: true,
        open: false,
      },
    };
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "do the work" } },
      staleCard,
      staleSwarm,
      { kind: "steer", text: "also check billing" },
      liveCard,
    ];
    const grouped = groupAgentActivity(items);
    const liveIdx = liveActivityGroupIndex(grouped);
    const chrome = grouped.flatMap((g, idx) => {
      if (g.kind !== "activity_group") return [];
      const isLiveFold = idx === liveIdx;
      const anyRunning = g.items.some((it) => it.kind === "card" && it.card.running);
      const swarmPendingRunning = g.items.some(
        (it) => it.kind === "swarm_pending" && (it.status || "running") === "running",
      );
      return [{
        isLiveFold,
        investigating: activityFoldInvestigating({
          isLiveFold,
          anyRunning,
          liveThinking: false,
          pausePoint: false,
          swarmPendingRunning,
          loopOpen: isLiveFold,
          hasFoldContent: g.items.length > 0,
        }),
      }];
    });
    expect(chrome).toHaveLength(2);
    expect(chrome[0]).toEqual({ isLiveFold: false, investigating: false });
    expect(chrome[1]).toEqual({ isLiveFold: true, investigating: true });
  });
});

/** Stable identity keys for append-only order assertions (ignore mutating text). */
function itemOrderKeys(items: Item[]): string[] {
  return items.map((it, i) => {
    if (it.kind === "msg") {
      const sid = it.msg.stream_id || "";
      const ch = it.msg.channel || "";
      // Segment index among same role+stream so post-tool bubbles get a new key.
      let seg = 0;
      for (let j = 0; j < i; j++) {
        const prev = items[j];
        if (
          prev.kind === "msg"
          && prev.msg.role === it.msg.role
          && (prev.msg.stream_id || "") === sid
          && (prev.msg.channel || "") === ch
        ) {
          seg += 1;
        }
      }
      return `msg:${it.msg.role}:${sid || "_"}:${ch || "_"}:${seg}`;
    }
    if (it.kind === "card") return `card:${it.card.id}`;
    if (it.kind === "thinking") return `thinking:${it.id || `anon-${i}`}`;
    if (it.kind === "tool_prep") return `tool_prep:${it.name}`;
    return `${it.kind}:${i}`;
  });
}

function expectOrderIsPrefix(prev: string[], next: string[]) {
  expect(next.slice(0, prev.length)).toEqual(prev);
}

describe("live transcript chronological append-only ordering", () => {
  it("keeps prose → tool → prose → final in event order with stable prefixes", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));
    const snapshots: string[][] = [];
    const snap = () => {
      const keys = itemOrderKeys(state.items);
      if (snapshots.length > 0) {
        expectOrderIsPrefix(snapshots[snapshots.length - 1], keys);
      }
      snapshots.push(keys);
    };
    snap();

    apply({
      kind: "message_delta",
      data: { text: "block A", stream_id: "S1", channel: "progress" },
    });
    snap();
    expect(state.items.filter((it) => it.kind === "msg" && it.msg.role === "assistant"))
      .toHaveLength(1);

    apply({
      kind: "tool_prep",
      data: { name: "Read", id: "T1", goal: "foo.ts" },
    });
    snap();

    apply({
      kind: "message_delta",
      data: { text: "block B", stream_id: "S1", channel: "progress" },
    });
    snap();

    apply({
      kind: "action_result",
      data: {
        id: "tool-prep:T1",
        call_id: "T1",
        kind: "read_file",
        goal: "foo.ts",
        status: "complete",
      },
    });
    snap();

    apply({
      kind: "message",
      data: { text: "final answer" },
    });
    snap();

    const assistants = state.items.filter(
      (it): it is Extract<Item, { kind: "msg" }> =>
        it.kind === "msg" && it.msg.role === "assistant",
    );
    const cards = state.items.filter((it) => it.kind === "card");
    expect(assistants.map((a) => a.msg.text)).toEqual([
      "block A",
      "block B",
      "final answer",
    ]);
    expect(cards.length).toBeGreaterThanOrEqual(1);

    const kinds = state.items.map((it) => {
      if (it.kind === "msg") {
        return it.msg.role === "user" ? "user" : `bubble:${it.msg.text}`;
      }
      if (it.kind === "card") return `card:${it.card.id || it.card.call_id}`;
      if (it.kind === "tool_prep") return "tool_prep";
      return it.kind;
    });
    // bubble(A), card(T1), bubble(B), final — nothing inserted above earlier rows.
    expect(kinds.indexOf("bubble:block A")).toBeLessThan(
      kinds.findIndex((k) => k.startsWith("card:")),
    );
    expect(kinds.findIndex((k) => k.startsWith("card:"))).toBeLessThan(
      kinds.indexOf("bubble:block B"),
    );
    expect(kinds.indexOf("bubble:block B")).toBeLessThan(
      kinds.indexOf("bubble:final answer"),
    );
  });
});

describe("createApplyStreamEvent waitHint lifecycle", () => {
  function makeWaitHintDeps() {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
      waitHint: null as string | null,
    };
    state.itemsRef.current = state.items;
    const deps = makeApplyDeps(state);
    deps.setWaitHint = (value: string | null | ((prev: string | null) => string | null)) => {
      state.waitHint = typeof value === "function" ? value(state.waitHint) : value;
    };
    return { state, apply: createApplyStreamEvent(deps) };
  }

  it("holds Still working waitHint on assistant_done with live background jobs", () => {
    const items = [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[];
    const itemsRef = { current: items };
    const typeBufRef = { current: "" };
    const hintState = { waitHint: null as string | null, status: "idle" as string };
    const deps = makeApplyDeps({ items, itemsRef, typeBufRef });
    deps.pendingJobIdsRef.current = ["local-bf1b30f4"];
    deps.setWaitHint = (value) => {
      hintState.waitHint = typeof value === "function" ? value(hintState.waitHint) : value;
    };
    deps.setStatus = ((value: any) => {
      hintState.status = typeof value === "function" ? value(hintState.status) : value;
    }) as typeof deps.setStatus;
    createApplyStreamEvent(deps)({ kind: "assistant_done", data: { stop_cause: "natural" } });
    expect(hintState.waitHint).toBe("Still working…");
    expect(hintState.status).toBe("awaiting_swarm");
  });
});

describe("worker_delta / message_delta stream isolation", () => {
  /**
   * Same deferred-setItems shape as the cover-gate suite, but flushTypewriter
   * drains typeBuf through appendStreamingText so pilot buffers commit before
   * worker_delta mutates items — matching Conversation wiring.
   */
  function makeDeferredIsolationDeps(opts: {
    items: Item[];
    itemsRef: { current: Item[] };
    typeBufRef: { current: string };
  }) {
    const pending: Array<(prev: Item[]) => Item[]> = [];
    let startTypewriterCalls = 0;
    let appendCalls = 0;
    const pendingJobIdsRef = { current: [] as string[] };
    const setItems = (updater: Item[] | ((prev: Item[]) => Item[])) => {
      if (typeof updater === "function") {
        pending.push(updater);
        return;
      }
      opts.items = updater;
      opts.itemsRef.current = updater;
    };
    const appendStreamingText = (chunk: string) => {
      appendCalls += 1;
      if (!chunk) return;
      setItems((p) => appendStreamingTextToItems(p, chunk));
    };
    const flushTypewriter = () => {
      flushTypewriterBuffer(
        {
          typeBufRef: opts.typeBufRef,
          typeRafRef: { current: null },
          typeDoneRef: { current: false },
        },
        appendStreamingText,
        () => {},
      );
    };
    const deps = {
      setCompactingStatus: ((_v?: string | null) => {}) as (v: string | null) => void,
      setItems,
      setDistillNotice: () => {},
      setWikiPrepared: () => {},
      setMemoryProposals: () => {},
      setWaitHint: (_value: string | null | ((prev: string | null) => string | null)) => {},
      setStatus: () => {},
      setTurnOpen: () => {},
      setPendingJobIds: () => {},
      pendingJobIdsRef,
      setSafeTimeout: () => {},
      itemsRef: opts.itemsRef,
      planTurnRef: { current: false },
      turnSettledRef: { current: false },
      resumeQueuedRef: { current: false },
      typeBufRef: opts.typeBufRef,
      flushTypewriter,
      startTypewriter: () => {
        startTypewriterCalls += 1;
      },
      appendStreamingText,
      setCard: () => {},
      onArtifacts: () => {},
      onJobChange: () => {},
      handleSwarmResult: () => {},
      refreshQueue: () => {},
      fetchContextUsage: () => {},
    };
    return {
      apply: createApplyStreamEvent(deps),
      flushPending: () => {
        while (pending.length) {
          const updater = pending.shift()!;
          const next = updater(opts.items);
          opts.items = next;
          opts.itemsRef.current = next;
        }
      },
      get startTypewriterCalls() {
        return startTypewriterCalls;
      },
      get appendCalls() {
        return appendCalls;
      },
    };
  }

  it("worker_delta with deferred setItems does not append into an open pilot streaming msg", () => {
    const state = {
      items: [
        { kind: "msg", msg: { role: "user", text: "swarm" } },
        {
          kind: "msg",
          msg: { role: "assistant", text: "Pilot draft", streaming: true },
        },
      ] as Item[],
      itemsRef: { current: [] as Item[] },
      // Pending pilot typewriter tokens must flush into the pilot bubble, not
      // share a buffer with the worker preview.
      typeBufRef: { current: " — more pilot" },
    };
    state.itemsRef.current = state.items;
    const harness = makeDeferredIsolationDeps(state);

    harness.apply({
      kind: "worker_delta",
      data: { kind: "text", text: "worker token" },
    });

    // Worker path must not use the shared typewriter.
    expect(harness.startTypewriterCalls).toBe(0);
    expect(state.typeBufRef.current).toBe("");

    harness.flushPending();

    const assistants = state.items.filter(
      (i): i is Extract<Item, { kind: "msg" }> =>
        i.kind === "msg" && i.msg.role === "assistant",
    );
    expect(assistants).toHaveLength(2);
    expect(assistants[0].msg.workerStream).toBeFalsy();
    expect(assistants[0].msg.text).toBe("Pilot draft — more pilot");
    expect(assistants[0].msg.streaming).toBe(true);
    expect(assistants[1].msg.workerStream).toBe(true);
    expect(assistants[1].msg.text).toBe("worker token");
    expect(assistants[1].msg.streaming).toBe(true);
  });

  it("concurrent worker_delta worker_ids keep separate capped preview bubbles", () => {
    const state = {
      items: [
        { kind: "msg", msg: { role: "user", text: "swarm" } },
        {
          kind: "card",
          card: {
            id: "run-par-1",
            goal: "parallel",
            cwd: null,
            kind: "run_parallel",
            running: true,
            open: false,
          },
        },
      ] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const harness = makeDeferredIsolationDeps(state);

    harness.apply({
      kind: "worker_delta",
      data: { kind: "text", text: "alpha-1", worker_id: "local-aa" },
    });
    harness.flushPending();
    harness.apply({
      kind: "worker_delta",
      data: { kind: "text", text: "beta-1", worker_id: "local-bb" },
    });
    harness.flushPending();
    // Interleaved resume must land on the matching worker_id bubble, not the
    // trailing peer that previously absorbed every worker_delta.
    harness.apply({
      kind: "worker_delta",
      data: { kind: "text", text: "alpha-2", worker_id: "local-aa" },
    });
    harness.flushPending();

    const workers = state.items.filter(
      (i): i is Extract<Item, { kind: "msg" }> =>
        i.kind === "msg" && i.msg.workerStream === true,
    );
    expect(workers).toHaveLength(2);
    expect(workers[0].msg.worker_id).toBe("local-aa");
    expect(workers[0].msg.text).toBe("alpha-1alpha-2");
    expect(workers[0].msg.streaming).toBe(true);
    expect(workers[1].msg.worker_id).toBe("local-bb");
    expect(workers[1].msg.text).toBe("beta-1");
    expect(workers[1].msg.streaming).toBe(true);
  });
});
