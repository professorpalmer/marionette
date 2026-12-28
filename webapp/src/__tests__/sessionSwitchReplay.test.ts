import { afterEach, describe, expect, it, vi } from "vitest";
import { createChatEventsReattach } from "../components/conversation/chatEventsReattach";
import { api } from "../lib/api";
import type { Item } from "../components/TranscriptList";

// Ring cursors restart at every stream generation (one per turn), so two turns
// of the same length carry the same cursors. Store ids keep counting.
function turnFrames(generation: number, text: string, firstStoreId: number) {
  const frames = [
    { kind: "message_delta", data: { text, channel: "answer" } },
    { kind: "message", data: { role: "assistant", text, streamed: true } },
    { kind: "assistant_done", data: { stop_cause: "natural" } },
  ];
  return frames.map((frame, i) => ({
    id: firstStoreId + i,
    kind: "stream",
    data: { ...frame, cursor: i + 1, generation },
    session_id: "sess",
  }));
}

function reattach(opts: {
  since: number;
  ringCursor: number;
  ringGeneration: number | undefined;
  applied: { kind: string; text: string }[];
  items?: Item[];
  transcriptRing?: { generation: number; cursor: number } | null;
}) {
  const refs = {
    lastAppliedCursorRef: { current: opts.since },
    lastAppliedRingCursorRef: { current: opts.ringCursor },
    ringGenerationRef: { current: opts.ringGeneration },
  };
  let items: Item[] = opts.items ?? [];
  const itemsRef = { current: items };
  const { pullChatEvents } = createChatEventsReattach({
    cancelled: () => false,
    loadGen: 1,
    transcriptLoadGenRef: { current: 1 },
    streamGenRef: { current: 1 },
    reattachGen: 1,
    reattachSid: "sess",
    cachedSessionIdRef: { current: "sess" },
    localStreamActiveRef: { current: false },
    userStoppedRef: { current: false },
    ...refs,
    detachedBusyRef: { current: false },
    runnerBusyPollGenRef: { current: 0 },
    itemsRef,
    transcriptFpRef: { current: "" },
    chatEventsPollTimerRef: { current: null },
    chatEventsLiveCancelRef: { current: null },
    applyStreamEventRef: {
      current: (ev) => { opts.applied.push({ kind: ev.kind, text: String(ev.data?.text ?? "") }); },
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
    transcriptRingRef: { current: opts.transcriptRing ?? null },
  });
  return { pullChatEvents, refs };
}

describe("session switch store replay", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("a replay from the start applies only the newest turn over the hydrated transcript", async () => {
    // Switching back reset the store cursor to 0. Before, turn 1's final
    // message replayed onto turn 2's bubble and turn 2's frames were dropped
    // as duplicates of turn 1's cursors: turn 2's answer vanished.
    const events = [...turnFrames(1, "turn one answer", 1), ...turnFrames(2, "turn two answer", 4)];
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true, session_id: "sess", cursor: 6, events,
    } as any);
    const applied: { kind: string; text: string }[] = [];
    const { pullChatEvents, refs } = reattach({ since: 0, ringCursor: 0, ringGeneration: undefined, applied });

    await pullChatEvents();

    expect(applied.map((a) => a.text).filter(Boolean)).toEqual(["turn two answer", "turn two answer"]);
    expect(applied.some((a) => a.text.includes("turn one"))).toBe(false);
    expect(refs.ringGenerationRef.current).toBe(2);
    expect(refs.lastAppliedRingCursorRef.current).toBe(3);
  });

  it("a later turn's low cursors are not duplicates of an earlier turn", async () => {
    // The live watch left (generation 1, cursor 145). A turn the client did not
    // start restarts its cursors at 1; every frame of it must still apply.
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true, session_id: "sess", cursor: 303, events: turnFrames(2, "next turn", 301),
    } as any);
    const applied: { kind: string; text: string }[] = [];
    const { pullChatEvents, refs } = reattach({ since: 300, ringCursor: 145, ringGeneration: 1, applied });

    await pullChatEvents();

    expect(applied.map((a) => a.kind)).toEqual(["message_delta", "message", "assistant_done"]);
    expect(refs.ringGenerationRef.current).toBe(2);
    expect(refs.lastAppliedRingCursorRef.current).toBe(3);
  });
});

describe("reload replay over a transcript that holds the turn", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const replay = (events: unknown[], cursor: number) => vi.spyOn(api, "readEventsSince").mockResolvedValue({
    ok: true, session_id: "sess", cursor, events, replay_reset: true,
  } as any);

  it("does not paint a settled turn again over the loaded rows", async () => {
    // Measured in the rig: after a reload the replay streamed the settled
    // newest turn over the 13 loaded rows (12 rows, then 13 again) before it
    // deduped. The transcript was read at ring (2, 3), past the turn's
    // terminal frame, so it already holds every frame of that turn.
    replay([...turnFrames(1, "turn one answer", 1), ...turnFrames(2, "turn two answer", 4)], 6);
    const applied: { kind: string; text: string }[] = [];
    const { pullChatEvents, refs } = reattach({
      since: 0, ringCursor: 0, ringGeneration: undefined, applied, transcriptRing: { generation: 2, cursor: 3 },
    });

    expect(await pullChatEvents()).toBe(true);

    expect(applied).toEqual([]);
    expect(refs.ringGenerationRef.current).toBe(2);
    expect(refs.lastAppliedRingCursorRef.current).toBe(3);
    expect(refs.lastAppliedCursorRef.current).toBe(6);
  });

  it("replays the whole turn when the transcript was read before the turn ended", async () => {
    // Mid-turn the display can lag the ring, so only a terminal frame at or
    // before the read cursor proves that the transcript holds the turn.
    replay(turnFrames(2, "answer", 4), 6);
    const applied: { kind: string; text: string }[] = [];
    const { pullChatEvents } = reattach({
      since: 0, ringCursor: 0, ringGeneration: undefined, applied, transcriptRing: { generation: 2, cursor: 2 },
    });

    await pullChatEvents();

    expect(applied.map((a) => a.kind)).toEqual(["message_delta", "message", "assistant_done"]);
  });
});

describe("Thought rows across a hydrate", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("a replay from the start skips Thoughts the hydrated turn holds, once each", async () => {
    const thought = (id: number, text: string) => ({
      id, kind: "stream", session_id: "sess",
      data: { kind: "thinking", data: { text, delta: true, channel: "reasoning" }, cursor: id, generation: 1 },
    });
    const done = (id: number) => ({
      id, kind: "stream", session_id: "sess",
      data: { kind: "stream_item_done", data: {}, cursor: id, generation: 1 },
    });
    vi.spyOn(api, "readEventsSince").mockResolvedValue({ ok: true, session_id: "sess", cursor: 7, events: [
      thought(1, "Read the "), thought(2, "handler first."), done(3),
      thought(4, "Read the handler first."), done(5),
      thought(6, "Read the handler first."), done(7),
    ] } as any);
    const hydrated: Item[] = [
      { kind: "msg", msg: { role: "user", text: "go" } },
      { kind: "thinking", text: "Read the handler first." },
      { kind: "card", card: { id: "c1", kind: "run_command", goal: "ls" } as any },
      { kind: "thinking", text: "Read the handler first." },
    ];
    const applied: { kind: string; text: string }[] = [];
    const { pullChatEvents } = reattach({ since: 0, ringCursor: 0, ringGeneration: undefined, applied, items: hydrated });

    await pullChatEvents();

    // Two held Thoughts cover two replayed chunks; the third is new.
    expect(applied.filter((a) => a.kind === "thinking")).toEqual([
      { kind: "thinking", text: "Read the handler first." },
    ]);
  });
});
