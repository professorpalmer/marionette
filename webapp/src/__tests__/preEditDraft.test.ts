import { describe, expect, it } from "vitest";
import type { ComposerQuote } from "../components/conversation/composerDraftCache";
import {
  restoredPreEditDraft,
  restoredPreEditQuotes,
  sentComposerContent,
  stashPreEditDraft,
} from "../components/conversation/preEditDraft";
import { composeQuotedLiteral, composeQuotedMessage, composeQuotedSubmission } from "../lib/quotedInput";

const item = (id: string, quote: string, reply = ""): ComposerQuote => ({ id, quote, reply });

describe("pre-edit composer draft", () => {
  it("gives the typed text back after an edit is cancelled", () => {
    const held = stashPreEditDraft(null, "s1", "half a prompt", [], false);
    expect(restoredPreEditDraft(held, "s1")).toBe("half a prompt");
  });

  it("keeps the first text when a second message is edited", () => {
    const first = stashPreEditDraft(null, "s1", "half a prompt", [], false);
    const second = stashPreEditDraft(first, "s1", "text of the old message", [], true);
    expect(restoredPreEditDraft(second, "s1")).toBe("half a prompt");
  });

  it("does not carry text or items into another session", () => {
    const held = stashPreEditDraft(null, "s1", "half a prompt", [item("a", "a quote", "its reply")], false);
    expect(restoredPreEditDraft(held, "s2")).toBe("");
    expect(restoredPreEditQuotes(held, "s2", [])).toEqual([]);
    expect(stashPreEditDraft(held, "s2", "other", [], true)).toEqual({ sessionId: "s2", text: "other", quotes: [], loaded: [] });
  });

  it("gives an empty composer when nothing is held", () => {
    expect(restoredPreEditDraft(null, "s1")).toBe("");
    expect(restoredPreEditQuotes(null, "s1", [])).toEqual([]);
  });

  it("sets the quote items aside with their replies and gives them back", () => {
    const unsent = [item("a", "first", "reply one"), item("b", "second")];
    const held = stashPreEditDraft(null, "s1", "half a prompt", unsent, false);
    expect(held.quotes).toEqual(unsent);
    expect(restoredPreEditQuotes(held, "s1", [])).toEqual(unsent);
  });

  it("does not give back the items that the edit loaded from the old message", () => {
    const unsent = [item("a", "unsent", "unsent reply")];
    const held = { ...stashPreEditDraft(null, "s1", "", unsent, false), loaded: ["m1", "m2"] };
    const inComposer = [item("m1", "old quote", "old reply"), item("m2", "old quote two")];
    expect(restoredPreEditQuotes(held, "s1", inComposer)).toEqual(unsent);
  });

  it("keeps an item that was made while the edit was open, after the stashed ones", () => {
    const unsent = [item("a", "first", "reply one")];
    const held = { ...stashPreEditDraft(null, "s1", "", unsent, false), loaded: ["m1"] };
    const made = item("n", "made in the edit", "new reply");
    expect(restoredPreEditQuotes(held, "s1", [item("m1", "old quote"), made])).toEqual([...unsent, made]);
  });

  it("keeps the first items when a second message is edited, with the items made in the first edit", () => {
    const unsent = [item("a", "first", "reply one")];
    const first = { ...stashPreEditDraft(null, "s1", "typed", unsent, false), loaded: ["m1"] };
    const made = item("n", "made in the edit");
    const second = stashPreEditDraft(first, "s1", "old message", [item("m1", "old quote"), made], true);
    expect(second).toEqual({ sessionId: "s1", text: "typed", quotes: [...unsent, made], loaded: [] });
  });
});

describe("the composer content of a sent message that an edit opens", () => {
  const items = [
    { quote: "first quote", reply: "reply one\n> typed" },
    { quote: "second quote", reply: "" },
  ];

  it("gives the items with their replies and the typed text", () => {
    const literal = composeQuotedLiteral({ items, text: "general text" });
    expect(sentComposerContent(literal, composeQuotedMessage({ items, text: "general text" }))).toEqual({ items, text: "general text" });
    expect(sentComposerContent(composeQuotedLiteral({ items, text: "" }), composeQuotedMessage({ items, text: "" }))).toEqual({ items, text: "" });
  });

  it("reads the literal text that the server gives back with no space at its ends", () => {
    const sent = composeQuotedSubmission(items, "general text \n");
    expect(sentComposerContent(sent.original_text.trim(), sent.text.trim())).toEqual({ items, text: "general text" });
  });

  it("gives nothing for a message with no layout mark, as v0.9.703 sent it", () => {
    expect(sentComposerContent(undefined, "> a quote\n\nmy reply")).toBeNull();
    expect(sentComposerContent("> a quote\n\nmy reply", "> a quote\n\nmy reply")).toBeNull();
  });

  it("takes the typed text from the model text, which can have a terminal selection", () => {
    const sent = composeQuotedSubmission(items, "see @terminal", "see\n```\n$ ls -la\n```");
    expect(sentComposerContent(sent.original_text, sent.text)).toEqual({ items, text: "see\n```\n$ ls -la\n```" });
  });

  it("gives nothing when the model text does not start with the items", () => {
    const literal = composeQuotedLiteral({ items, text: "general" });
    expect(sentComposerContent(literal, "some other text")).toBeNull();
    expect(sentComposerContent(literal, `${composeQuotedMessage({ items, text: "" })} and more on the same line`)).toBeNull();
  });
});

describe("an edit of a typed message that starts with a quote line", () => {
  it("has no item, so the edit opens the typed text", () => {
    const typed = "> typed by the user\n\nmore text";
    expect(sentComposerContent(composeQuotedLiteral({ items: [], text: typed }), typed)).toBeNull();
  });
});
