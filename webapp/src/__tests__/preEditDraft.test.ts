import { describe, expect, it } from "vitest";
import type { ComposerQuote } from "../components/conversation/composerDraftCache";
import {
  restoredPreEditDraft,
  restoredPreEditQuotes,
  sentComposerContent,
  stashPreEditDraft,
} from "../components/conversation/preEditDraft";
import { composeQuotedLiteral, composeQuotedMessage } from "../lib/quotedInput";

const item = (id: string, quote: string, reply = ""): ComposerQuote => ({ id, quote, reply });

describe("pre-edit composer draft", () => {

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

  it("keeps an item that was made while the edit was open, after the stashed ones", () => {
    const unsent = [item("a", "first", "reply one")];
    const held = { ...stashPreEditDraft(null, "s1", "", unsent, false), loaded: ["m1"] };
    const made = item("n", "made in the edit", "new reply");
    expect(restoredPreEditQuotes(held, "s1", [item("m1", "old quote"), made])).toEqual([...unsent, made]);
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
});
