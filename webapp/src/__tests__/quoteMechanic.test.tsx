import { useRef } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComposerQuoteStack from "../components/conversation/ComposerQuoteStack";
import QuoteReplyCard from "../components/conversation/QuoteReplyCard";
import {
  addComposerQuote,
  clearComposerDraftCache,
  peekComposerQuotes,
} from "../components/conversation/composerDraftCache";
import { TranscriptList, type Item } from "../components/TranscriptList";
import { composeQuotedLiteral, composeQuotedMessage, type QuotedInput } from "../lib/quotedInput";
import { rangeToQuoteText } from "../lib/quoteText";

afterEach(() => {
  cleanup();
  window.getSelection()?.removeAllRanges();
  clearComposerDraftCache();
  vi.restoreAllMocks();
});

const items = (sessionId: string) => peekComposerQuotes(sessionId).map(({ quote, reply }) => ({ quote, reply }));

function Composer({ sessionId = "s" }: { sessionId?: string }) {
  const inputRef = useRef<HTMLTextAreaElement>(null);
  return (
    <div className="chat-column">
      <ComposerQuoteStack sessionId={sessionId} inputRef={inputRef} />
      <textarea ref={inputRef} aria-label="Message" />
    </div>
  );
}

const rows = () => screen.getAllByTestId("composer-quote");
const rowButton = (index: number) => rows()[index].querySelector<HTMLButtonElement>("button[data-quote-row]")!;
const replyFields = () => screen.queryAllByLabelText<HTMLTextAreaElement>("Reply to the quote");
const messageInput = () => screen.getByLabelText("Message");

describe("composer quote items", () => {

  it("does not move the row list for a new item while a reply is open, also with the cursor in the message input", () => {
    addComposerQuote("s", "first", "");
    render(<Composer />);
    const list = screen.getByLabelText("Quotes");
    Object.defineProperty(list, "scrollHeight", { configurable: true, value: 400 });
    fireEvent.click(rowButton(0));
    act(() => messageInput().focus());
    act(() => addComposerQuote("s", "second", "from a card"));
    expect(replyFields()).toHaveLength(1);
    expect(list.scrollTop).toBe(0);
    fireEvent.keyDown(replyFields()[0], { key: "Enter" });
    expect(list.scrollTop).toBe(0);
    act(() => addComposerQuote("s", "third", ""));
    expect(list.scrollTop).toBe(400);
  });

  it("moves the focus to the row before the last one that goes, and to the message input after the only one", () => {
    addComposerQuote("s", "first", "");
    addComposerQuote("s", "second", "");
    render(<Composer />);
    fireEvent.click(screen.getByRole("button", { name: "Remove the quote: second" }));
    expect(document.activeElement).toBe(rowButton(0));
    fireEvent.click(screen.getByRole("button", { name: "Remove the quote: first" }));
    expect(screen.queryByLabelText("Quotes")).toBeNull();
    expect(document.activeElement).toBe(messageInput());
  });
});

function Feed({ sessionId = "s", second = true }: { sessionId?: string; second?: boolean }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  return (
    <div className="chat-column">
      <div ref={hostRef} data-testid="host">
        <QuoteReplyCard key={sessionId} feedRef={feedRef} hostRef={hostRef} composerRef={composerRef} sessionId={sessionId} />
        <div ref={feedRef}>
          <div className="transcript-msg-body" data-testid="first"><p>first message text</p></div>
          {second ? <div className="transcript-msg-body" data-testid="second"><p>second message text</p></div> : null}
        </div>
      </div>
      <p data-testid="composer-row">text of a composer row</p>
      <textarea ref={composerRef} aria-label="Message" />
      <p data-testid="settings">settings text</p>
    </div>
  );
}

async function frame() {
  await act(async () => {
    await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
  });
}

/** Select from the text of one element to the text of another, as a drag does. */
async function drag(from: string, to: string) {
  const start = screen.getByTestId(from).querySelector("p")?.firstChild ?? screen.getByTestId(from).firstChild!;
  const end = screen.getByTestId(to).querySelector("p")?.firstChild ?? screen.getByTestId(to).firstChild!;
  fireEvent.mouseDown(start.parentElement!);
  fireEvent(start.parentElement!, new Event("selectstart", { bubbles: true }));
  const range = document.createRange();
  range.setStart(start, 0);
  range.setEnd(end, end.nodeValue!.length);
  const selection = window.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent.mouseUp(end.parentElement!);
  await frame();
}

/** A full press on an element, as a click of the mouse gives it. */
async function press(element: Element) {
  fireEvent.pointerDown(element);
  fireEvent.mouseDown(element);
  fireEvent.mouseUp(element);
  fireEvent.click(element);
  await frame();
}

const cardInput = () => screen.getByTestId("quote-card").querySelector("textarea")!;
const quoteButton = () => screen.getByRole("button", { name: "Quote" });

/** A drag over the text, then a press on the Quote button that the selection shows. */
async function quoteDrag(from: string, to: string) {
  await drag(from, to);
  await press(quoteButton());
}
const VIEW = { top: 0, bottom: 600, left: 0, right: 800, width: 800, height: 600, x: 0, y: 0, toJSON: () => ({}) };
const TEXT = { ...VIEW, top: 100, bottom: 120, left: 10, right: 300, width: 290, height: 20, x: 10, y: 100 };

describe("quote reply card", () => {
  const rangeBox = Range.prototype.getBoundingClientRect;
  beforeEach(() => {
    // jsdom has no layout: the selected text is one visible rectangle in the view.
    Range.prototype.getBoundingClientRect = () => TEXT;
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(VIEW);
  });
  afterEach(() => {
    Range.prototype.getBoundingClientRect = rangeBox;
  });

  it("makes one item with the quote and the typed reply on Enter, closes, and gives the cursor to the message input", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "my reply to this" } });
    expect(fireEvent.keyDown(cardInput(), { key: "Enter" })).toBe(false);
    expect(items("s")).toEqual([{ quote: "first message text", reply: "my reply to this" }]);
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(document.activeElement).toBe(screen.getByLabelText("Message"));
  });

  it("closes with no item on Escape, with the typed reply dropped and the text selected again", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "not wanted" } });
    fireEvent.keyDown(cardInput(), { key: "Escape" });
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
    expect(window.getSelection()?.toString()).toBe("first message text");
  });

  it("keeps a typed reply as an item when a press elsewhere closes the card", async () => {
    render(<Feed />);
    await quoteDrag("second", "second");
    fireEvent.change(cardInput(), { target: { value: "keep this" } });
    await press(screen.getByTestId("settings"));
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(items("s")).toEqual([{ quote: "second message text", reply: "keep this" }]);
  });

  it("keeps a typed reply as an item of its session when the session changes", async () => {
    const view = render(<Feed sessionId="s" />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "typed before the switch" } });
    view.rerender(<Feed sessionId="other" />);
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(items("s")).toEqual([{ quote: "first message text", reply: "typed before the switch" }]);
    expect(peekComposerQuotes("other")).toEqual([]);
  });

  it("stays open while its text is in the view during a scroll", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    Range.prototype.getBoundingClientRect = () => ({ ...TEXT, top: 300, bottom: 320, y: 300 });
    fireEvent.scroll(screen.getByTestId("host"));
    await frame();
    expect(screen.getByTestId("quote-card")).toBeTruthy();
  });
});

function listProps(items: Item[]) {
  return {
    items,
    status: "done" as const,
    compactingStatus: null,
    editingIndex: null,
    auto: false,
    plan: false,
    turnOpen: false,
    scrollContainerRef: { current: null },
    onEditMessage: vi.fn(),
    onExecuteSend: vi.fn(),
    onImageClick: vi.fn(),
    onSetCard: vi.fn(),
    onExecutePlan: vi.fn(),
    onCommandApproval: vi.fn(),
  };
}

/** A user message as a send writes it: the model text, and the literal text with the layout marks. */
const sentMessage = (input: QuotedInput) =>
  ({ role: "user" as const, text: composeQuotedMessage(input), literal: composeQuotedLiteral(input) });

const parts = () =>
  Array.from(document.querySelectorAll("[data-part]"), (part) => [part.getAttribute("data-part"), part.textContent]);

describe("a sent quote in the transcript", () => {

  it("shows a quote line or prompt that the user typed in a reply as typed text", () => {
    const sent = [{ quote: "the quote", reply: ">>> x" }, { quote: "next", reply: "> typed, not a quote" }];
    const msg = sentMessage({ items: sent, text: "> typed too" });
    render(<TranscriptList {...listProps([{ kind: "msg", msg }])} />);
    expect(screen.getAllByTestId("message-quote").map((quote) => quote.textContent?.trim())).toEqual(["the quote", "next"]);
    expect(parts().filter(([kind]) => kind !== "quote")).toEqual([
      ["reply", ">>> x"],
      ["reply", "> typed, not a quote"],
      ["text", "> typed too"],
    ]);
  });

  it("folds a long quote by itself, so its reply stays in view", () => {
    const scrollHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollHeight");
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", {
      configurable: true,
      get(this: HTMLElement) {
        return this.querySelector("blockquote") ? 500 : 20;
      },
    });
    try {
      const sent = [{ quote: "a long quote", reply: "my reply" }];
      const msg = sentMessage({ items: sent, text: "" });
      render(<TranscriptList {...listProps([{ kind: "msg", msg }])} />);
      const folds = screen.getAllByTestId("transcript-clamp");
      expect(folds.map((fold) => [fold.dataset.collapsed, fold.textContent])).toEqual([
        ["1", "a long quote Show more"],
        ["0", "my reply"],
      ]);
    } finally {
      if (scrollHeight) Object.defineProperty(HTMLElement.prototype, "scrollHeight", scrollHeight);
    }
  });

  it("reads a code block of an assistant message back as a fenced quote", () => {
    const text = "Run this:\n\n```bash\nnpm test\n```\n\nThen stop.";
    const { container } = render(<TranscriptList {...listProps([{ kind: "msg", msg: { role: "assistant", text } }])} />);
    const body = container.querySelector(".transcript-msg-body")!;
    const range = document.createRange();
    range.selectNodeContents(body);
    expect(rangeToQuoteText(range)).toBe("Run this:\n\n```bash\nnpm test\n```\n\nThen stop.");
  });
});
