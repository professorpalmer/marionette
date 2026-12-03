/** The composer text that Edit replaced. Cancel and Revert give it back. */
export type PreEditDraft = { sessionId: string; text: string } | null;

/** While an edit is open the composer holds the old message, so the first stash stays. */
export function stashPreEditDraft(
  held: PreEditDraft,
  sessionId: string,
  composerText: string,
  editOpen: boolean,
): PreEditDraft {
  if (editOpen && held?.sessionId === sessionId) return held;
  return { sessionId, text: composerText };
}

export function restoredPreEditDraft(held: PreEditDraft, sessionId: string): string {
  return held?.sessionId === sessionId ? held.text : "";
}
