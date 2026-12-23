/**
 * Unified session store event cursor helpers (read_events_since).
 * One cursor covers mid-turn stream frames + runners/busy chrome.
 */

import type { StoreEvent } from "../../lib/transport";
import {
  chatFrameToStreamEvent,
  isChatEventReplayMiss,
  isTerminalStreamKind,
} from "./chatEvents";

/** Poll cadence for the single store-event subscription. */
export const STORE_EVENTS_POLL_MS = 1000;
/** Idle cap: with no turn running and nothing new, back off to this. A turn
 * started elsewhere is still picked up by the runners poll, which arms the
 * live watch. */
export const STORE_EVENTS_IDLE_MAX_MS = 8000;

/** Next store poll delay: 1s while busy or progressing, doubling while idle. */
export function storePollDelayMs(idleStreak: number): number {
  return Math.min(STORE_EVENTS_IDLE_MAX_MS, STORE_EVENTS_POLL_MS * 2 ** Math.max(0, idleStreak));
}

/** Advance last-applied store cursor after a read_events_since batch. */
export function nextStoreCursor(
  lastApplied: number,
  events: { id?: number }[],
  responseCursor?: number,
): number {
  let next = lastApplied;
  for (const ev of events) {
    if (typeof ev.id === "number" && ev.id > next) next = ev.id;
  }
  if (typeof responseCursor === "number" && responseCursor > next) {
    next = responseCursor;
  }
  return next;
}

/**
 * Advance the store cursor after a read_events_since batch.
 *
 * Store overflow (`gap`) rewinds to 0 so the next poll can read the
 * remaining buffer from the start. A ring_miss event without `gap` still
 * advances past that event id, but ignores the envelope high-water so a
 * hole cannot look like catch-up.
 */
export function storeCursorAfterBatch(opts: {
  lastApplied: number;
  events: StoreEvent[];
  responseCursor?: number;
  gap?: boolean;
}): number {
  if (opts.gap) return 0;
  const sawMiss = opts.events.some((ev) => isStoreRingMissEvent(ev));
  if (sawMiss) {
    return nextStoreCursor(opts.lastApplied, opts.events, undefined);
  }
  return nextStoreCursor(opts.lastApplied, opts.events, opts.responseCursor);
}

/**
 * Generation + session fence for store-event apply.
 * Late events from a prior stream generation or switched session must not paint.
 */
export function shouldApplyStoreEvent(opts: {
  streamGen: number;
  subscriptionGen: number;
  cachedSessionId: string | null | undefined;
  subscriptionSid: string;
}): boolean {
  if (opts.streamGen !== opts.subscriptionGen) return false;
  if (!opts.subscriptionSid) return false;
  return opts.cachedSessionId === opts.subscriptionSid;
}

/**
 * Skip store stream frames the live watch already accepted.
 * Missing ring cursor cannot prove a duplicate, so those frames still apply.
 * Ring cursors restart at every generation, so the position is the pair
 * (generation, cursor): a newer generation is new at any cursor.
 */
export function shouldApplyStoreStreamAfterLive(opts: {
  ringCursor: number | undefined;
  ringGeneration?: number;
  lastAppliedRingCursor: number;
  lastAppliedGeneration?: number;
}): boolean {
  if (typeof opts.ringCursor !== "number") return true;
  const gen = positiveGeneration(opts.ringGeneration);
  const lastGen = positiveGeneration(opts.lastAppliedGeneration);
  if (gen != null && lastGen != null && gen !== lastGen) return gen > lastGen;
  return opts.ringCursor > opts.lastAppliedRingCursor;
}

export function positiveGeneration(value: unknown): number | undefined {
  return typeof value === "number" && value > 0 ? value : undefined;
}

/**
 * Oldest generation a replay from the store start may apply. The hydrated
 * transcript already holds every settled turn before the newest one.
 */
export function replayGenerationFloor(events: readonly StoreEvent[]): number | undefined {
  let newest: number | undefined;
  for (const ev of events) {
    if (ev.kind !== "stream" || typeof ev.data !== "object" || ev.data === null) continue;
    const gen = positiveGeneration((ev.data as { generation?: unknown }).generation);
    if (gen != null && (newest == null || gen > newest)) newest = gen;
  }
  return newest;
}

/** SSE ring position at the moment the server read a transcript. */
export type TranscriptRing = { generation: number; cursor: number };

/** The ``ring`` field of a transcript response, or null when it is absent or malformed. */
export function parseTranscriptRing(value: unknown): TranscriptRing | null {
  if (typeof value !== "object" || value === null) return null;
  const { generation, cursor } = value as { generation?: unknown; cursor?: unknown };
  const gen = positiveGeneration(generation);
  if (gen == null || typeof cursor !== "number" || !Number.isInteger(cursor) || cursor < 1) return null;
  return { generation: gen, cursor };
}

/**
 * Ring cursor through which a replay repeats the loaded transcript, or 0.
 * The server writes a display row before it puts the frame in the ring, but
 * a message row lands one frame late. So only a terminal frame at or before
 * the read cursor proves that the transcript holds the turn up to that frame.
 */
export function transcriptSettledThrough(
  events: readonly StoreEvent[],
  ring: TranscriptRing | null,
): number {
  if (!ring) return 0;
  let through = 0;
  for (const ev of events) {
    if (ev.kind !== "stream" || typeof ev.data !== "object" || ev.data === null) continue;
    const frame = ev.data as { kind?: unknown; data?: unknown; cursor?: unknown; generation?: unknown };
    if (positiveGeneration(frame.generation) !== ring.generation) continue;
    if (typeof frame.cursor !== "number" || frame.cursor > ring.cursor) continue;
    if (isTerminalStreamKind(String(frame.kind || ""), frame.data)) through = Math.max(through, frame.cursor);
  }
  return through;
}

type StreamEvent = { kind: string; data?: any };

/** Join consecutive reasoning deltas of one stream into one chunk. */
export class ReplayThoughtRun {
  private pending: StreamEvent | null = null;
  private key = "";
  private readonly apply: (ev: StreamEvent) => void;

  constructor(apply: (ev: StreamEvent) => void) {
    this.apply = apply;
  }

  /** Hold a reasoning delta. False when ``ev`` is not one. */
  add(ev: StreamEvent, generation: number | undefined): boolean {
    const d = ev.data;
    if (ev.kind !== "thinking" || !d || !d.delta || typeof d.text !== "string") return false;
    const key = `${generation ?? ""}\0${d.stream_id ?? ""}`;
    if (this.pending && key === this.key) {
      this.pending = { ...this.pending, data: { ...this.pending.data, text: this.pending.data.text + d.text } };
      return true;
    }
    this.flush();
    this.pending = ev;
    this.key = key;
    return true;
  }

  flush(): void {
    if (!this.pending) return;
    const ev = this.pending;
    this.pending = null;
    this.apply(ev);
  }
}

/** Map a store ``stream`` event payload to the live stream-event shape. */
export function storeStreamToStreamEvent(data: {
  kind?: string;
  data?: any;
}): { kind: string; data?: any } {
  return chatFrameToStreamEvent({
    kind: String(data?.kind || "event"),
    data: data?.data,
  });
}

/** Whether a store event batch contained a terminal stream kind. */
export function storeBatchSawTerminal(events: StoreEvent[]): boolean {
  // The end of an older turn says nothing about the newest one.
  const newest = replayGenerationFloor(events);
  for (const ev of events) {
    if (ev.kind !== "stream") continue;
    const generation = positiveGeneration(ev.data?.generation);
    if (newest != null && generation != null && generation < newest) continue;
    const kind = String(ev.data?.kind || "");
    if (isTerminalStreamKind(kind, ev.data?.data)) return true;
  }
  return false;
}

/** Extract ring_miss payload fields for existing miss helpers. */
export function storeRingMissFields(ev: StoreEvent): {
  ok?: boolean;
  missed?: boolean;
  available?: boolean;
  code?: string;
  generation?: number;
} {
  const data = ev.data && typeof ev.data === "object" ? ev.data : {};
  return {
    ok: data.ok,
    missed: data.missed,
    available: data.available,
    code: data.code,
    generation: data.generation,
  };
}

export function isStoreRingMissEvent(ev: StoreEvent): boolean {
  if (ev.kind !== "ring_miss") return false;
  return isChatEventReplayMiss(storeRingMissFields(ev));
}
