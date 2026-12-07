/** The unsent draft that Edit replaced: the composer text and its quote chips. Cancel and Revert give it back. */
export type PreEditDraft = { sessionId: string; text: string; quotes: readonly string[] } | null;

/** While an edit is open the composer holds the old message, so the first stash stays. */
export function stashPreEditDraft(
  held: PreEditDraft,
  sessionId: string,
  composerText: string,
  composerQuotes: readonly string[],
  editOpen: boolean,
): PreEditDraft {
  if (editOpen && held?.sessionId === sessionId) return held;
  return { sessionId, text: composerText, quotes: composerQuotes };
}

export function restoredPreEditDraft(held: PreEditDraft, sessionId: string): string {
  return held?.sessionId === sessionId ? held.text : "";
}

/** The chips after an edit ends with no send: the stashed ones, then each chip made while the edit was open. */
export function restoredPreEditQuotes(
  held: PreEditDraft,
  sessionId: string,
  current: readonly string[],
): readonly string[] {
  if (held?.sessionId !== sessionId) return current;
  return [...held.quotes, ...current.filter((quote) => !held.quotes.includes(quote))];
}
