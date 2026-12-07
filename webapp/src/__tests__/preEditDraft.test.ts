import { describe, expect, it } from "vitest";
import {
  restoredPreEditDraft,
  restoredPreEditQuotes,
  stashPreEditDraft,
} from "../components/conversation/preEditDraft";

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

  it("does not carry text into another session", () => {
    const held = stashPreEditDraft(null, "s1", "half a prompt", ["a quote"], false);
    expect(restoredPreEditDraft(held, "s2")).toBe("");
    expect(restoredPreEditQuotes(held, "s2", [])).toEqual([]);
    expect(stashPreEditDraft(held, "s2", "other", [], true)).toEqual({ sessionId: "s2", text: "other", quotes: [] });
  });

  it("gives an empty composer when nothing is held", () => {
    expect(restoredPreEditDraft(null, "s1")).toBe("");
    expect(restoredPreEditQuotes(null, "s1", [])).toEqual([]);
  });

  it("sets the quote chips aside with the text and gives them back", () => {
    const held = stashPreEditDraft(null, "s1", "half a prompt", ["first", "second"], false);
    expect(held?.quotes).toEqual(["first", "second"]);
    expect(restoredPreEditQuotes(held, "s1", [])).toEqual(["first", "second"]);
  });

  it("keeps the first chips when a second message is edited", () => {
    const first = stashPreEditDraft(null, "s1", "", ["first"], false);
    const second = stashPreEditDraft(first, "s1", "old message", ["made in the edit"], true);
    expect(second).toBe(first);
  });

  it("keeps a chip that was made while the edit was open, after the stashed ones", () => {
    const held = stashPreEditDraft(null, "s1", "", ["first"], false);
    expect(restoredPreEditQuotes(held, "s1", ["made in the edit", "first"])).toEqual(["first", "made in the edit"]);
  });
});
