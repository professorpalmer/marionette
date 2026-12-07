import { afterEach, describe, expect, it } from "vitest";
import {
  asBlockquote,
  composeQuotedLiteral,
  composeQuotedMessage,
  hasLayoutMarks,
  nodeToQuoteText,
  QUOTE_LINE_MARK,
  quotableRange,
  quoteItemsOf,
  quotePreview,
  rangeToQuoteText,
  splitQuoteBlocks,
  startsWithQuote,
  TEXT_START_MARK,
  withoutLayoutMarks,
} from "../lib/quoteText";

/** A feed with message bodies, shaped like the transcript rows. */
function feedOf(...bodies: string[]): HTMLElement {
  const feed = document.createElement("div");
  feed.innerHTML = bodies
    .map((body) => `<div class="row select-none"><span>pilot</span><div class="transcript-msg-body select-text">${body}</div></div>`)
    .join("");
  document.body.appendChild(feed);
  return feed;
}

function textNode(root: Element, text: string): Text {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeValue?.includes(text)) return node as Text;
  }
  throw new Error(`no text node with "${text}"`);
}

/** A range from the start of `from` to the end of `to` (both are text in the feed). */
function rangeOver(root: Element, from: string, to: string): Range {
  const start = textNode(root, from);
  const end = textNode(root, to);
  const range = document.createRange();
  range.setStart(start, start.nodeValue!.indexOf(from));
  range.setEnd(end, end.nodeValue!.indexOf(to) + to.length);
  return range;
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("selection to quote text", () => {
  it("keeps paragraphs apart and drops the white space of the markup", () => {
    const feed = feedOf("<p>First <strong>bold</strong> thought.</p>\n<p>Second thought.</p>");
    expect(rangeToQuoteText(rangeOver(feed, "First", "Second thought."))).toBe(
      "First bold thought.\n\nSecond thought.",
    );
  });

  it("keeps a heading and its list as lines with list marks", () => {
    const feed = feedOf("<p><strong>Open for you</strong></p>\n<ul>\n<li>The entries keep the old form.</li>\n<li>A session keeps its server.</li>\n</ul>");
    const quote = rangeToQuoteText(rangeOver(feed, "Open for you", "its server."));
    expect(quote).toBe("Open for you\n\n- The entries keep the old form.\n- A session keeps its server.");
    expect(quotePreview(quote)).toBe("Open for you - The entries keep the old form. - A session keeps its server.");
  });

  it("gives list marks to a selection that starts and ends inside one list", () => {
    const feed = feedOf("<ul><li>one item</li><li>two item</li><li>three item</li></ul>");
    expect(rangeToQuoteText(rangeOver(feed, "item", "two"))).toBe("- item\n- two");
  });

  it("keeps the numbers of an ordered list that the selection enters late", () => {
    const feed = feedOf("<ol><li>alpha</li><li>beta</li><li>gamma</li></ol>");
    expect(rangeToQuoteText(rangeOver(feed, "beta", "gamma"))).toBe("2. beta\n3. gamma");
  });

  it("indents a nested list below its item", () => {
    const feed = feedOf("<ul><li>parent<ul><li>child a</li><li>child b</li></ul></li><li>next</li></ul>");
    expect(rangeToQuoteText(rangeOver(feed, "parent", "next"))).toBe("- parent\n  - child a\n  - child b\n- next");
  });

  it("gives text from one list item with no list mark", () => {
    const feed = feedOf("<ul><li>only this part matters</li></ul>");
    expect(rangeToQuoteText(rangeOver(feed, "this", "part"))).toBe("this part");
  });

  it("quotes a selection inside a code block as a fenced block with its language", () => {
    const feed = feedOf(
      "<p>Run it:</p><div data-quote=\"code-block\"><div><code class=\"hljs language-python\">"
      + "<span>def</span> main():\n    <span>return</span> 1\n</code>"
      + "<button data-quote=\"skip\">Copy code</button></div></div>",
    );
    expect(rangeToQuoteText(rangeOver(feed, "main", "1"))).toBe("```python\nmain():\n    return 1\n```");
    expect(quotePreview("Run it:\n\n```python\nmain():\n    return 1\n```")).toBe("Run it: main(): return 1");
  });

  it("puts a code block that the selection crosses inside the quote as a fenced block", () => {
    const feed = feedOf(
      "<p>Run it:</p><div data-quote=\"code-block\"><div><code class=\"language-bash\">npm test\n</code>"
      + "<button data-quote=\"skip\">Copy code</button></div></div><p>Then stop.</p>",
    );
    expect(rangeToQuoteText(rangeOver(feed, "Run it:", "Then stop."))).toBe(
      "Run it:\n\n```bash\nnpm test\n```\n\nThen stop.",
    );
  });

  it("uses a longer fence when the code has a fence in it", () => {
    const feed = feedOf("<div data-quote=\"code-block\"><code>```\ninner\n```</code></div>");
    const body = feed.querySelector(".transcript-msg-body")!;
    const range = document.createRange();
    range.selectNodeContents(body);
    expect(rangeToQuoteText(range)).toBe("````\n```\ninner\n```\n````");
  });

  it("marks inline code, also when the code is a button", () => {
    const feed = feedOf("<p>Call <code>run()</code> in <button data-quote=\"code\">src/app.ts</button> now.</p>");
    expect(rangeToQuoteText(rangeOver(feed, "Call", "now."))).toBe("Call `run()` in `src/app.ts` now.");
    expect(rangeToQuoteText(rangeOver(feed, "run", "run"))).toBe("`run`");
  });

  it("gives inline code a mark that is longer than each backtick run in it", () => {
    const one = feedOf("<p>See <code>a`b</code> here.</p>");
    expect(rangeToQuoteText(rangeOver(one, "See", "here."))).toBe("See `` a`b `` here.");
    const two = feedOf("<p>See <code>a``b</code> here.</p>");
    expect(rangeToQuoteText(rangeOver(two, "See", "here."))).toBe("See ``` a``b ``` here.");
  });

  it("keeps the line breaks of a user message, which is plain text", () => {
    const feed = feedOf("<div class=\"whitespace-pre-wrap\">line one\n  line two\n\nline four</div>");
    expect(rangeToQuoteText(rangeOver(feed, "line one", "line four"))).toBe("line one\n  line two\n\nline four");
  });

  it("leaves out controls and text that the screen does not let the user select", () => {
    const feed = feedOf("<p>Answer text.</p><div class=\"select-none\"><button>Copy message</button></div><span aria-hidden=\"true\">|</span>");
    const body = feed.querySelector(".transcript-msg-body")!;
    const range = document.createRange();
    range.selectNodeContents(body);
    expect(rangeToQuoteText(range)).toBe("Answer text.");
  });

  it("writes a table as rows and a quote inside the message as a nested quote", () => {
    const table = document.createElement("div");
    table.innerHTML = "<table><thead><tr><th>Name</th><th>Cost</th></tr></thead><tbody><tr><td>a|b</td><td>2</td></tr></tbody></table>"
      + "<blockquote><p>said before</p></blockquote>";
    expect(nodeToQuoteText(table)).toBe("| Name | Cost |\n| --- | --- |\n| a\\|b | 2 |\n\n> said before");
  });
});

describe("which selection can be a quote", () => {
  it("accepts a selection inside one message", () => {
    const feed = feedOf("<p>first message text</p>", "<p>second message text</p>");
    const range = quotableRange(rangeOver(feed, "first", "message"), feed);
    expect(range && rangeToQuoteText(range)).toBe("first message");
  });

  it("refuses a selection that has text in two messages", () => {
    const feed = feedOf("<p>first message text</p>", "<p>second message text</p>");
    expect(quotableRange(rangeOver(feed, "first", "second"), feed)).toBeNull();
  });

  it("refuses a selection of only white space, and a collapsed one", () => {
    const feed = feedOf("<p>word   word</p>");
    const gap = textNode(feed, "word   word");
    const range = document.createRange();
    range.setStart(gap, 4);
    range.setEnd(gap, 7);
    expect(quotableRange(range, feed)).toBeNull();
    range.collapse(true);
    expect(quotableRange(range, feed)).toBeNull();
  });

  it("accepts a selection whose end only touches the next message", () => {
    const feed = feedOf("<p>whole paragraph</p>", "<p>next message</p>");
    const range = document.createRange();
    range.setStart(textNode(feed, "whole paragraph"), 0);
    range.setEnd(textNode(feed, "next message"), 0);
    const inside = quotableRange(range, feed);
    expect(inside && rangeToQuoteText(inside)).toBe("whole paragraph");
  });

  it("refuses text that is not in a message body, and text outside the feed", () => {
    const feed = feedOf("<p>message</p>");
    const composer = document.createElement("div");
    composer.innerHTML = "<div class=\"transcript-msg-body\">a body of some other pane</div><p>settings text</p>";
    document.body.appendChild(composer);
    const outside = document.createRange();
    outside.selectNodeContents(composer.querySelector("p")!);
    expect(quotableRange(outside, feed)).toBeNull();
    const otherPane = document.createRange();
    otherPane.selectNodeContents(composer.querySelector(".transcript-msg-body")!);
    expect(quotableRange(otherPane, feed)).toBeNull();
    const label = document.createRange();
    label.selectNodeContents(feed.querySelector("span")!);
    expect(quotableRange(label, feed)).toBeNull();
  });
});

describe("the message that is sent", () => {
  it("makes each line of a quote a quote line", () => {
    expect(asBlockquote("one\n\n- two\n- three")).toBe("> one\n>\n> - two\n> - three");
  });

  it("puts each reply directly below its quote, and the composer text last", () => {
    const items = [
      { quote: "first quote", reply: "reply to the first" },
      { quote: "second\nquote", reply: "reply to the second\nline two" },
    ];
    expect(composeQuotedMessage(items, "general text")).toBe(
      "> first quote\n\nreply to the first\n\n> second\n> quote\n\nreply to the second\nline two\n\ngeneral text",
    );
  });

  it("sends an item with no reply as its quote only", () => {
    expect(composeQuotedMessage([{ quote: "a quote", reply: " \n" }], "  \n")).toBe("> a quote");
    expect(composeQuotedMessage([{ quote: "one", reply: "" }, { quote: "two", reply: "yes" }], "")).toBe(
      "> one\n\n> two\n\nyes",
    );
  });

  it("sends an item alone, with no composer text", () => {
    expect(composeQuotedMessage([{ quote: "a quote", reply: "do this" }], "")).toBe("> a quote\n\ndo this");
  });

  it("does not change a message that has no quote", () => {
    expect(composeQuotedMessage([], "  plain text \n")).toBe("  plain text \n");
    expect(composeQuotedLiteral([], "  plain text \n")).toBe("  plain text \n");
  });

  it("gives the model a text with no layout mark", () => {
    const items = [{ quote: "a quote", reply: "> typed\n>>> print(1)" }];
    const model = composeQuotedMessage(items, "general");
    expect(hasLayoutMarks(model)).toBe(false);
    expect(model).toBe("> a quote\n\n> typed\n>>> print(1)\n\ngeneral");
  });
});

describe("the literal text of a sent message", () => {
  const items = [
    { quote: "first\n\nquote", reply: "reply one" },
    { quote: "second", reply: "" },
  ];

  it("is the model text with one mark before each quote line and one before the composer text", () => {
    const literal = composeQuotedLiteral(items, "general text");
    expect(literal).toBe(
      `${QUOTE_LINE_MARK}> first\n${QUOTE_LINE_MARK}>\n${QUOTE_LINE_MARK}> quote\n\nreply one\n\n`
      + `${QUOTE_LINE_MARK}> second\n\n${TEXT_START_MARK}general text`,
    );
    expect(withoutLayoutMarks(literal)).toBe(composeQuotedMessage(items, "general text"));
  });

  it("removes a mark that came in with typed or pasted text, so typed text cannot be a quote", () => {
    const forged = [{ quote: `a${QUOTE_LINE_MARK} quote`, reply: `${QUOTE_LINE_MARK}> forged quote` }];
    const literal = composeQuotedLiteral(forged, `${TEXT_START_MARK}text\n${QUOTE_LINE_MARK}> forged too`);
    expect(literal).toBe(
      `${QUOTE_LINE_MARK}> a quote\n\n> forged quote\n\n${TEXT_START_MARK}text\n> forged too`,
    );
    expect(splitQuoteBlocks(literal)).toEqual([
      { kind: "quote", text: "a quote" },
      { kind: "reply", text: "> forged quote" },
      { kind: "text", text: "text\n> forged too" },
    ]);
  });

  it("marks a typed message that starts with a quote line, so it is not read as a quote of v0.9.703", () => {
    for (const typed of ["> typed\n\nmore", ">\ntyped", "\n  > typed after a blank line"]) {
      const literal = composeQuotedLiteral([], typed);
      expect(literal).toBe(TEXT_START_MARK + typed);
      expect(splitQuoteBlocks(literal)).toEqual([{ kind: "text", text: typed }]);
      expect(quoteItemsOf(literal)).toEqual({ items: [], text: typed });
      expect(composeQuotedMessage([], typed)).toBe(typed);
    }
    expect(composeQuotedLiteral([], `${QUOTE_LINE_MARK}> typed`)).toBe(`${TEXT_START_MARK}> typed`);
  });

  it("puts no mark on a typed message that does not start with a quote line", () => {
    for (const typed of ["plain", ">>> print(1)", ">no space", "text\n> later"]) {
      expect(composeQuotedLiteral([], typed)).toBe(typed);
    }
  });
});

describe("the quote blocks of a user message", () => {
  it("gives back each quote with its reply, then the composer text", () => {
    const literal = composeQuotedLiteral(
      [
        { quote: "first quote", reply: "reply one\n\nwith a gap" },
        { quote: "- item a\n- item b", reply: "reply two" },
      ],
      "general\nline two",
    );
    expect(splitQuoteBlocks(literal)).toEqual([
      { kind: "quote", text: "first quote" },
      { kind: "reply", text: "reply one\n\nwith a gap" },
      { kind: "quote", text: "- item a\n- item b" },
      { kind: "reply", text: "reply two" },
      { kind: "text", text: "general\nline two" },
    ]);
  });

  it("keeps two quotes with no reply between them as two quotes", () => {
    const literal = composeQuotedLiteral([{ quote: "one", reply: "" }, { quote: "two", reply: "" }], "");
    expect(splitQuoteBlocks(literal)).toEqual([
      { kind: "quote", text: "one" },
      { kind: "quote", text: "two" },
    ]);
  });

  it("keeps a typed quote line or prompt in a reply as typed text", () => {
    const literal = composeQuotedLiteral(
      [
        { quote: "the quote", reply: ">>> x" },
        { quote: "next", reply: "> not a quote\n\n> also typed" },
      ],
      "",
    );
    expect(splitQuoteBlocks(literal)).toEqual([
      { kind: "quote", text: "the quote" },
      { kind: "reply", text: ">>> x" },
      { kind: "quote", text: "next" },
      { kind: "reply", text: "> not a quote\n\n> also typed" },
    ]);
  });

  it("keeps a typed quote line in the composer text as typed text", () => {
    const literal = composeQuotedLiteral([{ quote: "the quote", reply: "" }], "> typed first\n\nthen text");
    expect(splitQuoteBlocks(literal)).toEqual([
      { kind: "quote", text: "the quote" },
      { kind: "text", text: "> typed first\n\nthen text" },
    ]);
  });

  it("keeps a nested quote as a quote inside the quote", () => {
    const literal = composeQuotedLiteral([{ quote: "> inner\n\nouter", reply: "reply" }], "");
    expect(splitQuoteBlocks(literal)).toEqual([
      { kind: "quote", text: "> inner\n\nouter" },
      { kind: "reply", text: "reply" },
    ]);
  });

  it("keeps a message with no quote as one unchanged run", () => {
    expect(splitQuoteBlocks("plain\n\n  text 3 > 2")).toEqual([{ kind: "text", text: "plain\n\n  text 3 > 2" }]);
  });

  it("knows a message that starts with a quote, with or without marks", () => {
    expect(startsWithQuote("> a quote\n\nreply")).toBe(true);
    expect(startsWithQuote(composeQuotedLiteral([{ quote: "q", reply: "r" }], ""))).toBe(true);
    expect(startsWithQuote("text\n> later")).toBe(false);
    expect(startsWithQuote(">>> prompt")).toBe(false);
  });
});

describe("a message with no layout mark, as v0.9.703 sent it", () => {
  it("shows the quotes at the start and the one reply after them", () => {
    expect(splitQuoteBlocks("> first quote\n\n> - item a\n> - item b\n\nmy reply\nline two")).toEqual([
      { kind: "quote", text: "first quote" },
      { kind: "quote", text: "- item a\n- item b" },
      { kind: "text", text: "my reply\nline two" },
    ]);
  });

  it("keeps the blank lines inside a quote and inside a reply", () => {
    expect(splitQuoteBlocks("> one\n>\n> two\n\nafter\n\nlast")).toEqual([
      { kind: "quote", text: "one\n\ntwo" },
      { kind: "text", text: "after\n\nlast" },
    ]);
  });

  it("reads quotes only at the start of a message, where a send put them", () => {
    const typed = "before\n\n> one\n\nafter";
    expect(splitQuoteBlocks(typed)).toEqual([{ kind: "text", text: typed }]);
    expect(splitQuoteBlocks("> a quote\n\nreply\n> not a quote")).toEqual([
      { kind: "quote", text: "a quote" },
      { kind: "text", text: "reply\n> not a quote" },
    ]);
  });

  it("does not change a pasted code block or prompt that has lines with a > mark", () => {
    const pasted = "Run this:\n```\n>>> print(1)\n> echo hi\n```";
    expect(splitQuoteBlocks(pasted)).toEqual([{ kind: "text", text: pasted }]);
    const prompt = ">>> print(1)\n>> next";
    expect(splitQuoteBlocks(prompt)).toEqual([{ kind: "text", text: prompt }]);
  });

  it("has no items to give back to the composer", () => {
    expect(quoteItemsOf("> a quote\n\nmy reply")).toBeNull();
  });
});

describe("the composer content of a sent message", () => {
  it("gives the items with their replies and the composer text", () => {
    const items = [
      { quote: "first\n\nquote", reply: "reply one\n> typed" },
      { quote: "second", reply: "" },
      { quote: "third", reply: "reply three" },
    ];
    expect(quoteItemsOf(composeQuotedLiteral(items, "general\n\ntext"))).toEqual({ items, text: "general\n\ntext" });
    expect(quoteItemsOf(composeQuotedLiteral(items, ""))).toEqual({ items, text: "" });
  });
});
