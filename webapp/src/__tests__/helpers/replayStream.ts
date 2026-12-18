import {
  appendStreamingTextToItems,
  flushTypewriterBuffer,
} from "../../components/Conversation";
import type { Item } from "../../components/TranscriptList";
import {
  createApplyStreamEvent,
  type StreamEvent,
} from "../../components/conversation/streamEventHandler";

/**
 * Replay recorded SSE frames through the real stream reducer and return the
 * transcript items. `seed` is the transcript before the first frame (the
 * user message of the turn).
 */
export function replayStream(events: StreamEvent[], seed: Item[]): Item[] {
  const state = { items: seed, itemsRef: { current: seed }, typeBufRef: { current: "" } };
  const setItems = (updater: Item[] | ((prev: Item[]) => Item[])) => {
    const next = typeof updater === "function" ? updater(state.items) : updater;
    state.items = next;
    state.itemsRef.current = next;
  };
  const appendStreamingText = (chunk: string) => {
    if (chunk) setItems((p) => appendStreamingTextToItems(p, chunk));
  };
  const flushTypewriter = () => {
    flushTypewriterBuffer(
      { typeBufRef: state.typeBufRef, typeRafRef: { current: null }, typeDoneRef: { current: false } },
      appendStreamingText,
      () => {},
    );
  };
  let pendingJobIds: string[] = [];
  const pendingJobIdsRef = { current: pendingJobIds };
  const apply = createApplyStreamEvent({
    setCompactingStatus: () => {},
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
    },
    pendingJobIdsRef,
    setSafeTimeout: () => {},
    itemsRef: state.itemsRef,
    planTurnRef: { current: false },
    turnSettledRef: { current: false },
    resumeQueuedRef: { current: false },
    typeBufRef: state.typeBufRef,
    flushTypewriter,
    // The cadence typewriter needs animation frames. A replay drains the
    // buffer at once, so text lands in the bubble in frame order.
    startTypewriter: flushTypewriter,
    appendStreamingText,
    setCard: () => {},
    onArtifacts: () => {},
    onJobChange: () => {},
    handleSwarmResult: () => {},
    refreshQueue: () => {},
    fetchContextUsage: () => {},
    get items() {
      return state.items;
    },
    get pendingJobIds() {
      return pendingJobIds;
    },
  } as unknown as Parameters<typeof createApplyStreamEvent>[0]);
  for (const ev of events) apply(ev);
  return state.items;
}
