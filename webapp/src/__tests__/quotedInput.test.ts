import { describe, expect, it } from "vitest";
import { composeQuotedLiteral, composeQuotedMessage, composeQuotedSubmission, hasLayoutMarks, normalQuotedInput, parseQuotedLiteral, QUOTE_LINE_MARK, quoteSegments, TEXT_START_MARK, withoutLayoutMarks, type QuotedInput } from "../lib/quotedInput";

const Q = QUOTE_LINE_MARK;
const T = TEXT_START_MARK;

describe("the literal text of an input", () => {
  const items = [
    { quote: "first\n\nquote", reply: "reply one" },
    { quote: "second", reply: "" },
  ];

  it("gives a send both texts, with the terminal selection only in the model text", () => {
    const quotes = [{ quote: "a quote", reply: "a reply" }];
    expect(composeQuotedSubmission(quotes, "see @terminal", "see\n```\n$ ls\n```")).toEqual({
      text: "> a quote\n\na reply\n\nsee\n```\n$ ls\n```",
      original_text: `${Q}> a quote\n\na reply\n\n${T}see @terminal`,
    });
    expect(composeQuotedSubmission([], "plain")).toEqual({ text: "plain", original_text: "plain" });
  });
});

/** A small generator with a seed, so a failure can be run again. */
function generator(seed: number) {
  let state = seed >>> 0;
  const next = () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const below = (n: number) => Math.floor(next() * n);
  const PIECES = [
    "a", "word", "two words", " ", "  ", "\t", "\n", "\n\n", "\r\n", "\r", ">", "> ", ">>> ", "> > ",
    "```", "```ts\n", "- ", "1. ", "# ", "|", "<!-- reply -->", "<!-- reply 2 -->\n", Q, T, `${Q}> `, `\n${Q}`, `\n${T}`,
    " ", " ", "﻿", "é", "\u{1d54f}", "\\", "`code`",
  ];
  const text = (most: number) => Array.from({ length: below(most + 1) }, () => PIECES[below(PIECES.length)]).join("");
  const input = (): QuotedInput => ({
    items: Array.from({ length: below(5) }, () => ({ quote: text(8), reply: below(3) ? text(8) : "" })),
    text: below(4) ? text(8) : "",
  });
  return { text, input };
}

describe("the round trip of generated inputs", () => {
  const CASES = 4000;

  it("parses each literal text back to the normal form of its input", () => {
    const make = generator(20261207);
    for (let n = 0; n < CASES; n += 1) {
      const input = make.input();
      const normal = normalQuotedInput(input);
      const literal = composeQuotedLiteral(input);
      expect(parseQuotedLiteral(literal), `case ${n}: ${JSON.stringify(input)}`).toEqual(normal);
      expect(normalQuotedInput(normal), `case ${n}: the normal form changed`).toEqual(normal);
      expect(composeQuotedLiteral(normal), `case ${n}: the literal text of the normal form`).toBe(literal);
    }
  });

  it("gives the model the literal text with the marks removed, and no other text", () => {
    const make = generator(703);
    for (let n = 0; n < CASES; n += 1) {
      const input = make.input();
      const literal = composeQuotedLiteral(input);
      const model = composeQuotedMessage(input);
      expect(model, `case ${n}: ${JSON.stringify(input)}`).toBe(withoutLayoutMarks(literal));
      expect(hasLayoutMarks(model)).toBe(false);
    }
  });
});

describe("a message that v0.9.703 sent, with no layout mark", () => {
  // The text of a user row that the server stored for a send of v0.9.703 (session 49a2fa522bd2 of the release proof).
  const SENT_BY_V0_9_703 = "> Open for you\n>\n> - The Puppetmaster entries in the two Cursor files keep the old form.\n> - An open session keeps its old MCP server until a restart.\n> - The score effect is not measured.\n\n> ```bash\n> cd webapp && npx tsc -b\n> npm test\n> ```\n\nDo the first item now.";

  it("shows the stored message as its two quotes and the one reply after them", () => {
    expect(quoteSegments(SENT_BY_V0_9_703)).toEqual([
      {
        kind: "quote",
        text: "Open for you\n\n- The Puppetmaster entries in the two Cursor files keep the old form.\n- An open session keeps its old MCP server until a restart.\n- The score effect is not measured.",
      },
      { kind: "quote", text: "```bash\ncd webapp && npx tsc -b\nnpm test\n```" },
      { kind: "text", text: "Do the first item now." },
    ]);
  });
});
