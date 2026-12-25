import { cutText, plainBlocks } from "./plainNarration";

/** How much of a thought its shut row takes: more than the widest column shows. */
const LINE = 260;
/** How much of a thought the row reads. */
const READ = 2400;

/**
 * Claude, GPT and Gemini send a short summary of what they think, and its first
 * words make a good row. Each other model sends its raw notes: they start with
 * the request of the user again. The Rune client has the same rule
 * (`thought_fold::sends_summary`).
 */
export function sendsThoughtSummary(model: string | null | undefined): boolean {
  return /(?:^|[:/.])(?:claude|gemini|gpt-(?!oss)|codex|o\d)/i.test(model || "");
}

/** The first words of a finished thought, with no Markdown marks. */
export function thoughtLine(text: string): string {
  // The cut can split a character of two code units: the half of it goes away.
  const source = text.trimStart().slice(0, READ).replace(/[\ud800-\udbff]$/, "");
  return cutText(plainBlocks(source).join(" ").replace(/\s+/g, " "), LINE);
}
