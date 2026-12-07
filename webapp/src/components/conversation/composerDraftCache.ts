/**
 * Per-session composer draft cache (Cursor-style per-chat drafts).
 * Survives activeSessionId switches so mid-type text is restored on return.
 *
 * A draft of a session that is known to be not encrypted also goes to
 * localStorage, so it survives a reload and a restart of the app.
 * localStorage is plain text. A draft of an encrypted session, or of a session
 * that no session list named yet, stays in memory only.
 *
 * A draft is the typed text and the quote chips. The typed text lives in
 * React state and comes here on a switch or a pause. The quotes live here,
 * so a session switch needs no code for them.
 */

const STORE_KEY = "marionette.composerDrafts.v1";
const MAX_STORED_DRAFTS = 100;
const MAX_STORED_CHARS = 100_000;

type StoredDraft = { text: string; at: number; quotes?: string[] };
type StoredDrafts = Record<string, StoredDraft>;

const NO_QUOTES: readonly string[] = [];

const composerDraftBySessionId = new Map<string, string>();
const composerQuotesBySessionId = new Map<string, readonly string[]>();
const quoteListeners = new Set<() => void>();
const plainSessionIds = new Set<string>();

function readStore(): StoredDrafts {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const drafts: StoredDrafts = {};
    for (const [id, entry] of Object.entries(parsed)) {
      if (entry && typeof entry.text === "string" && typeof entry.at === "number") {
        const quotes: unknown = entry.quotes;
        drafts[id] = Array.isArray(quotes) && quotes.length > 0 && quotes.every((quote) => typeof quote === "string")
          ? { text: entry.text, at: entry.at, quotes }
          : { text: entry.text, at: entry.at };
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
  const quotes = composerQuotesBySessionId.get(sessionId) ?? held?.quotes ?? NO_QUOTES;
  const size = quotes.reduce((sum, quote) => sum + quote.length, text.length);
  const keep = (text.trim().length > 0 || quotes.length > 0) && size <= MAX_STORED_CHARS;
  if (!keep && !held) return;
  if (keep) drafts[sessionId] = quotes.length > 0 ? { text, at: Date.now(), quotes: [...quotes] } : { text, at: Date.now() };
  else delete drafts[sessionId];
  writeStore(drafts);
}

function unstore(sessionId: string) {
  const drafts = readStore();
  if (!(sessionId in drafts)) return;
  delete drafts[sessionId];
  writeStore(drafts);
}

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
  composerDraftBySessionId.clear();
  composerQuotesBySessionId.clear();
  plainSessionIds.clear();
  quotesChanged();
}

/** Read cached draft for a session (undefined on miss). */
export function peekComposerDraft(sessionId: string): string | undefined {
  return composerDraftBySessionId.get(sessionId) ?? readStore()[sessionId]?.text;
}

/** Seed or overwrite the draft for a session. */
export function writeComposerDraft(sessionId: string, draft: string) {
  composerDraftBySessionId.set(sessionId, draft);
  if (plainSessionIds.has(sessionId)) store(sessionId);
}

/** A deleted session has no draft. */
export function dropComposerDraft(sessionId: string) {
  composerDraftBySessionId.delete(sessionId);
  composerQuotesBySessionId.set(sessionId, NO_QUOTES);
  plainSessionIds.delete(sessionId);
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
 * The quote chips of a session, in the order of the clicks. The same array
 * comes back until the quotes change, so it can be a store snapshot.
 */
export function peekComposerQuotes(sessionId: string): readonly string[] {
  const key = quoteKey(sessionId);
  const held = composerQuotesBySessionId.get(key);
  if (held) return held;
  const stored = readStore()[key]?.quotes ?? NO_QUOTES;
  composerQuotesBySessionId.set(key, stored);
  return stored;
}

function writeComposerQuotes(sessionId: string, quotes: readonly string[]) {
  const key = quoteKey(sessionId);
  composerQuotesBySessionId.set(key, quotes.length > 0 ? quotes : NO_QUOTES);
  if (plainSessionIds.has(key)) store(key);
  quotesChanged();
}

/** Add a quote after the others. Blank text and a quote already there do nothing. */
export function addComposerQuote(sessionId: string, quote: string) {
  const text = quote.trim();
  const quotes = peekComposerQuotes(sessionId);
  if (!text || quotes.includes(text)) return;
  writeComposerQuotes(sessionId, [...quotes, text]);
}

/** Remove quotes: one chip that was closed, or the quotes that a send carried. */
export function dropComposerQuotes(sessionId: string, gone: readonly string[]) {
  const quotes = peekComposerQuotes(sessionId);
  const left = quotes.filter((quote) => !gone.includes(quote));
  if (left.length !== quotes.length) writeComposerQuotes(sessionId, left);
}

export function clearComposerQuotes(sessionId: string) {
  if (peekComposerQuotes(sessionId).length > 0) writeComposerQuotes(sessionId, NO_QUOTES);
}

/** Put a whole chip list in place: the chips that an edit set aside come back this way. */
export function setComposerQuotes(sessionId: string, quotes: readonly string[]) {
  const held = peekComposerQuotes(sessionId);
  if (held.length === quotes.length && held.every((quote, n) => quote === quotes[n])) return;
  writeComposerQuotes(sessionId, quotes);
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
