/** How long a StatusBar harness-toast stays readable. */

const PROBLEM_WORDS = ["unavailable", "failed", "error", "refused", "could not", "cannot", "did not"];
const PROBLEM_MS = 12000;
const NOTE_MS = 4000;
const MS_PER_CHARACTER = 60;

export function toastDurationMs(message: string): number {
  const text = (message || "").toLowerCase();
  if (PROBLEM_WORDS.some((word) => text.includes(word))) return PROBLEM_MS;
  return Math.min(PROBLEM_MS, Math.max(NOTE_MS, 2000 + text.length * MS_PER_CHARACTER));
}

export type ToastTone = "warn" | "ok";

/** A note in the status bar. Tone "ok" is for a completed action, not a problem. */
export function showToast(message: string, tone: ToastTone = "warn"): void {
  window.dispatchEvent(new CustomEvent("harness-toast", { detail: tone === "ok" ? { message, tone } : message }));
}
