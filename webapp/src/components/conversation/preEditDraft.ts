import { composeQuotedMessage, quoteItemsOf, type QuoteItem } from "../../lib/quoteText";
import type { ComposerQuote } from "./composerDraftCache";

/**
 * The unsent draft that Edit replaced: the composer text and its quote items.
 * Cancel and Revert give it back. `loaded` has the ids of the items that Edit
 * put into the composer from the old message: they are not part of the draft.
 */
export type PreEditDraft = {
  sessionId: string;
  text: string;
  quotes: readonly ComposerQuote[];
  loaded: readonly string[];
} | null;

/** The items of the composer that the user made: not set aside before, and not from the old message. */
function madeInEdit(held: NonNullable<PreEditDraft>, current: readonly ComposerQuote[]): ComposerQuote[] {
  return current.filter((item) => !held.loaded.includes(item.id) && !held.quotes.some((kept) => kept.id === item.id));
}

/**
 * While an edit is open the composer holds the old message, so the first
 * stashed text stays. The items made while that edit was open join the stash.
 */
export function stashPreEditDraft(
  held: PreEditDraft,
  sessionId: string,
  composerText: string,
  composerQuotes: readonly ComposerQuote[],
  editOpen: boolean,
): NonNullable<PreEditDraft> {
  if (editOpen && held?.sessionId === sessionId) {
    return { ...held, quotes: [...held.quotes, ...madeInEdit(held, composerQuotes)], loaded: [] };
  }
  return { sessionId, text: composerText, quotes: composerQuotes, loaded: [] };
}

export function restoredPreEditDraft(held: PreEditDraft, sessionId: string): string {
  return held?.sessionId === sessionId ? held.text : "";
}

/**
 * The items after an edit ends with no send: the stashed ones, then each item
 * made while the edit was open. The items of the old message go away.
 */
export function restoredPreEditQuotes(
  held: PreEditDraft,
  sessionId: string,
  current: readonly ComposerQuote[],
): readonly ComposerQuote[] {
  if (held?.sessionId !== sessionId) return current;
  return [...held.quotes, ...madeInEdit(held, current)];
}

/**
 * The composer content of a sent message that an edit opens: its quote items
 * and its text. Null for a message with no layout mark. Null also when the
 * model text is not the literal text (a terminal selection went in): then the
 * edit opens the model text as typed text, and no content is lost.
 */
export function sentComposerContent(
  literal: string | undefined,
  modelText: string,
): { items: QuoteItem[]; text: string } | null {
  const sent = literal ? quoteItemsOf(literal) : null;
  if (!sent || composeQuotedMessage(sent.items, sent.text).trim() !== modelText.trim()) return null;
  return sent;
}
