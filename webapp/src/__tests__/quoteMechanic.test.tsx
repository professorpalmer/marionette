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
import { composeQuotedLiteral, composeQuotedMessage, rangeToQuoteText } from "../lib/quoteText";

afterEach(() => {
  cleanup();
  window.getSelection()?.removeAllRanges();
  clearComposerDraftCache();
  vi.restoreAllMocks();
});

const items = (sessionId: string) => peekComposerQuotes(sessionId).map(({ quote, reply }) => ({ quote, reply }));

function Composer({ sessionId = "s" }: { sessionId?: string }) {
  return (
    <div className="chat-column">
      <ComposerQuoteStack sessionId={sessionId} />
      <textarea aria-label="Message" />
    </div>
  );
}

describe("composer quote items", () => {
  it("shows one unit for each item in the order made: the quote line and its reply below it", () => {
    render(<Composer />);
    expect(screen.queryByLabelText("Quotes")).toBeNull();
    act(() => {
      addComposerQuote("s", "Open for you\n\n- The entries keep the `old` form.", "do this first");
      addComposerQuote("s", "Still to do");
    });
    const rows = screen.getAllByTestId("composer-quote");
    expect(rows.map((row) => row.querySelector("[data-testid='composer-quote-text']")?.textContent)).toEqual([
      "Open for you - The entries keep the old form.",
      "Still to do",
    ]);
    expect(rows.map((row) => row.querySelector("textarea")?.value)).toEqual(["do this first", ""]);
  });

  it("changes the reply of the item that is typed in, and no other", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "reply two");
    render(<Composer />);
    fireEvent.change(screen.getAllByLabelText("Reply to the quote")[1], { target: { value: "changed" } });
    expect(items("s")).toEqual([
      { quote: "first", reply: "reply one" },
      { quote: "second", reply: "changed" },
    ]);
    expect(screen.getAllByLabelText<HTMLTextAreaElement>("Reply to the quote").map((input) => input.value)).toEqual([
      "reply one",
      "changed",
    ]);
  });

  it("removes the item whose X is clicked, with its reply, and keeps the others", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "reply two");
    render(<Composer />);
    fireEvent.click(screen.getAllByRole("button", { name: "Remove quote" })[0]);
    expect(items("s")).toEqual([{ quote: "second", reply: "reply two" }]);
    expect(screen.getAllByLabelText<HTMLTextAreaElement>("Reply to the quote").map((input) => input.value)).toEqual(["reply two"]);
  });

  it("moves the cursor to the message input on Enter and on Escape, and makes a new line on Shift and Enter", () => {
    addComposerQuote("s", "first", "reply one");
    render(<Composer />);
    const reply = screen.getByLabelText("Reply to the quote");
    reply.focus();
    expect(fireEvent.keyDown(reply, { key: "Enter", shiftKey: true })).toBe(true);
    expect(document.activeElement).toBe(reply);
    expect(fireEvent.keyDown(reply, { key: "Enter" })).toBe(false);
    expect(document.activeElement).toBe(screen.getByLabelText("Message"));
    reply.focus();
    fireEvent.keyDown(reply, { key: "Escape" });
    expect(document.activeElement).toBe(screen.getByLabelText("Message"));
    expect(items("s")).toEqual([{ quote: "first", reply: "reply one" }]);
  });

  it("shows only the items of its session", () => {
    addComposerQuote("other", "not mine", "reply");
    render(<Composer />);
    expect(screen.queryByTestId("composer-quote")).toBeNull();
  });
});

function Feed() {
  const hostRef = useRef<HTMLDivElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  return (
    <div className="chat-column">
      <div ref={hostRef}>
        <QuoteReplyCard feedRef={feedRef} hostRef={hostRef} sessionId="s" />
        <div ref={feedRef}>
          <div className="transcript-msg-body" data-testid="first"><p>first message text</p></div>
          <div className="transcript-msg-body" data-testid="second"><p>second message text</p></div>
        </div>
      </div>
      <textarea aria-label="Message" />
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

describe("quote reply card", () => {
  beforeEach(() => {
    // jsdom has no layout: every box is the same visible rectangle.
    const box = { top: 100, bottom: 120, left: 10, right: 300, width: 290, height: 20, x: 10, y: 100, toJSON: () => ({}) };
    Range.prototype.getBoundingClientRect = () => box;
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ ...box, top: 0, bottom: 600, left: 0, right: 800 });
  });

  it("opens for a selection in one message, with the quote and an input that has the cursor", async () => {
    render(<Feed />);
    expect(screen.queryByTestId("quote-card")).toBeNull();
    await drag("first", "first");
    expect(screen.getByTestId("quote-card-preview").textContent).toBe("first message text");
    expect(cardInput().getAttribute("aria-label")).toBe("Reply to the quote");
    expect(document.activeElement).toBe(cardInput());
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("makes one item with the quote and the typed reply on Enter, and closes", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "my reply to this" } });
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    expect(items("s")).toEqual([{ quote: "first message text", reply: "my reply to this" }]);
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(document.activeElement).toBe(screen.getByLabelText("Message"));
  });

  it("makes an item with no reply on Enter in an empty input, and with the button", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    await drag("second", "second");
    fireEvent.click(screen.getByRole("button", { name: "Add to the message" }));
    expect(items("s")).toEqual([
      { quote: "first message text", reply: "" },
      { quote: "second message text", reply: "" },
    ]);
  });

  it("keeps a new line on Shift and Enter and makes no item", async () => {
    render(<Feed />);
    await drag("first", "first");
    expect(fireEvent.keyDown(cardInput(), { key: "Enter", shiftKey: true })).toBe(true);
    expect(screen.getByTestId("quote-card")).toBeTruthy();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("gives each of two selections its own reply", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "reply one" } });
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    await drag("second", "second");
    expect(cardInput().value).toBe("");
    fireEvent.change(cardInput(), { target: { value: "reply two" } });
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    expect(items("s")).toEqual([
      { quote: "first message text", reply: "reply one" },
      { quote: "second message text", reply: "reply two" },
    ]);
  });

  it("does not open for a selection across two messages or outside a message", async () => {
    render(<Feed />);
    await drag("first", "second");
    expect(screen.queryByTestId("quote-card")).toBeNull();
    await drag("settings", "settings");
    expect(screen.queryByTestId("quote-card")).toBeNull();
  });

  it("closes with no item on Escape, with the typed reply dropped and the text selected again", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "not wanted" } });
    fireEvent.keyDown(cardInput(), { key: "Escape" });
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
    expect(window.getSelection()?.toString()).toBe("first message text");
  });

  it("closes with no item on a press elsewhere", async () => {
    render(<Feed />);
    await drag("second", "second");
    fireEvent.change(cardInput(), { target: { value: "not wanted" } });
    await press(screen.getByTestId("settings"));
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("stays open for a press inside the card", async () => {
    render(<Feed />);
    await drag("first", "first");
    await press(screen.getByTestId("quote-card-preview"));
    expect(screen.getByTestId("quote-card")).toBeTruthy();
  });

  it("opens the card of a new selection that is made while a card is open, with an empty input", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "for the first" } });
    await drag("second", "second");
    fireEvent.click(screen.getByTestId("second"));
    await frame();
    expect(screen.getByTestId("quote-card-preview").textContent).toBe("second message text");
    expect(cardInput().value).toBe("");
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("opens again for a new drag over the text that Escape closed it for", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.keyDown(cardInput(), { key: "Escape" });
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    fireEvent.mouseUp(screen.getByTestId("first"));
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    await drag("first", "first");
    expect(screen.getByTestId("quote-card")).toBeTruthy();
  });

  it("copies the quoted text when no text is selected in the input", async () => {
    render(<Feed />);
    await drag("first", "first");
    const setData = vi.fn();
    fireEvent.copy(cardInput(), { clipboardData: { setData } });
    expect(setData).toHaveBeenCalledWith("text/plain", "first message text");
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

const parts = () =>
  Array.from(document.querySelectorAll("[data-part]"), (part) => [part.getAttribute("data-part"), part.textContent]);

describe("a sent quote in the transcript", () => {
  it("shows each quote block with its reply directly below it, then the composer text", () => {
    const sent = [
      { quote: "Open for you\n\n- first item\n- second item", reply: "do the first item" },
      { quote: "```python\nprint(1)\n```", reply: "run this" },
    ];
    const msg = { role: "user" as const, text: composeQuotedMessage(sent, "a general note"), literal: composeQuotedLiteral(sent, "a general note") };
    render(<TranscriptList {...listProps([{ kind: "msg", msg }])} />);
    const quotes = screen.getAllByTestId("message-quote");
    expect(quotes).toHaveLength(2);
    expect(Array.from(quotes[0].querySelectorAll("li"), (item) => item.textContent)).toEqual(["first item", "second item"]);
    expect(quotes[1].querySelector("[data-quote='code-block']")?.textContent).toContain("print(1)");
    expect(parts().map(([kind]) => kind)).toEqual(["quote", "reply", "quote", "reply", "text"]);
    expect(parts().filter(([kind]) => kind !== "quote").map(([, text]) => text)).toEqual([
      "do the first item",
      "run this",
      "a general note",
    ]);
  });

  it("shows a quote line or prompt that the user typed in a reply as typed text", () => {
    const sent = [{ quote: "the quote", reply: ">>> x" }, { quote: "next", reply: "> typed, not a quote" }];
    const msg = { role: "user" as const, text: composeQuotedMessage(sent, "> typed too"), literal: composeQuotedLiteral(sent, "> typed too") };
    render(<TranscriptList {...listProps([{ kind: "msg", msg }])} />);
    expect(screen.getAllByTestId("message-quote").map((quote) => quote.textContent?.trim())).toEqual(["the quote", "next"]);
    expect(parts().filter(([kind]) => kind !== "quote")).toEqual([
      ["reply", ">>> x"],
      ["reply", "> typed, not a quote"],
      ["text", "> typed too"],
    ]);
  });

  it("shows a message that v0.9.703 sent: the quotes first, then the one reply", () => {
    const text = "> Open for you\n\n> second quote\n\nmy reply\n> typed line";
    render(<TranscriptList {...listProps([{ kind: "msg", msg: { role: "user", text } }])} />);
    expect(screen.getAllByTestId("message-quote").map((quote) => quote.textContent?.trim())).toEqual(["Open for you", "second quote"]);
    expect(parts().filter(([kind]) => kind !== "quote")).toEqual([["text", "my reply\n> typed line"]]);
  });

  it("shows a typed message that starts with a quote line as typed text, with no quote block", () => {
    const typed = "> typed by the user\n\nmore text";
    const msg = { role: "user" as const, text: composeQuotedMessage([], typed), literal: composeQuotedLiteral([], typed) };
    render(<TranscriptList {...listProps([{ kind: "msg", msg }])} />);
    expect(screen.queryByTestId("message-quote")).toBeNull();
    expect(parts()).toEqual([["text", typed]]);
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
      const msg = { role: "user" as const, text: composeQuotedMessage(sent, ""), literal: composeQuotedLiteral(sent, "") };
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

  it("shows a user message with no quote as the same plain text", () => {
    render(<TranscriptList {...listProps([{ kind: "msg", msg: { role: "user", text: "plain\n  text" } }])} />);
    expect(screen.queryByTestId("message-quote")).toBeNull();
    expect(screen.getByTestId("transcript-clamp-body").textContent).toBe("plain\n  text");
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
