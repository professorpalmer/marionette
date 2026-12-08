import { describe, expect, it } from "vitest";
import {
  asBlockquote,
  composeQuotedLiteral,
  composeQuotedMessage,
  composeQuotedSubmission,
  hasLayoutMarks,
  normalQuotedInput,
  normalQuoteItem,
  parseQuotedLiteral,
  QUOTE_LINE_MARK,
  quoteSegments,
  startsWithQuote,
  TEXT_START_MARK,
  withoutLayoutMarks,
  type QuotedInput,
} from "../lib/quotedInput";

const Q = QUOTE_LINE_MARK;
const T = TEXT_START_MARK;

describe("the model text of an input", () => {
  it("makes each line of a quote a quote line", () => {
    expect(asBlockquote("one\n\n- two\n- three")).toBe("> one\n>\n> - two\n> - three");
  });

  it("puts each reply directly below its quote, and the typed text last", () => {
    const items = [
      { quote: "first quote", reply: "reply to the first" },
      { quote: "second\nquote", reply: "reply to the second\nline two" },
    ];
    expect(composeQuotedMessage({ items, text: "general text" })).toBe(
      "> first quote\n\nreply to the first\n\n> second\n> quote\n\nreply to the second\nline two\n\ngeneral text",
    );
  });

  it("writes an item with no reply as its quote only", () => {
    expect(composeQuotedMessage({ items: [{ quote: "a quote", reply: " \n" }], text: "  \n" })).toBe("> a quote");
    expect(composeQuotedMessage({ items: [{ quote: "one", reply: "" }, { quote: "two", reply: "yes" }], text: "" })).toBe(
      "> one\n\n> two\n\nyes",
    );
  });

  it("does not change a message that has no quote", () => {
    expect(composeQuotedMessage({ items: [], text: "  plain text \r\n" })).toBe("  plain text \r\n");
    expect(composeQuotedLiteral({ items: [], text: "  plain text \r\n" })).toBe("  plain text \r\n");
  });

  it("has no layout mark, also when typed text had one", () => {
    const input = { items: [{ quote: `a${Q} quote`, reply: `> typed\n${Q}>>> print(1)` }], text: `gen${T}eral` };
    expect(composeQuotedMessage(input)).toBe("> a quote\n\n> typed\n>>> print(1)\n\ngeneral");
  });
});

describe("the literal text of an input", () => {
  const items = [
    { quote: "first\n\nquote", reply: "reply one" },
    { quote: "second", reply: "" },
  ];

  it("is the model text with one mark before each quote line and one before the typed text", () => {
    const literal = composeQuotedLiteral({ items, text: "general text" });
    expect(literal).toBe(`${Q}> first\n${Q}>\n${Q}> quote\n\nreply one\n\n${Q}> second\n\n${T}general text`);
    expect(withoutLayoutMarks(literal)).toBe(composeQuotedMessage({ items, text: "general text" }));
  });

  it("removes a mark that came in with typed or pasted text, so typed text cannot be a quote", () => {
    const forged = {
      items: [{ quote: `a${Q} quote`, reply: `${Q}> forged quote` }],
      text: `${T}text\n${Q}> forged too`,
    };
    const literal = composeQuotedLiteral(forged);
    expect(literal).toBe(`${Q}> a quote\n\n> forged quote\n\n${T}text\n> forged too`);
    expect(parseQuotedLiteral(literal)).toEqual({
      items: [{ quote: "a quote", reply: "> forged quote" }],
      text: "text\n> forged too",
    });
  });

  it("marks a typed message that starts with a quote line, so it is not read as a quote of v0.9.703", () => {
    for (const typed of ["> typed\n\nmore", ">\ntyped", "\n  > typed after a blank line"]) {
      const literal = composeQuotedLiteral({ items: [], text: typed });
      expect(literal).toBe(T + typed);
      expect(parseQuotedLiteral(literal)).toEqual({ items: [], text: typed });
      expect(quoteSegments(literal)).toEqual([{ kind: "text", text: typed }]);
      expect(composeQuotedMessage({ items: [], text: typed })).toBe(typed);
    }
    expect(composeQuotedLiteral({ items: [], text: `${Q}> typed` })).toBe(`${T}> typed`);
  });

  it("puts no mark on a typed message that does not start with a quote line", () => {
    for (const typed of ["plain", ">>> print(1)", ">no space", "text\n> later"]) {
      expect(composeQuotedLiteral({ items: [], text: typed })).toBe(typed);
    }
  });

  it("gives a send both texts, with the terminal selection only in the model text", () => {
    const quotes = [{ quote: "a quote", reply: "a reply" }];
    expect(composeQuotedSubmission(quotes, "see @terminal", "see\n```\n$ ls\n```")).toEqual({
      text: "> a quote\n\na reply\n\nsee\n```\n$ ls\n```",
      original_text: `${Q}> a quote\n\na reply\n\n${T}see @terminal`,
    });
    expect(composeQuotedSubmission([], "plain")).toEqual({ text: "plain", original_text: "plain" });
  });
});

describe("the normal form of an input", () => {
  it("trims the quote, and the blank lines and spaces around the reply", () => {
    expect(normalQuoteItem("  a quote \n", "\n \n  an indented line\nnext \n\n")).toEqual({
      quote: "a quote",
      reply: "  an indented line\nnext",
    });
  });

  it("has no item for a blank quote", () => {
    expect(normalQuoteItem(" \n\t", "a reply")).toBeNull();
    expect(normalQuoteItem(Q + T, "a reply")).toBeNull();
    expect(normalQuotedInput({ items: [{ quote: " ", reply: "lost" }], text: "kept" })).toEqual({ items: [], text: "kept" });
  });

  it("gives the items only line feeds, and keeps the line ends of the typed text", () => {
    expect(normalQuoteItem("one\r\ntwo\rthree", "a\r\n\r\nb")).toEqual({ quote: "one\ntwo\nthree", reply: "a\n\nb" });
    expect(normalQuotedInput({ items: [], text: "a\r\nb" }).text).toBe("a\r\nb");
  });

  it("gives blank typed text as no text", () => {
    expect(normalQuotedInput({ items: [], text: " \n\t" }).text).toBe("");
    expect(composeQuotedLiteral({ items: [], text: " \n" })).toBe("");
  });
});

describe("the parser of a literal text", () => {
  it("gives back each quote with its reply, then the typed text", () => {
    const input = {
      items: [
        { quote: "first\n\nquote", reply: "reply one\n\nwith a gap\n> typed" },
        { quote: "- item a\n- item b", reply: "" },
        { quote: "third", reply: "reply three" },
      ],
      text: "general\n\ntext",
    };
    expect(parseQuotedLiteral(composeQuotedLiteral(input))).toEqual(input);
    expect(parseQuotedLiteral(composeQuotedLiteral({ ...input, text: "" }))).toEqual({ ...input, text: "" });
  });

  it("keeps two quotes with no reply between them as two quotes", () => {
    const items = [{ quote: "one", reply: "" }, { quote: "two", reply: "" }];
    expect(parseQuotedLiteral(composeQuotedLiteral({ items, text: "" }))).toEqual({ items, text: "" });
  });

  it("keeps a typed quote line, prompt or code fence in a reply and in the typed text", () => {
    const input = {
      items: [
        { quote: "the quote", reply: ">>> x" },
        { quote: "next", reply: "> not a quote\n\n> also typed\n```\n> in a fence\n```" },
      ],
      text: "> typed first\n\n```sh\n> echo\n```\nthen text",
    };
    expect(parseQuotedLiteral(composeQuotedLiteral(input))).toEqual(input);
  });

  it("keeps a nested quote and a code block inside the quote", () => {
    const input = { items: [{ quote: "> inner\n\nouter\n\n```ts\nconst a = 1;\n```", reply: "reply" }], text: "" };
    expect(parseQuotedLiteral(composeQuotedLiteral(input))).toEqual(input);
  });

  it("keeps the marker text of other tools as typed text", () => {
    const input = {
      items: [{ quote: "<!-- reply -->", reply: "<!-- reply 2 -->\n> quoted text" }],
      text: "<!-- reply -->\n> quoted text\n\nanswer",
    };
    expect(parseQuotedLiteral(composeQuotedLiteral(input))).toEqual(input);
  });

  it("reads a text with no mark as typed text, with no item", () => {
    expect(parseQuotedLiteral("> a quote of v0.9.703\n\nmy reply")).toEqual({
      items: [],
      text: "> a quote of v0.9.703\n\nmy reply",
    });
    expect(parseQuotedLiteral("")).toEqual({ items: [], text: "" });
  });

  it("reads a quote line only at a quote line mark, and does not fail on a text that no send wrote", () => {
    expect(parseQuotedLiteral(`before\n${Q}> one\nreply\n${Q}no quote sign\n\n${Q}>\n\nlost quote reply\n${T}text${T}more`)).toEqual({
      items: [{ quote: "one", reply: "reply" }, { quote: "no quote sign", reply: "" }],
      text: "before\n\nlost quote reply\n\ntextmore",
    });
    expect(parseQuotedLiteral(`typed${T}text`)).toEqual({ items: [], text: "typedtext" });
  });

  it("reads the literal text that the server gives back with no space at its ends", () => {
    const literal = composeQuotedLiteral({ items: [{ quote: "q", reply: "r" }], text: "general \n" });
    expect(parseQuotedLiteral(literal.trim())).toEqual({ items: [{ quote: "q", reply: "r" }], text: "general" });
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

  it("marks exactly the quote lines of the items, so no typed line is a quote", () => {
    const make = generator(42);
    for (let n = 0; n < CASES; n += 1) {
      const { items, text } = normalQuotedInput(make.input());
      const literal = composeQuotedLiteral({ items, text });
      const marked = literal.split("\n").filter((line) => line.startsWith(Q)).map((line) => line.slice(1));
      const quoteLines = items.flatMap((item) => asBlockquote(item.quote).split("\n"));
      expect(marked, `case ${n}: ${JSON.stringify({ items, text })}`).toEqual(quoteLines);
      expect(marked.filter((line) => !/^>(?: |$)/.test(line)), `case ${n}: a quote line with no quote sign`).toEqual([]);
      const shown = quoteSegments(literal);
      expect(shown.filter((part) => part.kind === "quote").map((part) => part.text)).toEqual(items.map((item) => item.quote));
      expect(shown.filter((part) => part.kind === "reply").map((part) => part.text)).toEqual(
        items.filter((item) => item.reply).map((item) => item.reply),
      );
      expect(shown.filter((part) => part.kind === "text").map((part) => part.text)).toEqual(
        hasLayoutMarks(literal) ? (text ? [text] : []) : [literal],
      );
    }
  });

  it("gives each item only line feeds, no mark and no space around it", () => {
    const make = generator(1128);
    for (let n = 0; n < CASES; n += 1) {
      const input = make.input();
      const { items, text } = normalQuotedInput(input);
      const where = `case ${n}: ${JSON.stringify(input)}`;
      for (const { quote, reply } of items) {
        expect(/[\r${Q}${T}]/.test(quote + reply), where).toBe(false);
        expect(quote, where).toBe(quote.trim());
        expect(quote, where).not.toBe("");
        expect(reply, where).toBe(reply.replace(/^(?:[ \t]*\n)+/, "").trimEnd());
      }
      expect(hasLayoutMarks(text), where).toBe(false);
      expect(text === "" || text.trim() !== "", where).toBe(true);
    }
  });

  it("loses no typed character of a text that it reads", () => {
    // Space, the quote sign and the marks are layout. Each other character must stay.
    const ink = (text: string) => Array.from(text.replace(new RegExp(`[\\s>${Q}${T}]`, "g"), "")).sort().join("");
    const make = generator(77);
    for (let n = 0; n < CASES; n += 1) {
      const any = make.text(24);
      const { items, text } = parseQuotedLiteral(any);
      const read = items.map((item) => item.quote + item.reply).join("") + text;
      expect(ink(read), `case ${n}: ${JSON.stringify(any)}`).toBe(ink(any));
    }
  });

  it("reads each text with no failure, and reads its own literal text to the same input", () => {
    const make = generator(9);
    for (let n = 0; n < CASES; n += 1) {
      const any = make.text(24);
      const parsed = parseQuotedLiteral(any);
      expect(normalQuotedInput(parsed), `case ${n}: ${JSON.stringify(any)}`).toEqual(parsed);
      expect(parseQuotedLiteral(composeQuotedLiteral(parsed)), `case ${n}: ${JSON.stringify(any)}`).toEqual(parsed);
    }
  });
});

describe("the parts of a user message on screen", () => {
  it("shows each quote, its reply below it, and the typed text last", () => {
    const literal = composeQuotedLiteral({
      items: [
        { quote: "first quote", reply: "answer one" },
        { quote: "second quote", reply: "" },
        { quote: "third quote", reply: "answer 3" },
      ],
      text: "general text",
    });
    expect(quoteSegments(literal)).toEqual([
      { kind: "quote", text: "first quote" },
      { kind: "reply", text: "answer one" },
      { kind: "quote", text: "second quote" },
      { kind: "quote", text: "third quote" },
      { kind: "reply", text: "answer 3" },
      { kind: "text", text: "general text" },
    ]);
  });

  it("shows the typed text as the model got it, with a terminal selection that the literal text does not have", () => {
    const items = [{ quote: "a quote", reply: "its reply" }];
    const sent = composeQuotedSubmission(items, "see @terminal:zsh", "see\n```\n$ ls -la\n```");
    expect(quoteSegments(sent.original_text, sent.text)).toEqual([
      { kind: "quote", text: "a quote" },
      { kind: "reply", text: "its reply" },
      { kind: "text", text: "see\n```\n$ ls -la\n```" },
    ]);
    // A typed quote line with no item: the mark says it is text, and the model text is what shows.
    const typed = composeQuotedSubmission([], "> typed @terminal:zsh", "> typed\n```\n$ ls\n```");
    expect(quoteSegments(typed.original_text, typed.text)).toEqual([{ kind: "text", text: "> typed\n```\n$ ls\n```" }]);
    // A model text that does not start with the items: the literal text shows.
    expect(quoteSegments(sent.original_text, "some other text")).toEqual([
      { kind: "quote", text: "a quote" },
      { kind: "reply", text: "its reply" },
      { kind: "text", text: "see @terminal:zsh" },
    ]);
  });

  it("keeps a message with no quote as one unchanged run", () => {
    expect(quoteSegments("plain\n\n  text 3 > 2")).toEqual([{ kind: "text", text: "plain\n\n  text 3 > 2" }]);
  });

  it("knows a message that starts with a quote line", () => {
    expect(startsWithQuote("> a quote\n\nreply")).toBe(true);
    expect(startsWithQuote(">\n> second line")).toBe(true);
    expect(startsWithQuote("text\n> later")).toBe(false);
    expect(startsWithQuote(">>> prompt")).toBe(false);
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

  it("has no items to give back to the composer, because its quote lines can be typed text", () => {
    expect(parseQuotedLiteral(SENT_BY_V0_9_703)).toEqual({ items: [], text: SENT_BY_V0_9_703 });
  });

  it("keeps the blank lines inside a quote and inside the reply", () => {
    expect(quoteSegments("> one\n>\n> two\n\nafter\n\nlast")).toEqual([
      { kind: "quote", text: "one\n\ntwo" },
      { kind: "text", text: "after\n\nlast" },
    ]);
  });

  it("reads quotes only at the start of a message, where a send put them", () => {
    const typed = "before\n\n> one\n\nafter";
    expect(quoteSegments(typed)).toEqual([{ kind: "text", text: typed }]);
    expect(quoteSegments("> a quote\n\nreply\n> not a quote")).toEqual([
      { kind: "quote", text: "a quote" },
      { kind: "text", text: "reply\n> not a quote" },
    ]);
  });

  it("does not change a pasted code block or prompt that has lines with a > mark", () => {
    const pasted = "Run this:\n```\n>>> print(1)\n> echo hi\n```";
    expect(quoteSegments(pasted)).toEqual([{ kind: "text", text: pasted }]);
    const prompt = ">>> print(1)\n>> next";
    expect(quoteSegments(prompt)).toEqual([{ kind: "text", text: prompt }]);
  });
});
