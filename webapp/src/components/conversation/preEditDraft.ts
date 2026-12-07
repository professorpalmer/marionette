import { composeQuotedMessage, parseQuotedLiteral, type QuotedInput } from "../../lib/quotedInput";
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
 * and its typed text. The items come from the literal text. The typed text
 * comes from the model text, which can have a terminal selection that the
 * literal text does not have. Null for a message with no quote item, and for
 * a model text that does not start with the items: then the edit opens the
 * model text as typed text.
 */
export function sentComposerContent(literal: string | undefined, modelText: string): QuotedInput | null {
  if (!literal) return null;
  const { items } = parseQuotedLiteral(literal);
  if (items.length === 0) return null;
  const quoted = composeQuotedMessage({ items, text: "" });
  const sent = modelText.trim();
  if (sent === quoted) return { items, text: "" };
  return sent.startsWith(`${quoted}\n\n`) ? { items, text: sent.slice(quoted.length + 2) } : null;
}
