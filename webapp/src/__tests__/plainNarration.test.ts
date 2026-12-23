import { describe, expect, it } from "vitest";
import { cutText, normalizePlainTextNarration, plainInline } from "../lib/plainNarration";

// The Rune client has the same examples (`thought_fold.rs`).
describe("plainInline", () => {
  it.each([
    ["**Plan:** read `a.py` and [the doc](x.md)", "Plan: read a.py and the doc"],
    ["an *emphasis* here, a*b*c stays", "an emphasis here, a*b*c stays"],
    ["***both*** and **one****two**", "both and onetwo"],
    ["**Still streams", "Still streams"],
    ["it ends **", "it ends "],
    ["compute 2 * 3 * 4 now", "compute 2 * 3 * 4 now"],
    ["compute 2**3 and 4 ** 5 here", "compute 2**3 and 4 ** 5 here"],
    ["2**3 and 4**5", "2**3 and 4**5"],
    ["rename my__var__name in __init__", "rename my__var__name in __init__"],
    ["pass `**kwargs` and `*args*` on", "pass **kwargs and *args* on"],
    ["**use `a**b` now**", "use a**b now"],
    ["__two words__ and ~~old~~", "two words and old"],
    ["\u5148**\u68c0\u67e5**\u6587\u4ef6", "\u5148\u68c0\u67e5\u6587\u4ef6"],
  ])("%s", (line, plain) => {
    expect(plainInline(line)).toBe(plain);
  });

  it("keeps the lines and drops the headings and the blank ends", () => {
    expect(normalizePlainTextNarration("\n## Plan:\r\n**Read** it.  \n\n")).toBe("Plan:\nRead it.");
    expect(normalizePlainTextNarration("`# comment` explains")).toBe("# comment explains");
  });

  it("cuts by whole characters", () => {
    expect(cutText("ab\u{1f600}c", 3)).toBe("ab\u{1f600}");
    expect(cutText("ab", 3)).toBe("ab");
  });
});
