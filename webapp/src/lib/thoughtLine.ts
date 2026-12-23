import { normalizePlainTextNarration } from "./plainNarration";

/** How much of a thought its shut row takes: more than the widest column shows. */
const LINE = 260;
/** How much of a thought the row reads: a live one is read again with each token. */
const READ = 2400;
/** A code fence, a rule, a table separator or a lone mark: a line with no words. */
const NO_WORDS = /^\s*(?:(?:`{3,}|~{3,})\S*\s*|[\s\-*_=|:+>#~`\u2022]*)$/;
const CJK = /[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]/g;

/** Plain text on one line, with no list, quote, heading, code or table marks. */
function flat(text: string): string {
  return normalizePlainTextNarration(text)
    .split("\n")
    .filter((line) => !NO_WORDS.test(line))
    .map((line) => {
      const words = line.replace(/^\s*(?:(?:[-*+>\u2022]|#{1,6})\s+)*/, "");
      return (words.startsWith("|") ? words.replace(/[\s|]+/g, " ") : words).trim();
    })
    .join(" ");
}

const cut = (text: string, length: number) => Array.from(text.slice(0, length * 2)).slice(0, length).join("");

/** The part of a thought that its shut row needs: the start, or the end of a live one. */
export function thoughtLineSource(text: string, live: boolean): string {
  // The cut can split a character of two code units: the half of it goes away.
  return live ? text.slice(-READ).replace(/^[\udc00-\udfff]/, "") : text.trimStart().slice(0, READ).replace(/[\ud800-\udbff]$/, "");
}

/**
 * The words of a shut thought, with no Markdown marks. A thought that the model
 * still writes gives its newest finished sentence, so the row changes
 * a sentence at a time. Empty before the first one. The Rune client has the
 * same rule and examples (`thought_fold::line`).
 */
export function thoughtLine(text: string, live: boolean): string {
  const source = thoughtLineSource(text, live);
  if (!live) return cut(flat(source), LINE);
  const ends: number[] = [];
  for (const m of source.matchAll(/\n|[.!?:](?=\s)|[\u3002\uff01\uff1f\uff1a]/g)) {
    // The dot of a list number ("2. Change it") ends no sentence.
    const line = source.slice(source.lastIndexOf("\n", m.index - 1) + 1, m.index);
    if (m[0] === "." && /^\s*\d+$/.test(line)) continue;
    ends.push(m.index + 1);
  }
  const end = ends[ends.length - 1];
  if (end === undefined) return "";
  for (const start of [...ends.slice(0, -1).reverse(), 0]) {
    const words = flat(source.slice(start, end));
    // One or two short words say little: take the sentence before them too.
    if (words.length + (words.match(CJK)?.length ?? 0) > 12) return cut(words, LINE);
  }
  return "";
}
