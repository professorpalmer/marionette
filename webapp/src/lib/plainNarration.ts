/**
 * Shared plain-text path for expanded Thought bodies and folded plan/progress
 * narration. Removes Markdown presentation markers while preserving line breaks
 * and ordinary text (including math/glob asterisks like 2*3*4).
 */
export function normalizePlainTextNarration(text: string): string {
  const raw = String(text || "").replace(/\r\n/g, "\n");
  return raw
    .split("\n")
    .map((line) => {
      let s = line;
      s = s.replace(/!\[([^\]]*)\]\([^)]+\)/g, "$1");
      s = s.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");
      s = s.replace(/`([^`]+)`/g, "$1");
      s = s.replace(/\*\*([^*]+)\*\*/g, "$1");
      s = s.replace(/__([^_]+)__/g, "$1");
      s = s.replace(/~~([^~]+)~~/g, "$1");
      s = s.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1$2");
      s = s.replace(/\*\*|__/g, "");
      s = s.replace(/^#{1,6}\s+/, "");
      return s.replace(/[ \t]+$/g, "");
    })
    .join("\n")
    .replace(/^\n+/, "")
    .replace(/\n+$/, "");
}
