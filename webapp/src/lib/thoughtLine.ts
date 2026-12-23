/** How much of a thought its shut row takes: more than the widest column shows. */
const LINE = 260;

/** Plain text on one line, with no list, quote or heading marks. */
function flat(plain: string): string {
  return plain
    .split("\n")
    .map((line) => line.replace(/^\s*(?:(?:[-*+>\u2022]|#{1,6})\s+)*/, "").trim())
    .filter(Boolean)
    .join(" ");
}

const cut = (text: string, length: number) => Array.from(text.slice(0, length * 2)).slice(0, length).join("");

/**
 * The words of a shut thought. `plain` has no inline Markdown. A thought that
 * the model still writes gives its newest finished sentence, so the row changes
 * a sentence at a time. Empty before the first one. The Rune client has the
 * same rule (`thought_fold::line`).
 */
export function thoughtLine(plain: string, live: boolean): string {
  if (!live) return cut(flat(cut(plain.trimStart(), LINE * 2)), LINE);
  const ends = [...plain.matchAll(/\n|[.!?:](?=\s)/g)].map((m) => m.index + 1);
  const end = ends[ends.length - 1];
  if (end === undefined) return "";
  for (const start of [...ends.slice(0, -1).reverse(), 0]) {
    const words = flat(plain.slice(start, end));
    if (words.length > 12) return cut(words, LINE);
  }
  return "";
}
