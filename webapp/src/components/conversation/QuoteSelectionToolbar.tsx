/**
 * Highlight and quote: text selected in one message of the transcript gets a
 * small toolbar. Quote puts the selection into the composer as a quote chip.
 *
 * The toolbar shows after the mouse button is up. Escape, a press elsewhere,
 * or the end of the selection closes it.
 */
import { useEffect, useRef, useState, type RefObject } from "react";
import { quotableRange, rangeToQuoteText } from "../../lib/quoteText";
import { FloatingBar } from "../ui/overlay";
import { addComposerQuote } from "./composerDraftCache";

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

export default function QuoteSelectionToolbar({
  feedRef,
  hostRef,
  sessionId,
}: {
  feedRef: RefObject<HTMLDivElement | null>;
  /** The box that holds the feed. The toolbar stays inside it. */
  hostRef: RefObject<HTMLDivElement | null>;
  sessionId: string;
}) {
  const [bar, setBar] = useState<{ anchor: { getBoundingClientRect: () => DOMRect }; host: Element } | null>(null);
  // The mouse button came up on a selection that can have the toolbar.
  const wanted = useRef(false);
  // The selection that Escape or a press elsewhere closed the toolbar for.
  const closedFor = useRef<Range | null>(null);

  useEffect(() => {
    let frame = 0;

    const update = () => {
      const host = hostRef.current;
      const range = wanted.current ? selectedRange(feedRef.current) : null;
      if (!host || !range) {
        wanted.current = false;
        setBar(null);
        return;
      }
      const box = range.getBoundingClientRect();
      const view = host.getBoundingClientRect();
      const inView = box.bottom > view.top && box.top < view.bottom;
      setBar(inView ? { anchor: { getBoundingClientRect: () => range.getBoundingClientRect() }, host } : null);
    };
    const later = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };

    // A new selection starts: a drag over the same text is a new selection.
    const onSelectStart = () => {
      closedFor.current = null;
      wanted.current = false;
      later();
    };
    // A drag of the selected text ends with dragend, not with mouseup.
    const onRelease = () => {
      const range = selectedRange(feedRef.current);
      wanted.current = range !== null && !sameRange(range, closedFor.current);
      later();
    };

    const host = hostRef.current;
    document.addEventListener("selectstart", onSelectStart);
    document.addEventListener("mouseup", onRelease, true);
    document.addEventListener("dragend", onRelease, true);
    document.addEventListener("selectionchange", later);
    window.addEventListener("resize", later);
    // Scroll events do not bubble: the capture phase sees the scroll of the feed.
    host?.addEventListener("scroll", later, true);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("selectstart", onSelectStart);
      document.removeEventListener("mouseup", onRelease, true);
      document.removeEventListener("dragend", onRelease, true);
      document.removeEventListener("selectionchange", later);
      window.removeEventListener("resize", later);
      host?.removeEventListener("scroll", later, true);
    };
  }, [feedRef, hostRef]);

  const close = () => {
    closedFor.current = selectedRange(feedRef.current);
    wanted.current = false;
    setBar(null);
  };
  const quote = () => {
    const range = selectedRange(feedRef.current);
    const text = range ? rangeToQuoteText(range) : "";
    if (text) addComposerQuote(sessionId, text);
    window.getSelection()?.removeAllRanges();
    close();
    hostRef.current?.closest(".chat-column")?.querySelector<HTMLTextAreaElement>("textarea[aria-label='Message']")?.focus();
  };

  return (
    <FloatingBar
      anchor={bar?.anchor ?? null}
      onClose={close}
      label="Selection"
      boundary={bar?.host}
      testId="quote-toolbar"
      className="flex items-center rounded-lg border border-edge2 bg-panel p-0.5 shadow-lg shadow-black/30 select-none"
    >
      <button
        type="button"
        // The selection must stay while the pointer is on the button.
        onMouseDown={(event) => event.preventDefault()}
        onClick={quote}
        className="rounded-md px-2.5 py-1 text-ui-12 text-txt hover:bg-panel2 focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
      >
        Quote
      </button>
    </FloatingBar>
  );
}
