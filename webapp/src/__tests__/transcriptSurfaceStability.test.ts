import { describe, expect, it } from "vitest";
import { appendActionStartCard, appendStreamingTextToItems, ensureAssistantStreamingBubble, finalizeOpenPilotBubble, finalizePilotMessage, flushTypewriterBuffer, mergeTranscriptItems, RUNNERS_IDLE_CONFIRM_POLLS, runnersBusyTickDecision, sealOpenStreamSurfaces, sealedAssistantCoversDelta, upsertStreamingThinking, upsertToolPrep } from "../components/Conversation";
import { type Item } from "../components/TranscriptList";
import { createApplyStreamEvent } from "../components/conversation/streamEventHandler";

/** Compact kind fingerprint for order/stability assertions (ignores tool_prep chrome). */
function surfaceKinds(items: Item[]): string[] {
  return items
    .filter((it) => it.kind !== "tool_prep")
    .map((it) => {
      if (it.kind === "msg") return `msg:${it.msg.role}${it.msg.streaming ? "*" : ""}`;
      if (it.kind === "thinking") return `thinking${it.streaming ? "*" : ""}`;
      if (it.kind === "card") return `card:${it.card.kind || "tool"}`;
      return it.kind;
    });
}

function thinkingTexts(items: Item[]): string[] {
  return items
    .filter((it): it is Extract<Item, { kind: "thinking" }> => it.kind === "thinking")
    .map((it) => it.text);
}

function assistantTexts(items: Item[]): string[] {
  return items
    .filter(
      (it): it is Extract<Item, { kind: "msg" }> =>
        it.kind === "msg" && it.msg.role === "assistant",
    )
    .map((it) => it.msg.text);
}

function makeApplyDeps(opts: {
  items: Item[];
  itemsRef: { current: Item[] };
  typeBufRef: { current: string };
  order?: string[];
  pendingJobIds?: string[];
}) {
  const order = opts.order;
  let pendingJobIds = opts.pendingJobIds || [];
  const pendingJobIdsRef = { current: pendingJobIds };
  const setItems = (updater: Item[] | ((prev: Item[]) => Item[])) => {
    order?.push("setItems");
    const prev = opts.items;
    const next = typeof updater === "function" ? updater(prev) : updater;
    opts.items = next;
    opts.itemsRef.current = next;
  };
  const appendStreamingText = (chunk: string) => {
    if (!chunk) return;
    setItems((p) => appendStreamingTextToItems(p, chunk));
  };
  const flushTypewriter = () => {
    order?.push("flush");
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
    setWaitHint: () => {},
    setStatus: () => {},
    setTurnOpen: () => {},
    setPendingJobIds: (updater: string[] | ((prev: string[]) => string[])) => {
      pendingJobIds = typeof updater === "function" ? updater(pendingJobIds) : updater;
      pendingJobIdsRef.current = pendingJobIds;
      if (opts.pendingJobIds) opts.pendingJobIds = pendingJobIds;
    },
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
    get items() {
      return opts.items;
    },
    get pendingJobIds() {
      return pendingJobIds;
    },
  };
}

describe("transcript surface stability (no mid-turn reclassification)", () => {
  it("keeps kinds/order stable across thinking → message → thinking → tool → action → message", () => {
    let items: Item[] = [{ kind: "msg", msg: { role: "user", text: "go" } }];

    // thinking_delta
    items = upsertStreamingThinking(finalizeOpenPilotBubble(items), "reason-A ");
    expect(surfaceKinds(items)).toEqual(["msg:user", "thinking*"]);
    const afterThink1 = surfaceKinds(items);
    const think1Text = thinkingTexts(items)[0];

    // message_delta (seals thinking, opens assistant bubble)
    items = ensureAssistantStreamingBubble(items);
    items = appendStreamingTextToItems(items, "narration-B");
    expect(surfaceKinds(items)).toEqual(["msg:user", "thinking", "msg:assistant*"]);
    expect(thinkingTexts(items)).toEqual([think1Text]);
    expect(assistantTexts(items)).toEqual(["narration-B"]);
    // First thinking row stays finalized in place (only the streaming flag drops).
    expect(afterThink1).toEqual(["msg:user", "thinking*"]);

    // thinking_delta again (seals pilot bubble, APPENDS new thinking row)
    items = upsertStreamingThinking(finalizeOpenPilotBubble(items), "reason-C");
    expect(surfaceKinds(items)).toEqual([
      "msg:user",
      "thinking",
      "msg:assistant",
      "thinking*",
    ]);
    expect(thinkingTexts(items)).toEqual(["reason-A ", "reason-C"]);
    expect(assistantTexts(items)).toEqual(["narration-B"]);
    const afterThink2 = surfaceKinds(items);

    // tool_prep / tool_call (seal surfaces; tool card holds only tool data)
    items = upsertToolPrep(sealOpenStreamSurfaces(items), "Read", {
      id: "call-1",
      goal: "foo.ts",
    });
    expect(surfaceKinds(items)).toEqual([
      "msg:user",
      "thinking",
      "msg:assistant",
      "thinking",
      "card:read_file",
    ]);
    expect(thinkingTexts(items)).toEqual(["reason-A ", "reason-C"]);
    expect(assistantTexts(items)).toEqual(["narration-B"]);
    const prepCard = items.find(
      (it) => it.kind === "card" && it.card.id === "tool-prep:call-1",
    ) as Extract<Item, { kind: "card" }>;
    expect(prepCard.card.goal).toBe("foo.ts");
    expect(prepCard.card.goal).not.toContain("reason");
    expect(prepCard.card.goal).not.toContain("narration");
    const afterTool = surfaceKinds(items);

    // action_start (real card; prior fragments unchanged)
    items = appendActionStartCard(items, {
      id: "action-1",
      goal: "foo.ts",
      kind: "read_file",
    });
    expect(surfaceKinds(items)).toEqual([
      "msg:user",
      "thinking",
      "msg:assistant",
      "thinking",
      "card:read_file",
    ]);
    const promoted = items.find(
      (it) => it.kind === "card" && it.card.id === "action-1",
    ) as Extract<Item, { kind: "card" }>;
    expect(promoted.card.running).toBe(true);
    expect(items.some(
      (it) => it.kind === "card" && it.card.id.startsWith("tool-prep:"),
    )).toBe(false);
    expect(thinkingTexts(items)).toEqual(["reason-A ", "reason-C"]);
    expect(assistantTexts(items)).toEqual(["narration-B"]);
    // Prefix through sealed thinking rows is unchanged across tool_prep → action_start
    expect(afterTool.slice(0, 4)).toEqual(afterThink2.slice(0, 4).map((k) =>
      k.endsWith("*") ? k.slice(0, -1) : k,
    ));

    // final message event
    items = finalizePilotMessage(items, "final-D");
    expect(surfaceKinds(items)).toEqual([
      "msg:user",
      "thinking",
      "msg:assistant",
      "thinking",
      "card:read_file",
      "msg:assistant",
    ]);
    expect(thinkingTexts(items)).toEqual(["reason-A ", "reason-C"]);
    expect(assistantTexts(items)).toEqual(["narration-B", "final-D"]);
  });

  it("reload hydrate keeps call_id tool slot before final prose", () => {
    const remote: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "msg",
        msg: { role: "assistant", text: "Checking first." },
      },
      {
        kind: "card",
        card: {
          id: "call-hyd",
          goal: "a.ts",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          call_id: "call-hyd",
          result: { status: "complete" },
        },
      },
      {
        kind: "msg",
        msg: { role: "assistant", text: "Done." },
      },
    ];
    // Local painted the same turn without durable cards yet.
    const local: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "msg",
        msg: { role: "assistant", text: "Checking first." },
      },
      {
        kind: "card",
        card: {
          id: "tool-prep:call-hyd",
          goal: "a.ts",
          cwd: null,
          kind: "read_file",
          running: true,
          open: false,
          call_id: "call-hyd",
        },
      },
      {
        kind: "msg",
        msg: { role: "assistant", text: "Done." },
      },
    ];
    const merged = mergeTranscriptItems(local, remote);
    expect(surfaceKinds(merged)).toEqual([
      "msg:user",
      "msg:assistant",
      "card:read_file",
      "msg:assistant",
    ]);
    const card = merged.find((it) => it.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(card.card.call_id).toBe("call-hyd");
    expect(card.card.running).toBe(false);
    expect(assistantTexts(merged)).toEqual(["Checking first.", "Done."]);
  });

  it("cursor_gap replay does not double narration or remove tool rows", () => {
    const durable: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "msg",
        msg: { role: "assistant", text: "I will inspect the handler." },
      },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "streamEventHandler.ts",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          result: { status: "ok" },
        },
      },
    ];
    expect(sealedAssistantCoversDelta(durable, "I will inspect")).toBe(true);
    expect(sealedAssistantCoversDelta(durable, " the handler.")).toBe(true);
    // Replayed deltas must be no-ops against durable sealed prose.
    let items = appendStreamingTextToItems(durable, "I will inspect");
    items = appendStreamingTextToItems(items, " the handler.");
    expect(assistantTexts(items)).toEqual(["I will inspect the handler."]);
    expect(items.filter((it) => it.kind === "card")).toHaveLength(1);

    const remoteOnlyMsg: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "msg",
        msg: { role: "assistant", text: "I will inspect the handler." },
      },
    ];
    const merged = mergeTranscriptItems(durable, remoteOnlyMsg);
    expect(merged.filter((it) => it.kind === "card")).toHaveLength(1);
    expect(assistantTexts(merged)).toEqual(["I will inspect the handler."]);

    // Exact final replay is also idempotent.
    items = finalizePilotMessage(items, "I will inspect the handler.", {
      streamed: true,
    });
    expect(assistantTexts(items)).toEqual(["I will inspect the handler."]);
  });

  it("completed cards + idle runner settle only after confirmed idle polls", () => {
    const completed: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "foo.ts",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          result: { status: "ok" },
        },
      },
    ];
    // First idle sighting must not finalize (transient false poll).
    expect(
      runnersBusyTickDecision({
        userStopped: false,
        localStreamActive: false,
        runnerBusy: false,
        detachedBusy: true,
        chatEventsPollArmed: false,
        items: completed,
        consecutiveIdlePolls: 1,
      }).kind,
    ).toBe("hold_idle_unconfirmed");
    expect(
      runnersBusyTickDecision({
        userStopped: false,
        localStreamActive: false,
        runnerBusy: false,
        detachedBusy: true,
        chatEventsPollArmed: false,
        items: completed,
        consecutiveIdlePolls: RUNNERS_IDLE_CONFIRM_POLLS,
      }).kind,
    ).toBe("finalize_idle_refresh");

    const running: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "card",
        card: {
          id: "a2",
          goal: "bar.ts",
          cwd: null,
          kind: "read_file",
          running: true,
          open: false,
        },
      },
    ];
    expect(
      runnersBusyTickDecision({
        userStopped: false,
        localStreamActive: false,
        runnerBusy: false,
        detachedBusy: true,
        chatEventsPollArmed: false,
        items: running,
        consecutiveIdlePolls: RUNNERS_IDLE_CONFIRM_POLLS,
      }).kind,
    ).toBe("hold_live_investigation");

    // Sticky between tool batches while the runner is still busy.
    expect(
      runnersBusyTickDecision({
        userStopped: false,
        localStreamActive: false,
        runnerBusy: true,
        detachedBusy: true,
        chatEventsPollArmed: true,
        items: completed,
        consecutiveIdlePolls: 0,
      }).kind,
    ).toBe("skip_disk_while_reattach");
  });

  it("applyStreamEvent flushes typewriter via real buffer before tool_prep seal", () => {
    const order: string[] = [];
    const state = {
      items: [
        { kind: "msg", msg: { role: "user", text: "go" } },
        {
          kind: "msg",
          msg: { role: "assistant", text: "partial", streaming: true },
        },
      ] as Item[],
      itemsRef: {
        current: [] as Item[],
      },
      typeBufRef: { current: " buffered" },
      order,
    };
    state.itemsRef.current = state.items;
    const deps = makeApplyDeps(state);
    const apply = createApplyStreamEvent(deps);

    apply({
      kind: "tool_prep",
      data: { name: "Read", id: "c1", goal: "foo.ts" },
    });
    expect(order[0]).toBe("flush");
    expect(order).toContain("setItems");
    expect(assistantTexts(state.items)).toEqual(["partial buffered"]);
    expect(state.items.some((it) => it.kind === "card")).toBe(true);
    expect(state.typeBufRef.current).toBe("");
  });

  it("cursor-gap multi-frame replay keeps post-tool deltas despite stale itemsRef", () => {
    const durable: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      {
        kind: "msg",
        msg: { role: "assistant", text: "I will inspect the handler carefully." },
      },
      {
        kind: "card",
        card: {
          id: "a1",
          goal: "handler.ts",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          result: { status: "ok" },
        },
      },
    ];
    const state = {
      items: [...durable],
      // Stale ref as if useEffect has not run after hydrate+prior frames.
      itemsRef: { current: [...durable] },
      typeBufRef: { current: "" },
    };
    const deps = makeApplyDeps(state);
    const apply = createApplyStreamEvent(deps);

    // Short shared prefix must not be dropped as "already covered".
    apply({ kind: "message_delta", data: { text: "I will" } });
    expect(assistantTexts(state.items)).toEqual([
      "I will inspect the handler carefully.",
      "I will",
    ]);
    // Second frame appends into the open post-tool bubble even if itemsRef
    // was stale at the start of the batch.
    state.itemsRef.current = durable;
    apply({ kind: "message_delta", data: { text: " fix the bug." } });
    expect(assistantTexts(state.items)).toEqual([
      "I will inspect the handler carefully.",
      "I will fix the bug.",
    ]);
    expect(state.items.filter((it) => it.kind === "card")).toHaveLength(1);
  });

  it("aborted compaction clears summarizing chrome and appends an abort notice", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    let compacting: string | null = "Summarizing chat context";
    const deps = makeApplyDeps(state);
    deps.setCompactingStatus = (v: string | null) => {
      compacting = v;
    };
    const apply = createApplyStreamEvent(deps);

    apply({
      kind: "compaction",
      data: {
        before_tokens: 12000,
        after_tokens: 12000,
        summarized_messages: 0,
        aborted: true,
        reason: "insufficient_reduction",
      },
    });
    expect(compacting).toBeNull();
    const rows = state.items.filter((it) => it.kind === "compaction");
    expect(rows).toHaveLength(1);
    const row = rows[0];
    expect(row.kind).toBe("compaction");
    if (row.kind !== "compaction") throw new Error("expected compaction");
    expect(row.aborted).toBe(true);
    expect(row.reason).toBe("insufficient_reduction");
    expect(row.message).toMatch(/insufficient_reduction/);
    expect(row.message).not.toMatch(/Context summarized/i);
  });

  it("vault_cite appends a from compacted history chip payload", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));

    apply({
      kind: "vault_cite",
      data: {
        route: "fts",
        snippets: ["omega-cache-token-9f3a observed"],
        query: "What cache-shard measurement tokens were returned?",
      },
    });
    const rows = state.items.filter((it) => it.kind === "vault_cite");
    expect(rows).toHaveLength(1);
    const row = rows[0];
    if (row.kind !== "vault_cite") throw new Error("expected vault_cite");
    expect(row.route).toBe("fts");
    expect(row.snippets[0]).toMatch(/omega-cache-token-9f3a/);
    expect(row.query).toMatch(/cache-shard/);
  });

  it("replayed swarm_pending stays one pill and set-unions pendingJobIds", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
      pendingJobIds: [] as string[],
    };
    state.itemsRef.current = state.items;
    const deps = makeApplyDeps(state);
    const apply = createApplyStreamEvent(deps);

    for (let i = 0; i < 20; i++) {
      apply({
        kind: "swarm_pending",
        data: { job_ids: ["local-swarm-a1"], objective: "fix auth" },
      });
    }
    expect(state.items.filter((it) => it.kind === "swarm_pending")).toHaveLength(1);
    expect(deps.pendingJobIds).toEqual(["local-swarm-a1"]);
    expect(state.items).toHaveLength(2);
  });

  it("quality_gate ConvEvent paints a compact transcript receipt", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));

    apply({
      kind: "quality_gate",
      data: {
        outcome: "failed",
        passed: false,
        cmd: "npm test",
        attempts: 2,
        block_finish: true,
        output: "FAIL suite",
      },
    });
    const rows = state.items.filter((it) => it.kind === "quality_gate");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      kind: "quality_gate",
      outcome: "failed",
      passed: false,
      cmd: "npm test",
      attempts: 2,
      block_finish: true,
    });
    expect(state.items.some((it) => it.kind === "msg" && it.msg.role === "assistant")).toBe(false);

    apply({
      kind: "quality_gate",
      data: { outcome: "budget_halt", passed: false, cmd: "npm test", attempts: 3 },
    });
    expect(state.items.filter((it) => it.kind === "quality_gate")).toHaveLength(2);
  });

  it("verifying/auto_verify/verification ConvEvents paint compact receipts", () => {
    const state = {
      items: [{ kind: "msg", msg: { role: "user", text: "go" } }] as Item[],
      itemsRef: { current: [] as Item[] },
      typeBufRef: { current: "" },
    };
    state.itemsRef.current = state.items;
    const apply = createApplyStreamEvent(makeApplyDeps(state));

    apply({ kind: "verifying", data: { cmd: "pytest -q", auto: true } });
    expect(state.items.filter((it) => it.kind === "verifying")).toHaveLength(1);

    apply({
      kind: "auto_verify",
      data: {
        passed: false,
        command: "pytest -q",
        output_excerpt: "1 failed",
      },
    });
    // Trailing verifying is replaced by the terminal auto_verify receipt.
    expect(state.items.filter((it) => it.kind === "verifying")).toHaveLength(0);
    expect(state.items.filter((it) => it.kind === "auto_verify")).toHaveLength(1);
    expect(state.items[state.items.length - 1]).toMatchObject({
      kind: "auto_verify",
      passed: false,
      command: "pytest -q",
    });

    apply({ kind: "verifying", data: { cmd: "make check" } });
    apply({
      kind: "verification",
      data: { passed: true, output: "ok", cmd: "make check" },
    });
    expect(state.items.filter((it) => it.kind === "verifying")).toHaveLength(0);
    expect(state.items.filter((it) => it.kind === "verification")).toHaveLength(1);
    expect(state.items[state.items.length - 1]).toMatchObject({
      kind: "verification",
      passed: true,
      cmd: "make check",
    });
  });

  it("open pilot bubble absorbs snapshot replay instead of concatenating Benton #345", () => {
    const phrase = "Received—single response.";
    let items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "ping" } },
      { kind: "msg", msg: { role: "assistant", text: phrase, streaming: true } },
    ];
    items = appendStreamingTextToItems(items, phrase);
    expect(assistantTexts(items)).toEqual([phrase]);
    items = appendStreamingTextToItems(items, phrase);
    expect(assistantTexts(items)).toEqual([phrase]);
    items = appendStreamingTextToItems(items, `\n\n${phrase}`);
    expect(assistantTexts(items)).toEqual([phrase]);
    items = appendStreamingTextToItems(items, `${phrase}\n\n${phrase}`);
    expect(assistantTexts(items)).toEqual([phrase]);
    items = appendStreamingTextToItems(items, `${phrase} Next.`);
    expect(assistantTexts(items)).toEqual([`${phrase} Next.`]);
    items = appendStreamingTextToItems(items, `\n\n${phrase} Next.`);
    expect(assistantTexts(items)).toEqual([`${phrase} Next.`]);
  });
});
