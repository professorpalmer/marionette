/**
 * Mid-turn chat-event reattach (Live-XOR-Store).
 * Detached-busy prefers ``api.chatEventsLive``; ``api.readEventsSince`` is the
 * bounded fallback for idle/unknown, runner snapshots, live open-miss,
 * error/EOF before terminal, and reconnect exhaustion. Never both owners.
 */

import { api } from "../../lib/api";
import type { Item } from "../TranscriptList";
import {
  chatFrameToStreamEvent,
  isChatEventsLiveOpenMiss,
  isChatEventsLiveRingMissFrame,
  isChatEventsReattachArmed,
  isTerminalStreamKind,
  liveWatchCloseDecision,
  recordPrimaryStreamFrame,
  ringGenerationAfterReplayMiss,
  shouldHydrateTranscriptOnReplayMiss,
  shouldPollChatEvents,
  shouldRetryRingAfterReplayMiss,
  shouldStartLiveChatEventsWatch,
} from "./chatEvents";
import {
  isStoreRingMissEvent,
  positiveGeneration,
  ReplayThoughtRun,
  replayGenerationFloor,
  storePollDelayMs,
  storeCursorAfterBatch,
  shouldApplyStoreEvent,
  shouldApplyStoreStreamAfterLive,
  storeBatchSawTerminal,
  storeRingMissFields,
  storeStreamToStreamEvent,
  transcriptSettledThrough,
  type TranscriptRing,
} from "./storeEvents";
import { HeldThoughts } from "./thinkingToolPrep";
import {
  mergeTranscriptItems,
  transcriptFingerprint,
  transcriptResponseToItems,
} from "./transcriptItems";
import { captureTranscriptRead, writeTranscriptCache } from "./transcriptCache";
import {
  preserveOrThinking,
  runnersBusyTickDecision,
  staleLocalStreamTickDecision,
  userStoppedBusyChrome,
  RUNNERS_IDLE_CONFIRM_POLLS,
} from "./runnersBusy";
import { reattachSessionStateFailureDecision } from "./sessionHydrate";
import { shouldApplySwarmLiveMerge } from "./streamApply";
import {
  sessionStateShowsAwaitingSwarm,
  SWARM_AWAIT_HINT,
} from "./swarmPoll";
import type { SessionStatus } from "./useSessionSwitch";

const CHAT_EVENTS_POLL_IN_FLIGHT = -1;

export type ChatEventsReattachDeps = {
  cancelled: () => boolean;
  loadGen: number;
  transcriptLoadGenRef: { current: number };
  streamGenRef: { current: number };
  reattachGen: number;
  reattachSid: string;
  cachedSessionIdRef: { current: string | null };
  localStreamActiveRef: { current: boolean };
  userStoppedRef: { current: boolean };
  /** Unified store cursor (read_events_since), not the SSE ring cursor. */
  lastAppliedCursorRef: { current: number };
  /** Live ``?watch=1`` ring cursor; advance only from accepted live frames. */
  lastAppliedRingCursorRef: { current: number };
  ringGenerationRef: { current: number | undefined };
  detachedBusyRef: { current: boolean };
  runnerBusyPollGenRef: { current: number };
  itemsRef: { current: Item[] };
  transcriptFpRef: { current: string };
  chatEventsPollTimerRef: { current: number | null };
  /** Live ``?watch=1`` cancel; never set at the same time as the poll timer. */
  chatEventsLiveCancelRef: { current: null | (() => void) };
  applyStreamEventRef: { current: (ev: { kind: string; data?: any }) => void };
  flushTypewriterRef: { current: () => void };
  maybeRunQueuedResumeRef: { current: () => void };
  maybeDrainQueueRef: { current: () => void };
  onRunnerReady?: (sessionId: string) => void;
  clearChatEventsPoll: () => void;
  setItems: (items: Item[] | ((prev: Item[]) => Item[])) => void;
  setTranscriptStale: (v: boolean) => void;
  setTurnOpen: (v: boolean) => void;
  setStatus: (updater: any) => void;
  setCompactingStatus?: (v: string | null) => void;
  setWaitHint?: (v: string | null) => void;
  setBackendPendingSwarms?: (v: boolean | ((prev: boolean) => boolean)) => void;
  turnSettledRef?: { current: boolean };
  abandonStaleLocalStreamRef?: { current: () => void };
  /** Ring position at which the server read the loaded transcript. */
  transcriptRingRef?: { current: TranscriptRing | null };
};

type SwarmCallIdentity = {
  id: string;
  callId: string;
};

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return value != null && typeof value === "object" && !Array.isArray(value);
}

function trimmedDisplayString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** Durable run_swarm ActionCards stay suppressed; only identity is harvested. */
function parseTerminalRunSwarmCall(row: unknown): SwarmCallIdentity | null {
  if (!isPlainRecord(row)) return null;
  if (row.type !== "card" || row.kind !== "run_swarm") return null;
  if (row.result == null) return null;
  const id = trimmedDisplayString(row.id);
  const callId = trimmedDisplayString(row.call_id);
  if (!id && !callId) return null;
  return { id, callId };
}

function collectTerminalRunSwarmCalls(display: unknown): SwarmCallIdentity[] {
  if (!Array.isArray(display)) return [];
  const out: SwarmCallIdentity[] = [];
  for (const row of display) {
    const parsed = parseTerminalRunSwarmCall(row);
    if (parsed) out.push(parsed);
  }
  return out;
}

function liveRunSwarmIdentity(card: { id?: string; call_id?: string }): SwarmCallIdentity {
  return {
    id: typeof card.id === "string" ? card.id.trim() : "",
    callId: typeof card.call_id === "string" ? card.call_id.trim() : "",
  };
}

/**
 * Call identity wins when both rows have it. Never compare one row's id to
 * the other row's call_id — that would drop an unrelated live swarm.
 */
function liveRunSwarmMatchesTerminal(
  live: SwarmCallIdentity,
  terminal: SwarmCallIdentity,
): boolean {
  if (live.callId && terminal.callId) return live.callId === terminal.callId;
  return Boolean(live.id && terminal.id && live.id === terminal.id);
}

/** Delay before sampling session state to confirm a single idle event. */
export const IDLE_CONFIRM_SAMPLE_MS = 1500;
/** Samples per idle stretch; a card still running after these stays held. */
const IDLE_CONFIRM_MAX_SAMPLES = 4;

export function createChatEventsReattach(deps: ChatEventsReattachDeps) {
  const {
    cancelled,
    loadGen,
    transcriptLoadGenRef,
    streamGenRef,
    reattachGen,
    reattachSid,
    cachedSessionIdRef,
    localStreamActiveRef,
    userStoppedRef,
    lastAppliedCursorRef,
    lastAppliedRingCursorRef,
    ringGenerationRef,
    detachedBusyRef,
    runnerBusyPollGenRef,
    itemsRef,
    transcriptFpRef,
    chatEventsPollTimerRef,
    chatEventsLiveCancelRef,
    applyStreamEventRef,
    flushTypewriterRef,
    maybeRunQueuedResumeRef,
    maybeDrainQueueRef,
    onRunnerReady,
    clearChatEventsPoll,
    setItems,
    setTranscriptStale,
    setTurnOpen,
    setStatus,
    setCompactingStatus,
    setWaitHint,
    setBackendPendingSwarms,
    turnSettledRef,
    abandonStaleLocalStreamRef,
    transcriptRingRef,
  } = deps;

  let consecutiveIdlePolls = 0;
  let staleStreamIdlePolls = 0;
  let sawRunnerBusyThisStream = false;
  // The ring generation whose turn end this subscription already saw.
  let endedGeneration: number | undefined;
  // The generation of the ring cursor when the server lost that ring.
  let missedGeneration: number | undefined;
  // The session event store appends a `runners` event only when session state
  // changes, so a finished turn yields ONE idle event. The idle confirmations
  // below need a second sighting; take it by sampling session state directly
  // instead of waiting for an event that will not come.
  let idleConfirmTimer: ReturnType<typeof setTimeout> | null = null;
  let idleConfirmSamples = 0;
  const scheduleIdleConfirm = () => {
    if (idleConfirmTimer != null || idleConfirmSamples >= IDLE_CONFIRM_MAX_SAMPLES) return;
    idleConfirmTimer = setTimeout(() => {
      idleConfirmTimer = null;
      if (cancelled() || !fenceOk() || userStoppedRef.current) return;
      idleConfirmSamples += 1;
      void api.getSessionState({ sessionId: reattachSid }).then((st) => {
        if (cancelled() || !fenceOk()) return;
        return applyRunnersEvent({
          state: st?.state,
          pending_swarms: !!st?.pending_swarms,
          runners: st?.runners,
        });
      }).catch(() => {
        // Unknown state: the next store event or sample decides.
      });
    }, IDLE_CONFIRM_SAMPLE_MS);
  };

  const fenceOk = () => shouldApplyStoreEvent({
    streamGen: streamGenRef.current,
    subscriptionGen: reattachGen,
    cachedSessionId: cachedSessionIdRef.current,
    subscriptionSid: reattachSid,
  });

  const chatEventsReattachArmed = () => isChatEventsReattachArmed({
    pollTimer: chatEventsPollTimerRef.current,
    liveCancel: chatEventsLiveCancelRef.current,
  });

  const subscriptionFencesStillPass = (sid: string): boolean => (
    !cancelled()
    && loadGen === transcriptLoadGenRef.current
    && streamGenRef.current === reattachGen
    && cachedSessionIdRef.current === sid
    && !localStreamActiveRef.current
  );

  const hydrateDurableTranscript = async (): Promise<void> => {
    const missHydrateGen = ++runnerBusyPollGenRef.current;
    const missSid = reattachSid;
    const readStillCurrent = captureTranscriptRead(missSid, itemsRef, streamGenRef);
    try {
      const tres = await api.sessionTranscript(missSid);
      if (missHydrateGen !== runnerBusyPollGenRef.current) return;
      if (!subscriptionFencesStillPass(missSid) || !readStillCurrent()) return;
      const loadedItems = transcriptResponseToItems(tres, missSid);
      const next = mergeTranscriptItems(itemsRef.current, loadedItems);
      const fp = transcriptFingerprint(next);
      if (fp === transcriptFpRef.current) return;
      transcriptFpRef.current = fp;
      setItems(next);
      itemsRef.current = next;
      writeTranscriptCache(missSid, next);
      setTranscriptStale(false);
    } catch {
      // Disk hydrate is best-effort.
    }
  };

  const transcriptRefreshStillCurrent = (pollGen: number, sid: string): boolean => {
    if (pollGen !== runnerBusyPollGenRef.current) return false;
    if (!subscriptionFencesStillPass(sid)) return false;
    return shouldApplySwarmLiveMerge({
      pollGen,
      currentGen: runnerBusyPollGenRef.current,
      pollSessionId: sid,
      cachedSessionId: cachedSessionIdRef.current,
      activeSessionId: cachedSessionIdRef.current,
    });
  };

  const refreshTranscriptFromDisk = async (sid: string): Promise<void> => {
    const pollGen = ++runnerBusyPollGenRef.current;
    const readStillCurrent = captureTranscriptRead(sid, itemsRef, streamGenRef);
    try {
      const tres = await api.sessionTranscript(sid);
      if (!transcriptRefreshStillCurrent(pollGen, sid) || !readStillCurrent()) return;
      const terminalSwarmCalls = collectTerminalRunSwarmCalls(tres.display);
      const loadedItems = transcriptResponseToItems(tres, sid);
      const local = itemsRef.current.filter((item) => {
        if (item.kind !== "card" || item.card.kind !== "run_swarm") return true;
        const live = liveRunSwarmIdentity(item.card);
        return !terminalSwarmCalls.some((terminal) => (
          liveRunSwarmMatchesTerminal(live, terminal)
        ));
      });
      const next = mergeTranscriptItems(local, loadedItems);
      const fp = transcriptFingerprint(next);
      if (fp === transcriptFpRef.current) return;
      transcriptFpRef.current = fp;
      itemsRef.current = next;
      setItems(next);
      writeTranscriptCache(sid, next);
      setTranscriptStale(false);
    } catch {
      // best-effort
    }
  };

  const applyRunnersEvent = async (data: {
    state?: string | null;
    pending_swarms?: boolean;
    runners?: Record<string, string>;
  }): Promise<boolean> => {
    if (!fenceOk()) return false;
    if (userStoppedRef.current) {
      consecutiveIdlePolls = 0;
      staleStreamIdlePolls = 0;
      sawRunnerBusyThisStream = false;
      detachedBusyRef.current = false;
      clearChatEventsPoll();
      setBackendPendingSwarms?.(false);
      setStatus((prev: SessionStatus) => userStoppedBusyChrome(prev));
      return false;
    }

    const sid = reattachSid;
    const runners = data?.runners || {};
    const runnerState = runners[sid];
    if (runnerState === "idle" || runnerState === "running") onRunnerReady?.(sid);
    const running = runnerState === "running";
    const awaitingSwarm = sessionStateShowsAwaitingSwarm({
      state: data?.state,
      pendingSwarms: !!data?.pending_swarms,
      userStopped: userStoppedRef.current,
    });

    if (localStreamActiveRef.current) {
      if (running || awaitingSwarm) {
        sawRunnerBusyThisStream = true;
        staleStreamIdlePolls = 0;
        idleConfirmSamples = 0;
        return true;
      }
      const nextIdlePolls = staleStreamIdlePolls + 1;
      const staleTick = staleLocalStreamTickDecision({
        localStreamActive: true,
        userStopped: userStoppedRef.current,
        runnerBusy: running,
        awaitingSwarm,
        turnSettled: turnSettledRef?.current ?? false,
        sawRunnerBusyThisStream,
        consecutiveIdlePolls: nextIdlePolls,
      });
      if (staleTick.kind === "hold_unconfirmed") {
        staleStreamIdlePolls = nextIdlePolls;
        scheduleIdleConfirm();
        return true;
      }
      if (staleTick.kind === "abandon") {
        staleStreamIdlePolls = 0;
        sawRunnerBusyThisStream = false;
        abandonStaleLocalStreamRef?.current();
      }
      return true;
    }

    if (running || awaitingSwarm) {
      consecutiveIdlePolls = 0;
      idleConfirmSamples = 0;
      if (awaitingSwarm) {
        detachedBusyRef.current = running;
        setTurnOpen(false);
        setStatus("awaiting_swarm");
        setWaitHint?.(SWARM_AWAIT_HINT);
        setBackendPendingSwarms?.(true);
      } else {
        detachedBusyRef.current = true;
        setTurnOpen(true);
        setStatus((prev: SessionStatus) => preserveOrThinking(prev));
      }
      if (!running) {
        return true;
      }
      const tick = runnersBusyTickDecision({
        userStopped: userStoppedRef.current,
        localStreamActive: localStreamActiveRef.current,
        runnerBusy: true,
        detachedBusy: true,
        chatEventsPollArmed: chatEventsReattachArmed(),
        items: itemsRef.current,
        consecutiveIdlePolls: 0,
      });
      if (tick.kind === "arm_reattach") {
        return true;
      }
      if (tick.kind === "skip_disk_while_reattach") return true;
      await refreshTranscriptFromDisk(sid);
      return true;
    }

    if (detachedBusyRef.current) {
      consecutiveIdlePolls += 1;
      let refreshedAfterConfirmedIdle = false;
      let tick = runnersBusyTickDecision({
        userStopped: userStoppedRef.current,
        localStreamActive: localStreamActiveRef.current,
        runnerBusy: false,
        detachedBusy: true,
        chatEventsPollArmed: chatEventsReattachArmed(),
        items: itemsRef.current,
        consecutiveIdlePolls,
        idleConfirmPolls: RUNNERS_IDLE_CONFIRM_POLLS,
      });
      if (
        tick.kind === "hold_live_investigation"
        && consecutiveIdlePolls >= RUNNERS_IDLE_CONFIRM_POLLS
      ) {
        // A missed terminal can leave the local card running forever. Once the
        // backend is durably idle, refresh its completed transcript before
        // deciding whether the investigation is still live.
        await refreshTranscriptFromDisk(sid);
        refreshedAfterConfirmedIdle = true;
        if (!subscriptionFencesStillPass(sid)) {
          return true;
        }
        tick = runnersBusyTickDecision({
          userStopped: userStoppedRef.current,
          localStreamActive: localStreamActiveRef.current,
          runnerBusy: false,
          detachedBusy: true,
          chatEventsPollArmed: chatEventsReattachArmed(),
          items: itemsRef.current,
          consecutiveIdlePolls,
          idleConfirmPolls: RUNNERS_IDLE_CONFIRM_POLLS,
        });
      }
      if (
        tick.kind === "hold_live_investigation"
        || tick.kind === "hold_idle_unconfirmed"
      ) {
        scheduleIdleConfirm();
        return true;
      }
      // `noop` (e.g. a new local stream) is not authorization to idle.
      if (tick.kind !== "finalize_idle_refresh") {
        return true;
      }
      if (!subscriptionFencesStillPass(sid)) {
        return true;
      }
      consecutiveIdlePolls = 0;
      detachedBusyRef.current = false;
      // Do not clearChatEventsPoll here — store cursor stays armed for the session.
      setTurnOpen(false);
      setStatus("idle");
      setCompactingStatus?.(null);
      setBackendPendingSwarms?.(false);
      if (!refreshedAfterConfirmedIdle) {
        await refreshTranscriptFromDisk(sid);
      }
      return true;
    }

    return true;
  };

  const handleRingMiss = async (ev: {
    kind: string;
    data?: {
      ok?: boolean;
      missed?: boolean;
      available?: boolean;
      code?: string;
      generation?: number;
    };
  }, missRetried: boolean): Promise<"retry" | "continue" | "stop"> => {
    const replay = storeRingMissFields({
      id: 0,
      kind: ev.kind,
      data: ev.data ?? {},
    });
    const prevGen = ringGenerationRef.current;
    ringGenerationRef.current = ringGenerationAfterReplayMiss(replay, prevGen);
    // A cursor counts inside one generation only.
    if (ringGenerationRef.current != null && ringGenerationRef.current !== prevGen) {
      lastAppliedRingCursorRef.current = 0;
    } else if (ringGenerationRef.current == null) {
      missedGeneration = prevGen ?? missedGeneration;
    }
    if (shouldHydrateTranscriptOnReplayMiss(replay)) {
      await hydrateDurableTranscript();
    }
    if (
      shouldRetryRingAfterReplayMiss(replay, {
        alreadyRetried: missRetried,
        prevGeneration: prevGen,
        nextGeneration: ringGenerationRef.current,
      })
    ) {
      return "retry";
    }
    return "continue";
  };

  const pullChatEvents = async (missRetried = false): Promise<boolean> => {
    if (cancelled()) return false;
    if (loadGen !== transcriptLoadGenRef.current) return false;
    if (!fenceOk()) return false;
    if (userStoppedRef.current) return false;
    if (chatEventsLiveCancelRef.current != null) return false;
    if (chatEventsPollTimerRef.current == null) {
      chatEventsPollTimerRef.current = CHAT_EVENTS_POLL_IN_FLIGHT;
    }
    try {
      const since = lastAppliedCursorRef.current;
      const batch = await api.readEventsSince({
        session: reattachSid,
        since,
        ...(ringGenerationRef.current != null
          ? { generation: ringGenerationRef.current }
          : {}),
      });
      if (cancelled()) return false;
      if (loadGen !== transcriptLoadGenRef.current) return false;
      if (!fenceOk()) return false;
      if (userStoppedRef.current) return false;
      if (chatEventsLiveCancelRef.current != null) return false;

      if (batch.replay_reset) {
        lastAppliedCursorRef.current = 0;
        lastAppliedRingCursorRef.current = 0;
        ringGenerationRef.current = undefined;
      }
      const events = Array.isArray(batch.events) ? batch.events : [];
      // A replay from the store start carries every turn of the session. The
      // hydrated transcript holds the settled ones, so apply only the newest.
      const generationFloor = since === 0 || batch.replay_reset
        ? replayGenerationFloor(events)
        : undefined;
      // A reload replays the newest turn too. When the transcript was read
      // after that turn's terminal frame, it holds those frames: painting
      // them again streams the turn over the loaded rows for a moment.
      const transcriptRing = generationFloor != null ? transcriptRingRef?.current ?? null : null;
      const settledThrough = transcriptSettledThrough(events, transcriptRing);
      let wantRetry = false;
      // A run of reasoning deltas paints as one chunk. On a replay from the
      // start, a chunk that a sealed Thought of the hydrated turn holds is skipped.
      const held = generationFloor != null ? new HeldThoughts(itemsRef.current) : null;
      const thoughtRun = new ReplayThoughtRun((chunk) => {
        if (held?.take(String(chunk.data?.text ?? ""))) return;
        applyStreamEventRef.current(chunk);
      });

      for (const ev of events) {
        if (!fenceOk()) return false;
        if (ev.kind !== "stream") thoughtRun.flush();
        if (ev.kind === "ring_miss" && isStoreRingMissEvent(ev)) {
          const decision = await handleRingMiss(ev, missRetried);
          if (decision === "retry") wantRetry = true;
          continue;
        }
        if (ev.kind === "runners") {
          const keep = await applyRunnersEvent(ev.data || {});
          if (!keep) {
            lastAppliedCursorRef.current = storeCursorAfterBatch({
              lastApplied: lastAppliedCursorRef.current,
              events,
              responseCursor: batch.cursor,
              gap: batch.gap,
            });
            return false;
          }
          continue;
        }
        if (ev.kind === "stream") {
          const frame = isPlainRecord(ev.data) ? ev.data : {};
          const terminal = isTerminalStreamKind(String(frame.kind || ""), frame.data);
          // The durable cursor is the recovery path when a live SSE remains open
          // but misses its terminal frame. Ignore duplicate progress, not an
          // authoritative terminal the live path has not settled.
          if (
            localStreamActiveRef.current
            && (!terminal || (turnSettledRef?.current ?? false))
          ) {
            continue;
          }
          const ringCursor = typeof frame.cursor === "number" ? frame.cursor : undefined;
          const ringGeneration = positiveGeneration(frame.generation);
          if (generationFloor != null && ringGeneration != null && ringGeneration < generationFloor) {
            continue;
          }
          if (
            ringGenerationRef.current == null && missedGeneration != null
            && ringGeneration != null && ringGeneration > missedGeneration
          ) {
            // The ring that the cursor belongs to is gone, and this is the next one.
            lastAppliedRingCursorRef.current = 0;
          }
          if (!shouldApplyStoreStreamAfterLive({
            ringCursor,
            ringGeneration,
            lastAppliedRingCursor: lastAppliedRingCursorRef.current,
            lastAppliedGeneration: ringGenerationRef.current,
          })) {
            continue;
          }
          // `done` closes the transport of a turn. After the end frame of that
          // turn it says nothing, and it is no start of a turn.
          const closing = frame.kind === "done";
          if (!closing) openBackendTurn(ringGeneration);
          recordPrimaryStreamFrame({ lastAppliedRingCursorRef, ringGenerationRef }, {
            cursor: ringCursor,
            generation: ringGeneration,
          });
          if (
            ringGeneration != null && ringGeneration === transcriptRing?.generation
            && ringCursor != null && ringCursor <= settledThrough
          ) {
            if (terminal && !closing) endedGeneration = ringGeneration;
            continue;
          }
          if (closing && ringGeneration != null && ringGeneration === endedGeneration) continue;
          if (terminal && !closing) endedGeneration = ringGeneration;
          const streamEvent = storeStreamToStreamEvent(frame);
          if (thoughtRun.add(streamEvent, ringGeneration)) continue;
          thoughtRun.flush();
          applyStreamEventRef.current(streamEvent);
        }
      }
      thoughtRun.flush();

      lastAppliedCursorRef.current = storeCursorAfterBatch({
        lastApplied: lastAppliedCursorRef.current,
        events,
        responseCursor: batch.cursor,
        gap: batch.gap,
      });

      if (wantRetry && !missRetried) {
        return pullChatEvents(true);
      }

      if (storeBatchSawTerminal(events)) {
        flushTypewriterRef.current();
        detachedBusyRef.current = false;
        maybeRunQueuedResumeRef.current();
        maybeDrainQueueRef.current();
        return true;
      }

      return shouldPollChatEvents({
        detachedBusy: true,
        localStreamActive: false,
        userStopped: userStoppedRef.current,
        sawTerminal: false,
      });
    } catch {
      return !userStoppedRef.current;
    }
  };

  /**
   * A frame from a newer ring generation than the turn this view settled is
   * a turn the backend started (a nested-session wake, a bridge message).
   * Reopen the turn, or the stream handler reads its frames and its terminal
   * as late frames of the settled turn and the view stays on Stop.
   */
  function openBackendTurn(generation: number | undefined) {
    if (generation == null || !turnSettledRef?.current) return;
    const last = ringGenerationRef.current;
    if (last != null && generation <= last) return;
    turnSettledRef.current = false;
    detachedBusyRef.current = true;
    setTurnOpen(true);
    setStatus((prev: SessionStatus) => preserveOrThinking(prev));
  }

  const releasePollInFlight = () => {
    if (chatEventsPollTimerRef.current === CHAT_EVENTS_POLL_IN_FLIGHT) {
      chatEventsPollTimerRef.current = null;
    }
  };

  const startChatEventsPoll = () => {
    if (cancelled() || userStoppedRef.current) return;
    if (chatEventsLiveCancelRef.current != null) return;
    if (chatEventsPollTimerRef.current != null) return;

    chatEventsPollTimerRef.current = CHAT_EVENTS_POLL_IN_FLIGHT;

    // Consecutive empty polls with no detached turn: an idle session need not
    // be asked for events every second.
    let idleStreak = 0;
    const nextDelay = (cursorBefore: number) => {
      const progressed = lastAppliedCursorRef.current !== cursorBefore;
      idleStreak = detachedBusyRef.current || progressed ? 0 : idleStreak + 1;
      return storePollDelayMs(idleStreak);
    };

    const armNext = (delayMs: number) => {
      if (cancelled() || userStoppedRef.current) {
        releasePollInFlight();
        return;
      }
      if (streamGenRef.current !== reattachGen) {
        releasePollInFlight();
        return;
      }
      if (chatEventsLiveCancelRef.current != null) {
        releasePollInFlight();
        return;
      }
      if (
        chatEventsPollTimerRef.current != null
        && chatEventsPollTimerRef.current !== CHAT_EVENTS_POLL_IN_FLIGHT
      ) {
        return;
      }
      chatEventsPollTimerRef.current = window.setTimeout(() => {
        chatEventsPollTimerRef.current = CHAT_EVENTS_POLL_IN_FLIGHT;
        const cursorBefore = lastAppliedCursorRef.current;
        void pullChatEvents().then((keepPolling) => {
          if (!keepPolling || cancelled()) {
            clearChatEventsPoll();
            return;
          }
          if (streamGenRef.current !== reattachGen) {
            releasePollInFlight();
            return;
          }
          if (chatEventsLiveCancelRef.current != null) {
            releasePollInFlight();
            return;
          }
          armNext(nextDelay(cursorBefore));
        });
      }, delayMs) as unknown as number;
    };

    // Non-overlapping request-driven chain: next poll only after the prior settles.
    const firstCursor = lastAppliedCursorRef.current;
    void pullChatEvents().then((keepPolling) => {
      if (!keepPolling || cancelled()) {
        releasePollInFlight();
        return;
      }
      if (streamGenRef.current !== reattachGen) {
        releasePollInFlight();
        return;
      }
      if (chatEventsLiveCancelRef.current != null) {
        releasePollInFlight();
        return;
      }
      armNext(nextDelay(firstCursor));
    });
  };

  const settleLiveTerminal = () => {
    flushTypewriterRef.current();
    detachedBusyRef.current = false;
    clearChatEventsPoll();
    startChatEventsPoll();
    maybeRunQueuedResumeRef.current();
    maybeDrainQueueRef.current();
  };

  /**
   * Prefer live ``?watch=1`` SSE while the turn is open.
   * Returns true when this owner installed (or already owns) the live slot.
   * Open miss / error / EOF before terminal reconnects once, then store poll.
   */
  const startLiveChatEventsWatch = (reconnectUsed = false): boolean => {
    if (cancelled() || localStreamActiveRef.current || userStoppedRef.current) {
      return false;
    }
    if (!fenceOk()) return false;
    if (chatEventsLiveCancelRef.current != null) return true;
    if (chatEventsPollTimerRef.current != null) return false;

    let sawTerminal = false;
    let settled = false;
    let released = false;
    let streamCancel: (() => void) | null = null;
    const cancel = () => {
      released = true;
      streamCancel?.();
    };
    chatEventsLiveCancelRef.current = cancel;

    const releaseOwner = () => {
      released = true;
      if (chatEventsLiveCancelRef.current === cancel) {
        chatEventsLiveCancelRef.current = null;
      }
    };

    const fallBackToPoll = () => {
      if (released || settled || cancelled()) return;
      if (!fenceOk()) return;
      if (localStreamActiveRef.current || userStoppedRef.current) return;
      if (sawTerminal) return;
      releaseOwner();
      startChatEventsPoll();
    };

    const fallBackAfterRingMissHydrate = async () => {
      if (released || settled || cancelled()) return;
      if (!fenceOk()) return;
      if (localStreamActiveRef.current || userStoppedRef.current) return;
      if (sawTerminal) return;
      releaseOwner();
      streamCancel?.();
      await hydrateDurableTranscript();
      if (cancelled() || settled || sawTerminal) return;
      if (!fenceOk()) return;
      if (localStreamActiveRef.current || userStoppedRef.current) return;
      startChatEventsPoll();
    };

    const closeLive = (openMiss: boolean) => {
      if (settled || cancelled() || released) {
        releaseOwner();
        return;
      }
      if (!fenceOk()) {
        releaseOwner();
        return;
      }
      const decision = liveWatchCloseDecision({
        sawTerminal,
        openMiss,
        reconnectUsed,
      });
      if (decision === "settle") {
        settled = true;
        settleLiveTerminal();
        return;
      }
      if (decision === "reconnect") {
        releaseOwner();
        startLiveChatEventsWatch(true);
        return;
      }
      fallBackToPoll();
    };

    streamCancel = api.chatEventsLive(
      {
        session: reattachSid,
        since: lastAppliedRingCursorRef.current,
        ...(ringGenerationRef.current != null
          ? { generation: ringGenerationRef.current }
          : {}),
      },
      (ev) => {
        if (released || settled || cancelled()) return;
        if (!fenceOk()) return;
        if (localStreamActiveRef.current || userStoppedRef.current) return;
        const kind = String(ev?.kind || "");
        if (kind === "endpoint_replay_reset") {
          lastAppliedCursorRef.current = 0;
          lastAppliedRingCursorRef.current = 0;
          ringGenerationRef.current = undefined;
          return;
        }
        if (kind === "done") return;
        if (isChatEventsLiveRingMissFrame(ev)) {
          void fallBackAfterRingMissHydrate();
          return;
        }
        openBackendTurn(positiveGeneration(ev.generation));
        applyStreamEventRef.current(chatFrameToStreamEvent(ev));
        recordPrimaryStreamFrame({ lastAppliedRingCursorRef, ringGenerationRef }, ev);
        if (isTerminalStreamKind(kind, ev.data)) {
          sawTerminal = true;
          settled = true;
          endedGeneration = positiveGeneration(ev.generation) ?? ringGenerationRef.current;
          settleLiveTerminal();
        }
      },
      () => {
        closeLive(false);
      },
      (err) => {
        closeLive(isChatEventsLiveOpenMiss(err));
      },
    );
    return true;
  };

  const startChatEventsReattach = async () => {
    if (cancelled() || userStoppedRef.current) return;
    if (streamGenRef.current !== reattachGen) return;
    if (chatEventsLiveCancelRef.current != null) return;
    if (!detachedBusyRef.current && !localStreamActiveRef.current) {
      const maxAttempts = 2;
      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        try {
          const st = await api.getSessionState({ sessionId: reattachSid });
          if (cancelled() || streamGenRef.current !== reattachGen || localStreamActiveRef.current) return;
          if (cachedSessionIdRef.current !== reattachSid) return;
          const runnerState = st?.runners?.[reattachSid];
          const running = runnerState === "running";
          if (runnerState === "idle" || runnerState === "running") onRunnerReady?.(reattachSid);
          const awaiting = sessionStateShowsAwaitingSwarm({
            state: st?.state,
            pendingSwarms: !!st?.pending_swarms,
            userStopped: userStoppedRef.current,
          });
          if (running || awaiting) {
            if (awaiting) {
              detachedBusyRef.current = running;
              setTurnOpen(false);
              setStatus("awaiting_swarm");
              setWaitHint?.(SWARM_AWAIT_HINT);
              setBackendPendingSwarms?.(true);
            } else {
              detachedBusyRef.current = true;
              setTurnOpen(true);
              setStatus((prev: any) => preserveOrThinking(prev));
            }
          }
          break;
        } catch {
          const decision = reattachSessionStateFailureDecision({
            attempt,
            maxAttempts,
          });
          if (decision === "retry") {
            await new Promise((r) => setTimeout(r, 100 * attempt));
            continue;
          }
          // Session state unknown — arm store poll without inventing a turn.
          break;
        }
      }
    }
    if (streamGenRef.current !== reattachGen) return;
    if (shouldStartLiveChatEventsWatch({
      detachedBusy: detachedBusyRef.current,
      localStreamActive: localStreamActiveRef.current,
      userStopped: userStoppedRef.current,
    })) {
      if (startLiveChatEventsWatch()) return;
    }
    startChatEventsPoll();
  };

  return { pullChatEvents, startChatEventsReattach };
}
