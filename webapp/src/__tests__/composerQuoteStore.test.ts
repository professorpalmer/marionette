import { afterEach, describe, expect, it, vi } from "vitest";
import {
  addComposerQuote,
  clearComposerDraftCache,
  clearComposerQuotes,
  dropComposerDraft,
  dropComposerQuotes,
  flushComposerQuoteStore,
  forgetComposerDraftMemory,
  noteSessionSeals,
  peekComposerDraft,
  peekComposerQuotes,
  setComposerQuoteReply,
  setComposerQuotes,
  subscribeComposerQuotes,
  writeComposerDraft,
} from "../components/conversation/composerDraftCache";

const STORE_KEY = "marionette.composerDrafts.v1";
const stored = () => localStorage.getItem(STORE_KEY) || "";

/** The items of a session without the page ids. */
const items = (sessionId: string) => peekComposerQuotes(sessionId).map(({ quote, reply }) => ({ quote, reply }));
const quotes = (sessionId: string) => peekComposerQuotes(sessionId).map((item) => item.quote);
const item = (sessionId: string, quote: string) => {
  const found = peekComposerQuotes(sessionId).find((entry) => entry.quote === quote);
  if (!found) throw new Error(`no item with the quote "${quote}"`);
  return found;
};

afterEach(() => {
  vi.useRealTimers();
  clearComposerDraftCache();
});

describe("composer quote items", () => {
  it("keeps each quote with its own reply, in the order made", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second");
    addComposerQuote("s", "third", "reply three");
    expect(items("s")).toEqual([
      { quote: "first", reply: "reply one" },
      { quote: "second", reply: "" },
      { quote: "third", reply: "reply three" },
    ]);
    expect(new Set(peekComposerQuotes("s").map((entry) => entry.id)).size).toBe(3);
  });

  it("ignores blank text and an item with the same quote and the same reply", () => {
    addComposerQuote("s", "same", "reply");
    addComposerQuote("s", "  same \n", " reply ");
    addComposerQuote("s", "   ", "a reply with no quote");
    expect(items("s")).toEqual([{ quote: "same", reply: "reply" }]);
  });

  it("keeps the same quote two times when the replies are different", () => {
    addComposerQuote("s", "same", "first point");
    addComposerQuote("s", "same", "second point");
    expect(items("s")).toEqual([
      { quote: "same", reply: "first point" },
      { quote: "same", reply: "second point" },
    ]);
  });

  it("changes the reply of one item only", () => {
    addComposerQuote("s", "first", "reply one");
    addComposerQuote("s", "second", "reply two");
    const before = peekComposerQuotes("s");
    setComposerQuoteReply("s", item("s", "second").id, "changed");
    expect(items("s")).toEqual([
      { quote: "first", reply: "reply one" },
      { quote: "second", reply: "changed" },
    ]);
    expect(peekComposerQuotes("s")[0]).toBe(before[0]);
    expect(peekComposerQuotes("s")[1].id).toBe(before[1].id);
  });

  it("removes one item, the items that a send carried, or all of them", () => {
    for (const quote of ["a", "b", "c", "d"]) addComposerQuote("s", quote, `reply to ${quote}`);
    dropComposerQuotes("s", [item("s", "b")]);
    expect(quotes("s")).toEqual(["a", "c", "d"]);
    dropComposerQuotes("s", [item("s", "a"), item("s", "c")]);
    expect(items("s")).toEqual([{ quote: "d", reply: "reply to d" }]);
    clearComposerQuotes("s");
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("removes only the item that was closed when two items have the same quote", () => {
    addComposerQuote("s", "same", "first point");
    addComposerQuote("s", "same", "second point");
    dropComposerQuotes("s", [peekComposerQuotes("s")[0]]);
    expect(items("s")).toEqual([{ quote: "same", reply: "second point" }]);
  });

  it("puts a whole item list in place, and tells a listener only of a change", () => {
    addComposerQuote("s1", "made in the edit", "its reply");
    const made = peekComposerQuotes("s1")[0];
    let calls = 0;
    const stop = subscribeComposerQuotes(() => { calls += 1; });
    setComposerQuotes("s1", [{ quote: "first", reply: "from the stash" }, made]);
    expect(items("s1")).toEqual([
      { quote: "first", reply: "from the stash" },
      { quote: "made in the edit", reply: "its reply" },
    ]);
    expect(peekComposerQuotes("s1")[1].id).toBe(made.id);
    setComposerQuotes("s1", peekComposerQuotes("s1"));
    expect(calls).toBe(1);
    setComposerQuotes("s1", []);
    expect(peekComposerQuotes("s1")).toEqual([]);
    stop();
  });

  it("keeps the items of each session apart", () => {
    addComposerQuote("one", "from one", "reply one");
    addComposerQuote("two", "from two", "reply two");
    expect(items("one")).toEqual([{ quote: "from one", reply: "reply one" }]);
    expect(items("two")).toEqual([{ quote: "from two", reply: "reply two" }]);
    expect(peekComposerQuotes("three")).toEqual([]);
    clearComposerQuotes("one");
    expect(quotes("two")).toEqual(["from two"]);
  });

  it("gives the same array until the items change, and tells a listener of each change", () => {
    const listener = vi.fn();
    const stop = subscribeComposerQuotes(listener);
    expect(peekComposerQuotes("s")).toBe(peekComposerQuotes("s"));
    addComposerQuote("s", "one");
    const first = peekComposerQuotes("s");
    expect(peekComposerQuotes("s")).toBe(first);
    addComposerQuote("s", "one");
    expect(listener).toHaveBeenCalledTimes(1);
    setComposerQuoteReply("s", first[0].id, "typed");
    expect(listener).toHaveBeenCalledTimes(2);
    setComposerQuoteReply("s", first[0].id, "typed");
    expect(listener).toHaveBeenCalledTimes(2);
    dropComposerQuotes("s", peekComposerQuotes("s"));
    expect(listener).toHaveBeenCalledTimes(3);
    expect(peekComposerQuotes("s")).not.toBe(first);
    stop();
    addComposerQuote("s", "two");
    expect(listener).toHaveBeenCalledTimes(3);
  });
});

describe("stored quote items", () => {
  it("gives the items with their replies back after a reload for a session that is not encrypted", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "kept quote", "kept reply");
    addComposerQuote("plain", "no reply");
    writeComposerDraft("plain", "typed text");
    forgetComposerDraftMemory();
    expect(items("plain")).toEqual([
      { quote: "kept quote", reply: "kept reply" },
      { quote: "no reply", reply: "" },
    ]);
    expect(peekComposerDraft("plain")).toBe("typed text");
  });

  it("loads the chips that v0.9.703 stored as items with no reply", () => {
    localStorage.setItem(STORE_KEY, JSON.stringify({
      old: { text: "one reply for all", at: 1, quotes: ["first chip", "second\nchip"] },
    }));
    expect(items("old")).toEqual([
      { quote: "first chip", reply: "" },
      { quote: "second\nchip", reply: "" },
    ]);
    expect(peekComposerDraft("old")).toBe("one reply for all");
  });

  it("drops a stored entry that is not a quote", () => {
    localStorage.setItem(STORE_KEY, JSON.stringify({
      odd: { text: "", at: 1, quotes: ["", 4, null, { reply: "no quote" }, { quote: "good", reply: 7 }, { quote: "kept", reply: "r" }] },
    }));
    expect(items("odd")).toEqual([
      { quote: "good", reply: "" },
      { quote: "kept", reply: "r" },
    ]);
  });

  it("stores a typed reply after a pause, and at once when the page goes away", () => {
    vi.useFakeTimers();
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "quote");
    const id = peekComposerQuotes("plain")[0].id;
    setComposerQuoteReply("plain", id, "typed re");
    expect(stored()).not.toContain("typed re");
    setComposerQuoteReply("plain", id, "typed reply");
    vi.advanceTimersByTime(299);
    expect(stored()).not.toContain("typed reply");
    vi.advanceTimersByTime(1);
    expect(stored()).toContain("typed reply");
    setComposerQuoteReply("plain", id, "last words");
    flushComposerQuoteStore();
    expect(stored()).toContain("last words");
    forgetComposerDraftMemory();
    expect(items("plain")).toEqual([{ quote: "quote", reply: "last words" }]);
  });

  it("does not store the page id of an item", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "quote", "reply");
    expect(JSON.parse(stored()).plain.quotes).toEqual([{ quote: "quote", reply: "reply" }]);
  });

  it("keeps items with no typed text, and typed text when the last item goes", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "only a quote");
    forgetComposerDraftMemory();
    expect(quotes("plain")).toEqual(["only a quote"]);
    noteSessionSeals([{ id: "plain" }]);
    writeComposerDraft("plain", "words");
    clearComposerQuotes("plain");
    forgetComposerDraftMemory();
    expect(peekComposerQuotes("plain")).toEqual([]);
    expect(peekComposerDraft("plain")).toBe("words");
  });

  it("removes the stored draft when the text and the items are gone", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "quote");
    writeComposerDraft("plain", "words");
    writeComposerDraft("plain", "");
    expect(stored()).toContain("quote");
    clearComposerQuotes("plain");
    expect(stored()).toBe("");
  });

  it("keeps the items and replies of an encrypted session out of localStorage", () => {
    vi.useFakeTimers();
    noteSessionSeals([{ id: "secret", sealed: true }]);
    addComposerQuote("secret", "private quote", "private reply");
    setComposerQuoteReply("secret", peekComposerQuotes("secret")[0].id, "changed private reply");
    vi.advanceTimersByTime(1000);
    flushComposerQuoteStore();
    expect(items("secret")).toEqual([{ quote: "private quote", reply: "changed private reply" }]);
    expect(stored()).not.toContain("private");
    forgetComposerDraftMemory();
    expect(peekComposerQuotes("secret")).toEqual([]);
  });

  it("keeps items in memory until a session list says the session is not encrypted", () => {
    addComposerQuote("new", "quoted before the list came", "with a reply");
    expect(stored()).toBe("");
    noteSessionSeals([{ id: "new" }]);
    expect(stored()).toContain("quoted before the list came");
    expect(stored()).toContain("with a reply");
  });

  it("removes stored items when the session turns out to be encrypted, also a reply that waits", () => {
    vi.useFakeTimers();
    noteSessionSeals([{ id: "s" }]);
    addComposerQuote("s", "quote");
    setComposerQuoteReply("s", peekComposerQuotes("s")[0].id, "waits for its pause");
    noteSessionSeals([{ id: "s", sealed: true }]);
    vi.advanceTimersByTime(1000);
    expect(stored()).toBe("");
    addComposerQuote("s", "more");
    expect(stored()).toBe("");
    expect(quotes("s")).toEqual(["quote", "more"]);
  });

  it("removes the items of a deleted session", () => {
    noteSessionSeals([{ id: "gone" }]);
    addComposerQuote("gone", "quote", "reply");
    dropComposerDraft("gone");
    expect(peekComposerQuotes("gone")).toEqual([]);
    expect(stored()).toBe("");
  });

  it("keeps the items of a composer that has no session yet in memory", () => {
    addComposerQuote("", "no session yet", "reply");
    expect(items("")).toEqual([{ quote: "no session yet", reply: "reply" }]);
    expect(stored()).toBe("");
  });
});
