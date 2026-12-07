/**
 * The quote chips of the composer: one row for each quote, in the order of the
 * clicks, directly above the input. A send puts each quote into the message
 * as a blockquote, and the typed text is the reply.
 */
import { useSyncExternalStore } from "react";
import { Reply, X } from "lucide-react";
import { quotePreview } from "../../lib/quoteText";
import { dropComposerQuotes, peekComposerQuotes, subscribeComposerQuotes } from "./composerDraftCache";

export function useComposerQuotes(sessionId: string): readonly string[] {
  return useSyncExternalStore(subscribeComposerQuotes, () => peekComposerQuotes(sessionId));
}

export default function ComposerQuoteStack({ sessionId }: { sessionId: string }) {
  const quotes = useComposerQuotes(sessionId);
  if (quotes.length === 0) return null;
  return (
    <ul aria-label="Quotes" className="flex flex-col gap-1.5 px-2 pt-2">
      {quotes.map((quote) => (
        <li
          key={quote}
          data-testid="composer-quote"
          title={quote}
          className="flex h-8 min-w-0 items-center gap-2 rounded-lg border border-edge bg-panel/50 pl-2.5 pr-1 text-ui-12 text-muted select-none"
        >
          <Reply size={13} className="shrink-0 text-faint" aria-hidden />
          <span className="flex min-w-0 flex-1">
            <span aria-hidden>"</span>
            <span className="truncate">{quotePreview(quote)}</span>
            <span aria-hidden>"</span>
          </span>
          <span className="shrink-0 rounded border border-edge px-1.5 py-px text-ui-10 text-faint">With reply</span>
          <button
            type="button"
            aria-label="Remove quote"
            title="Remove quote"
            onClick={() => dropComposerQuotes(sessionId, [quote])}
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded text-faint hover:bg-panel2 hover:text-txt focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
          >
            <X size={13} />
          </button>
        </li>
      ))}
    </ul>
  );
}
