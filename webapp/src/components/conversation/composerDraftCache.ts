/**
 * Per-session composer draft cache (Cursor-style per-chat drafts).
 * Survives activeSessionId switches so mid-type text is restored on return.
 *
 * A draft of a session that is known to be not encrypted also goes to
 * localStorage, so it survives a reload and a restart of the app.
 * localStorage is plain text. A draft of an encrypted session, or of a session
 * that no session list named yet, stays in memory only.
 */

const STORE_KEY = "marionette.composerDrafts.v1";
const MAX_STORED_DRAFTS = 100;
const MAX_STORED_CHARS = 100_000;

type StoredDrafts = Record<string, { text: string; at: number }>;

const composerDraftBySessionId = new Map<string, string>();
const plainSessionIds = new Set<string>();

function readStore(): StoredDrafts {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const drafts: StoredDrafts = {};
    for (const [id, entry] of Object.entries(parsed)) {
      if (entry && typeof entry.text === "string" && typeof entry.at === "number") {
        drafts[id] = { text: entry.text, at: entry.at };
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

function store(sessionId: string, draft: string) {
  const drafts = readStore();
  const keep = draft.trim().length > 0 && draft.length <= MAX_STORED_CHARS;
  if (!keep && !(sessionId in drafts)) return;
  if (keep) drafts[sessionId] = { text: draft, at: Date.now() };
  else delete drafts[sessionId];
  writeStore(drafts);
}

/** Test helper: drop all draft entries. */
export function clearComposerDraftCache() {
  composerDraftBySessionId.clear();
  plainSessionIds.clear();
  try {
    localStorage.removeItem(STORE_KEY);
  } catch {
    // No storage to clear.
  }
}

/** Test helper: drop the memory copy only, as a reload does. */
export function forgetComposerDraftMemory() {
  composerDraftBySessionId.clear();
  plainSessionIds.clear();
}

/** Read cached draft for a session (undefined on miss). */
export function peekComposerDraft(sessionId: string): string | undefined {
  return composerDraftBySessionId.get(sessionId) ?? readStore()[sessionId]?.text;
}

/** Seed or overwrite the draft for a session. */
export function writeComposerDraft(sessionId: string, draft: string) {
  composerDraftBySessionId.set(sessionId, draft);
  if (plainSessionIds.has(sessionId)) store(sessionId, draft);
}

/** A deleted session has no draft. */
export function dropComposerDraft(sessionId: string) {
  composerDraftBySessionId.delete(sessionId);
  plainSessionIds.delete(sessionId);
  store(sessionId, "");
}

/**
 * Session rows from the server say which sessions are encrypted. Only a row
 * that is not encrypted lets its draft go to localStorage.
 */
export function noteSessionSeals(rows: readonly { id: string; sealed?: boolean }[]) {
  for (const row of rows) {
    if (row.sealed) {
      plainSessionIds.delete(row.id);
      store(row.id, "");
    } else if (!plainSessionIds.has(row.id)) {
      plainSessionIds.add(row.id);
      const typed = composerDraftBySessionId.get(row.id);
      if (typed !== undefined) store(row.id, typed);
    }
  }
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
