import { afterEach, describe, expect, it, vi } from "vitest";
import { addComposerQuote, clearComposerDraftCache, dropComposerQuotes, flushComposerQuoteStore, forgetComposerDraftMemory, noteSessionSeals, peekComposerDraft, peekComposerQuotes, setComposerQuoteReply, setComposerQuotes, subscribeComposerQuotes, writeComposerDraft } from "../components/conversation/composerDraftCache";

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

  it("drops a stored entry that is not a quote", () => {
    localStorage.setItem(STORE_KEY, JSON.stringify({
      odd: { text: "", at: 1, quotes: ["", 4, null, { reply: "no quote" }, { quote: "good", reply: 7 }, { quote: "kept", reply: "r" }] },
    }));
    expect(items("odd")).toEqual([
      { quote: "good", reply: "" },
      { quote: "kept", reply: "r" },
    ]);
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
});
