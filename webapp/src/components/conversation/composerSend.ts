/**
 * Pure composer / send-path helpers. Conversation.tsx keeps the React wiring.
 */

import { inputFailureMessage } from "../../lib/inputFailure";
import type { CommandPaletteActionId } from "../../lib/commandPalette";
import { isPilotMouthBusy } from "./runnersBusy";
import type { InputDocument, ReasoningEffort } from "../../lib/api";
import type { Item, SteerItem } from "../TranscriptList";
import { hasLayoutMarks } from "../../lib/quotedInput";
import { appendCompaction } from "./streamApply";

export type PilotSetupGate =
  | { kind: "awaiting_session"; model: string; reasoning?: ReasoningEffort; requestId: number }
  | { kind: "binding"; model: string; sessionId: string; requestId: number }
  | { kind: "failed"; model: string; sessionId: string; requestId: number }
  | { kind: "ready"; model: string; sessionId: string; requestId: number };

export function pilotSetupBlocksDispatch(
  setup: PilotSetupGate | undefined,
  activeSessionId: string | null,
): boolean {
  if (!setup) return false;
  if (setup.kind === "awaiting_session") return activeSessionId === null;
  return setup.sessionId === activeSessionId && setup.kind !== "ready";
}

/**
 * Enter busy latch — same truth as composerBusy / isPilotMouthBusy.
 * awaiting_swarm does not shut the mouth; Send starts a new turn.
 * Steer stays the piggyback inject until after Send stays Send.
 */
export function composerEnterBusy(opts: {
  turnOpen: boolean;
  status: string;
}): boolean {
  return isPilotMouthBusy(opts.turnOpen, opts.status);
}

/**
 * Enter while busy: Cmd/Ctrl+Enter queues; Alt+Enter interrupts then queues
 * the typed prompt; plain Enter steers/sends. Meta/ctrl wins over alt.
 * Empty composer while busy is a no-op — never invent a steer.
 */
export function composerEnterAction(opts: {
  busy: boolean;
  metaOrCtrl: boolean;
  altKey?: boolean;
  hasText?: boolean;
}): "queue" | "send" | "interrupt" | "noop" {
  if (opts.busy && opts.hasText === false) return "noop";
  if (opts.busy && opts.metaOrCtrl) return "queue";
  if (opts.busy && opts.altKey) return "interrupt";
  return "send";
}

/** Mid-turn steer/interrupt requires typed text. Images-only is a new turn. */
export function shouldSteerWhileBusy(opts: { text: string }): boolean {
  return Boolean(opts.text.trim());
}

/**
 * executeSend entry gates: stale transcript blocks real sends; Stop blocks
 * keep-alive resume turns.
 */
export function executeSendGate(opts: {
  transcriptStale: boolean;
  resume: boolean;
  userStopped: boolean;
  pilotSetup?: PilotSetupGate;
  activeSessionId: string | null;
}): "ok" | "stale" | "stopped_resume" | "pilot_setup" {
  if (opts.transcriptStale && !opts.resume) return "stale";
  if (opts.resume && opts.userStopped) return "stopped_resume";
  if (pilotSetupBlocksDispatch(opts.pilotSetup, opts.activeSessionId)) return "pilot_setup";
  return "ok";
}

/** Top-level send(): empty composer (no text and no images) is a no-op. */
export function shouldBlockEmptySend(opts: {
  transcriptStale: boolean;
  text: string;
  imageCount: number;
}): boolean {
  if (opts.transcriptStale) return true;
  if (!opts.text.trim() && opts.imageCount === 0) return true;
  return false;
}

export function formatHelpSlashReply(
  commands: { cmd: string; desc: string }[],
): string {
  return (
    "Available Slash Commands:\n\n"
    + commands.map((s) => `* \`${s.cmd}\` - ${s.desc}`).join("\n")
    + "\n\nLocal chrome (not sent to the model): `/swarm` `/terminal` `/settings` `/memory` `/mcp` `/files` `/state` `/refine` `/todo` `/advise` `/routines` `/ping` `/privacy` `/images-strip`."
    + "\n\nType @ to list and mention files in your message context."
  );
}

/** What POST /api/session/compact returns on success. */
export type CompactSessionResult = {
  before_tokens: number;
  after_tokens: number;
  mode?: string;
  kept?: string[];
  dropped?: string[];
  handles?: string[];
  story?: string[];
};

/** Manual Compact Now settled: the same compaction row an auto pass paints. */
export function appendCompactResult(items: Item[], res: CompactSessionResult): Item[] {
  return appendCompaction(items, res.before_tokens, res.after_tokens, {
    mode: res.mode,
    kept: res.kept,
    dropped: res.dropped,
    handles: res.handles,
    story: res.story,
  });
}

/** Manual Compact Now did not compact: an aborted compaction row says why. */
export function appendCompactFailure(items: Item[], err: unknown): Item[] {
  const reason = compactErrorReason(err);
  return appendCompaction(items, 0, 0, {
    aborted: true,
    reason: reason || undefined,
    message: formatCompactErrorMessage(err).replace(/^\[error\]\s*/, ""),
  });
}

/** True when Compact Now found nothing to do: a no-op, not a failure. */
export function compactFailureIsNoop(err: unknown): boolean {
  const reason = compactErrorReason(err);
  return reason === "no_compactable_history" || reason === "below_min_compactable";
}

function compactErrorReason(err: unknown): string {
  return err && typeof err === "object" && "reason" in err
    ? String((err as { reason?: unknown }).reason || "")
    : "";
}

/**
 * Apply /compact (or harness-compact-session) settle paints only while still
 * on the session that started the request — soft-fail so a mid-flight A→B
 * switch never paints A's thinking/receipt into B's transcript.
 */
export function shouldApplyCompactSettle(opts: {
  requestSessionId: string | null;
  activeSessionId: string | null;
}): boolean {
  return opts.requestSessionId === opts.activeSessionId;
}

export function formatCompactErrorMessage(err: unknown): string {
  return COMPACT_REASON_MESSAGES[compactErrorReason(err)] ?? formatComposerActionError(err, "Compaction");
}

const COMPACT_REASON_MESSAGES: Record<string, string> = {
  no_compactable_history: "Nothing to compact: the recent turn is already compact",
  summary_rejected: "Compaction summary rejected: history unchanged",
  below_min_compactable: "Not enough history to compact yet",
  archive_failed: "Compaction could not archive the old history: history unchanged",
};

function formatComposerActionError(err: unknown, action: string): string {
  return inputFailureMessage(err) || `[error] ${action} failed. Please try again.`;
}

export function formatSteerErrorMessage(err: unknown): string {
  return formatComposerActionError(err, "Steer");
}

export function formatInterruptErrorMessage(err: unknown): string {
  return formatComposerActionError(err, "Interrupt");
}

/**
 * Cursor parity: clear the steer composer draft only after a successful
 * submit. Failed steers (4xx / network) keep the operator's text.
 */
export function shouldClearSteerDraftOnResult(ok: boolean): boolean {
  return ok;
}

/**
 * Chrome after POST /api/session/steer. Match the action the harness took —
 * a vision busy-Enter queues a follow-up and must not also paint `steer:`.
 */
export function steerResultChrome(opts: {
  action?: string;
  composerMode?: "send" | "queue" | "interrupt" | "noop";
}): "steer" | "queue" | "interrupt" {
  if (opts.composerMode === "interrupt" || opts.action === "interrupt_then_queue") {
    return "interrupt";
  }
  if (opts.action === "enqueue_prompt") return "queue";
  return "steer";
}

/** Transcript `steer:` / `interrupt:` row — never for a queued follow-up.
 *  Carries what was attached so the row matches what was sent. */
export function steerTranscriptItem(opts: {
  text: string;
  /** The literal text of the input. The row keeps it only when it has layout marks. */
  literal?: string;
  chrome: "steer" | "queue" | "interrupt";
  images?: SteerItem["images"];
  documents?: SteerItem["documents"];
}): SteerItem | null {
  if (opts.chrome === "queue") return null;
  return {
    kind: "steer",
    text: opts.text,
    ...(opts.literal && hasLayoutMarks(opts.literal) ? { literal: opts.literal } : {}),
    ...(opts.chrome === "interrupt" ? { mode: "interrupt" as const } : {}),
    ...(opts.images?.length ? { images: opts.images } : {}),
    ...(opts.documents?.length ? { documents: opts.documents } : {}),
  };
}

/** Chip names for attached documents (name, else the path/ref basename). */
export function documentChips(documents: readonly InputDocument[]): { name: string }[] {
  return documents.map((doc) => {
    const locator = "path" in doc ? doc.path : doc.ref;
    return { name: doc.name || locator.split(/[\\/]/).pop() || locator };
  });
}

export type StopHonestyNotice = {
  message?: string;
  reason?: string;
  count?: number;
};

export type InterruptSessionResponse = {
  ok: boolean;
  notices?: StopHonestyNotice[];
};

export function formatRenderCommandErrorMessage(err: unknown): string {
  return formatComposerActionError(err, "Render");
}

/** Shown while auto stop+rewind runs after edit during an active turn. */
export const EDIT_BUSY_PROGRESS_NOTICE =
  "Sending will stop and revert to this message…";

/** Visible when Stop's backend interrupt fails (parity with edit-rewind honesty). */
export const STOP_INTERRUPT_FAILED_NOTICE =
  "Could not stop the current turn.";

export type EditOrdinalItem = {
  kind: string;
  msg?: { role: string };
};

/** User-message ordinal for rewind: UI-only rows before idx are skipped. */
export function userOrdinalBeforeIndex(
  items: EditOrdinalItem[],
  idx: number,
): number {
  return items
    .slice(0, idx)
    .filter((it) => it.kind === "msg" && it.msg?.role === "user").length;
}

/** Standalone editNotice with no edit/revert chrome needs an explicit dismiss. */
export function showStandaloneEditNoticeDismiss(opts: {
  editingIndex: number | null;
  canRevertEdit: boolean;
  editNotice: string | null;
}): boolean {
  return (
    opts.editNotice !== null
    && opts.editingIndex === null
    && !opts.canRevertEdit
  );
}

export type RewindSessionResponse = {
  ok: boolean;
  prefill?: string;
  notice?: string;
  error?: string;
  /** True when harness restored workspace files from a turn checkpoint. */
  workspace_restored?: boolean;
  checkpoint_id?: string | null;
  restored_files?: string[];
};

export type EditMessageFlowResult =
  | { kind: "interrupt_failed"; notice: string }
  | { kind: "rewind_failed"; notice: string }
  | {
      kind: "success";
      truncateToIndex: number;
      prefill: string;
      notice: string;
      workspace_restored: boolean;
    };

function editFlowErrorMessage(err: unknown, fallback: string): string {
  if (err && typeof err === "object" && "message" in err) {
    return String((err as { message?: unknown }).message || fallback);
  }
  return fallback;
}

export type StopFlowResult =
  | { kind: "ok"; notices: StopHonestyNotice[] }
  | { kind: "interrupt_failed"; notice: string };

/**
 * Stop: settle local UI chrome, then await backend interrupt.
 * Surfaces a visible notice on interrupt failure (parity with edit-rewind).
 * After a successful interrupt, optionally refresh the live transcript so
 * Stop honesty rows (owned-command orphan / steer drop) appear immediately.
 */
export async function runStopFlow(opts: {
  stopLocal: () => void;
  interruptSession: () => Promise<InterruptSessionResponse>;
  refreshTranscript?: () => Promise<void>;
}): Promise<StopFlowResult> {
  opts.stopLocal();
  try {
    const interruptRes = await opts.interruptSession();
    if (!interruptRes?.ok) {
      return {
        kind: "interrupt_failed",
        notice: STOP_INTERRUPT_FAILED_NOTICE,
      };
    }
    if (opts.refreshTranscript) {
      try {
        await opts.refreshTranscript();
      } catch {
        /* best-effort — notices may still arrive via SSE flush / interrupt body */
      }
    }
    return { kind: "ok", notices: interruptRes.notices || [] };
  } catch {
    return {
      kind: "interrupt_failed",
      notice: STOP_INTERRUPT_FAILED_NOTICE,
    };
  }
}

/**
 * Idle edit: rewind only. Busy edit: stop local UI, await interrupt, then rewind.
 * Caller must guard duplicate clicks with editBusy and set EDIT_BUSY_PROGRESS_NOTICE
 * before awaiting when composerBusy.
 */
export async function runEditMessageFlow(opts: {
  composerBusy: boolean;
  idx: number;
  userOrdinal: number;
  originalText: string;
  /** The clicked row's id; the harness finds the turn by it before the ordinal. */
  messageId?: string;
  stopLocal: () => void;
  interruptSession: () => Promise<InterruptSessionResponse>;
  rewindSession: (
    userOrdinal: number,
    target: { text?: string; input_id?: string },
  ) => Promise<RewindSessionResponse>;
}): Promise<EditMessageFlowResult> {
  if (opts.composerBusy) {
    const stopResult = await runStopFlow({
      stopLocal: opts.stopLocal,
      interruptSession: opts.interruptSession,
    });
    if (stopResult.kind === "interrupt_failed") {
      return stopResult;
    }
  }

  try {
    const res = await opts.rewindSession(opts.userOrdinal, {
      text: opts.originalText,
      ...(opts.messageId ? { input_id: opts.messageId } : {}),
    });
    if (!res?.ok) {
      return {
        kind: "rewind_failed",
        notice: res?.error || "Could not rewind transcript for edit.",
      };
    }
    return {
      kind: "success",
      truncateToIndex: opts.idx,
      prefill: res.prefill || opts.originalText,
      notice: res.notice || "Editing — resubmit, or Revert to restore.",
      workspace_restored: Boolean(res.workspace_restored),
    };
  } catch (err) {
    return {
      kind: "rewind_failed",
      notice: editFlowErrorMessage(err, "Rewind failed."),
    };
  }
}

export type LocalSlashAction =
  | { kind: "advise"; question: string }
  | { kind: "advice" }
  | { kind: "routines" }
  | { kind: "routine"; prompt: string; every: string }
  | { kind: "none" }
  | { kind: "clear" }
  | { kind: "new" }
  | { kind: "compact" }
  | { kind: "ping"; action: "start" | "stop" | "status" | "invalid" }
  | { kind: "images-strip" }
  | { kind: "privacy"; text: string }
  | { kind: "refine"; text: string }
  | { kind: "todo"; text: string }
  | { kind: "model" }
  | { kind: "help" }
  | { kind: "swarm" }
  | { kind: "terminal" }
  | { kind: "settings" }
  | { kind: "memory" }
  | { kind: "mcp" }
  | { kind: "files" }
  | { kind: "state" }
  | { kind: "custom"; name: string; args: string };

/**
 * Session-chrome intent for /clear vs /new.
 * /clear resets the visible transcript in place; /new abandons to a new session.
 */
export function localSlashChromeAction(
  action: LocalSlashAction,
): "clear_visible" | "new_session" | null {
  if (action.kind === "clear") return "clear_visible";
  if (action.kind === "new") return "new_session";
  return null;
}

/**
 * Map navigation slash kinds onto Cmd-K palette action ids so Conversation
 * can reuse runCommandPaletteAction (same events as the palette).
 */
export function localSlashPaletteAction(
  action: LocalSlashAction,
): CommandPaletteActionId | null {
  switch (action.kind) {
    case "swarm":
      return "open-swarm";
    case "terminal":
      return "open-terminal";
    case "settings":
      return "open-settings";
    case "memory":
      return "open-memory";
    case "mcp":
      return "open-mcp";
    case "files":
      return "open-files";
    case "state":
      return "open-state";
    default:
      return null;
  }
}

/**
 * Classify a composer message that starts with `/` into a local slash action.
 * Built-in commands unknown here fall through as `none` (sent to the model).
 */
export function classifyLocalSlashCommand(opts: {
  message: string;
  isBuiltIn: (cmd: string) => boolean;
  customNames: string[];
}): LocalSlashAction {
  const msg = opts.message;
  const routine = /^([\s\S]+?)\s+--every\s+(\S+)\s*$/.exec(msg);
  if (routine && !msg.startsWith("/")) return { kind: "routine", prompt: routine[1].trim(), every: routine[2] };
  if (!msg.startsWith("/")) return { kind: "none" };
  const parts = msg.split(/\s+/);
  const cmd = parts[0] || "";
  if (cmd === "/advise") return { kind: "advise", question: msg.substring(cmd.length).trim() };
  if (cmd === "/advice") return { kind: "advice" };
  if (cmd === "/routines") return { kind: "routines" };
  if (cmd === "/clear") return { kind: "clear" };
  if (cmd === "/new") return { kind: "new" };
  if (cmd === "/compact") return { kind: "compact" };
  if (cmd === "/ping") {
    const action = parts[1] || "status";
    return { kind: "ping", action: parts.length <= 2 && (action === "start" || action === "stop" || action === "status") ? action : "invalid" };
  }
  if (cmd === "/images-strip") return { kind: "images-strip" };
  if (cmd === "/privacy") {
    return { kind: "privacy", text: msg.substring(cmd.length).trim() };
  }
  if (cmd === "/refine") {
    return { kind: "refine", text: msg.substring(cmd.length).trim() };
  }
  if (cmd === "/todo") {
    return { kind: "todo", text: msg.substring(cmd.length).trim() };
  }
  if (cmd === "/model") return { kind: "model" };
  if (cmd === "/help") return { kind: "help" };
  if (cmd === "/swarm") return { kind: "swarm" };
  if (cmd === "/terminal") return { kind: "terminal" };
  if (cmd === "/settings") return { kind: "settings" };
  if (cmd === "/memory") return { kind: "memory" };
  if (cmd === "/mcp") return { kind: "mcp" };
  if (cmd === "/files") return { kind: "files" };
  if (cmd === "/state") return { kind: "state" };
  if (!opts.isBuiltIn(cmd)) {
    const customCmdName = cmd.startsWith("/") ? cmd.slice(1) : cmd;
    if (opts.customNames.includes(customCmdName)) {
      return {
        kind: "custom",
        name: customCmdName,
        args: msg.substring(cmd.length).trim(),
      };
    }
  }
  return { kind: "none" };
}
