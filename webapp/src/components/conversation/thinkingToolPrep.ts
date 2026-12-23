import { absorbThoughtSnapshot, isRedundantToolGoal, normalizeToolKind } from "../../lib/turnProgress";
import type { Item } from "../TranscriptList";

let thinkingIdSeq = 0;
/** Durable id for a thinking row (exported for non-streaming inserts in Conversation). */
export function newThinkingId(): string {
  thinkingIdSeq += 1;
  return `th-${Date.now().toString(36)}-${thinkingIdSeq}`;
}

/**
 * Drop streaming:true from live reasoning rows once the phase ends. Returns
 * the same array when nothing is streaming: this runs on every plain
 * message_delta, and a fresh array there made React re-render the whole
 * transcript per token on top of the typewriter's own commit.
 */
export function finalizeStreamingThinking(items: Item[]): Item[] {
  if (!items.some((it) => it.kind === "thinking" && it.streaming)) return items;
  const now = Date.now();
  return items.map((it) => (it.kind === "thinking" && it.streaming ? sealedThinking(it, now) : it));
}

/** A finished thought, with the time that it took. */
function sealedThinking(it: Extract<Item, { kind: "thinking" }>, now: number): Item {
  const started =
    typeof it.started_at_ms === "number" && Number.isFinite(it.started_at_ms)
      ? it.started_at_ms
      : now;
  const duration_ms =
    typeof it.duration_ms === "number" && Number.isFinite(it.duration_ms)
      ? it.duration_ms
      : Math.max(0, now - started);
  return {
    kind: "thinking" as const,
    text: it.text,
    id: it.id || newThinkingId(),
    ...(it.stream_id ? { stream_id: it.stream_id } : {}),
    started_at_ms: started,
    duration_ms,
  };
}

/**
 * Empty/whitespace or markdown-formatting-only assistant crumbs (Sol dual-
 * channel `*` / `**` / `****` markers). Narrow on purpose: non-Latin prose
 * and meaningful symbol-only text remain real narration fences.
 */
export function isTrivialAssistantCrumb(text: string): boolean {
  const t = (text || "").trim();
  if (!t) return true;
  // Emphasis / code-fence crumbs only — not "→", "…", or CJK/etc. prose.
  return /^[*_`~]+$/.test(t);
}

/**
 * Codex / Luna Max status headlines (Investigating / Planning / Searching…).
 * Discrete frames must replace each other — never glue with `****` or spaces.
 */
const STATUS_HEADLINE_RE =
  /^(Investigating|Explored|Diagnosing|Inspecting|Planning|Assessing|Searching|Looking|Thinking|Thought|Validating|Finalizing|Still working|Working)\b/i;

/** Codex in-progress titles: "Creating concise manifest summaries". */
const GERUND_TITLE_RE = /^[A-Z][A-Za-z]*ing\b/;

function isTitleFrameCore(core: string): boolean {
  if (!core) return false;
  if (STATUS_HEADLINE_RE.test(core)) return true;
  if (core.includes("\n")) return false;
  // Sentence end, not version dots in "GPT-5.6 Luna pinning".
  if (/[.!?](?:\s|$)/.test(core)) return false;
  if (core.length > 96) return false;
  const words = core.split(/\s+/).filter(Boolean);
  if (words.length === 0 || words.length > 12) return false;
  return GERUND_TITLE_RE.test(core);
}

/** Strip surrounding emphasis markers so `**Planning…**` compares as a title. */
export function stripThinkingEmphasisChrome(text: string): string {
  let t = String(text || "").trim();
  // Peel paired wrappers and leftover glue runs (`****` between titles).
  for (let i = 0; i < 4; i++) {
    // Every alternative is anchored: an unanchored `_+|`+|~+` deleted every
    // interior underscore, backtick and tilde (snake_case -> snakecase).
    const next = t
      .replace(/^(?:\*+|_+|`+|~+)/, "")
      .replace(/(?:\*+|_+|`+|~+)$/, "")
      .trim();
    if (next === t) break;
    t = next;
  }
  return t;
}

export function looksLikeStatusHeadline(text: string): boolean {
  const raw = String(text || "");
  const core = stripThinkingEmphasisChrome(raw);
  if (isTitleFrameCore(core)) return true;
  // `**Creating…****Preparing…**` — end-peel leaves **** in the middle.
  if (!/\*{2,}|_{2,}/.test(raw)) return false;
  const parts = raw
    .split(/\*{2,}|_{2,}/)
    .map((part) => stripThinkingEmphasisChrome(part))
    .filter(Boolean);
  return parts.length >= 2 && parts.every(isTitleFrameCore);
}

/** Whole-answer suppression requires every fragment to be standalone status chrome. */
export function isAssistantStatusOnly(text: string): boolean {
  if (isTrivialAssistantCrumb(text)) return true;
  // Preserve paragraph boundaries before emphasis splitting can erase them.
  if (/[\r\n]/.test(text.trim())) return false;
  const parts = text
    .split(/\*{2,}|_{2,}/)
    .map(stripThinkingEmphasisChrome)
    .filter(Boolean);
  return parts.length > 0 && parts.every((part) => {
    const core = part.replace(/(?:\.{3}|…)$/, "");
    // A leading status word cannot classify later sentences.
    if (/[.!?…](?:\s|$)/.test(core)) return false;
    if (core.length > 96 || core.split(/\s+/).length > 12) return false;
    return isTrivialAssistantCrumb(part) || isTitleFrameCore(core);
  });
}

/**
 * Drop `****` / `**` glue between status headlines. Keeps the latest title when
 * two headlines were concatenated; otherwise strips marker runs only.
 */
export function sanitizeThinkingStatusGlue(text: string): string {
  const raw = String(text || "");
  if (!raw.includes("*") && !raw.includes("_")) return raw;
  // Split on emphasis glue runs; if ANY non-empty part is a status headline,
  // keep only the latest (Codex bold-title frames).
  const parts = raw
    .split(/\*{2,}|_{2,}/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length >= 2 && parts.some(looksLikeStatusHeadline)) {
    const headlines = parts.filter(looksLikeStatusHeadline);
    return stripThinkingEmphasisChrome(headlines[headlines.length - 1] || parts[parts.length - 1]);
  }
  // Marker-only crumbs already handled upstream; strip residual glue runs so
  // `redesign****Finalizing...` never paints literal asterisks.
  if (/\*{2,}|_{2,}/.test(raw)) {
    return raw
      .split(/\*{2,}|_{2,}/)
      .map((p) => p.trim())
      .filter(Boolean)
      .join(" ")
      .trim();
  }
  return raw;
}

/**
 * Merge a cumulative snapshot frame into an existing thinking row.
 * Identical / stale-prefix / strict-extension snapshots replace once;
 * status headlines replace (never concatenate); other non-overlapping
 * fragments still append. Used by non-delta (`appendNonStreamingThinking`)
 * paths and shared with delta merge so `****` glue cannot leak.
 */
export function coalesceThinkingChunk(existing: string, chunk: string): string {
  if (!chunk) return existing;
  if (isTrivialAssistantCrumb(chunk)) return existing;
  if (!existing || isTrivialAssistantCrumb(existing)) {
    return sanitizeThinkingStatusGlue(chunk);
  }
  if (chunk === existing) return existing;
  if (existing.startsWith(chunk)) return sanitizeThinkingStatusGlue(existing);
  if (chunk.startsWith(existing)) return sanitizeThinkingStatusGlue(chunk);

  const existingCore = stripThinkingEmphasisChrome(existing);
  const chunkCore = stripThinkingEmphasisChrome(chunk);
  // Two investigating / planning / searching titles → keep the latest only.
  if (looksLikeStatusHeadline(existingCore) && looksLikeStatusHeadline(chunkCore)) {
    return chunkCore;
  }

  // Partial overlap: longest suffix of existing that is a prefix of chunk
  // (avoids "world"+"world foo" style duplication on snapshot frames).
  const maxOverlap = Math.min(existing.length, chunk.length);
  for (let n = maxOverlap; n > 0; n--) {
    if (chunk.startsWith(existing.slice(-n))) {
      return sanitizeThinkingStatusGlue(existing + chunk.slice(n));
    }
  }
  return sanitizeThinkingStatusGlue(existing + chunk);
}

export type UpsertStreamingThinkingOpts = {
  /**
   * When true, treat `chunk` as a cumulative snapshot (ring/replay).
   * Default false: strict append for live `delta:true` provider chunks so
   * repeated or prefix-looking deltas are never dropped.
   */
  coalesceSnapshots?: boolean;
  /** Provider output-item identity — keys the surface across interleaved channels. */
  streamId?: string;
};

const THINKING_HEADLINE_SCAN_MAX = 256;

function mergeThinkingText(
  existing: string,
  chunk: string,
  coalesceSnapshots: boolean,
): string {
  if (coalesceSnapshots) return coalesceThinkingChunk(existing, chunk);
  if (!chunk) return existing;
  if (!existing) return chunk;
  // A status headline is at most ~96 chars, so accumulated reasoning past
  // this bound cannot be one; skipping the strip there keeps each token O(1)
  // instead of re-scanning the whole reasoning text.
  const existingIsHeadline = existing.length <= THINKING_HEADLINE_SCAN_MAX
    && looksLikeStatusHeadline(stripThinkingEmphasisChrome(existing));
  const chunkCore = stripThinkingEmphasisChrome(chunk);
  const chunkIsHeadline = looksLikeStatusHeadline(chunkCore);
  if (existingIsHeadline && chunkIsHeadline) {
    return chunkCore;
  }
  if (chunkIsHeadline && !existingIsHeadline) {
    const withoutStatusChrome = existing.replace(/(?:[*_`~]+\s*)+$/, "");
    const sep = !withoutStatusChrome || /\s$/.test(withoutStatusChrome) ? "" : " ";
    return withoutStatusChrome + sep + chunkCore;
  }
  return existing + chunk;
}

function turnStartIndex(items: Item[]): number {
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.kind === "msg" && it.msg.role === "user") return i + 1;
  }
  return 0;
}

function thinkingStartedAt(it: { started_at_ms?: number } | undefined): number {
  if (typeof it?.started_at_ms === "number" && Number.isFinite(it.started_at_ms)) {
    return it.started_at_ms;
  }
  return Date.now();
}

/**
 * Append/update the open streaming reasoning row for the current turn.
 * When `streamId` is present, identity owns the surface — interleaved
 * assistant/progress deltas never mint a new REASONING row. Tool/prep cards
 * are a hard fence: post-tool deltas for the same stream_id open a NEW
 * reasoning segment at the end (append-only). Seal only via explicit
 * lifecycle helpers (item done / tool start / terminal).
 */
/** Shorter chunks are never proof that a Thought is a replay. */
const THOUGHT_COVER_MIN_CHARS = 12;

function thoughtKey(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/**
 * Sealed Thought texts of the last turn. A store replay from the start paints
 * a turn the hydrate already holds; each held Thought covers one replayed
 * chunk with the same text (a model can repeat a Thought after a tool).
 */
export class HeldThoughts {
  private readonly keys: string[];

  constructor(items: Item[]) {
    const keys: string[] = [];
    for (let i = items.length - 1; i >= 0; i--) {
      const it = items[i];
      if (it.kind === "msg" && it.msg.role === "user") break;
      if (it.kind === "thinking" && !it.streaming) keys.push(thoughtKey(it.text));
    }
    this.keys = keys;
  }

  /** True once per held Thought that holds ``chunk`` whole. */
  take(chunk: string): boolean {
    const key = thoughtKey(chunk);
    if (key.length < THOUGHT_COVER_MIN_CHARS) return false;
    const i = this.keys.indexOf(key);
    if (i < 0) return false;
    this.keys.splice(i, 1);
    return true;
  }
}

export function upsertStreamingThinking(
  items: Item[],
  chunk: string,
  opts?: UpsertStreamingThinkingOpts,
): Item[] {
  const coalesceSnapshots = Boolean(opts?.coalesceSnapshots);
  const streamId = (opts?.streamId || "").trim();
  const turnStart = turnStartIndex(items);

  if (streamId) {
    let latestThinkingIdx = -1;
    for (let i = items.length - 1; i >= turnStart; i--) {
      const it = items[i];
      // Never resume a reasoning row that sits above a tool boundary.
      if (it.kind === "card" || it.kind === "tool_prep") {
        break;
      }
      if (it.kind === "thinking" && it.stream_id === streamId) {
        const copy = items.slice();
        copy[i] = {
          kind: "thinking",
          text: mergeThinkingText(it.text, chunk, coalesceSnapshots),
          streaming: true,
          id: it.id || newThinkingId(),
          stream_id: streamId,
          started_at_ms: thinkingStartedAt(it),
        };
        return copy;
      }
      if (it.kind === "thinking" && latestThinkingIdx < 0) {
        latestThinkingIdx = i;
      }
    }
    // Codex/Luna Responses rotates output-item ids per reasoning snapshot.
    // Same phase (no tool fence) continues the latest Thought fold.
    if (latestThinkingIdx >= 0) {
      const it = items[latestThinkingIdx];
      if (it.kind === "thinking") {
        const copy = items.slice();
        copy[latestThinkingIdx] = {
          kind: "thinking",
          text: mergeThinkingText(it.text, chunk, coalesceSnapshots),
          streaming: true,
          id: it.id || newThinkingId(),
          stream_id: streamId,
          started_at_ms: thinkingStartedAt(it),
        };
        return copy;
      }
    }
    return [
      ...items,
      {
        kind: "thinking",
        text: mergeThinkingText("", chunk, coalesceSnapshots),
        streaming: true,
        id: newThinkingId(),
        stream_id: streamId,
        started_at_ms: Date.now(),
      },
    ];
  }

  // Legacy path (no stream identity): append into the open streaming row, or
  // start a new one after a committed card / substantive assistant fence.
  for (let i = items.length - 1; i >= turnStart; i--) {
    const it = items[i];
    if (
      it.kind === "card"
      || (it.kind === "msg" && it.msg.role === "assistant" && !it.msg.workerStream)
    ) {
      if (
        it.kind === "msg"
        && isTrivialAssistantCrumb(it.msg.text || "")
      ) {
        continue;
      }
      // Substantive assistant (open or sealed) fences identity-less thinking so
      // a later reasoning phase starts a new row. Trivial crumbs are skipped
      // above so markdown markers cannot mint one REASONING header per word.
      const replayOfPrior = items.slice(turnStart).some(
        (row) => row.kind === "thinking" && !absorbThoughtSnapshot(row.text, chunk),
      );
      if (replayOfPrior) {
        return finalizeStreamingThinking(items);
      }
      const sealed = finalizeStreamingThinking(items);
      return [
        ...sealed,
        {
          kind: "thinking",
          text: mergeThinkingText("", chunk, coalesceSnapshots),
          streaming: true,
          id: newThinkingId(),
          started_at_ms: Date.now(),
        },
      ];
    }
    if (it.kind === "thinking") {
      const copy = items.slice();
      copy[i] = {
        kind: "thinking",
        text: mergeThinkingText(it.text, chunk, coalesceSnapshots),
        streaming: true,
        id: it.id || newThinkingId(),
        ...(it.stream_id ? { stream_id: it.stream_id } : {}),
        started_at_ms: thinkingStartedAt(it),
      };
      return copy;
    }
  }
  return [
    ...items,
    {
      kind: "thinking",
      text: mergeThinkingText("", chunk, coalesceSnapshots),
      streaming: true,
      id: newThinkingId(),
      started_at_ms: Date.now(),
    },
  ];
}

export type ToolPrepOpts = {
  /** Path / command / query for the row (Cursor ACP locations / args). */
  goal?: string;
  /** What the model wrote about a command. */
  note?: string;
  /** Stable Cursor toolCallId / stream call_id — accumulate one row per id. */
  id?: string;
  /** pending | in_progress | completed | failed | cancelled */
  status?: string;
};

/**
 * True when sealed assistant prose looks like a finished answer rather than
 * a short pre-tool preamble ("I'll validate…").
 *
 * Cursor CLI/ACP often flushes the final readout before buffered tool_call
 * events arrive; without this, the first tool card appends *after* that
 * answer and the Explored fold renders under the summary.
 */
export function looksLikeFinalAnswer(text: string): boolean {
  const t = (text || "").trim();
  if (!t) return false;
  // Status headlines are fold chrome, not a 343 spoken finale.
  if (looksLikeStatusHeadline(t)) return false;
  if (t.length >= 240) return true;
  if ((t.match(/\n/g) || []).length >= 3) return true;
  // Markdown table (audit validation summaries).
  if (/^\|.+\|$/m.test(t) && t.includes("|---")) return true;
  return false;
}

/** True when `it` is a sealed assistant that looks like a finished answer. */
function isSealedFinalAssistant(it: Item): boolean {
  return (
    it.kind === "msg"
    && it.msg.role === "assistant"
    && !it.msg.streaming
    && !it.msg.workerStream
    && looksLikeFinalAnswer(it.msg.text || "")
  );
}

/**
 * Hydrate/replay cleanup only: move investigation rows (Cursor-native tool
 * cards, reasoning, tool_prep chrome) that landed after a trailing sealed
 * final-looking assistant to just before that assistant — preserving their
 * relative order. A turn with a host tool call below that assistant keeps
 * its order.
 *
 * Must NOT run on the live streaming path. Mid-turn application is strictly
 * append-only; reordering already-rendered items causes visible jumps once
 * surfaces are identity-keyed. Call only from end-of-turn / hydrate cleanup
 * that cannot fire while a turn is still streaming.
 *
 * `stopped`: the turn ends with a terminal chip (Stop, a failure, a dirty
 * end). Reasoning after the message then came after it (a host pilot stopped
 * while it thought), so it stays in stream order. A turn_terminal row after
 * the message means the same on reload. Late native tool cards still move.
 */
export function hoistCardsBeforeTrailingFinals(items: Item[], opts?: { stopped?: boolean }): Item[] {
  let turnStart = 0;
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.kind === "msg" && it.msg.role === "user") {
      turnStart = i + 1;
      break;
    }
  }

  // Find the last assistant message in the current turn.
  // Only the trailing finale of a turn can ever have late investigation hoisted
  // before it. Earlier assistant messages (pre-tool commentary, etc.) must NEVER
  // have subsequent cards hoisted before them (which would reorder cause/effect
  // and concatenate intermediate narration with the final answer).
  let finalIdx = -1;
  for (let i = items.length - 1; i >= turnStart; i--) {
    const it = items[i];
    if (it.kind === "msg" && it.msg.role === "assistant") {
      finalIdx = i;
      break;
    }
  }
  if (finalIdx < 0) return items;
  if (!isSealedFinalAssistant(items[finalIdx])) return items;

  let nativeAfter = false;
  let thinkingAfter = false;
  let stopped = Boolean(opts?.stopped);
  for (let j = finalIdx + 1; j < items.length; j++) {
    const later = items[j];
    if (later.kind === "msg" && later.msg.role === "user") break;
    // A host tool call below a message ran after that message: the turn
    // stopped (Stop, failure, step limit) before a later message came.
    if (later.kind === "card" && !later.card.native_tool) return items;
    if (later.kind === "card") nativeAfter = true;
    if (later.kind === "thinking") thinkingAfter = true;
    if (later.kind === "turn_terminal") stopped = true;
  }
  if (!nativeAfter && (stopped || !thinkingAfter)) return items;

  const head = items.slice(0, finalIdx);
  const finalItem = items[finalIdx];
  const hoist: Item[] = [];
  const hoistPreps: Extract<Item, { kind: "tool_prep" }>[] = [];
  const tail: Item[] = [];
  for (let j = finalIdx + 1; j < items.length; j++) {
    const it = items[j];
    if (it.kind === "msg" && it.msg.role === "user") {
      tail.push(...items.slice(j));
      break;
    }
    if (it.kind === "card" || (it.kind === "thinking" && !stopped)) {
      hoist.push(it);
    } else if (it.kind === "tool_prep") {
      // Keep every trailing tool_prep in relative order (not just the last).
      hoistPreps.push(it);
    } else {
      tail.push(it);
    }
  }
  if (hoist.length === 0) return items;
  return [
    ...head,
    ...hoist,
    ...hoistPreps,
    finalItem,
    ...tail.filter((it) => it.kind !== "tool_prep"),
  ];
}

/**
 * Insert index for a new tool/prep card.
 *
 * Default is append (chronological): a host tool hint (no lifecycle status)
 * comes in stream order, so a message that announces a step stays above the
 * tools of that step. Cursor CLI/ACP often flushes a sealed final-looking
 * answer before its buffered tool_call events, and each of those events has
 * a lifecycle status — slot such a card immediately before that trailing
 * finale (scanning past already-late cards/thinking) so Explored does not
 * render under the summary.
 */
function toolPrepInsertIndex(items: Item[], turnStart: number, lateLifecycle: boolean): number {
  if (!lateLifecycle) return items.length;
  for (let i = items.length - 1; i >= turnStart; i--) {
    const it = items[i];
    if (it.kind === "msg" && it.msg.role === "user") break;
    if (isSealedFinalAssistant(it)) {
      return i;
    }
    if (
      it.kind === "card"
      || it.kind === "thinking"
      || it.kind === "tool_prep"
      || it.kind === "swarm_result"
      || it.kind === "codegraph_context"
      || it.kind === "vault_cite"
    ) {
      continue;
    }
    break;
  }
  return items.length;
}

function withToolPrepChrome(
  items: Item[],
  insertAt: number,
  card: Extract<Item, { kind: "card" }>,
  kind: string,
): Item[] {
  const head = items.slice(0, insertAt);
  const tail = items.slice(insertAt);
  return [
    ...head,
    card,
    { kind: "tool_prep" as const, name: kind },
    ...tail.filter((it) => it.kind !== "tool_prep"),
  ];
}

/** Upsert a provisional running card for tool_prep so ActivityGroup appears
 * as soon as tools start. Cursor ACP/CLI pass call ids so each native tool
 * keeps its own row; legacy string-only hints still replace the anonymous
 * placeholder (pre-action_start). Correlation is call_id-primary only —
 * never kind-only / oldest-prep matching. */
export function upsertToolPrep(
  items: Item[],
  name: string,
  opts?: ToolPrepOpts,
): Item[] {
  const callId = (opts?.id || "").trim();
  const status = (opts?.status || "").toLowerCase().trim();
  const done =
    status === "completed" || status === "failed" || status === "cancelled";
  const kind = normalizeToolKind(name) || (name || "").trim() || "tool_call";
  // Real path/command/query only — never echo the kind as the goal
  // ("Read" + "read file" / "Tool" + "tool" painted as doubled chrome).
  const given = (opts?.goal || "").trim();
  const goalRaw = isRedundantToolGoal(kind, given) ? "" : given;
  const prepId = callId ? `tool-prep:${callId}` : `tool-prep:${kind}`;

  let lastUser = -1;
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.kind === "msg" && it.msg.role === "user") {
      lastUser = i;
      break;
    }
  }
  const turnStart = lastUser + 1;

  // A late hint does not start a finished call again.
  if (callId && !done && items.some((it, i) => i >= turnStart && it.kind === "card" && !it.card.running
    && (it.card.id === prepId || it.card.id === callId || it.card.call_id === callId))) {
    return items;
  }

  // Status-only / completed patch for a known call — never clobber a path
  // goal with the bare kind label ("read file"). Match the provisional prep
  // id OR a promoted durable card that carries the same call_id / id.
  if (callId && done) {
    let hit = false;
    const patched = items.map((it, i) => {
      if (i < turnStart || it.kind !== "card") return it;
      const card = it.card;
      const matchesPrep = card.id === prepId;
      const matchesPromoted =
        card.call_id === callId
        || card.id === callId;
      if (!matchesPrep && !matchesPromoted) return it;
      hit = true;
      const terminalResult =
        status === "failed"
          ? { ...(card.result || {}), error: "failed" }
          : status === "cancelled"
            ? { ...(card.result || {}), error: "cancelled", status: "interrupted" }
            : (card.result || (matchesPromoted ? { status: "complete" } : undefined));
      return {
        ...it,
        card: {
          ...card,
          running: false,
          call_id: card.call_id || callId,
          kind: (kind !== "tool_call" ? kind : card.kind) || kind,
          goal: goalRaw || card.goal || "",
          ...(terminalResult ? { result: terminalResult } : {}),
        },
      };
    });
    if (hit) {
      return patched.filter((it, i) => !(i >= turnStart && it.kind === "tool_prep"));
    }
  }

  const card = {
    id: prepId,
    goal: goalRaw,
    cwd: null as string | null,
    kind,
    ...(opts?.note ? { note: opts.note } : {}),
    // Stamp stable call identity on create so late completed/failed prep and
    // action_result can patch this row (or its promoted durable successor).
    ...(callId ? { call_id: callId } : {}),
    ...(status ? { native_tool: true as const } : {}),
    running: !done,
    open: false,
    ...(status === "failed" ? { result: { error: "failed" } } : {}),
  };

  // With a stable call id: keep prior Cursor tool rows; update matching id.
  if (callId) {
    let replaced = false;
    const next = items.map((it, i) => {
      if (i < turnStart) return it;
      if (it.kind === "tool_prep") return it; // drop below
      if (it.kind === "card" && it.card.id === prepId) {
        replaced = true;
        return {
          kind: "card" as const,
          card: {
            ...it.card,
            ...card,
            goal: goalRaw || it.card.goal || "",
            kind: kind !== "tool_call" ? kind : (it.card.kind || kind),
            running: card.running,
          },
        };
      }
      return it;
    }).filter((it, i) => !(i >= turnStart && it.kind === "tool_prep"));
    if (replaced) {
      return [
        ...next,
        { kind: "tool_prep" as const, name: kind },
      ];
    }
    return withToolPrepChrome(
      next,
      toolPrepInsertIndex(next, turnStart, status !== ""),
      { kind: "card" as const, card },
      kind,
    );
  }

  // Legacy string-only hint: only replace the matching prep id (kind[+goal]).
  // Never wipe unrelated provisional rows — that stole Read slots for Write.
  // Never fall back to kind-only / oldest-prep across unrelated rows.
  const goalKey = goalRaw ? `:${goalRaw}` : "";
  const legacyId = `tool-prep:${kind}${goalKey}`;
  const legacyCard = { ...card, id: goalRaw ? legacyId : prepId };
  let replaced = false;
  const next = items.map((it, i) => {
    if (i < turnStart) return it;
    if (it.kind === "tool_prep") return it;
    if (it.kind === "card" && typeof it.card.id === "string") {
      if (it.card.id === legacyCard.id || (!goalRaw && it.card.id === prepId)) {
        replaced = true;
        return {
          kind: "card" as const,
          card: {
            ...it.card,
            ...legacyCard,
            goal: goalRaw || it.card.goal || "",
            kind: kind !== "tool_call" ? kind : (it.card.kind || kind),
            running: legacyCard.running,
          },
        };
      }
    }
    return it;
  }).filter((it, i) => !(i >= turnStart && it.kind === "tool_prep"));
  if (replaced) {
    return [
      ...next,
      { kind: "tool_prep" as const, name: kind },
    ];
  }
  return withToolPrepChrome(
    next,
    toolPrepInsertIndex(next, turnStart, status !== ""),
    { kind: "card" as const, card: legacyCard },
    kind,
  );
}

/** Strip provisional tool-prep cards (and footer hints) before a real action_start. */
export function clearToolPrepPlaceholders(items: Item[]): Item[] {
  return items.filter((it) => {
    if (it.kind === "tool_prep") return false;
    if (
      it.kind === "card"
      && typeof it.card.id === "string"
      && it.card.id.startsWith("tool-prep:")
    ) {
      return false;
    }
    return true;
  });
}

/** Seal a single stream surface by provider stream_id (item-done barrier). */
export function sealStreamById(items: Item[], streamId: string): Item[] {
  const sid = (streamId || "").trim();
  if (!sid) return items;
  const next: Item[] = [];
  for (const it of items) {
    if (it.kind === "thinking" && it.stream_id === sid && it.streaming) {
      next.push(sealedThinking(it, Date.now()));
      continue;
    }
    if (
      it.kind === "msg"
      && it.msg.role === "assistant"
      && it.msg.stream_id === sid
      && it.msg.streaming
      && !it.msg.workerStream
    ) {
      if (isTrivialAssistantCrumb(it.msg.text || "")) continue;
      next.push({ kind: "msg", msg: { ...it.msg, streaming: false } });
      continue;
    }
    next.push(it);
  }
  return next;
}
