import { useRef } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComposerQuoteStack from "../components/conversation/ComposerQuoteStack";
import QuoteSelectionToolbar from "../components/conversation/QuoteSelectionToolbar";
import {
  addComposerQuote,
  clearComposerDraftCache,
  peekComposerQuotes,
} from "../components/conversation/composerDraftCache";
import { TranscriptList, type Item } from "../components/TranscriptList";
import { composeQuotedMessage, rangeToQuoteText } from "../lib/quoteText";

afterEach(() => {
  cleanup();
  window.getSelection()?.removeAllRanges();
  clearComposerDraftCache();
  vi.restoreAllMocks();
});

describe("composer quote chips", () => {
  it("shows one row for each quote in click order, cut to one line, with the tag", () => {
    render(<ComposerQuoteStack sessionId="s" />);
    expect(screen.queryByLabelText("Quotes")).toBeNull();
    act(() => {
      addComposerQuote("s", "Open for you\n\n- The entries keep the `old` form.");
      addComposerQuote("s", "Still to do");
    });
    const rows = screen.getAllByTestId("composer-quote");
    expect(rows.map((row) => row.textContent)).toEqual([
      "\"Open for you - The entries keep the old form.\"With reply",
      "\"Still to do\"With reply",
    ]);
  });

  it("removes the chip whose X is clicked and keeps the others", () => {
    addComposerQuote("s", "first");
    addComposerQuote("s", "second");
    render(<ComposerQuoteStack sessionId="s" />);
    fireEvent.click(screen.getAllByRole("button", { name: "Remove quote" })[0]);
    expect(screen.getAllByTestId("composer-quote").map((row) => row.textContent)).toEqual(["\"second\"With reply"]);
    expect(peekComposerQuotes("s")).toEqual(["second"]);
  });

  it("shows only the chips of its session", () => {
    addComposerQuote("other", "not mine");
    render(<ComposerQuoteStack sessionId="s" />);
    expect(screen.queryByTestId("composer-quote")).toBeNull();
  });
});

function Feed() {
  const hostRef = useRef<HTMLDivElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  return (
    <div className="chat-column">
      <div ref={hostRef}>
        <QuoteSelectionToolbar feedRef={feedRef} hostRef={hostRef} sessionId="s" />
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
  await act(async () => {
    await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
  });
}

describe("quote toolbar", () => {
  beforeEach(() => {
    // jsdom has no layout: every box is the same visible rectangle.
    const box = { top: 100, bottom: 120, left: 10, right: 300, width: 290, height: 20, x: 10, y: 100, toJSON: () => ({}) };
    Range.prototype.getBoundingClientRect = () => box;
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ ...box, top: 0, bottom: 600, left: 0, right: 800 });
  });

  it("shows for a selection in one message and puts the quote into the composer", async () => {
    render(<Feed />);
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
    await drag("first", "first");
    fireEvent.click(screen.getByRole("button", { name: "Quote" }));
    expect(peekComposerQuotes("s")).toEqual(["first message text"]);
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
    expect(window.getSelection()?.isCollapsed ?? true).toBe(true);
    expect(document.activeElement).toBe(screen.getByLabelText("Message"));
  });

  it("does not show for a selection across two messages or outside a message", async () => {
    render(<Feed />);
    await drag("first", "second");
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
    await drag("settings", "settings");
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
  });

  it("closes on Escape and on a click that leaves the selection as it is", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
    await drag("second", "second");
    expect(screen.getByTestId("quote-toolbar")).toBeTruthy();
    fireEvent.pointerDown(screen.getByTestId("settings"));
    fireEvent.mouseDown(screen.getByTestId("settings"));
    fireEvent.mouseUp(screen.getByTestId("settings"));
    fireEvent.click(screen.getByTestId("settings"));
    await act(async () => {
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
    });
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
  });

  it("shows again for a new drag over the text that Escape closed it for", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByTestId("quote-toolbar")).toBeNull();
    await drag("first", "first");
    expect(screen.getByTestId("quote-toolbar")).toBeTruthy();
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

describe("a sent quote in the transcript", () => {
  it("shows each quote of a user message as a quote block and the reply as text", () => {
    const text = composeQuotedMessage(["Open for you\n\n- first item\n- second item", "```python\nprint(1)\n```"], "my reply");
    render(<TranscriptList {...listProps([{ kind: "msg", msg: { role: "user", text } }])} />);
    const quotes = screen.getAllByTestId("message-quote");
    expect(quotes).toHaveLength(2);
    expect(Array.from(quotes[0].querySelectorAll("li"), (item) => item.textContent)).toEqual(["first item", "second item"]);
    expect(quotes[1].querySelector("[data-quote='code-block']")?.textContent).toContain("print(1)");
    const bodies = screen.getAllByTestId("transcript-clamp-body");
    expect(bodies.map((body) => body.textContent).join("")).not.toContain(">");
    expect(bodies[bodies.length - 1].textContent).toBe("my reply");
  });

  it("folds a long quote by itself, so the reply stays in view", () => {
    const scrollHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollHeight");
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", {
      configurable: true,
      get(this: HTMLElement) {
        return this.querySelector("blockquote") ? 500 : 20;
      },
    });
    try {
      const text = composeQuotedMessage(["a long quote"], "my reply");
      render(<TranscriptList {...listProps([{ kind: "msg", msg: { role: "user", text } }])} />);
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
