/**
 * Per-session composer draft cache (Cursor-style per-chat drafts).
 * Survives activeSessionId switches so mid-type text is restored on return.
 *
 * A draft of a session that is known to be not encrypted also goes to
 * localStorage, so it survives a reload and a restart of the app.
 * localStorage is plain text. A draft of an encrypted session goes to the
 * backend, which keeps it encrypted (`harness/sealed_drafts.py`). A draft of a
 * session that no session list named yet stays in memory only.
 *
 * A draft is the typed text and the quote items. A quote item is a quote from
 * the transcript with the reply that belongs to it. The typed text lives in
 * React state and comes here on a switch or a pause. The quote items live
 * here, so a session switch needs no code for them.
 */
import { normalQuoteItem, type QuoteItem } from "../../lib/quotedInput";
import { hasSecretShape } from "../../lib/secretShape";

const STORE_KEY = "marionette.composerDrafts.v1";
const MAX_STORED_DRAFTS = 100;
const MAX_STORED_CHARS = 100_000;

const REPLY_STORE_DELAY_MS = 300;

/** A quote item of the composer. The id is for this page only: it is not stored. */
export type ComposerQuote = QuoteItem & { id: string };

type StoredDraft = { text: string; at: number; quotes: readonly QuoteItem[] };
type StoredDrafts = Record<string, StoredDraft>;

const NO_QUOTES: readonly ComposerQuote[] = [];

const composerDraftBySessionId = new Map<string, string>();
const composerQuotesBySessionId = new Map<string, readonly ComposerQuote[]>();
const replyStoreTimers = new Map<string, ReturnType<typeof setTimeout>>();
let nextQuoteId = 1;

/**
 * A stored quote. v0.9.703 stored each quote chip as a string: it is an item
 * with no reply.
 */
function storedQuote(value: unknown): QuoteItem | null {
  if (typeof value === "string") return normalQuoteItem(value, "");
  if (!value || typeof value !== "object") return null;
  const quote: unknown = "quote" in value ? value.quote : undefined;
  const reply: unknown = "reply" in value ? value.reply : undefined;
  if (typeof quote !== "string") return null;
  return normalQuoteItem(quote, typeof reply === "string" ? reply : "");
}

function withId(item: QuoteItem): ComposerQuote {
  nextQuoteId += 1;
  return { id: `q${nextQuoteId}`, quote: item.quote, reply: item.reply };
}
const quoteListeners = new Set<() => void>();
const plainSessionIds = new Set<string>();

type DraftBody = { text: string; quotes: readonly QuoteItem[] };
type SealedDraftSaver = (sessionId: string, draft: DraftBody | null) => void;
const sealedSessionIds = new Set<string>();
/** What the backend holds for each encrypted session, as JSON. */
const sealedSaved = new Map<string, string>();
/** Null until the kept drafts came: an empty composer must not delete one before that. */
let saveSealedDraft: SealedDraftSaver | null = null;

function readStore(): StoredDrafts {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const drafts: StoredDrafts = {};
    for (const [id, entry] of Object.entries(parsed)) {
      if (entry && typeof entry.text === "string" && typeof entry.at === "number") {
        const held: unknown = entry.quotes;
        const quotes = Array.isArray(held)
          ? held.map(storedQuote).filter((quote): quote is QuoteItem => quote !== null)
          : [];
        drafts[id] = { text: entry.text, at: entry.at, quotes };
      }
    }
    return drafts;
  } catch {
    return {};
  }
}

function writeStore(drafts: StoredDrafts) {
  const newest = Object.entries(drafts)
    .sort((a, b) => b[1].at - a[1].at)
    .slice(0, MAX_STORED_DRAFTS);
  try {
    if (newest.length === 0) localStorage.removeItem(STORE_KEY);
    else localStorage.setItem(STORE_KEY, JSON.stringify(Object.fromEntries(newest)));
  } catch {
    // Storage is full or off. The draft stays in memory.
  }
}

/** Write the draft of a session as memory has it. An empty draft has no entry. */
function store(sessionId: string) {
  const drafts = readStore();
  const held = drafts[sessionId];
  const text = composerDraftBySessionId.get(sessionId) ?? held?.text ?? "";
  const quotes: readonly QuoteItem[] = composerQuotesBySessionId.get(sessionId) ?? held?.quotes ?? [];
  const size = quotes.reduce((sum, item) => sum + item.quote.length + item.reply.length, text.length);
  // A pasted key stays in memory only: localStorage is plain text on disk.
  const secret = hasSecretShape(text) || quotes.some((item) => hasSecretShape(item.quote) || hasSecretShape(item.reply));
  const keep = (text.trim().length > 0 || quotes.length > 0) && size <= MAX_STORED_CHARS && !secret;
  if (!keep && !held) return;
  if (keep) drafts[sessionId] = { text, at: Date.now(), quotes: quotes.map(({ quote, reply }) => ({ quote, reply })) };
  else delete drafts[sessionId];
  writeStore(drafts);
}

/** The draft of an encrypted session goes to the backend when it changed. */
function storeSealed(sessionId: string) {
  if (!saveSealedDraft) return;
  const text = composerDraftBySessionId.get(sessionId) ?? "";
  const quotes = (composerQuotesBySessionId.get(sessionId) ?? []).map(({ quote, reply }) => ({ quote, reply }));
  const size = quotes.reduce((sum, item) => sum + item.quote.length + item.reply.length, text.length);
  const draft = (text.trim() || quotes.length > 0) && size <= MAX_STORED_CHARS ? { text, quotes } : null;
  const body = draft ? JSON.stringify(draft) : "";
  if (body === (sealedSaved.get(sessionId) ?? "")) return;
  sealedSaved.set(sessionId, body);
  saveSealedDraft(sessionId, draft);
}

/** Keep the draft where drafts of this kind of session go. */
function persist(sessionId: string) {
  if (plainSessionIds.has(sessionId)) store(sessionId);
  else if (sealedSessionIds.has(sessionId)) storeSealed(sessionId);
}

/** The kept drafts of the encrypted sessions, at the start. A draft typed since then stays. */
export function takeSealedDrafts(drafts: Record<string, unknown>, save: SealedDraftSaver) {
  saveSealedDraft = save;
  for (const [id, value] of Object.entries(drafts)) {
    if (!value || typeof value !== "object") continue;
    const text = "text" in value && typeof value.text === "string" ? value.text : "";
    const held: unknown = "quotes" in value ? value.quotes : undefined;
    const quotes = Array.isArray(held) ? held.map(storedQuote).filter((quote): quote is QuoteItem => quote !== null) : [];
    plainSessionIds.delete(id);
    sealedSessionIds.add(id);
    sealedSaved.set(id, JSON.stringify({ text, quotes }));
    if (composerDraftBySessionId.get(id)?.trim() || composerQuotesBySessionId.get(id)?.length) continue;
    composerDraftBySessionId.set(id, text);
    composerQuotesBySessionId.set(id, quotes.length > 0 ? quotes.map(withId) : NO_QUOTES);
  }
  for (const id of sealedSessionIds) storeSealed(id);
  quotesChanged();
}

function unstore(sessionId: string) {
  cancelReplyStore(sessionId);
  const drafts = readStore();
  if (!(sessionId in drafts)) return;
  delete drafts[sessionId];
  writeStore(drafts);
}

function cancelReplyStore(key: string) {
  const timer = replyStoreTimers.get(key);
  if (timer !== undefined) clearTimeout(timer);
  replyStoreTimers.delete(key);
}

/** Write each reply that waits for its pause. A page that goes away calls this. */
export function flushComposerQuoteStore() {
  for (const key of Array.from(replyStoreTimers.keys())) {
    cancelReplyStore(key);
    persist(key);
  }
}

if (typeof window !== "undefined") window.addEventListener("pagehide", flushComposerQuoteStore);

function quotesChanged() {
  for (const listener of quoteListeners) listener();
}

/** Test helper: drop all draft entries. */
export function clearComposerDraftCache() {
  forgetComposerDraftMemory();
  try {
    localStorage.removeItem(STORE_KEY);
  } catch {
    // No storage to clear.
  }
}

/** Test helper: drop the memory copy only, as a reload does. */
export function forgetComposerDraftMemory() {
  for (const key of Array.from(replyStoreTimers.keys())) cancelReplyStore(key);
  composerDraftBySessionId.clear();
  composerQuotesBySessionId.clear();
  plainSessionIds.clear();
  sealedSessionIds.clear();
  sealedSaved.clear();
  saveSealedDraft = null;
  quotesChanged();
}

/** Read cached draft for a session (undefined on miss). */
export function peekComposerDraft(sessionId: string): string | undefined {
  return composerDraftBySessionId.get(sessionId) ?? readStore()[sessionId]?.text;
}

/** Seed or overwrite the draft for a session. */
export function writeComposerDraft(sessionId: string, draft: string) {
  composerDraftBySessionId.set(sessionId, draft);
  persist(sessionId);
}

/** A deleted session has no draft. */
export function dropComposerDraft(sessionId: string) {
  composerDraftBySessionId.delete(sessionId);
  composerQuotesBySessionId.set(sessionId, NO_QUOTES);
  plainSessionIds.delete(sessionId);
  sealedSessionIds.delete(sessionId);
  sealedSaved.delete(sessionId);
  unstore(sessionId);
  quotesChanged();
}

/**
 * Session rows from the server say which sessions are encrypted. Only a row
 * that is not encrypted lets its draft go to localStorage.
 */
export function noteSessionSeals(rows: readonly { id: string; sealed?: boolean }[]) {
  for (const row of rows) {
    if (row.sealed) {
      plainSessionIds.delete(row.id);
      unstore(row.id);
      if (sealedSessionIds.has(row.id)) continue;
      sealedSessionIds.add(row.id);
      if (composerDraftBySessionId.has(row.id) || composerQuotesBySessionId.get(row.id)?.length) storeSealed(row.id);
    } else if (!plainSessionIds.has(row.id)) {
      plainSessionIds.add(row.id);
      if (composerDraftBySessionId.has(row.id) || composerQuotesBySessionId.get(row.id)?.length) store(row.id);
    }
  }
}

/** A composer with no session yet keeps its quotes under one key. */
function quoteKey(sessionId: string): string {
  return sessionId || "_draft";
}

/**
 * The quote items of a session, in the order made. The same array comes back
 * until the items change, so it can be a store snapshot.
 */
export function peekComposerQuotes(sessionId: string): readonly ComposerQuote[] {
  const key = quoteKey(sessionId);
  const held = composerQuotesBySessionId.get(key);
  if (held) return held;
  const stored = readStore()[key]?.quotes;
  const quotes = stored?.length ? stored.map(withId) : NO_QUOTES;
  composerQuotesBySessionId.set(key, quotes);
  return quotes;
}

function writeComposerQuotes(sessionId: string, quotes: readonly ComposerQuote[], soon = false) {
  const key = quoteKey(sessionId);
  composerQuotesBySessionId.set(key, quotes.length > 0 ? quotes : NO_QUOTES);
  cancelReplyStore(key);
  if (soon) {
    replyStoreTimers.set(key, setTimeout(() => {
      replyStoreTimers.delete(key);
      persist(key);
    }, REPLY_STORE_DELAY_MS));
  } else {
    persist(key);
  }
  quotesChanged();
}

/**
 * Add a quote with its reply after the other items. A blank quote, and an item
 * with the same quote and the same reply, do nothing.
 */
export function addComposerQuote(sessionId: string, quote: string, reply: string) {
  const item = normalQuoteItem(quote, reply);
  const quotes = peekComposerQuotes(sessionId);
  if (!item || quotes.some((held) => held.quote === item.quote && held.reply.trim() === item.reply.trim())) return;
  writeComposerQuotes(sessionId, [...quotes, withId(item)]);
}

/** The reply of one item changed in the composer. The store gets it after a pause. */
export function setComposerQuoteReply(sessionId: string, id: string, reply: string) {
  const quotes = peekComposerQuotes(sessionId);
  if (!quotes.some((item) => item.id === id && item.reply !== reply)) return;
  writeComposerQuotes(sessionId, quotes.map((item) => (item.id === id ? { ...item, reply } : item)), true);
}

/**
 * Remove items: one that was closed, or the items that a send carried. An item
 * whose reply changed after the send took it stays, as changed typed text does.
 */
export function dropComposerQuotes(sessionId: string, gone: readonly ComposerQuote[]) {
  const quotes = peekComposerQuotes(sessionId);
  const left = quotes.filter((item) => !gone.some((sent) => sent.id === item.id && sent.reply === item.reply));
  if (left.length !== quotes.length) writeComposerQuotes(sessionId, left);
}

export function clearComposerQuotes(sessionId: string) {
  if (peekComposerQuotes(sessionId).length > 0) writeComposerQuotes(sessionId, NO_QUOTES);
}

/** Put a whole item list in place: the items that an edit set aside come back this way. */
export function setComposerQuotes(sessionId: string, quotes: readonly ComposerQuote[]) {
  const held = peekComposerQuotes(sessionId);
  const same = held.length === quotes.length
    && held.every((item, n) => item.id === quotes[n].id && item.reply === quotes[n].reply && item.quote === quotes[n].quote);
  if (!same) writeComposerQuotes(sessionId, quotes);
}

/**
 * Replace the items with the items of a sent message that an edit opens. The
 * new items come back, each with its id.
 */
export function loadComposerQuotes(sessionId: string, items: readonly QuoteItem[]): readonly ComposerQuote[] {
  const quotes = items.map(withId);
  writeComposerQuotes(sessionId, quotes);
  return quotes;
}

export function subscribeComposerQuotes(listener: () => void): () => void {
  quoteListeners.add(listener);
  return () => {
    quoteListeners.delete(listener);
  };
}

/**
 * Cache the outgoing session's draft and restore the incoming session's.
 * Empty / missing cache → empty composer (never leave A's text painted on B).
 */
export function resolveComposerDraftOnSwitch(opts: {
  prevId: string | null;
  nextId: string | null;
  currentDraft: string;
}): string {
  if (opts.prevId && opts.prevId !== opts.nextId) {
    writeComposerDraft(opts.prevId, opts.currentDraft);
  }
  if (!opts.nextId) return "";
  return peekComposerDraft(opts.nextId) ?? "";
}
