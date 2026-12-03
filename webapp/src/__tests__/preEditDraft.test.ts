import { describe, expect, it } from "vitest";
import { restoredPreEditDraft, stashPreEditDraft } from "../components/conversation/preEditDraft";

describe("pre-edit composer draft", () => {
  it("gives the typed text back after an edit is cancelled", () => {
    const held = stashPreEditDraft(null, "s1", "half a prompt", false);
    expect(restoredPreEditDraft(held, "s1")).toBe("half a prompt");
  });

  it("keeps the first text when a second message is edited", () => {
    const first = stashPreEditDraft(null, "s1", "half a prompt", false);
    const second = stashPreEditDraft(first, "s1", "text of the old message", true);
    expect(restoredPreEditDraft(second, "s1")).toBe("half a prompt");
  });

  it("does not carry text into another session", () => {
    const held = stashPreEditDraft(null, "s1", "half a prompt", false);
    expect(restoredPreEditDraft(held, "s2")).toBe("");
    expect(stashPreEditDraft(held, "s2", "other", true)).toEqual({ sessionId: "s2", text: "other" });
  });

  it("gives an empty composer when nothing is held", () => {
    expect(restoredPreEditDraft(null, "s1")).toBe("");
  });
});
