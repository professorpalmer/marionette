/**
 * The sent text of a user input with quotes: one type, one serializer and one
 * parser.
 *
 * An input has two texts. The model text is plain Markdown: each quote as a
 * blockquote, then its reply, then the text of the composer. The literal text
 * is the model text with layout marks: one before each quote line that the
 * quote feature wrote, and one before the text of the composer. The literal
 * text goes to the server as the original text of the input and comes back
 * with the transcript row. It never goes to the model.
 *
 * The marks are Unicode noncharacters, which are for internal use only. The
 * serializer removes each mark from typed and pasted text. Thus only the quote
 * feature can make a quote block: a ">" line that the user typed is text, also
 * inside a reply.
 *
 * For each input: parseQuotedLiteral(composeQuotedLiteral(input)) is
 * normalQuotedInput(input), and composeQuotedMessage(input) is the literal
 * text with the marks removed.
 */

/** A quote with the reply that belongs to it. The reply can be empty. */
export type QuoteItem = { readonly quote: string; readonly reply: string };

/** The content of the composer: the quote items in their order, then the typed text. */
export type QuotedInput = { readonly items: readonly QuoteItem[]; readonly text: string };

export const QUOTE_LINE_MARK = "﷐";
export const TEXT_START_MARK = "﷑";
const LAYOUT_MARKS = /[﷐﷑]/g;

/** A quote line as `asBlockquote` writes it: the mark alone, or the mark, a space and the text. */
const QUOTE_LINE = /^>(?: |$)/;

export function hasLayoutMarks(text: string): boolean {
  return text.includes(QUOTE_LINE_MARK) || text.includes(TEXT_START_MARK);
}

export function withoutLayoutMarks(text: string): string {
  return text.replace(LAYOUT_MARKS, "");
}

/** A Markdown blockquote: each line of the text gets the quote mark. */
export function asBlockquote(text: string): string {
  return text.split("\n").map((line) => (line ? `> ${line}` : ">")).join("\n");
}

/** True for a message that starts with a quote line. */
export function startsWithQuote(message: string): boolean {
  return QUOTE_LINE.test(message.split("\n", 1)[0]);
}

/**
 * An item as a send writes it, or null for a blank quote. The quote and the
 * reply have no layout mark and only "\n" line ends. The quote has no space
 * around it. The reply has no blank line before it and no space after it.
 */
export function normalQuoteItem(quote: string, reply: string): QuoteItem | null {
  const typed = (text: string) => withoutLayoutMarks(text).replace(/\r\n?/g, "\n");
  const text = typed(quote).trim();
  if (!text) return null;
  return { quote: text, reply: typed(reply).replace(/^(?:[ \t]*\n)+/, "").replace(/\s+$/, "") };
}

/** An input as a send writes it. The typed text keeps its spaces and line ends; blank text is "". */
export function normalQuotedInput(input: QuotedInput): QuotedInput {
  const items: QuoteItem[] = [];
  for (const item of input.items) {
    const normal = normalQuoteItem(item.quote, item.reply);
    if (normal) items.push(normal);
  }
  const text = withoutLayoutMarks(input.text);
  return { items, text: text.trim() ? text : "" };
}

function composed(input: QuotedInput, marked: boolean): string {
  const { items, text } = normalQuotedInput(input);
  const parts: string[] = [];
  for (const item of items) {
    const lines = asBlockquote(item.quote).split("\n");
    parts.push((marked ? lines.map((line) => QUOTE_LINE_MARK + line) : lines).join("\n"));
    if (item.reply) parts.push(item.reply);
  }
  // A message with no mark that starts with a quote line is a quote of v0.9.703.
  // The mark says that the user typed this one.
  const textMark = marked && (items.length > 0 || startsWithQuote(text.trimStart()));
  if (text) parts.push(textMark ? TEXT_START_MARK + text : text);
  return parts.join("\n\n");
}

/** The model text: for each item its quote as a blockquote, then its reply. The typed text comes last. */
export function composeQuotedMessage(input: QuotedInput): string {
  return composed(input, false);
}

/** The literal text: the model text with the layout marks. */
export function composeQuotedLiteral(input: QuotedInput): string {
  return composed(input, true);
}

/**
 * The two texts that a send gives the server. `delivered` is the typed text as
 * the model gets it, when that is not the typed text itself.
 */
export function composeQuotedSubmission(
  items: readonly QuoteItem[],
  typed: string,
  delivered: string = typed,
): { text: string; original_text: string } {
  return {
    text: composeQuotedMessage({ items, text: delivered }),
    original_text: composeQuotedLiteral({ items, text: typed }),
  };
}

/**
 * The input of a literal text. The parser reads each text and does not fail.
 * A line is a quote line only when it starts with the quote line mark. The
 * lines after a quote are its reply, up to the next quote or to the text start
 * mark. The text after the text start mark is the typed text. A text with no
 * quote line mark has no item: it is typed text.
 */
export function parseQuotedLiteral(literal: string): QuotedInput {
  const textAt = literal.indexOf(TEXT_START_MARK);
  const head = textAt < 0 ? literal : literal.slice(0, textAt);
  if (!head.includes(QUOTE_LINE_MARK)) return normalQuotedInput({ items: [], text: literal });

  type Block = { quote: string[]; reply: string[] };
  const blocks: Block[] = [];
  // Typed lines before the first quote. A send does not write them.
  const loose: string[] = [];
  let block: Block | null = null;
  for (const line of head.split("\n")) {
    if (line.startsWith(QUOTE_LINE_MARK)) {
      // A quote line after a typed line starts the next item.
      if (!block || block.reply.length > 0) {
        block = { quote: [], reply: [] };
        blocks.push(block);
      }
      block.quote.push(line.slice(1).replace(/^> ?/, ""));
    } else if (block) {
      block.reply.push(line);
    } else {
      loose.push(line);
    }
  }

  const items: QuoteItem[] = [];
  const texts = [loose.join("\n").trim()];
  for (const { quote, reply } of blocks) {
    const item = normalQuoteItem(quote.join("\n"), reply.join("\n"));
    if (item) items.push(item);
    else texts.push(reply.join("\n").trim());
  }
  const typed = textAt < 0 ? "" : literal.slice(textAt + 1);
  const text = [...texts.filter(Boolean), typed].join("\n\n");
  return normalQuotedInput({ items, text });
}

/**
 * One part of a user message on screen. A `reply` is typed text that belongs to
 * the quote before it. A `text` is the typed text of the composer.
 */
export type QuoteSegment = { readonly kind: "quote" | "reply" | "text"; readonly text: string };

/**
 * A message with no layout mark, as v0.9.703 sent it. That version put the
 * quotes at the start of the message, so only quote lines there are quotes.
 * The text after them is one text run, unchanged: a pasted prompt or code
 * block with a ">" line stays as the user typed it.
 */
function unmarkedSegments(message: string): QuoteSegment[] {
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

/**
 * The typed text of a sent message as the model got it. The model text can
 * have a terminal selection that the literal text does not have. Null for a
 * model text that does not start with the items.
 */
export function sentTypedText(items: readonly QuoteItem[], modelText: string): string | null {
  const quoted = composeQuotedMessage({ items, text: "" });
  const sent = modelText.trim();
  if (!quoted || sent === quoted) return quoted ? "" : sent;
  return sent.startsWith(`${quoted}\n\n`) ? sent.slice(quoted.length + 2) : null;
}

/**
 * A user message as the transcript shows it: its quotes, their replies and the
 * typed text. Give it the literal text when the message has one, and then the
 * model text also: the typed text shows as the model got it.
 */
export function quoteSegments(message: string, modelText?: string): QuoteSegment[] {
  if (!hasLayoutMarks(message)) return unmarkedSegments(message);
  const literal = parseQuotedLiteral(message);
  const { items } = literal;
  const text = (modelText === undefined ? null : sentTypedText(items, modelText)) ?? literal.text;
  const segments: QuoteSegment[] = [];
  for (const item of items) {
    segments.push({ kind: "quote", text: item.quote });
    if (item.reply) segments.push({ kind: "reply", text: item.reply });
  }
  if (text) segments.push({ kind: "text", text });
  return segments;
}
