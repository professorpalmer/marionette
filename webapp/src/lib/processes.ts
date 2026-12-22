/** Running and recent pilot shell commands (the Processes pane).

The backend keeps a live record of each run_command (`harness/command_live.py`).
This module reads it: the list for a chat, the output of one command by char
offset, and the two controls (move to background, stop).

A transcript click names a command by its card id (the action id) or its job
id. `matchProcess` resolves either one to a row.
*/
import { getJSON, getJSONSoft, postJSON } from "./transport";

export type ProcessMode = "foreground" | "background";

/** `harness/command_live.py` RUNNING plus `command_jobs._live_state` words. */
export type ProcessState = "running" | "completed" | "failed" | "cancelled" | "timeout" | "truncated";

export type ProcessRow = {
  job_id: string;
  session_id: string;
  action_id: string;
  command: string;
  /** What the model wrote about the command. An old row has none. */
  note?: string;
  cwd: string;
  mode: ProcessMode;
  state: ProcessState;
  running: boolean;
  exit_code: number | null;
  started_at: number;
  finished_at: number | null;
  elapsed_s: number;
  can_background: boolean;
  can_stop: boolean;
  output_chars?: number;
};

export type ProcessOutput = ProcessRow & {
  text: string;
  offset: number;
  next: number;
  gap: boolean;
};

/** What a click asks the pane to show. `output` is the card snapshot. */
export type ProcessTarget = {
  id: string;
  command: string;
  output?: string;
};

export function listProcesses(sessionId: string): Promise<{ processes: ProcessRow[] }> {
  return getJSON(`/api/processes?session_id=${encodeURIComponent(sessionId)}`);
}

/** Returns null when the backend has no live record (a restart, or a non-job link). */
export async function readProcessOutput(jobId: string, since: number): Promise<ProcessOutput | null> {
  const reply = await getJSONSoft<ProcessOutput & { error?: string }>(
    `/api/processes/output?job_id=${encodeURIComponent(jobId)}&since=${since}`,
  );
  if (!reply || reply.error) return null;
  return reply;
}

export type ProcessActionReply = { ok: boolean; error?: string };

/**
 * A control is a race with the command: it can end between two polls. The
 * backend then answers 409 (or 404 after a prune). That is a refusal for the
 * pane to show, not a transport failure for the global banner. Any other
 * status error also stays in the pane, which shows it as an alert.
 */
async function processAction(path: string, jobId: string): Promise<ProcessActionReply> {
  try {
    return await postJSON<ProcessActionReply>(path, { job_id: jobId }, { failureKind: "lookup" });
  } catch (err) {
    if (err instanceof Error && "status" in err && (err.status === 409 || err.status === 404)) {
      const body = "body" in err && err.body && typeof err.body === "object" ? err.body : {};
      return { ok: false, error: "error" in body && typeof body.error === "string" ? body.error : "refused" };
    }
    throw err;
  }
}

export function moveProcessToBackground(jobId: string): Promise<ProcessActionReply> {
  return processAction("/api/processes/background", jobId);
}

export function stopProcess(jobId: string): Promise<ProcessActionReply> {
  return processAction("/api/processes/stop", jobId);
}

/**
 * The row a click means. Job ids match exactly. A card id matches the action
 * id, also when the backend scoped a positional call id as `sid/uN/<id>`.
 */
export function matchProcess(rows: readonly ProcessRow[], id: string): ProcessRow | null {
  const key = (id || "").trim();
  if (!key) return null;
  return rows.find((r) => r.job_id === key)
    ?? rows.find((r) => r.action_id === key)
    ?? rows.find((r) => r.action_id.endsWith(`/${key}`))
    ?? null;
}

/** "4s", "2m 05s", "1h 02m". */
export function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
}

export type ProcessTone = "running" | "good" | "risk";

/** Label and tone for a row. Status is never color alone: the label says it. */
export function processStatus(row: Pick<ProcessRow, "state" | "exit_code" | "mode">): { label: string; tone: ProcessTone } {
  switch (row.state) {
    case "running":
      return { label: row.mode === "background" ? "Running in background" : "Running", tone: "running" };
    case "completed":
      return { label: `Exit ${row.exit_code ?? 0}`, tone: "good" };
    case "failed":
      return { label: row.exit_code != null ? `Failed · exit ${row.exit_code}` : "Failed", tone: "risk" };
    case "cancelled":
      return { label: "Stopped", tone: "risk" };
    case "timeout":
      return { label: "Timed out", tone: "risk" };
    case "truncated":
      return { label: "Output cap hit", tone: "risk" };
    default: {
      const _exhaustive: never = row.state;
      return { label: String(_exhaustive || "Unknown"), tone: "risk" };
    }
  }
}

/** True when a finished command did not do its work. A stop by the user is no failure. */
export function processFailed(state: ProcessState): boolean {
  switch (state) {
    case "failed":
    case "timeout":
    case "truncated":
      return true;
    case "running":
    case "completed":
    case "cancelled":
      return false;
    default: {
      const _exhaustive: never = state;
      void _exhaustive;
      return false;
    }
  }
}

// eslint-disable-next-line no-control-regex
const ANSI = /\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]/g;

/**
 * Plain text for the output view. Color codes go; a carriage return keeps
 * only the last write of its line (progress bars), the way a terminal shows it.
 */
export function plainOutput(text: string): string {
  const clean = (text || "").replace(ANSI, "").replace(/\r\n/g, "\n");
  if (!clean.includes("\r")) return clean;
  return clean
    .split("\n")
    .map((line) => {
      const parts = line.split("\r");
      for (let i = parts.length - 1; i >= 0; i--) if (parts[i]) return parts[i];
      return "";
    })
    .join("\n");
}

/** Keep at most `max` chars of the tail. Same limit as the backend tail. */
export const OUTPUT_VIEW_MAX = 512 * 1024;

/** Join a new read onto what the view holds. A gap means the head is gone. */
export function joinOutput(held: string, read: Pick<ProcessOutput, "text" | "gap">): string {
  const next = read.gap ? read.text : held + read.text;
  return next.length > OUTPUT_VIEW_MAX ? next.slice(-OUTPUT_VIEW_MAX) : next;
}

// ---- the open request ------------------------------------------------------

let selected: ProcessTarget | null = null;
/** The chat that first showed `selected`; null until the pane shows it. */
let selectedFor: string | null = null;
let selectedVersion = 0;
const listeners = new Set<() => void>();

export function subscribeProcessSelection(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function getProcessSelection(): ProcessTarget | null {
  return selected;
}

export function getProcessSelectionVersion(): number {
  return selectedVersion;
}

/**
 * The selection for the pane of `sessionId`. A click opens the pane in the
 * chat where it happened, so the first chat that reads a new selection owns
 * it. Another chat sees its own list; a return to the owner shows it again.
 */
export function processSelectionFor(sessionId: string): ProcessTarget | null {
  if (!selected) return null;
  if (selectedFor === null) selectedFor = sessionId;
  return selectedFor === sessionId ? selected : null;
}

export function selectProcess(target: ProcessTarget | null): void {
  selected = target;
  selectedFor = null;
  selectedVersion += 1;
  listeners.forEach((fn) => fn());
}

/** Show one command in the Processes pane (opens the pane). */
export function openProcess(target: ProcessTarget): void {
  if (!target.id.trim() && !target.command.trim()) return;
  selectProcess(target);
  try {
    window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "processes" }));
  } catch {
    /* ignore */
  }
}

/** Show the list with nothing selected (opens the pane). */
export function openProcessList(): void {
  selectProcess(null);
  try {
    window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "processes" }));
  } catch {
    /* ignore */
  }
}
