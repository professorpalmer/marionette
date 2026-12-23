/**
 * Shared nested-action bounds / status normalization for live merge and
 * durable hydrate. Keep in sync with harness.job_actions for nested rows,
 * and with harness.local_jobs._TERMINAL_LOCAL_JOB_STATUSES for wave
 * aggregates (partial / timed_out).
 */

export const MAX_JOB_ACTIONS = 80;
export const MAX_ACTION_KIND_CHARS = 64;
export const MAX_ACTION_GOAL_CHARS = 240;
export const MAX_ACTION_NOTE_CHARS = 120;
export const MAX_ACTION_ERROR_CHARS = 240;
export const MAX_ACTION_ID_CHARS = 128;

const TERMINAL_JOB_STATUSES = new Set([
  "completed",
  "complete",
  "failed",
  "cancelled",
  "canceled",
  "done",
  "ok",
  "success",
  "error",
  "timeout",
  "timed_out",
  "truncated",
  "interrupted",
  "stalled",
  "degraded",
  "partial",
]);

export function isTerminalJobStatus(status: string | undefined | null): boolean {
  return TERMINAL_JOB_STATUSES.has(String(status || "").trim().toLowerCase());
}

export type TerminalJobOutcome = "complete" | "failed" | "cancelled";

export function terminalOutcomeFromJobStatus(
  status: string | undefined | null,
): TerminalJobOutcome {
  const s = String(status || "").trim().toLowerCase();
  if (s === "cancelled" || s === "canceled" || s === "interrupted") return "cancelled";
  // A step that still ran when its job ended this way did not finish.
  if (["failed", "error", "timeout", "timed_out", "stalled", "degraded", "partial", "truncated"].includes(s)) return "failed";
  return "complete";
}

/** Bound a live/hydrate action string the same way the harness sanitizer does. */
export function boundActionField(value: unknown, limit: number): string {
  const text = String(value ?? "").trim();
  if (text.length <= limit) return text;
  if (limit <= 1) return text.slice(0, limit);
  return `${text.slice(0, Math.max(0, limit - 1))}…`;
}

export type NestedActionStatus = "running" | "complete" | "failed";

/** Normalize live/hydrate nested status (aligned across poll + reload). */
export function normalizeNestedActionStatus(
  raw: unknown,
  error?: unknown,
): NestedActionStatus {
  const statusRaw = String(raw || "").toLowerCase().trim();
  if (statusRaw === "complete" || statusRaw === "failed" || statusRaw === "running") {
    return statusRaw;
  }
  if (
    statusRaw === "completed"
    || statusRaw === "done"
    || statusRaw === "success"
    || statusRaw === "ok"
  ) {
    return "complete";
  }
  if (
    statusRaw === "error"
    || statusRaw === "cancelled"
    || statusRaw === "canceled"
    || statusRaw === "interrupted"
  ) {
    return "failed";
  }
  if (
    statusRaw === "in_progress"
    || statusRaw === "pending"
    || statusRaw === "started"
    || statusRaw === "queued"
    || statusRaw === "active"
  ) {
    return "running";
  }
  // Unknown: match transcript hydrate — error → failed, else complete (not running).
  return error ? "failed" : "complete";
}

/**
 * Never regress terminal → running; never silently upgrade failed → complete.
 * Mirrors harness.job_actions._monotonic_status — same action_id is one action.
 */
export function monotonicNestedActionStatus(
  existing: NestedActionStatus,
  incoming: NestedActionStatus,
): NestedActionStatus {
  if ((existing === "complete" || existing === "failed") && incoming === "running") {
    return existing;
  }
  if (existing === "failed" && incoming === "complete") {
    return existing;
  }
  return incoming;
}
