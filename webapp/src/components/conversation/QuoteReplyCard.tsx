/**
 * Highlight and quote: text selected in one message of the transcript shows a
 * Quote button at the selection. The button takes no focus and the page keeps
 * its selection, so a selection for a copy stays a plain selection. A press on
 * Quote opens the reply card: the card shows the quote and has an input for
 * the reply. Enter puts the quote and its reply into the composer as one item.
 *
 * The button shows after the mouse button is up. A typed reply is never lost:
 * when a press elsewhere, a new selection, a change of the message or a change
 * of the session closes the card, the quote and its reply go to the composer
 * as an item. A card with no reply closes with no item. Escape closes the card
 * with no item and selects the text again.
 *
 * A press closes the card at once, but its item goes to the composer when the
 * button is up. A new row in the composer moves the transcript, and the press
 * can be the start of the next selection.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type KeyboardEvent, type RefObject } from "react";
import { CornerDownLeft, TextQuote } from "lucide-react";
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
  /** `offer`: only the Quote button. `reply`: the card with the quote and the reply input. */
  step: "offer" | "reply";
};

type Held = { quote: string; reply: string };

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
  composerRef,
  sessionId,
}: {
  feedRef: RefObject<HTMLDivElement | null>;
  /** The box that holds the feed. The card stays inside it. */
  hostRef: RefObject<HTMLDivElement | null>;
  /** The message input: it gets the focus after the item goes to the composer. */
  composerRef: RefObject<HTMLTextAreaElement | null>;
  sessionId: string;
}) {
  const [card, setCard] = useState<Card | null>(null);
  const [reply, setReply] = useState("");
  // A scroll or a resize moves the quoted text: a new number makes a new anchor.
  const [moved, setMoved] = useState(0);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  // The open card and its reply, as the document listeners see them.
  const live = useRef<{ card: Card | null; reply: string }>({ card: null, reply: "" });
  live.current = { card, reply };
  // The bar keeps the look of its last card while it closes.
  const lastCard = useRef<Card | null>(null);
  if (card) lastCard.current = card;
  const shown = card ?? lastCard.current;
  // The selection that Escape closed the card for.
  const closedFor = useRef<Range | null>(null);
  // The item of a card that a press closed. It waits for the release of the button.
  const held = useRef<Held | null>(null);
  useAutoHeight(inputRef, reply);

  /** The card goes away. A typed reply comes back with its quote. */
  const take = useCallback((): Held | null => {
    const { card: open, reply: typed } = live.current;
    if (!open) return null;
    live.current = { card: null, reply: "" };
    setCard(null);
    return typed.trim() ? { quote: open.quote, reply: typed } : null;
  }, []);
  const keep = useCallback((item: Held | null) => {
    if (item) addComposerQuote(sessionId, item.quote, item.reply);
  }, [sessionId]);
  const release = useCallback(() => {
    keep(held.current);
    held.current = null;
  }, [keep]);
  /** The card goes away. A typed reply goes to the composer with its quote. */
  const dismiss = useCallback(() => keep(take()), [keep, take]);

  useEffect(() => {
    // A drag of the selected text ends with dragend, not with mouseup.
    const onRelease = () => {
      release();
      const range = selectedRange(feedRef.current);
      if (!range || sameRange(range, closedFor.current)) return;
      // Some browsers keep the page selection while the input of the card has the cursor.
      const open = live.current.card;
      if (open && sameRange(range, open.range)) return;
      const quote = rangeToQuoteText(range);
      if (!quote) return;
      dismiss();
      closedFor.current = null;
      setReply("");
      setCard({ range: range.cloneRange(), quote, step: "offer" });
    };
    // A new selection starts: a drag over the same text is a new selection.
    const onSelectStart = (event: Event) => {
      if (event.target instanceof Node && inputRef.current?.contains(event.target)) return;
      closedFor.current = null;
    };
    document.addEventListener("selectstart", onSelectStart);
    document.addEventListener("mouseup", onRelease, true);
    document.addEventListener("dragend", onRelease, true);
    // A press that opens a context menu, or that ends in a different window, gives no mouseup here.
    document.addEventListener("contextmenu", release, true);
    window.addEventListener("blur", release);
    return () => {
      document.removeEventListener("selectstart", onSelectStart);
      document.removeEventListener("mouseup", onRelease, true);
      document.removeEventListener("dragend", onRelease, true);
      document.removeEventListener("contextmenu", release, true);
      window.removeEventListener("blur", release);
      // The session changes: the card goes away with its component.
      release();
      dismiss();
    };
  }, [feedRef, dismiss, release]);

  // While a card is open, it follows its text.
  useEffect(() => {
    const host = hostRef.current;
    const feed = feedRef.current;
    if (!card || !host || !feed) return;
    let frame = 0;
    const follow = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = card.range.getBoundingClientRect();
        const view = host.getBoundingClientRect();
        const offScreen = box.bottom <= view.top || box.top >= view.bottom;
        // The message changed or went away, or the text of a card with no reply left the screen.
        const gone = card.range.collapsed || !card.range.startContainer.isConnected;
        if (gone || (offScreen && !live.current.reply.trim())) dismiss();
        else setMoved((n) => n + 1);
      });
    };
    const changes = new MutationObserver(follow);
    changes.observe(feed, { childList: true, subtree: true, characterData: true });
    window.addEventListener("resize", follow);
    // Scroll events do not bubble: the capture phase sees the scroll of the feed.
    host.addEventListener("scroll", follow, true);
    return () => {
      cancelAnimationFrame(frame);
      changes.disconnect();
      window.removeEventListener("resize", follow);
      host.removeEventListener("scroll", follow, true);
    };
  }, [card, feedRef, hostRef, dismiss]);

  // The Quote button leaves the page selection as it is. The input of the card takes it.
  const replyRange = card?.step === "reply" ? card.range : null;
  useEffect(() => {
    paintHighlight(replyRange);
    if (replyRange) inputRef.current?.focus();
    return () => paintHighlight(null);
  }, [replyRange]);

  const anchor = useMemo(
    () => (card ? { getBoundingClientRect: () => card.range.getBoundingClientRect() } : null),
    // `moved` is not read: it makes a new anchor after a scroll, so the card follows the text.
    [card, moved],
  );

  /** Quote: the card opens with the quote and the reply input. */
  const openReply = () => {
    const open = live.current.card;
    if (open) setCard({ ...open, step: "reply" });
  };
  /** Escape: no item. The text is selected again, as before the card. */
  const cancel = () => {
    const open = live.current.card;
    if (!open) return;
    live.current = { card: null, reply: "" };
    setCard(null);
    if (open.range.collapsed) return;
    const selection = window.getSelection();
    inputRef.current?.blur();
    selection?.removeAllRanges();
    selection?.addRange(open.range);
    closedFor.current = selectedRange(feedRef.current);
  };
  const close = (cause: FloatingBarClose) => {
    if (cause === "escape") cancel();
    else if (cause === "press") held.current = take() ?? held.current;
    else dismiss();
  };
  /** Enter: the quote goes to the composer with its reply, also with no reply. */
  const add = () => {
    const { card: open, reply: typed } = live.current;
    if (!open) return;
    live.current = { card: null, reply: "" };
    addComposerQuote(sessionId, open.quote, typed);
    setCard(null);
    composerRef.current?.focus();
  };
  /** Shift and Enter makes a new line. */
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

  if (shown?.step === "offer") {
    return (
      <FloatingBar
        anchor={anchor}
        onClose={close}
        label="Selection"
        boundary={hostRef.current}
        align="center"
        testId="quote-offer"
        className="flex items-center rounded-lg border border-edge2 bg-panel p-0.5 shadow-lg shadow-black/30 select-none"
      >
        <button
          type="button"
          // The page keeps its selection while the pointer is on the button.
          onMouseDown={(event) => event.preventDefault()}
          onClick={openReply}
          className="flex items-center gap-1.5 rounded-md px-2.5 py-1 text-ui-12 text-txt hover:bg-panel2 focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        >
          <TextQuote size={13} aria-hidden />
          Quote
        </button>
      </FloatingBar>
    );
  }

  return (
    <FloatingBar
      anchor={anchor}
      onClose={close}
      label="Reply to the selected text"
      boundary={hostRef.current}
      align="center"
      testId="quote-card"
      className="flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2 rounded-xl border border-edge2 bg-panel p-2.5 shadow-lg shadow-black/30"
    >
      <p
        data-testid="quote-card-preview"
        title={shown?.quote}
        className="line-clamp-2 break-words border-l-2 border-edge2 pl-2 text-ui-12 leading-snug text-muted select-none"
      >
        {shown ? quotePreview(shown.quote) : ""}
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
