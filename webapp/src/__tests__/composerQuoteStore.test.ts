import { afterEach, describe, expect, it, vi } from "vitest";
import {
  addComposerQuote,
  clearComposerDraftCache,
  clearComposerQuotes,
  dropComposerDraft,
  dropComposerQuotes,
  flushComposerQuoteStore,
  forgetComposerDraftMemory,
  loadComposerQuotes,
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
    addComposerQuote("s", "second", "");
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

  it("keeps an item in the form that a send writes: no layout mark, line feeds only", () => {
    addComposerQuote("s", "\uFDD0one\r\ntwo ", "\n\uFDD1  kept indent\r\nline two \n");
    expect(items("s")).toEqual([{ quote: "one\ntwo", reply: "  kept indent\nline two" }]);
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
    const stashed = { id: "stashed", quote: "first", reply: "from the stash" };
    let calls = 0;
    const stop = subscribeComposerQuotes(() => { calls += 1; });
    setComposerQuotes("s1", [stashed, made]);
    expect(peekComposerQuotes("s1")).toEqual([stashed, made]);
    setComposerQuotes("s1", peekComposerQuotes("s1"));
    expect(calls).toBe(1);
    setComposerQuotes("s1", []);
    expect(peekComposerQuotes("s1")).toEqual([]);
    stop();
  });

  it("replaces the items with the items of a sent message, and gives each a new id", () => {
    addComposerQuote("s1", "unsent", "its reply");
    const unsent = peekComposerQuotes("s1")[0];
    const loaded = loadComposerQuotes("s1", [{ quote: "sent one", reply: "reply one" }, { quote: "sent two", reply: "" }]);
    expect(peekComposerQuotes("s1")).toBe(loaded);
    expect(items("s1")).toEqual([{ quote: "sent one", reply: "reply one" }, { quote: "sent two", reply: "" }]);
    expect(new Set([unsent.id, ...loaded.map((entry) => entry.id)]).size).toBe(3);
    expect(loadComposerQuotes("s1", [])).toEqual([]);
    expect(peekComposerQuotes("s1")).toEqual([]);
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
    addComposerQuote("s", "one", "");
    const first = peekComposerQuotes("s");
    expect(peekComposerQuotes("s")).toBe(first);
    addComposerQuote("s", "one", "");
    expect(listener).toHaveBeenCalledTimes(1);
    setComposerQuoteReply("s", first[0].id, "typed");
    expect(listener).toHaveBeenCalledTimes(2);
    setComposerQuoteReply("s", first[0].id, "typed");
    expect(listener).toHaveBeenCalledTimes(2);
    dropComposerQuotes("s", peekComposerQuotes("s"));
    expect(listener).toHaveBeenCalledTimes(3);
    expect(peekComposerQuotes("s")).not.toBe(first);
    stop();
    addComposerQuote("s", "two", "");
    expect(listener).toHaveBeenCalledTimes(3);
  });
});

describe("items that a send carried", () => {
  it("keeps an item whose reply changed after the send took it", () => {
    addComposerQuote("s", "first", "A");
    addComposerQuote("s", "second", "B");
    const sent = peekComposerQuotes("s");
    setComposerQuoteReply("s", sent[0].id, "A, and also B");
    dropComposerQuotes("s", sent);
    expect(items("s")).toEqual([{ quote: "first", reply: "A, and also B" }]);
  });
});

describe("stored quote items", () => {
  it("gives the items with their replies back after a reload for a session that is not encrypted", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "kept quote", "kept reply");
    addComposerQuote("plain", "no reply", "");
    writeComposerDraft("plain", "typed text");
    forgetComposerDraftMemory();
    expect(items("plain")).toEqual([
      { quote: "kept quote", reply: "kept reply" },
      { quote: "no reply", reply: "" },
    ]);
    expect(peekComposerDraft("plain")).toBe("typed text");
  });

  it("loads the chips that v0.9.703 stored as items with no reply", () => {
    // The value that the draft store of v0.9.703 wrote for two quote chips and typed text.
    const STORED_BY_V0_9_703 = '{"49a2fa522bd2":{"text":"Do the first item now.","at":1796678785103,"quotes":["Open for you\\n\\n- The Puppetmaster entries in the two Cursor files keep the old form.\\n- An open session keeps its old MCP server until a restart.","```bash\\ncd webapp && npx tsc -b\\nnpm test\\n```"]}}';
    localStorage.setItem(STORE_KEY, STORED_BY_V0_9_703);
    expect(items("49a2fa522bd2")).toEqual([
      {
        quote: "Open for you\n\n- The Puppetmaster entries in the two Cursor files keep the old form.\n- An open session keeps its old MCP server until a restart.",
        reply: "",
      },
      { quote: "```bash\ncd webapp && npx tsc -b\nnpm test\n```", reply: "" },
    ]);
    expect(peekComposerDraft("49a2fa522bd2")).toBe("Do the first item now.");
  });

  it("keeps the chips of v0.9.703 when the session gets a new item", () => {
    localStorage.setItem(STORE_KEY, JSON.stringify({ old: { text: "", at: 1, quotes: ["first chip"] } }));
    noteSessionSeals([{ id: "old" }]);
    addComposerQuote("old", "new quote", "new reply");
    forgetComposerDraftMemory();
    expect(items("old")).toEqual([
      { quote: "first chip", reply: "" },
      { quote: "new quote", reply: "new reply" },
    ]);
  });

  it("reads a stored item in the form that a send writes, and drops a blank quote", () => {
    localStorage.setItem(STORE_KEY, JSON.stringify({
      raw: { text: "", at: 1, quotes: ["   ", { quote: "\n", reply: "lost" }, "chip \n", { quote: "a\r\nb ", reply: "\n\nr " }] },
    }));
    expect(items("raw")).toEqual([
      { quote: "chip", reply: "" },
      { quote: "a\nb", reply: "r" },
    ]);
    // The same quote again is the same item, not a second one.
    addComposerQuote("raw", "chip", "");
    expect(items("raw")).toHaveLength(2);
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
    addComposerQuote("plain", "quote", "");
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
    addComposerQuote("plain", "only a quote", "");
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
    addComposerQuote("plain", "quote", "");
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
    addComposerQuote("s", "quote", "");
    setComposerQuoteReply("s", peekComposerQuotes("s")[0].id, "waits for its pause");
    noteSessionSeals([{ id: "s", sealed: true }]);
    vi.advanceTimersByTime(1000);
    expect(stored()).toBe("");
    addComposerQuote("s", "more", "");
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
