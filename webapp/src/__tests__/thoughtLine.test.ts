import { describe, expect, it } from "vitest";
import { thoughtLine } from "../lib/thoughtLine";

// The Rune client has the same examples (`thought_fold.rs`).
describe("thoughtLine", () => {
  it("is the first words of a finished thought, with no list marks", () => {
    expect(thoughtLine("Already seeing issues:\n\n- Sidebar has 14 items\n- Modal", false))
      .toBe("Already seeing issues: Sidebar has 14 items Modal");
    expect(thoughtLine("\n  ", false)).toBe("");
    expect(Array.from(thoughtLine("\u{1f600}".repeat(600), false))).toHaveLength(260);
  });

  it("is the newest finished sentence of a live thought", () => {
    expect(thoughtLine("I read the file. Now I check the modal. Then the", true)).toBe("Now I check the modal.");
    expect(thoughtLine("I read a.ts and v1.2 first", true)).toBe("");
    expect(thoughtLine("Look at every screen first.\n\nOk.\n", true)).toBe("Look at every screen first. Ok.");
  });
});
