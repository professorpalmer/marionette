import { afterEach, describe, expect, it, vi } from "vitest";
import {
  addComposerQuote,
  clearComposerDraftCache,
  clearComposerQuotes,
  dropComposerDraft,
  dropComposerQuotes,
  forgetComposerDraftMemory,
  noteSessionSeals,
  peekComposerDraft,
  peekComposerQuotes,
  setComposerQuotes,
  subscribeComposerQuotes,
  writeComposerDraft,
} from "../components/conversation/composerDraftCache";

const STORE_KEY = "marionette.composerDrafts.v1";
const stored = () => localStorage.getItem(STORE_KEY) || "";

afterEach(() => {
  clearComposerDraftCache();
});

describe("composer quote chips", () => {
  it("keeps quotes in the order of the clicks", () => {
    addComposerQuote("s", "first");
    addComposerQuote("s", "second");
    expect(peekComposerQuotes("s")).toEqual(["first", "second"]);
  });

  it("ignores blank text and a quote that is already a chip", () => {
    addComposerQuote("s", "same");
    addComposerQuote("s", "  same \n");
    addComposerQuote("s", "   ");
    expect(peekComposerQuotes("s")).toEqual(["same"]);
  });

  it("removes one chip, the chips that a send carried, or all of them", () => {
    for (const quote of ["a", "b", "c", "d"]) addComposerQuote("s", quote);
    dropComposerQuotes("s", ["b"]);
    expect(peekComposerQuotes("s")).toEqual(["a", "c", "d"]);
    dropComposerQuotes("s", ["a", "c"]);
    expect(peekComposerQuotes("s")).toEqual(["d"]);
    clearComposerQuotes("s");
    expect(peekComposerQuotes("s")).toEqual([]);
  });

  it("puts a whole chip list in place, and tells a listener only of a change", () => {
    addComposerQuote("s1", "made in the edit");
    let calls = 0;
    const stop = subscribeComposerQuotes(() => { calls += 1; });
    setComposerQuotes("s1", ["first", "made in the edit"]);
    expect(peekComposerQuotes("s1")).toEqual(["first", "made in the edit"]);
    setComposerQuotes("s1", ["first", "made in the edit"]);
    expect(calls).toBe(1);
    setComposerQuotes("s1", []);
    expect(peekComposerQuotes("s1")).toEqual([]);
    stop();
  });

  it("keeps the chips of each session apart", () => {
    addComposerQuote("one", "from one");
    addComposerQuote("two", "from two");
    expect(peekComposerQuotes("one")).toEqual(["from one"]);
    expect(peekComposerQuotes("two")).toEqual(["from two"]);
    expect(peekComposerQuotes("three")).toEqual([]);
    clearComposerQuotes("one");
    expect(peekComposerQuotes("two")).toEqual(["from two"]);
  });

  it("gives the same array until the quotes change, and tells a listener of each change", () => {
    const listener = vi.fn();
    const stop = subscribeComposerQuotes(listener);
    expect(peekComposerQuotes("s")).toBe(peekComposerQuotes("s"));
    addComposerQuote("s", "one");
    const first = peekComposerQuotes("s");
    expect(peekComposerQuotes("s")).toBe(first);
    addComposerQuote("s", "one");
    expect(listener).toHaveBeenCalledTimes(1);
    dropComposerQuotes("s", ["one"]);
    expect(listener).toHaveBeenCalledTimes(2);
    expect(peekComposerQuotes("s")).not.toBe(first);
    stop();
    addComposerQuote("s", "two");
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("gives the chips back after a reload for a session that is not encrypted", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "kept quote");
    writeComposerDraft("plain", "typed reply");
    forgetComposerDraftMemory();
    expect(peekComposerQuotes("plain")).toEqual(["kept quote"]);
    expect(peekComposerDraft("plain")).toBe("typed reply");
  });

  it("keeps chips with no typed text, and typed text when the last chip goes", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "only a quote");
    forgetComposerDraftMemory();
    expect(peekComposerQuotes("plain")).toEqual(["only a quote"]);
    noteSessionSeals([{ id: "plain" }]);
    writeComposerDraft("plain", "words");
    clearComposerQuotes("plain");
    forgetComposerDraftMemory();
    expect(peekComposerQuotes("plain")).toEqual([]);
    expect(peekComposerDraft("plain")).toBe("words");
  });

  it("removes the stored draft when the text and the chips are gone", () => {
    noteSessionSeals([{ id: "plain" }]);
    addComposerQuote("plain", "quote");
    writeComposerDraft("plain", "words");
    writeComposerDraft("plain", "");
    expect(stored()).toContain("quote");
    clearComposerQuotes("plain");
    expect(stored()).toBe("");
  });

  it("keeps the chips of an encrypted session out of localStorage", () => {
    noteSessionSeals([{ id: "secret", sealed: true }]);
    addComposerQuote("secret", "private quote");
    expect(peekComposerQuotes("secret")).toEqual(["private quote"]);
    expect(stored()).not.toContain("private quote");
    forgetComposerDraftMemory();
    expect(peekComposerQuotes("secret")).toEqual([]);
  });

  it("keeps chips in memory until a session list says the session is not encrypted", () => {
    addComposerQuote("new", "quoted before the list came");
    expect(stored()).toBe("");
    noteSessionSeals([{ id: "new" }]);
    expect(stored()).toContain("quoted before the list came");
  });

  it("removes stored chips when the session turns out to be encrypted", () => {
    noteSessionSeals([{ id: "s" }]);
    addComposerQuote("s", "quote");
    noteSessionSeals([{ id: "s", sealed: true }]);
    expect(stored()).toBe("");
    addComposerQuote("s", "more");
    expect(stored()).toBe("");
    expect(peekComposerQuotes("s")).toEqual(["quote", "more"]);
  });

  it("removes the chips of a deleted session", () => {
    noteSessionSeals([{ id: "gone" }]);
    addComposerQuote("gone", "quote");
    dropComposerDraft("gone");
    expect(peekComposerQuotes("gone")).toEqual([]);
    expect(stored()).toBe("");
  });

  it("keeps the chips of a composer that has no session yet in memory", () => {
    addComposerQuote("", "no session yet");
    expect(peekComposerQuotes("")).toEqual(["no session yet"]);
    expect(stored()).toBe("");
  });
});
