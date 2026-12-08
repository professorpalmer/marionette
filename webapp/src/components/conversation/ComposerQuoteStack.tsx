/**
 * The quote items of the composer, directly above the input: one row for each
 * quote with its reply, in the order made. A row shows the quote on one line
 * and says if the quote has a reply. A press on the row opens its reply for a
 * change, and one reply is open at a time. A send puts each quote into the
 * message as a blockquote with its reply below it. The typed text of the
 * composer comes after the items.
 */
import { useEffect, useId, useRef, useState, useSyncExternalStore, type KeyboardEvent, type RefObject } from "react";
import { Reply, X } from "lucide-react";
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

/** Where the focus goes when the reply closes: the message input after Enter, the row after Escape. */
type ReplyEnd = "input" | "row";

function ReplyField({
  id,
  sessionId,
  item,
  onDone,
}: {
  id: string;
  sessionId: string;
  item: ComposerQuote;
  onDone: (end: ReplyEnd) => void;
}) {
  const fieldRef = useRef<HTMLTextAreaElement | null>(null);
  useAutoHeight(fieldRef, item.reply);
  // The field is on screen only after a press on its row: it takes the focus.
  useEffect(() => {
    const field = fieldRef.current;
    if (!field) return;
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
    field.scrollIntoView?.({ block: "nearest" });
  }, []);
  /** Shift and Enter makes a new line. An input method composition owns its Enter and its Escape. */
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    const enter = event.key === "Enter" && !event.shiftKey;
    if (!enter && event.key !== "Escape") return;
    event.preventDefault();
    onDone(enter ? "input" : "row");
  };
  return (
    <textarea
      ref={fieldRef}
      id={id}
      value={item.reply}
      rows={1}
      aria-label="Reply to the quote"
      placeholder="Add a reply"
      onChange={(event) => setComposerQuoteReply(sessionId, item.id, event.target.value)}
      onKeyDown={onKeyDown}
      className="max-h-24 w-full resize-none overflow-y-auto bg-transparent pb-1.5 pl-8 pr-2 text-ui-13 text-txt placeholder:text-faint focus:outline-none"
    />
  );
}

function QuoteRow({
  sessionId,
  item,
  open,
  onToggle,
  onDone,
  onRemove,
}: {
  sessionId: string;
  item: ComposerQuote;
  open: boolean;
  onToggle: () => void;
  onDone: (end: ReplyEnd) => void;
  onRemove: () => void;
}) {
  const replyId = useId();
  const preview = quotePreview(item.quote);
  const replied = item.reply.trim().length > 0;
  return (
    <li data-testid="composer-quote" className="min-w-0 rounded-lg border border-edge bg-panel/50">
      <div className="flex min-w-0 items-center">
        <button
          type="button"
          data-quote-row={item.id}
          aria-expanded={open}
          aria-controls={open ? replyId : undefined}
          onClick={onToggle}
          className="flex h-8 min-w-0 flex-1 items-center gap-2 rounded-l-lg pl-2.5 pr-1 text-left select-none hover:bg-panel2/60 focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        >
          <Reply size={14} aria-hidden className="shrink-0 text-faint" />
          <span className="flex min-w-0 text-ui-12 text-muted">
            <span aria-hidden>&ldquo;</span>
            <span data-testid="composer-quote-text" title={item.quote} className="min-w-0 truncate">{preview}</span>
            <span aria-hidden>&rdquo;</span>
          </span>
          <span
            data-testid="composer-quote-pill"
            title={replied ? item.reply : "Add a reply"}
            className={`shrink-0 rounded-full border border-edge px-1.5 py-px text-ui-10.5 ${replied ? "text-muted" : "text-faint"}`}
          >
            {replied ? "With reply" : "No reply"}
          </span>
        </button>
        <button
          type="button"
          aria-label={`Remove the quote: ${preview}`}
          title="Remove the quote"
          onClick={onRemove}
          className="mx-1 flex h-6 w-6 shrink-0 items-center justify-center rounded text-faint hover:bg-panel2 hover:text-txt focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        >
          <X size={13} aria-hidden />
        </button>
      </div>
      {open ? <ReplyField id={replyId} sessionId={sessionId} item={item} onDone={onDone} /> : null}
    </li>
  );
}

export default function ComposerQuoteStack({
  sessionId,
  inputRef,
}: {
  sessionId: string;
  /** The message input: it gets the focus after Enter in a reply and after the last item goes. */
  inputRef: RefObject<HTMLTextAreaElement | null>;
}) {
  const quotes = useComposerQuotes(sessionId);
  const [openId, setOpenId] = useState<string | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);
  // A new item goes in last. The list shows a limited number of rows, so it scrolls to the new one.
  // While a reply is open in a row, the list does not move: the open reply stays where it is.
  // `openId` can name an item that is gone, so the open item must be in the list.
  const count = quotes.length;
  const replyOpen = quotes.some((item) => item.id === openId);
  const shown = useRef(count);
  useEffect(() => {
    const list = listRef.current;
    if (list && count > shown.current && !replyOpen) list.scrollTop = list.scrollHeight;
    shown.current = count;
  }, [count, replyOpen]);
  if (count === 0) return null;

  const rowButton = (id: string) => listRef.current?.querySelector<HTMLButtonElement>(`[data-quote-row="${id}"]`);
  const done = (item: ComposerQuote, end: ReplyEnd) => {
    setOpenId(null);
    (end === "input" ? inputRef.current : rowButton(item.id))?.focus();
  };
  /** The focus goes to the row that takes the place of the removed one, else to the message input. */
  const remove = (index: number) => {
    const next = quotes[index + 1] ?? quotes[index - 1];
    dropComposerQuotes(sessionId, [quotes[index]]);
    (next ? rowButton(next.id) : inputRef.current)?.focus();
  };

  return (
    <ul ref={listRef} aria-label="Quotes" className="flex max-h-60 flex-col gap-1.5 overflow-y-auto px-2 pt-2">
      {quotes.map((item, index) => (
        <QuoteRow
          key={item.id}
          sessionId={sessionId}
          item={item}
          open={openId === item.id}
          onToggle={() => setOpenId(openId === item.id ? null : item.id)}
          onDone={(end) => done(item, end)}
          onRemove={() => remove(index)}
        />
      ))}
    </ul>
  );
}
