/** A private character that no text uses. */
const CODE = "\ue000";

/** At most `length` characters as a reader counts them: no accent or emoji is cut in half. */
export function cutText(text: string, length: number): string {
  if (text.length <= length) return text;
  let end = 0;
  let count = 0;
  for (const { index, segment } of new Intl.Segmenter().segment(text)) {
    if (count === length) break;
    count += 1;
    end = index + segment.length;
  }
  return text.slice(0, end);
}

/**
 * One line with no inline Markdown marks. A mark opens before a word and closes
 * after one, as in Markdown, so math and names stay as they are: `2 * 3 * 4`,
 * `2**3`, `my__var__name`, `__init__`.
 */
export function plainInline(line: string): string {
  // Code keeps each character (`**kwargs`): one mark stands for it until the end.
  const code: string[] = [];
  return line
    .replaceAll(CODE, "")
    // A span closes with as many backticks as it opens with: ``a ` b``.
    .replace(/(?<!`)(`+)(?!`)(.*?[^`])\1(?!`)/g, (_span, _ticks, text: string) => {
      code.push(/^ .*[^ ].* $/.test(text) ? text.slice(1, -1) : text);
      return CODE;
    })
    .replace(/!\[([^\]]*)\]\([^)]+\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/(?<!\w)\*\*(?=\S)([^*]+)(?<=\S)\*\*(?!\w)/g, "$1")
    // One word between double underscores is a name far more often than bold.
    .replace(/(?<!\w)__(?=\S)([^_]*\s[^_]*)(?<=\S)__(?!\w)/g, "$1")
    .replace(/~~([^~]+)~~/g, "$1")
    .replace(/(^|[\s(])\*(?=\S)([^*\n]+)(?<=\S)\*(?=[\s).,!?:;]|$)/g, "$1$2")
    // A bold mark with no partner goes away (a line that still streams). Between
    // two words or two spaces it is math.
    .replace(/\*{2,}/g, (mark, at: number, all: string) => {
      const before = all[at - 1] ?? "";
      const after = all[at + 2] ?? "";
      const math = (/[\w)]/.test(before) && /[\w(+\-.]/.test(after)) || (/\s/.test(before) && /\s/.test(after));
      return mark.length === 2 && math ? mark : "";
    })
    .replaceAll(CODE, () => code.shift() ?? "");
}

/**
 * Shared plain-text path for expanded Thought bodies and folded plan/progress
 * narration. Removes Markdown presentation markers while preserving line breaks
 * and ordinary text.
 */
export function normalizePlainTextNarration(text: string): string {
  return String(text || "")
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((line) => plainInline(line.replace(/^#{1,6}\s+/, "")).replace(/[ \t]+$/g, ""))
    .join("\n")
    .replace(/^\n+/, "")
    .replace(/\n+$/, "");
}
