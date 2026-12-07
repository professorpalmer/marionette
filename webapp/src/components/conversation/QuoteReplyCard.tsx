/**
 * Highlight and quote: text selected in one message of the transcript opens a
 * small card at the selection. The card shows the quote and has an input for
 * the reply. Enter puts the quote and its reply into the composer as one item.
 *
 * The card opens after the mouse button is up. Escape or a press elsewhere
 * closes it with no item.
 */
import { useEffect, useMemo, useRef, useState, type ClipboardEvent, type KeyboardEvent, type RefObject } from "react";
import { CornerDownLeft } from "lucide-react";
import { quotableRange, quotePreview, rangeSelectedText, rangeToQuoteText } from "../../lib/quoteText";
import { FloatingBar, type FloatingBarClose } from "../ui/overlay";
import { addComposerQuote } from "./composerDraftCache";
import { useAutoHeight } from "./useAutoHeight";

/** The name of the CSS highlight that keeps the quoted text marked while the input has the cursor. */
const HIGHLIGHT = "quote-reply";

type Card = {
  /** The quoted text in the document. It stays correct when the selection goes away. */
  range: Range;
  quote: string;
};

function selectedRange(feed: Element | null): Range | null {
  const selection = window.getSelection();
  if (!feed || !selection || selection.rangeCount === 0) return null;
  return quotableRange(selection.getRangeAt(0), feed);
}

function sameRange(a: Range, b: Range | null): boolean {
  return b !== null
    && a.startContainer === b.startContainer && a.startOffset === b.startOffset
    && a.endContainer === b.endContainer && a.endOffset === b.endOffset;
}

/** The input takes the selection of the page, so a highlight shows the quoted text. */
function paintHighlight(range: Range | null) {
  if (typeof CSS === "undefined" || !CSS.highlights || typeof Highlight === "undefined") return;
  if (range) CSS.highlights.set(HIGHLIGHT, new Highlight(range));
  else CSS.highlights.delete(HIGHLIGHT);
}

export default function QuoteReplyCard({
  feedRef,
  hostRef,
  sessionId,
}: {
  feedRef: RefObject<HTMLDivElement | null>;
  /** The box that holds the feed. The card stays inside it. */
  hostRef: RefObject<HTMLDivElement | null>;
  sessionId: string;
}) {
  const [card, setCard] = useState<Card | null>(null);
  const [reply, setReply] = useState("");
  // A scroll or a resize moves the quoted text: a new number makes a new anchor.
  const [moved, setMoved] = useState(0);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const cardRef = useRef<Card | null>(null);
  cardRef.current = card;
  // The selection that Escape closed the card for.
  const closedFor = useRef<Range | null>(null);
  useAutoHeight(inputRef, reply);

  useEffect(() => {
    let frame = 0;
    const later = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const open = cardRef.current;
        // The message that had the quoted text changed or went away.
        if (open && (open.range.collapsed || !open.range.startContainer.isConnected)) setCard(null);
        else if (open) setMoved((n) => n + 1);
      });
    };
    // A drag of the selected text ends with dragend, not with mouseup.
    const onRelease = () => {
      const range = selectedRange(feedRef.current);
      if (!range || sameRange(range, closedFor.current)) return;
      const quote = rangeToQuoteText(range);
      if (!quote) return;
      closedFor.current = null;
      setReply("");
      setCard({ range: range.cloneRange(), quote });
    };
    // A new selection starts: a drag over the same text is a new selection.
    const onSelectStart = (event: Event) => {
      if (event.target instanceof Node && inputRef.current?.contains(event.target)) return;
      closedFor.current = null;
    };

    const host = hostRef.current;
    document.addEventListener("selectstart", onSelectStart);
    document.addEventListener("mouseup", onRelease, true);
    document.addEventListener("dragend", onRelease, true);
    window.addEventListener("resize", later);
    // Scroll events do not bubble: the capture phase sees the scroll of the feed.
    host?.addEventListener("scroll", later, true);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("selectstart", onSelectStart);
      document.removeEventListener("mouseup", onRelease, true);
      document.removeEventListener("dragend", onRelease, true);
      window.removeEventListener("resize", later);
      host?.removeEventListener("scroll", later, true);
    };
  }, [feedRef, hostRef]);

  useEffect(() => {
    paintHighlight(card?.range ?? null);
    return () => paintHighlight(null);
  }, [card]);

  const host = hostRef.current;
  const anchor = useMemo(() => {
    if (!card || !host) return null;
    const box = card.range.getBoundingClientRect();
    const view = host.getBoundingClientRect();
    // Quoted text that is not on screen has no card. The card comes back with the text.
    if (box.bottom <= view.top || box.top >= view.bottom) return null;
    return { getBoundingClientRect: () => card.range.getBoundingClientRect() };
    // `moved` is not read: it makes a new anchor after a scroll, so the card follows the text.
  }, [card, host, moved]);

  const composer = () =>
    hostRef.current?.closest(".chat-column")?.querySelector<HTMLTextAreaElement>("textarea[aria-label='Message']") ?? null;

  /** No item. After Escape the text is selected again, as before the card. */
  const close = (cause: FloatingBarClose) => {
    const open = cardRef.current;
    if (!open) return;
    setCard(null);
    if (cause !== "escape" || open.range.collapsed) return;
    const selection = window.getSelection();
    inputRef.current?.blur();
    selection?.removeAllRanges();
    selection?.addRange(open.range);
    closedFor.current = selectedRange(feedRef.current);
  };
  const add = () => {
    const open = cardRef.current;
    if (!open) return;
    addComposerQuote(sessionId, open.quote, reply);
    setCard(null);
    composer()?.focus();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    add();
  };
  /** The input has the selection of the page. A copy with no text selected in it copies the quoted text. */
  const onCopy = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const input = event.currentTarget;
    if (!card || input.selectionStart !== input.selectionEnd) return;
    event.preventDefault();
    event.clipboardData.setData("text/plain", rangeSelectedText(card.range));
  };

  return (
    <FloatingBar
      anchor={anchor}
      onClose={close}
      label="Reply to the selected text"
      boundary={host}
      align="center"
      initialFocus={inputRef}
      testId="quote-card"
      className="flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2 rounded-xl border border-edge2 bg-panel p-2.5 shadow-lg shadow-black/30"
    >
      <p
        data-testid="quote-card-preview"
        title={card?.quote}
        className="line-clamp-2 break-words border-l-2 border-edge2 pl-2 text-ui-12 leading-snug text-muted select-none"
      >
        {card ? quotePreview(card.quote) : ""}
      </p>
      <div className="flex items-end gap-1.5">
        <textarea
          ref={inputRef}
          value={reply}
          rows={1}
          aria-label="Reply to the quote"
          placeholder="Reply to the pilot"
          onChange={(event) => setReply(event.target.value)}
          onKeyDown={onKeyDown}
          onCopy={onCopy}
          className="max-h-32 min-w-0 flex-1 resize-none overflow-y-auto bg-transparent py-1 text-ui-13 text-txt placeholder:text-faint focus:outline-none"
        />
        <button
          type="button"
          aria-label="Add to the message"
          title="Add to the message (Enter)"
          onClick={add}
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-faint hover:bg-panel2 hover:text-txt focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        >
          <CornerDownLeft size={14} aria-hidden />
        </button>
      </div>
    </FloatingBar>
  );
}
