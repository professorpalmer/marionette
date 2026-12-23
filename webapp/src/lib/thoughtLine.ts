import { cutText, plainBlocks } from "./plainNarration";

/** How much of a thought its shut row takes: more than the widest column shows. */
const LINE = 260;
/** How much of a thought the row reads: a live one is read again with each token. */
const READ = 2400;
const CJK = /[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]/g;

/** The part of a thought that its shut row needs: the start, or the end of a live one. */
export function thoughtLineSource(text: string, live: boolean): string {
  // The cut can split a character of two code units: the half of it goes away.
  return live
    ? text.slice(-READ).replace(/^[\udc00-\udfff]/, "")
    : text.trimStart().slice(0, READ).replace(/[\ud800-\udbff]$/, "");
}

/**
 * The words of a shut thought, with no Markdown marks. A thought that the model
 * still writes gives its newest finished sentence, so the row changes a sentence
 * at a time. Empty before the first one. The Rune client has the same line
 * (`thought_fold::line`).
 */
export function thoughtLine(text: string, live: boolean): string {
  const source = thoughtLineSource(text, live);
  const blocks = plainBlocks(source);
  if (!live) return cutText(blocks.join(" ").replace(/\s+/g, " "), LINE);
  const sentences = blocks
    // The dot of a list number ("1. Open it") ends no sentence.
    .flatMap((block) => block.split(/\n|(?<=[.!?:])(?<!^\s*\d+\.)\s|(?<=[\u3002\uff01\uff1f\uff1a])/m))
    .map((sentence) => sentence.trim())
    .filter(Boolean);
  // The model still writes the last one, but not after a space or a line end.
  if (!/(?:\n\s*|[.!?:]\s+|[\u3002\uff01\uff1f\uff1a]\s*)$/.test(source)) sentences.pop();
  let line = "";
  while (sentences.length > 0) {
    line = `${sentences.pop()} ${line}`.trim();
    // One or two short words say little: take the sentence before them too.
    if (line.length + (line.match(CJK)?.length ?? 0) > 12) break;
  }
  return cutText(line, LINE);
}
