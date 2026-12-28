import { afterEach, describe, expect, it, vi } from "vitest";
import { createChatEventsReattach } from "../components/conversation/chatEventsReattach";
import { EndpointSessionClient } from "../lib/endpointSession";
import { api } from "../lib/api";

type Frame = { kind: string; cursor: number; generation?: number };

/** The view of a chat whose own stream ended its turn (generation 1, cursor 7). */
function settledView(opts: { ringCursor: number; ringGeneration?: number; settled?: boolean; cursor?: number; transcriptRing?: { generation: number; cursor: number } }) {
  const applied: string[] = [];
  const turnSettledRef = { current: opts.settled ?? true };
  const opened = vi.fn();
  const view = createChatEventsReattach({
    cancelled: () => false,
    loadGen: 1,
    transcriptLoadGenRef: { current: 1 },
    streamGenRef: { current: 1 },
    reattachGen: 1,
    reattachSid: "sess",
    cachedSessionIdRef: { current: "sess" },
    localStreamActiveRef: { current: false },
    userStoppedRef: { current: false },
    lastAppliedCursorRef: { current: opts.cursor ?? 0 },
    lastAppliedRingCursorRef: { current: opts.ringCursor },
    ringGenerationRef: { current: opts.ringGeneration },
    detachedBusyRef: { current: false },
    runnerBusyPollGenRef: { current: 0 },
    itemsRef: { current: [] },
    transcriptFpRef: { current: "" },
    chatEventsPollTimerRef: { current: null },
    chatEventsLiveCancelRef: { current: null },
    applyStreamEventRef: { current: (ev) => { applied.push(ev.kind); } },
    flushTypewriterRef: { current: () => {} },
    maybeRunQueuedResumeRef: { current: () => {} },
    maybeDrainQueueRef: { current: () => {} },
    clearChatEventsPoll: () => {},
    setItems: () => {},
    setTranscriptStale: () => {},
    setTurnOpen: opened,
    setStatus: () => {},
    turnSettledRef,
    transcriptRingRef: { current: opts.transcriptRing ?? null },
  });
  return { ...view, applied, turnSettledRef, opened };
}

function store(frames: Frame[]) {
  vi.spyOn(api, "readEventsSince").mockResolvedValue({
    ok: true, session_id: "sess", cursor: frames.length,
    events: frames.map((frame, i) => ({ id: i + 1, kind: "stream", data: { ...frame, data: {} }, session_id: "sess" })),
  } as never);
}

const TURN: Frame[] = [
  { kind: "swarm_pending", cursor: 5, generation: 1 },
  { kind: "action_result", cursor: 6, generation: 1 },
  { kind: "assistant_done", cursor: 7, generation: 1 },
  { kind: "done", cursor: 8, generation: 1 },
];

describe("a ring that the server lost", () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it("gives the next ring its own cursor and shows the old one no second time", async () => {
    vi.spyOn(api, "sessionTranscript").mockRejectedValue(new Error("none") as never);
    const frame = (id: number, generation: number, cursor: number, kind: string) =>
      ({ id, kind: "stream", data: { kind, cursor, generation, data: {} }, session_id: "sess" });
    vi.spyOn(api, "readEventsSince").mockResolvedValue({
      ok: true, session_id: "sess", cursor: 5, events: [
        { id: 1, kind: "ring_miss", data: { ok: false, code: "ring_miss", missed: true, available: false, generation: 0 }, session_id: "sess" },
        frame(2, 1, 6, "action_result"), frame(3, 2, 1, "message_delta"), frame(4, 2, 2, "message_delta"),
      ],
    } as never);
    const view = settledView({ ringCursor: 7, ringGeneration: 1, settled: false, cursor: 1 });
    await view.pullChatEvents();
    expect(view.applied).toEqual(["message_delta", "message_delta"]);
  });
});

describe("the end of a turn that the chat stream already showed", () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it("a lone `done` does not open the settled turn again", async () => {
    // The chat stream writes `done` with no cursor, so the store still has it at 8.
    // It opened a turn with nothing in it, which read "Provider stream ended".
    store(TURN);
    const view = settledView({ ringCursor: 7 });
    await view.pullChatEvents();
    expect(view.turnSettledRef.current).toBe(true);
    expect(view.opened).not.toHaveBeenCalledWith(true);
  });

  it("a transcript read between the end frame and `done` gives no second end", async () => {
    store(TURN);
    const view = settledView({ ringCursor: 0, settled: false, transcriptRing: { generation: 1, cursor: 7 } });
    await view.pullChatEvents();
    expect(view.applied).toEqual([]);
  });

  it("a turn that ends with `done` only still ends", async () => {
    store([{ kind: "message", cursor: 1, generation: 2 }, { kind: "done", cursor: 2, generation: 2 }]);
    const view = settledView({ ringCursor: 7, ringGeneration: 1 });
    await view.pullChatEvents();
    expect(view.applied).toEqual(["message", "done"]);
  });

  it("the live watch of a new turn opens it from its generation", () => {
    let feed: (ev: Record<string, unknown>) => void = () => {};
    vi.spyOn(api, "chatEventsLive").mockImplementation(((_o: unknown, onEvent: typeof feed) => { feed = onEvent; return () => {}; }) as never);
    vi.spyOn(api, "getSessionState").mockResolvedValue({ state: "thinking", runners: { sess: "running" } } as never);
    const view = settledView({ ringCursor: 7, ringGeneration: 1 });
    return view.startChatEventsReattach().then(() => {
      feed({ kind: "message_delta", cursor: 1, generation: 2, data: { text: "x" } });
      expect(view.turnSettledRef.current).toBe(false);
      expect(view.applied).toEqual(["message_delta"]);
    });
  });
});

describe("the ring position of a chat stream", () => {
  const identity = async () => ({
    kind: "response", status: 200, correlationId: "",
    text: JSON.stringify({ ok: true, protocol_version: 1, endpoint_id: "e", boot_id: "b", capabilities: ["endpoint_fence_v1", "session_replay_fence_v1"] }),
  }) as never;

  it("a watch after a chat stream goes on from there", async () => {
    const client = new EndpointSessionClient();
    const pin = await client.connect(identity);
    client.holdRing("s", pin);
    const watch = client.prepare("/api/chat/events?session=s&since=7&generation=1&watch=1", pin);
    expect(watch.ringReset).toBe(false);
    expect(watch.path).toContain("since=7");
    expect(client.prepare("/api/chat/events?session=other&since=7", pin).ringReset).toBe(true);
  });
});
