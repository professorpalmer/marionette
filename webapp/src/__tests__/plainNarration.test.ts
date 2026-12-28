import { describe, expect, it } from "vitest";
import { normalizePlainTextNarration, plainBlocks } from "../lib/plainNarration";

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

  it("keeps the words of an image that is a reference", () => {
    expect(normalizePlainTextNarration("See ![logo][l].\n\n[l]: x.png")).toBe("See logo.");
    expect(normalizePlainTextNarration("See [the doc][d] now.\n\n[d]: x.md")).toBe("See the doc now.");
    expect(plainBlocks("See ![logo][l].\n\n[l]: x.png")).toEqual(["See logo."]);
  });
});
