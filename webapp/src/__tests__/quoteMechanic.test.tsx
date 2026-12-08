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
const pills = () => screen.getAllByTestId("composer-quote-pill").map((pill) => pill.textContent);
const replyFields = () => screen.queryAllByLabelText<HTMLTextAreaElement>("Reply to the quote");
const messageInput = () => screen.getByLabelText("Message");

describe("composer quote items", () => {
  it("shows one row for each item in the order made: the quote on one line and a pill for the reply", () => {
    render(<Composer />);
    expect(screen.queryByLabelText("Quotes")).toBeNull();
    act(() => {
      addComposerQuote("s", "Open for you\n\n- The entries keep the `old` form.", "do this first");
      addComposerQuote("s", "Still to do", "");
    });
    expect(screen.getAllByTestId("composer-quote-text").map((text) => text.textContent)).toEqual([
      "Open for you - The entries keep the old form.",
      "Still to do",
    ]);
    expect(rows().map((row) => row.textContent)).toEqual([
      "\u201cOpen for you - The entries keep the old form.\u201dWith reply",
      "\u201cStill to do\u201dNo reply",
    ]);
    expect(replyFields()).toEqual([]);
  });

  it("gives the full quote and the full reply as the hover text of a row", () => {
    addComposerQuote("s", "Open for you\n\n- The entries keep the `old` form.", "do this first\nthen the next");
    addComposerQuote("s", "Still to do", "");
    render(<Composer />);
    expect(screen.getAllByTestId("composer-quote-text").map((text) => text.title)).toEqual([
      "Open for you\n\n- The entries keep the `old` form.",
      "Still to do",
    ]);
    expect(screen.getAllByTestId("composer-quote-pill").map((pill) => pill.title)).toEqual([
      "do this first\nthen the next",
      "Add a reply",
    ]);
  });

  it("says a reply of only spaces is no reply", () => {
    addComposerQuote("s", "first", "  \n ");
    render(<Composer />);
    expect(pills()).toEqual(["No reply"]);
  });

  it("opens the reply of the pressed row with the cursor at its end, and closes it on the next press", () => {
    addComposerQuote("s", "first", "reply one");
    render(<Composer />);
    expect(rowButton(0).getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(rowButton(0));
    const [field] = replyFields();
    expect(field.value).toBe("reply one");
    expect(document.activeElement).toBe(field);
    expect([field.selectionStart, field.selectionEnd]).toEqual([9, 9]);
    expect(rowButton(0).getAttribute("aria-expanded")).toBe("true");
    expect(rowButton(0).getAttribute("aria-controls")).toBe(field.id);
    fireEvent.click(rowButton(0));
    expect(replyFields()).toEqual([]);
    expect(rowButton(0).getAttribute("aria-expanded")).toBe("false");
    expect(items("s")).toEqual([{ quote: "first", reply: "reply one" }]);
  });

  it("keeps one reply open at a time", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "reply two");
    render(<Composer />);
    fireEvent.click(rowButton(0));
    fireEvent.click(rowButton(1));
    expect(replyFields().map((field) => field.value)).toEqual(["reply two"]);
    expect(document.activeElement).toBe(replyFields()[0]);
  });

  it("changes the reply of the open item and no other, and the pill follows the reply", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "");
    render(<Composer />);
    fireEvent.click(rowButton(1));
    fireEvent.change(replyFields()[0], { target: { value: "changed" } });
    expect(items("s")).toEqual([
      { quote: "first", reply: "reply one" },
      { quote: "second", reply: "changed" },
    ]);
    expect(replyFields()[0].value).toBe("changed");
    expect(pills()).toEqual(["With reply", "With reply"]);
    fireEvent.change(replyFields()[0], { target: { value: "" } });
    expect(pills()).toEqual(["With reply", "No reply"]);
  });

  it("closes the reply on Enter with the cursor in the message input", () => {
    addComposerQuote("s", "first", "reply one");
    render(<Composer />);
    fireEvent.click(rowButton(0));
    expect(fireEvent.keyDown(replyFields()[0], { key: "Enter" })).toBe(false);
    expect(replyFields()).toEqual([]);
    expect(document.activeElement).toBe(messageInput());
    expect(items("s")).toEqual([{ quote: "first", reply: "reply one" }]);
  });

  it("leaves Enter and Escape to an input method composition in a reply", () => {
    addComposerQuote("s", "first", "reply one");
    render(<Composer />);
    fireEvent.click(rowButton(0));
    for (const key of ["Enter", "Escape"]) {
      expect(fireEvent.keyDown(replyFields()[0], { key, isComposing: true })).toBe(true);
      expect(fireEvent.keyDown(replyFields()[0], { key, keyCode: 229 })).toBe(true);
    }
    expect(replyFields()).toHaveLength(1);
    expect(document.activeElement).toBe(replyFields()[0]);
  });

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

  it("scrolls the row list to a new item after the item with the open reply is gone", () => {
    addComposerQuote("s", "first", "");
    addComposerQuote("s", "second", "");
    render(<Composer />);
    const list = screen.getByLabelText("Quotes");
    Object.defineProperty(list, "scrollHeight", { configurable: true, value: 400 });
    fireEvent.click(rowButton(0));
    fireEvent.click(screen.getByRole("button", { name: "Remove the quote: first" }));
    expect(replyFields()).toEqual([]);
    act(() => addComposerQuote("s", "third", ""));
    expect(list.scrollTop).toBe(400);
  });

  it("closes the reply on Escape with the focus on its row", () => {
    addComposerQuote("s", "first", "reply one");
    render(<Composer />);
    fireEvent.click(rowButton(0));
    expect(fireEvent.keyDown(replyFields()[0], { key: "Escape" })).toBe(false);
    expect(replyFields()).toEqual([]);
    expect(document.activeElement).toBe(rowButton(0));
    expect(items("s")).toEqual([{ quote: "first", reply: "reply one" }]);
  });

  it("keeps the reply open on Shift and Enter and on Enter of an input method", () => {
    addComposerQuote("s", "first", "reply one");
    render(<Composer />);
    fireEvent.click(rowButton(0));
    const [field] = replyFields();
    expect(fireEvent.keyDown(field, { key: "Enter", shiftKey: true })).toBe(true);
    expect(fireEvent.keyDown(field, { key: "Enter", keyCode: 229, isComposing: true })).toBe(true);
    expect(replyFields()).toEqual([field]);
    expect(document.activeElement).toBe(field);
  });

  it("names each control for a screen reader", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "");
    render(<Composer />);
    expect(screen.getByRole("list", { name: "Quotes" })).toBeTruthy();
    expect(rowButton(0).textContent).toBe("\u201cfirst\u201dWith reply");
    expect(screen.getByRole("button", { name: "Remove the quote: first" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove the quote: second" })).toBeTruthy();
  });

  it("removes the item whose remove control is pressed, with its reply, and moves the focus to the row that takes its place", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "reply two");
    addComposerQuote("s", "third", "");
    render(<Composer />);
    fireEvent.click(screen.getByRole("button", { name: "Remove the quote: first" }));
    expect(items("s")).toEqual([{ quote: "second", reply: "reply two" }, { quote: "third", reply: "" }]);
    expect(document.activeElement).toBe(rowButton(0));
    expect(rowButton(0).textContent).toContain("second");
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

  it("cuts a long quote in the row and keeps the full reply", () => {
    const reply = "r".repeat(5000);
    addComposerQuote("s", "q".repeat(5000), reply);
    render(<Composer />);
    expect(screen.getByTestId("composer-quote-text").textContent).toBe(`${"q".repeat(240)}...`);
    fireEvent.click(rowButton(0));
    expect(replyFields()[0].value).toBe(reply);
  });

  it("shows only the items of its session", () => {
    addComposerQuote("other", "not mine", "reply");
    render(<Composer />);
    expect(screen.queryByTestId("composer-quote")).toBeNull();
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

  it("shows only a Quote button for a selection in one message, and leaves the focus and the selection alone", async () => {
    render(<Feed />);
    await drag("first", "first");
    expect(screen.getByTestId("quote-offer")).toBeTruthy();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(document.activeElement).toBe(document.body);
    expect(window.getSelection()?.toString()).toBe("first message text");
    // A press on the button does not take the selection away from the page.
    expect(fireEvent.mouseDown(quoteButton())).toBe(false);
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("closes the Quote button with no item and no card on a press elsewhere", async () => {
    render(<Feed />);
    await drag("first", "first");
    // A press on text puts the caret there: the browser drops the selection.
    window.getSelection()!.collapse(screen.getByTestId("settings").firstChild!, 0);
    await press(screen.getByTestId("settings"));
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("closes the Quote button on Escape, keeps the selection, and does not show it again for that selection", async () => {
    render(<Feed />);
    await drag("first", "first");
    fireEvent.keyDown(document.body, { key: "Escape" });
    await frame();
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    expect(window.getSelection()?.toString()).toBe("first message text");
    fireEvent.mouseUp(screen.getByTestId("first"));
    await frame();
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("opens the card on Quote, with the quote and an input that has the cursor", async () => {
    render(<Feed />);
    expect(screen.queryByTestId("quote-card")).toBeNull();
    await quoteDrag("first", "first");
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    expect(screen.getByTestId("quote-card-preview").textContent).toBe("first message text");
    expect(cardInput().getAttribute("aria-label")).toBe("Reply to the quote");
    expect(document.activeElement).toBe(cardInput());
    expect(peekComposerQuotes("s")).toEqual([]);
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

  it("stays open with its reply for a press in the card while the page keeps the selection", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "half a reply" } });
    // A browser that keeps the page selection while the input has the cursor: the selection is still the quoted text.
    const text = screen.getByTestId("first").querySelector("p")!.firstChild!;
    const kept = document.createRange();
    kept.setStart(text, 0);
    kept.setEnd(text, text.nodeValue!.length);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(kept);
    await press(cardInput());
    expect(cardInput().value).toBe("half a reply");
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("makes an item with no reply on Enter in an empty input, and with the button", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    await quoteDrag("second", "second");
    fireEvent.click(screen.getByRole("button", { name: "Add to the message" }));
    expect(items("s")).toEqual([
      { quote: "first message text", reply: "" },
      { quote: "second message text", reply: "" },
    ]);
  });

  it("keeps a new line on Shift and Enter and makes no item", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    expect(fireEvent.keyDown(cardInput(), { key: "Enter", shiftKey: true })).toBe(true);
    expect(screen.getByTestId("quote-card")).toBeTruthy();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("does not submit on the Enter that ends an input method composition", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "\u65e5\u672c" } });
    expect(fireEvent.keyDown(cardInput(), { key: "Enter", keyCode: 229, isComposing: true })).toBe(true);
    expect(screen.getByTestId("quote-card")).toBeTruthy();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("gives each of two selections its own reply", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "reply one" } });
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    await quoteDrag("second", "second");
    expect(cardInput().value).toBe("");
    fireEvent.change(cardInput(), { target: { value: "reply two" } });
    fireEvent.keyDown(cardInput(), { key: "Enter" });
    expect(items("s")).toEqual([
      { quote: "first message text", reply: "reply one" },
      { quote: "second message text", reply: "reply two" },
    ]);
  });

  it("shows no Quote button for a selection across two messages, in the composer, or outside a message", async () => {
    render(<Feed />);
    await drag("first", "second");
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    await drag("composer-row", "composer-row");
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    await drag("settings", "settings");
    expect(screen.queryByTestId("quote-offer")).toBeNull();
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

  it("adds the item of a pressed-away card when the button is up, not while it is down", async () => {
    render(<Feed />);
    await quoteDrag("second", "second");
    fireEvent.change(cardInput(), { target: { value: "keep this" } });
    // A row that goes in during the press moves the transcript below the pointer of a new selection.
    fireEvent.mouseDown(screen.getByTestId("first"));
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
    fireEvent.mouseUp(screen.getByTestId("first"));
    expect(items("s")).toEqual([{ quote: "second message text", reply: "keep this" }]);
  });

  it.each([
    ["a context menu", () => fireEvent.contextMenu(screen.getByTestId("settings"))],
    ["a change to a different window", () => fireEvent.blur(window)],
    ["a change of the session", () => cleanup()],
  ])("adds the item of a pressed-away card at %s, when no release comes", async (_name, end) => {
    render(<Feed />);
    await quoteDrag("second", "second");
    fireEvent.change(cardInput(), { target: { value: "keep this" } });
    fireEvent.mouseDown(screen.getByTestId("settings"));
    await frame();
    expect(peekComposerQuotes("s")).toEqual([]);
    end();
    expect(items("s")).toEqual([{ quote: "second message text", reply: "keep this" }]);
  });

  it("closes with no item on a press elsewhere when no reply is typed", async () => {
    render(<Feed />);
    await quoteDrag("second", "second");
    fireEvent.change(cardInput(), { target: { value: "  " } });
    await press(screen.getByTestId("settings"));
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("stays open for a press inside the card", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "typed" } });
    await press(screen.getByTestId("quote-card-preview"));
    expect(screen.getByTestId("quote-card")).toBeTruthy();
    expect(cardInput().value).toBe("typed");
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("opens the card of a new selection with an empty input, and keeps the typed reply of the old card as an item", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "for the first" } });
    await quoteDrag("second", "second");
    fireEvent.click(screen.getByTestId("second"));
    await frame();
    expect(screen.getByTestId("quote-card-preview").textContent).toBe("second message text");
    expect(cardInput().value).toBe("");
    expect(items("s")).toEqual([{ quote: "first message text", reply: "for the first" }]);
  });

  it("replaces a card that has no reply with the card of a new selection, with no item", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    await quoteDrag("second", "second");
    expect(screen.getByTestId("quote-card-preview").textContent).toBe("second message text");
    expect(peekComposerQuotes("s")).toEqual([]);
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

  it("keeps a typed reply as an item when its message goes away", async () => {
    const view = render(<Feed />);
    await quoteDrag("second", "second");
    fireEvent.change(cardInput(), { target: { value: "typed before the change" } });
    view.rerender(<Feed second={false} />);
    await frame();
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(items("s")).toEqual([{ quote: "second message text", reply: "typed before the change" }]);
  });

  it("closes a card with no reply when its text leaves the view, and keeps a card with a reply", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.change(cardInput(), { target: { value: "typed" } });
    Range.prototype.getBoundingClientRect = () => ({ ...TEXT, top: -50, bottom: -30, y: -50 });
    fireEvent.scroll(screen.getByTestId("host"));
    await frame();
    expect(cardInput().value).toBe("typed");
    fireEvent.change(cardInput(), { target: { value: "" } });
    fireEvent.scroll(screen.getByTestId("host"));
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("stays open while its text is in the view during a scroll", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    Range.prototype.getBoundingClientRect = () => ({ ...TEXT, top: 300, bottom: 320, y: 300 });
    fireEvent.scroll(screen.getByTestId("host"));
    await frame();
    expect(screen.getByTestId("quote-card")).toBeTruthy();
  });

  it("opens again for a new drag over the text that Escape closed it for", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
    fireEvent.keyDown(cardInput(), { key: "Escape" });
    await frame();
    expect(screen.queryByTestId("quote-card")).toBeNull();
    fireEvent.mouseUp(screen.getByTestId("first"));
    await frame();
    expect(screen.queryByTestId("quote-offer")).toBeNull();
    await drag("first", "first");
    expect(screen.getByTestId("quote-offer")).toBeTruthy();
  });

  it("copies the quoted text when no text is selected in the input", async () => {
    render(<Feed />);
    await quoteDrag("first", "first");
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

/** A user message as a send writes it: the model text, and the literal text with the layout marks. */
const sentMessage = (input: QuotedInput) =>
  ({ role: "user" as const, text: composeQuotedMessage(input), literal: composeQuotedLiteral(input) });

const parts = () =>
  Array.from(document.querySelectorAll("[data-part]"), (part) => [part.getAttribute("data-part"), part.textContent]);

describe("a sent quote in the transcript", () => {
  it("shows each quote block with its reply directly below it, then the composer text", () => {
    const sent = [
      { quote: "Open for you\n\n- first item\n- second item", reply: "do the first item" },
      { quote: "```python\nprint(1)\n```", reply: "run this" },
    ];
    const msg = sentMessage({ items: sent, text: "a general note" });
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
    const msg = sentMessage({ items: sent, text: "> typed too" });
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
    const msg = sentMessage({ items: [], text: typed });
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
