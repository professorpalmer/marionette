/**
 * The quote items of the composer: one unit for each quote with its reply, in
 * the order made, directly above the input. The reply can be changed and the
 * item can be removed before the send. A send puts each quote into the message
 * as a blockquote with its reply below it. The typed text of the composer
 * comes after the items.
 */
import { useRef, useSyncExternalStore, type KeyboardEvent } from "react";
import { X } from "lucide-react";
import { quotePreview } from "../../lib/quoteText";
import {
  dropComposerQuotes,
  peekComposerQuotes,
  setComposerQuoteReply,
  subscribeComposerQuotes,
  type ComposerQuote,
} from "./composerDraftCache";
import { useAutoHeight } from "./useAutoHeight";

export function useComposerQuotes(sessionId: string): readonly ComposerQuote[] {
  return useSyncExternalStore(subscribeComposerQuotes, () => peekComposerQuotes(sessionId));
}

function QuoteItemRow({ sessionId, item }: { sessionId: string; item: ComposerQuote }) {
  const replyRef = useRef<HTMLTextAreaElement | null>(null);
  useAutoHeight(replyRef, item.reply);
  /** Enter and Escape go back to the message input. Shift and Enter makes a new line. */
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    const done = event.key === "Escape" || (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing);
    if (!done) return;
    event.preventDefault();
    event.currentTarget.closest(".chat-column")?.querySelector<HTMLTextAreaElement>("textarea[aria-label='Message']")?.focus();
  };
  return (
    <li
      data-testid="composer-quote"
      className="flex min-w-0 items-start gap-1 rounded-lg border border-edge bg-panel/50 py-1.5 pl-2.5 pr-1"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p
          data-testid="composer-quote-text"
          title={item.quote}
          className="truncate border-l-2 border-edge2 pl-2 text-ui-12 text-muted select-none"
        >
          {quotePreview(item.quote)}
        </p>
        <textarea
          ref={replyRef}
          value={item.reply}
          rows={1}
          aria-label="Reply to the quote"
          placeholder="Add a reply"
          onChange={(event) => setComposerQuoteReply(sessionId, item.id, event.target.value)}
          onKeyDown={onKeyDown}
          className="max-h-24 w-full resize-none overflow-y-auto bg-transparent text-ui-13 text-txt placeholder:text-faint focus:outline-none"
        />
      </div>
      <button
        type="button"
        aria-label="Remove quote"
        title="Remove quote"
        onClick={() => dropComposerQuotes(sessionId, [item])}
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded text-faint hover:bg-panel2 hover:text-txt focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
      >
        <X size={13} />
      </button>
    </li>
  );
}

export default function ComposerQuoteStack({ sessionId }: { sessionId: string }) {
  const quotes = useComposerQuotes(sessionId);
  if (quotes.length === 0) return null;
  return (
    <ul aria-label="Quotes" className="flex max-h-60 flex-col gap-1.5 overflow-y-auto px-2 pt-2">
      {quotes.map((item) => <QuoteItemRow key={item.id} sessionId={sessionId} item={item} />)}
    </ul>
  );
}
