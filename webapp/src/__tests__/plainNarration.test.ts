import { describe, expect, it } from "vitest";
import { cutText, normalizePlainTextNarration, plainBlocks } from "../lib/plainNarration";

describe("plain narration", () => {
  it.each([
    ["**Plan:** read `a.py` and [the doc](x.md)", "Plan: read a.py and the doc"],
    ["an *emphasis* here, a*b*c stays", "an emphasis here, a*b*c stays"],
    ["***both*** and **one****two**", "both and one two"],
    ["**Still streams", "**Still streams"],
    ["see [a](https://x.y/a_(b)) now", "see a now"],
    ['he said "*hi*" loudly', 'he said "hi" loudly'],
    ["compute `x`**2 now", "compute x**2 now"],
    ["x**2 + y**2 and 2**-1", "x**2 + y**2 and 2**-1"],
    ["compute 2 * 3 * 4 now", "compute 2 * 3 * 4 now"],
    ["compute 2**3 and 4 ** 5 here", "compute 2**3 and 4 ** 5 here"],
    ["2**3 and 4**5", "2**3 and 4**5"],
    ["rename my__var__name in __init__", "rename my__var__name in __init__"],
    ["pass `**kwargs` and `*args*` on", "pass **kwargs and *args* on"],
    ["**use `a**b` now**", "use a**b now"],
    ["use ``a`b`` here", "use a`b here"],
    ["use `` `a` `` here", "use `a` here"],
    ["run `a****b` and ![logo][l]", "run a****b and ![logo][l]"],
    ["see [](x.md) now", "see  now"],
    ["2**-1 and x**.5", "2**-1 and x**.5"],
    ["__two words__ and ~~old~~", "two words and old"],
    ["\u5148**\u68c0\u67e5**\u6587\u4ef6", "\u5148\u68c0\u67e5\u6587\u4ef6"],
  ])("%s", (line, plain) => {
    expect(normalizePlainTextNarration(line)).toBe(plain);
  });

  it("keeps the lines and drops the headings and the blank ends", () => {
    expect(normalizePlainTextNarration("\n## Plan:\r\n**Read** it.  \n\n")).toBe("Plan:\nRead it.");
    expect(normalizePlainTextNarration("`# comment` explains")).toBe("# comment explains");
  });

  it("leaves code spans for a text that Markdown draws", () => {
    expect(normalizePlainTextNarration("**Read** `a**b`", true)).toBe("Read `a**b`");
  });

  it("gives the words of each block", () => {
    expect(plainBlocks("# Title\n\n1. Open *it*\n2. Shut\n\n> quote\n\n---\n\n| a | b |\n| - | - |\n| c | d |\n\n```py\nrun()\n```"))
      .toEqual(["Title", "Open it", "Shut", "quote", "a b", "c d", "run()"]);
  });

  it("keeps the words of an image that is a reference", () => {
    expect(normalizePlainTextNarration("See ![logo][l].\n\n[l]: x.png")).toBe("See logo.");
    expect(normalizePlainTextNarration("See [the doc][d] now.\n\n[d]: x.md")).toBe("See the doc now.");
    expect(plainBlocks("See ![logo][l].\n\n[l]: x.png")).toEqual(["See logo."]);
  });

  it("cuts by whole characters", () => {
    expect(cutText("ab\u{1f600}c", 3)).toBe("ab\u{1f600}");
    expect(cutText("ab", 3)).toBe("ab");
    expect(cutText("e\u0301e\u0301", 1)).toBe("e\u0301");
    expect(cutText("a\u{1f468}\u200d\u{1f469}\u200d\u{1f467}b", 2)).toBe("a\u{1f468}\u200d\u{1f469}\u200d\u{1f467}");
  });
});
