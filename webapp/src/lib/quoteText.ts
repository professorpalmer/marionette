/**
 * Highlight and quote: selected transcript text becomes a quote in the next
 * user message, with a reply that belongs to it. This module is the pure part:
 * selection to Markdown, the message that is sent, and the split that the
 * transcript renders.
 *
 * The transcript marks three things for the reader of a selection:
 *   data-quote="code-block"  a fenced code block
 *   data-quote="code"        inline code that is not a <code> element
 *   data-quote="skip"        a control inside selectable text
 */

/** A message body: the only place a selection can become a quote. */
export const QUOTE_SOURCE_SELECTOR = ".transcript-msg-body";

const BLOCK_TAGS = new Set([
  "P", "DIV", "UL", "OL", "LI", "BLOCKQUOTE", "PRE", "TABLE", "THEAD", "TBODY",
  "TR", "H1", "H2", "H3", "H4", "H5", "H6", "HR",
]);
/** A selection inside one of these loses the element, so the reader puts it back. */
const CONTEXT_TAGS = new Set(["UL", "OL", "TABLE", "THEAD", "TBODY", "TR"]);

type Walk = {
  /** Text below a select-none element is not on screen as selected text. */
  selectable: boolean;
  /** A pre-wrap container: its line breaks are content. */
  pre: boolean;
};

function isElement(node: Node): node is Element {
  return node.nodeType === 1;
}

function elementOf(node: Node): Element | null {
  return isElement(node) ? node : node.parentElement;
}

function hidden(el: Element): boolean {
  return el.getAttribute("data-quote") === "skip" || el.getAttribute("aria-hidden") === "true";
}

function enter(el: Element, walk: Walk): Walk {
  const classes = el.classList;
  let { selectable, pre } = walk;
  if (classes.contains("select-none")) selectable = false;
  if (classes.contains("select-text")) selectable = true;
  if (el.tagName === "PRE" || classes.contains("whitespace-pre-wrap") || classes.contains("whitespace-pre")) pre = true;
  if (classes.contains("whitespace-normal")) pre = false;
  return { selectable, pre };
}

/** The walk state at a node of the live document: its ancestors decide it. */
function walkAt(node: Node): Walk {
  const chain: Element[] = [];
  for (let el = elementOf(node); el; el = el.parentElement) chain.push(el);
  let walk: Walk = { selectable: true, pre: false };
  for (const el of chain.reverse()) walk = enter(el, walk);
  return walk;
}

function isInlineCode(el: Element): boolean {
  return el.tagName === "CODE" || el.getAttribute("data-quote") === "code";
}

function isCodeBlock(el: Element): boolean {
  return el.getAttribute("data-quote") === "code-block";
}

function isBlock(el: Element): boolean {
  return BLOCK_TAGS.has(el.tagName) || isCodeBlock(el);
}

function holdsBlock(el: Element): boolean {
  return Array.from(el.children).some((child) => !hidden(child) && (isBlock(child) || holdsBlock(child)));
}

/** Selected text as the screen shows it, with no structure. */
function plainText(node: Node, walk: Walk): string {
  if (node.nodeType === 3) return walk.selectable ? node.nodeValue || "" : "";
  if (isElement(node)) {
    if (hidden(node)) return "";
    if (node.tagName === "BR") return "\n";
    walk = enter(node, walk);
  }
  let text = "";
  for (const child of Array.from(node.childNodes)) text += plainText(child, walk);
  return text;
}

function codeLanguage(el: Element): string {
  const carriers = [el, ...Array.from(el.querySelectorAll("[class*='language-']"))];
  for (const carrier of carriers) {
    const match = /(?:^|\s)language-([\w+#.-]+)/.exec(carrier.getAttribute("class") || "");
    if (match) return match[1];
  }
  return "";
}

function fenced(code: string, language: string): string {
  const body = code.replace(/^\n+|\s+$/g, "");
  if (!body.trim()) return "";
  const longest = Math.max(0, ...Array.from(body.matchAll(/`{3,}/g), (run) => run[0].length));
  const fence = "`".repeat(Math.max(3, longest + 1));
  return `${fence}${language}\n${body}\n${fence}`;
}

function inlineCode(text: string): string {
  const body = text.trim();
  if (!body) return "";
  const longest = Math.max(0, ...Array.from(body.matchAll(/`+/g), (run) => run[0].length));
  if (!longest) return `\`${body}\``;
  const mark = "`".repeat(longest + 1);
  return `${mark} ${body} ${mark}`;
}

function indent(block: string, pad: string): string {
  return block.split("\n").map((line, n) => (n === 0 || !line ? line : pad + line)).join("\n");
}

function listBlock(list: Element, walk: Walk): string {
  const ordered = list.tagName === "OL";
  let number = Number(list.getAttribute("start")) || 1;
  const lines: string[] = [];
  for (const item of Array.from(list.children)) {
    if (item.tagName !== "LI" || hidden(item)) continue;
    const box = item.querySelector(":scope > input[type='checkbox']");
    const task = box instanceof HTMLInputElement ? (box.checked ? "[x] " : "[ ] ") : "";
    const marker = ordered ? `${number}. ` : "- ";
    number += 1;
    const body = blocksOf(item, enter(item, walk)).join("\n");
    if (body.trim()) lines.push(marker + task + indent(body, " ".repeat(marker.length)));
  }
  return lines.join("\n");
}

function rowCells(row: Element, walk: Walk): string[] {
  return Array.from(row.children)
    .filter((cell) => cell.tagName === "TD" || cell.tagName === "TH")
    .map((cell) => plainText(cell, enter(cell, walk)).replace(/\s+/g, " ").trim().replace(/\|/g, "\\|"));
}

function tableBlock(table: Element, walk: Walk): string {
  const rows = table.tagName === "TR" ? [table] : Array.from(table.querySelectorAll("tr"));
  const lines: string[] = [];
  rows.forEach((row, n) => {
    const cells = rowCells(row, walk);
    if (!cells.length) return;
    lines.push(`| ${cells.join(" | ")} |`);
    if (n === 0 && row.querySelector("th")) lines.push(`| ${cells.map(() => "---").join(" | ")} |`);
  });
  return lines.join("\n");
}

function elementBlocks(el: Element, walk: Walk): string[] {
  if (isCodeBlock(el)) return [fenced(plainText(el, { ...walk, pre: true }), codeLanguage(el))];
  const inner = enter(el, walk);
  switch (el.tagName) {
    case "UL":
    case "OL":
      return [listBlock(el, inner)];
    case "TABLE":
    case "THEAD":
    case "TBODY":
    case "TR":
      return [tableBlock(el, inner)];
    case "BLOCKQUOTE":
      return [asBlockquote(blocksOf(el, inner).join("\n\n"))];
    case "HR":
      return ["---"];
    case "PRE":
      return el.querySelector("code")
        ? [fenced(plainText(el, inner), codeLanguage(el))]
        : blocksOf(el, inner);
    default:
      return blocksOf(el, inner);
  }
}

/** The text of an inline run. Spaces at the ends of an element stay. */
function inlineText(node: Node, walk: Walk): string {
  if (node.nodeType === 3) {
    if (!walk.selectable) return "";
    const text = node.nodeValue || "";
    return walk.pre ? text : text.replace(/\s+/g, " ");
  }
  if (!isElement(node) || hidden(node)) return "";
  if (node.tagName === "BR") return "\n";
  if (node.tagName === "INPUT" || node.tagName === "IMG") return "";
  const inner = enter(node, walk);
  if (isInlineCode(node)) return inlineCode(plainText(node, inner));
  let text = "";
  for (const child of Array.from(node.childNodes)) text += inlineText(child, inner);
  return text;
}

/** The Markdown blocks below a node. Inline runs between blocks are paragraphs. */
function blocksOf(parent: Node, walk: Walk): string[] {
  const blocks: string[] = [];
  let run = "";
  const flush = () => {
    const text = walk.pre
      ? run.replace(/^\s*\n|\s+$/g, "")
      : run.replace(/[ \t\r\f]*\n[ \t\r\f]*/g, "\n").trim();
    if (text.trim()) blocks.push(text);
    run = "";
  };
  for (const child of Array.from(parent.childNodes)) {
    if (isElement(child) && !hidden(child) && (isBlock(child) || holdsBlock(child))) {
      flush();
      blocks.push(...elementBlocks(child, walk).filter((block) => block.trim()));
    } else {
      run += inlineText(child, walk);
    }
  }
  flush();
  return blocks;
}

/** Markdown for a DOM tree (a fragment of a selection, or a wrapper around it). */
export function nodeToQuoteText(node: Node, walk: Partial<Walk> = {}): string {
  const state: Walk = { selectable: true, pre: false, ...walk };
  const blocks = isElement(node) && isBlock(node) ? elementBlocks(node, state) : blocksOf(node, state);
  return blocks.filter((block) => block.trim()).join("\n\n");
}

/** The element whose shape a selection inside it must keep (list, table row, code). */
function contextElement(range: Range): Element | null {
  const el = elementOf(range.commonAncestorContainer);
  if (!el) return null;
  return el.closest("code, [data-quote='code']") ?? (CONTEXT_TAGS.has(el.tagName) ? el : null);
}

/** An ordered list that starts at the third item keeps the number 3. */
function listStart(list: Element, range: Range): number {
  const first = Number(list.getAttribute("start")) || 1;
  const items = Array.from(list.children).filter((child) => child.tagName === "LI");
  const at = range.startContainer === list
    ? items.indexOf(list.children[range.startOffset])
    : items.findIndex((item) => item.contains(range.startContainer));
  return first + Math.max(0, at);
}

/** The Markdown of a selection: lists, paragraphs and code keep their shape. */
export function rangeToQuoteText(range: Range): string {
  const origin = range.commonAncestorContainer;
  const walk = walkAt(origin);
  const block = elementOf(origin)?.closest("[data-quote='code-block']");
  if (block) return fenced(plainText(range.cloneContents(), { ...walk, pre: true }), codeLanguage(block));
  const fragment = range.cloneContents();
  const context = contextElement(range);
  if (!context) return nodeToQuoteText(fragment, walk);
  const shell = context.cloneNode(false);
  if (!isElement(shell)) return nodeToQuoteText(fragment, walk);
  if (shell.tagName === "OL") shell.setAttribute("start", String(listStart(context, range)));
  shell.appendChild(fragment);
  const outer = context.parentElement ? walkAt(context.parentElement) : { selectable: true, pre: false };
  if (isInlineCode(shell)) return inlineCode(plainText(shell, enter(shell, outer)));
  return nodeToQuoteText(shell, outer);
}

/** The text of a range as the screen shows it: the text that a copy gives. */
export function rangeSelectedText(range: Range): string {
  return plainText(range.cloneContents(), walkAt(range.commonAncestorContainer)).trim();
}

/**
 * The part of a selection that can become a quote, or null. The selection must
 * have text in exactly one message body of `feed`. An end that only touches
 * the next message (a triple click does that) does not count as text there.
 */
export function quotableRange(range: Range, feed: Element): Range | null {
  if (range.collapsed) return null;
  const bodies = new Set<Element>();
  for (const end of [range.startContainer, range.endContainer]) {
    const body = elementOf(end)?.closest(QUOTE_SOURCE_SELECTOR);
    if (body && feed.contains(body)) bodies.add(body);
  }
  for (const body of bodies) {
    const inside = range.cloneRange();
    if (!body.contains(range.startContainer)) inside.setStart(body, 0);
    if (!body.contains(range.endContainer)) inside.setEnd(body, body.childNodes.length);
    const before = range.cloneRange();
    before.setEnd(inside.startContainer, inside.startOffset);
    const after = range.cloneRange();
    after.setStart(inside.endContainer, inside.endOffset);
    if (rangeSelectedText(before) || rangeSelectedText(after) || !rangeSelectedText(inside)) continue;
    return inside;
  }
  return null;
}

/** One line for a quote in the composer: the quote with its line breaks and code marks removed. */
export function quotePreview(quote: string): string {
  return quote.replace(/^`{3,}.*$/gm, "").replace(/`+/g, "").replace(/\s+/g, " ").trim();
}

/** A Markdown blockquote: each line of the text gets the quote mark. */
export function asBlockquote(text: string): string {
  return text.split("\n").map((line) => (line ? `> ${line}` : ">")).join("\n");
}

/** A quote with the reply that belongs to it. The reply can be empty. */
export type QuoteItem = { quote: string; reply: string };

/**
 * The layout marks of a user message. A user message has two texts. The model
 * text is plain Markdown: each quote as a blockquote, then its reply. The
 * literal text is the same text with one mark before each quote line that the
 * quote feature wrote and one mark before the text of the composer. The marks
 * are Unicode noncharacters, which are for internal use only. Typed and pasted
 * text has no mark, because a send removes each mark from it. Thus a quote
 * line that the user typed is never a quote block, also inside a reply.
 * The literal text goes to the input receipt of the server and comes back with
 * the transcript row. It never goes to the model.
 */
export const QUOTE_LINE_MARK = "\uFDD0";
export const TEXT_START_MARK = "\uFDD1";
const LAYOUT_MARKS = /[\uFDD0\uFDD1]/g;

export function hasLayoutMarks(text: string): boolean {
  return text.includes(QUOTE_LINE_MARK) || text.includes(TEXT_START_MARK);
}

/** The literal text as plain Markdown: the form that the model gets. */
export function withoutLayoutMarks(text: string): string {
  return text.replace(LAYOUT_MARKS, "");
}

/** A reply as typed, without the blank lines and spaces around it. */
function replyText(reply: string): string {
  return reply.replace(/^(?:[ \t]*\n)+/, "").replace(/\s+$/, "");
}

/** A quote line as `asBlockquote` writes it: the mark alone, or the mark, a space and the text. */
const QUOTE_LINE = /^>(?: |$)/;

function composed(items: readonly QuoteItem[], text: string, marked: boolean): string {
  const typed = (part: string) => (marked ? withoutLayoutMarks(part) : part);
  if (items.length === 0) {
    const plain = typed(text);
    // A message with no mark that starts with a quote line is a quote of v0.9.703.
    // The mark says that the user typed this one.
    const typedQuoteLine = marked && QUOTE_LINE.test(plain.trimStart().split("\n", 1)[0]);
    return typedQuoteLine ? TEXT_START_MARK + plain : plain;
  }
  const parts: string[] = [];
  for (const item of items) {
    const quote = asBlockquote(typed(item.quote));
    parts.push(marked ? quote.split("\n").map((line) => QUOTE_LINE_MARK + line).join("\n") : quote);
    const reply = replyText(typed(item.reply));
    if (reply) parts.push(reply);
  }
  if (text.trim()) parts.push(marked ? TEXT_START_MARK + typed(text) : text);
  return parts.join("\n\n");
}

/**
 * The user message for the model: for each item its quote as a blockquote,
 * then its reply as plain text. The text of the composer comes last.
 */
export function composeQuotedMessage(items: readonly QuoteItem[], text: string): string {
  return composed(items, text, false);
}

/** The same message with the layout marks: the literal text of the input. */
export function composeQuotedLiteral(items: readonly QuoteItem[], text: string): string {
  return composed(items, text, true);
}

/**
 * One part of a user message on screen. A `reply` is typed text that belongs to
 * the quote before it. A `text` is the typed text of the composer.
 */
export type QuoteSegment = { kind: "quote" | "reply" | "text"; text: string };

/** True for a user message that a send gave a quote block. */
export function startsWithQuote(message: string): boolean {
  return QUOTE_LINE.test(withoutLayoutMarks(message.split("\n", 1)[0]));
}

/**
 * A message with no layout mark, as v0.9.703 and each typed message has it. A
 * send of v0.9.703 put the quotes at the start of the message, so only quote
 * lines there are quotes. Each other message, and the text after the quotes, is
 * one text run, unchanged: a pasted prompt or code block with a ">" mark stays
 * as the user typed it.
 */
function plainSegments(message: string): QuoteSegment[] {
  const lines = message.split("\n");
  const segments: QuoteSegment[] = [];
  let at = 0;
  while (at < lines.length && QUOTE_LINE.test(lines[at])) {
    const quote: string[] = [];
    for (; at < lines.length && QUOTE_LINE.test(lines[at]); at += 1) quote.push(lines[at].replace(/^> ?/, ""));
    segments.push({ kind: "quote", text: quote.join("\n") });
    // The blank lines after a quote are its margin, not content.
    while (at < lines.length && !lines[at].trim()) at += 1;
  }
  if (segments.length === 0) return [{ kind: "text", text: message }];
  if (at < lines.length) segments.push({ kind: "text", text: lines.slice(at).join("\n") });
  return segments;
}

/** A literal text: only a marked line is a quote line. Each other line is typed text. */
function markedSegments(literal: string): QuoteSegment[] {
  const textAt = literal.indexOf(TEXT_START_MARK);
  const head = textAt < 0 ? literal : literal.slice(0, textAt);
  const segments: QuoteSegment[] = [];
  let quote: string[] = [];
  let typed: string[] = [];
  const flushQuote = () => {
    if (quote.length) segments.push({ kind: "quote", text: quote.join("\n") });
    quote = [];
  };
  const flushTyped = () => {
    const text = replyText(typed.join("\n"));
    // Typed text with no quote before it cannot come from a send. It stays text.
    if (text) segments.push({ kind: segments.length ? "reply" : "text", text });
    typed = [];
  };
  for (const line of head.split("\n")) {
    if (line.startsWith(QUOTE_LINE_MARK)) {
      flushTyped();
      quote.push(withoutLayoutMarks(line).replace(/^> ?/, ""));
    } else {
      flushQuote();
      typed.push(line);
    }
  }
  flushQuote();
  flushTyped();
  if (textAt >= 0) {
    const text = withoutLayoutMarks(literal.slice(textAt));
    if (text.trim()) segments.push({ kind: "text", text });
  }
  return segments;
}

/**
 * A user message as its quotes, their replies and the text of the composer.
 * Give it the literal text when the message has one.
 */
export function splitQuoteBlocks(message: string): QuoteSegment[] {
  return hasLayoutMarks(message) ? markedSegments(message) : plainSegments(message);
}

/**
 * The composer content of a sent message: its items and its text. Null for a
 * message with no layout mark, because its quote lines can be typed text.
 */
export function quoteItemsOf(literal: string): { items: QuoteItem[]; text: string } | null {
  if (!hasLayoutMarks(literal)) return null;
  const items: QuoteItem[] = [];
  let text = "";
  for (const segment of markedSegments(literal)) {
    if (segment.kind === "quote") items.push({ quote: segment.text, reply: "" });
    else if (segment.kind === "reply" && items.length) items[items.length - 1].reply = segment.text;
    else text = text ? `${text}\n\n${segment.text}` : segment.text;
  }
  return { items, text };
}
