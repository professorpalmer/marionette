import { afterEach, describe, expect, it } from "vitest";
import { nodeToQuoteText, quotableRange, rangeToQuoteText } from "../lib/quoteText";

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

  it("keeps the numbers of an ordered list that the selection enters late", () => {
    const feed = feedOf("<ol><li>alpha</li><li>beta</li><li>gamma</li></ol>");
    expect(rangeToQuoteText(rangeOver(feed, "beta", "gamma"))).toBe("2. beta\n3. gamma");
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

  it("marks inline code, also when the code is a button", () => {
    const feed = feedOf("<p>Call <code>run()</code> in <button data-quote=\"code\">src/app.ts</button> now.</p>");
    expect(rangeToQuoteText(rangeOver(feed, "Call", "now."))).toBe("Call `run()` in `src/app.ts` now.");
    expect(rangeToQuoteText(rangeOver(feed, "run", "run"))).toBe("`run`");
  });

  it("writes a table as rows and a quote inside the message as a nested quote", () => {
    const table = document.createElement("div");
    table.innerHTML = "<table><thead><tr><th>Name</th><th>Cost</th></tr></thead><tbody><tr><td>a|b</td><td>2</td></tr></tbody></table>"
      + "<blockquote><p>said before</p></blockquote>";
    expect(nodeToQuoteText(table)).toBe("| Name | Cost |\n| --- | --- |\n| a\\|b | 2 |\n\n> said before");
  });
});

describe("which selection can be a quote", () => {

  it("refuses a selection that has text in two messages", () => {
    const feed = feedOf("<p>first message text</p>", "<p>second message text</p>");
    expect(quotableRange(rangeOver(feed, "first", "second"), feed)).toBeNull();
  });
});
