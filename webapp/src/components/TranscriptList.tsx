import { moveProcessToBackground } from "../lib/processes";
import { SwarmLinkSessionContext, useOpenSwarmJob } from '../lib/useOpenSwarmJob';
import { captureSessionViewport, sessionViewportOffset, type TranscriptViewportHandle } from "./conversation/sessionViewport";
import { useEffect, useLayoutEffect, useRef, useState, useCallback, useSyncExternalStore, useMemo, memo, forwardRef, type ReactNode } from "react";
import { useVirtualizer, type VirtualItem } from "@tanstack/react-virtual";
import { measureAfterCommit } from "../lib/virtualRowMeasure";
import { visibleCommand } from "../lib/visibleCommand";
import { copyText } from "../lib/copyText";
import { ChevronRight, Loader2, ChevronDown, ChevronUp, Play, Copy, Check, Pencil, RefreshCw, History, Share2, CheckCircle2, XCircle, Eye, Shield, FileText, AlertTriangle, Minimize2, Repeat } from "lucide-react";
import { EditDiffCounts, EditDiffPatch, parseEditDiff } from "./conversation/EditDiff";
import { SwarmWorkerRows } from "./conversation/SwarmWorkerRows";
import { swarmPendingStatusOf } from "./conversation/swarmPendingIdentity";
import { localSwarmJobId } from "../lib/localJobMetadata";
import { TurnChangesFooter, type TurnChangedFile, type TurnChangesItem } from "./conversation/TurnChangesFooter";
import { SystemEventRow, compactTokens } from "./conversation/SystemEventRow";
import { SessionNoteRow, sessionNoteKey, type SessionNoteItem } from "./conversation/SessionNoteRow";
import { commandRisk } from "../lib/commandRisk";
import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import "highlight.js/styles/github-dark.css";
import {
  openAgentLink,
  parseFileHref,
  fileMarkdownHref,
  openAgentFile,
  openAgentUrl,
  openAgentCommand,
  openAgentImage,
  openAgentWorkspace,
  openAgentSpill,
  isExternalUrl,
  looksLikeJobId,
  looksLikeSpillUri,
  looksLikePathInlineCode,
  classifyActionGoal,
  classifyTranscriptHref,
  autolinkAgentText,
  type AgentLinkKind,
} from "../lib/agentLinks";
import {
  dismissAgentCommandSession,
  getAgentCommandIndexVersion,
  lookupAgentCommandSession,
  lookupAgentCommandSessionById,
  registerAgentCommandSession,
  subscribeAgentCommandIndex,
} from "../lib/agentCommandIndex";
import {
  pathTokenInCodeLine,
  tokenizeClickableOutput,
} from "../lib/clickableOutput";
import { splitMarkdownBlocks, splitStreamingMarkdown } from "../lib/streamMarkdown";
import { rehypeStreamCaret, STREAM_CARET_CLASS } from "../lib/streamCaret";
import { quoteSegments, type QuoteSegment } from "../lib/quotedInput";
import {
  activityWorkDurationMs,
  activityHeadline,
  explorationBucket,
  cardEffectivelyRunning,
  cardHasDurableJob,
  deriveBusyProgress,
  joinThoughtFoldText,
  liveActivityLine,
  partitionActivityRows,
  PLAN_TOOL_KIND,
  swarmDoneFoldLabel,
  resolveCardCliInput,
  shortenGoal,
  isWorkingEllipsisFallback,
  quietWorkingCueVisible,
  shouldShowBusyFooter,
  thoughtFoldLabel,
  toolInputFieldKey,
  toolRowLabel,
  toolVerb,
  isRedundantToolGoal,
  workFoldLabel,
  workedForLabel,
  resolveSealedWorkMs,
  turnSpanMs,
  maxKnown,
  headlineFocusCard,
  formatBusyElapsed,
  shortPilotModelLabel,
} from "../lib/turnProgress";
import { isAgentLoopOpen } from "./conversation/runnersBusy";
import {
  isAssistantStatusOnly,
  isTrivialAssistantCrumb,
} from "./conversation/thinkingToolPrep";
import {
  autoHaltPresentation,
  autoStatusPresentation,
  commandApprovalStatusCopy,
  commandBlockedPresentation,
  qualityGatePresentation,
  verificationReceiptPresentation,
  type AutoBudgetSnapshot,
} from "../lib/autoReceipts";
import { authFailureDiagnostic } from "../lib/operationalDiagnostic";
import { getCorrelationId } from "../lib/correlationId";
import { publishDiagnostic } from "../lib/operationalDiagnosticBus";
import { executeDiagnosticRecovery } from "../lib/operationalRecovery";
import TraceCopy from "./conversation/TraceCopy";
import { focusSettingsPage } from "./SettingsShell";
import { TranscriptImage } from "./conversation/TranscriptImage";
import { searchableRowText } from "../lib/transcriptFind";
import {
  FEED_UNPIN_BUBBLE_EVENT,
  nextFeedPinState,
  scrollToFeedEnd,
  shouldStopNestedWheelBubble,
  shouldUnpinInnerOnWheel,
  THINKING_INNER_PIN_THRESHOLD_PX,
} from "./conversation/feedScroll";
import { partitionTranscriptLiveTail } from "./conversation/transcriptLiveTail";
import {
  isOccludedScrollParentSize,
  shouldUseVirtualTranscriptWindow,
} from "./conversation/transcriptVirtualWindow";
import {
  messageBlockId,
  transcriptBlockRowId,
} from "./conversation/transcriptRowIdentity";
import {
  assistantTextForMeasure,
  createTranscriptRowHeightCache,
  type TranscriptRowHeightCache,
  rowMeasureSignal,
  shouldAttachDomMeasure,
  shouldRemeasureImmediately,
  transcriptFeedInnerWidth,
  TRANSCRIPT_ROW_FALLBACK_PX,
  TRANSCRIPT_QUOTE_CLAMP_PX,
  TRANSCRIPT_USER_CLAMP_PX,
} from "./conversation/transcriptRowHeight";
import {
  compactionKeptDroppedLine,
  compactionSuccessLabel,
  focusReviewTabAndRefresh,
  vaultCiteChipLabel,
} from "./conversation/streamApply";

/** Divider before the first user turn that runs on a different pilot model. */
export type ModelSwitchItem = { kind: "model_switch"; from: string; to: string };

/** Mid-turn steer/interrupt row; carries the attachments it was sent with. */
export type SteerItem = {
  kind: "steer";
  text: string;
  /** The text with the quote layout marks (lib/quoteText). Only an input with a quote item has it. */
  literal?: string;
  mode?: "steer" | "interrupt";
  images?: Msg["images"];
  documents?: Msg["documents"];
};

export type Msg = {
  role: "user" | "assistant";
  text: string;
  /**
   * A user message with a quote item: the text with the layout marks of
   * lib/quoteText. The transcript reads from it which lines are quotes.
   */
  literal?: string;
  /** Durable identity — optimistic echo and persist hydrate share this. */
  /** Pilot model spec a user turn ran on (server stamps it on the row). */
  model?: string;
  id?: string;
  isPlan?: boolean;
  images?: { path: string; name: string; previewUrl: string }[];
  /** Attached files shown as chips (names only; content went to the model). */
  documents?: { name: string }[];
  streaming?: boolean;
  // Ephemeral live preview of a swarm worker's token stream. Rendered in a
  // height-capped, auto-scrolling window and DROPPED when the action finalizes
  // (the worker's real output is carried by the swarm artifacts/summary), so a
  // multi-worker swarm can't concatenate into one unbounded permanent bubble.
  workerStream?: boolean;
  /** Owning swarm/local worker id — keys parallel workerStream previews apart. */
  worker_id?: string;
  /** Provider output-item identity (Codex/Sol dual-channel streams). */
  stream_id?: string;
  /** Visible channel: progress (commentary) vs answer (final_answer). */
  channel?: "progress" | "answer" | string;
  /** Epoch ms the row entered the saved transcript (hydrated rows only). */
  ts?: number;
};
/** Bounded nested worker tool row (from local job actions[] / display hydrate). */
export type NestedAction = {
  action_id: string;
  kind: string;
  goal?: string;
  status: "running" | "complete" | "failed";
  duration_ms?: number | null;
  error?: string;
  worker_id?: string;
};

export type Card = {
  id: string; goal: string; cwd?: string | null;
  running: boolean; open: boolean;
  kind?: string;
  /** Stable provider tool call id (tool_prep promotion / reload). */
  call_id?: string;
  /** run_parallel parent goals (hydrated from display / action_start). */
  goals?: string[];
  /** Nested sanitized worker actions (never stdout/args). */
  actions?: NestedAction[];
  /** Owning local job id when actions were mirrored from a worker. */
  worker_id?: string;
  /** Epoch ms the card entered the saved transcript, and its turn's user message. */
  ts?: number;
  turn_ts?: number;
  // Fields are optional because a card's result can be a full tool outcome
  // (num/types/artifacts) OR a lightweight dispatch ack (status/message) for a
  // backgrounded run_implement/run_parallel job. Rendering must not assume the
  // rich shape -- expanding a dispatch-only card used to crash on types.join.
  result?: { job_id?: string; num?: number; types?: string[]; adapter?: string;
             artifacts?: { type: string; headline: string }[]; error?: string;
             status?: string; message?: string; duration_ms?: number;
             /** Truncated shell stdout/stderr excerpt for run_command cards. */
             output?: string;
             exit_code?: number | string;
             command?: string;
             /** spill:// when stdout exceeded the inline capture budget. */
             spill_uri?: string;
             /** True when full output was spilled off the wire. */
             output_spilled?: boolean;
             /** Full spilled output length in characters (when known). */
             output_chars?: number;
             /** Bounded preview when spilled or truncated. */
             output_preview?: string;
             /** Line diff of a file write; parse with parseEditDiff. */
             diff?: unknown };
};
/**
 * Inline swarm status pill lifecycle (running spinner vs terminal chips).
 * "waiting" is a non-terminal flow run paused for the pilot: at a gate for an
 * answer, or interrupted and waiting to be resumed.
 */
export type SwarmPendingStatus = "running" | "waiting" | "done" | "failed" | "ended" | "partial";

export type SwarmPendingItem = {
  kind: "swarm_pending";
  job_ids: string[];
  objective: string;
  /** @deprecated prefer status; true means terminal "done". */
  resolved?: boolean;
  status?: SwarmPendingStatus;
  /** Job ids that already received a swarm_result (for run_parallel). */
  terminal_job_ids?: string[];
};

/**
 * One headline step per swarm in a fold. A swarm shows as its run_swarm
 * card, its pill, or its result card, and which of these a fold holds
 * differs live, after the turn ends, and after a reload. Each job counts
 * once, so the fold names the swarm the same way in all three.
 */
export function foldSwarmSteps(items: readonly ActivityItem[]): { kind: string; target: string; running: boolean }[] {
  const steps: { kind: string; target: string; running: boolean }[] = [];
  const seen = new Set<string>();
  const counted = (ids: readonly string[]) => ids.some((id) => seen.has(id));
  for (const it of items) {
    if (it.kind !== "card" || explorationBucket(it.card.kind || "") !== "swarms") continue;
    const job = String(it.card.result?.job_id || "").trim();
    if (job) seen.add(job);
    if (it.card.id) seen.add(localSwarmJobId(it.card.id));
  }
  for (const it of items) {
    if (it.kind === "swarm_result") {
      if (counted([it.job_id])) continue;
      seen.add(it.job_id);
      steps.push({ kind: "run_swarm", target: it.objective || "", running: false });
    }
  }
  for (const it of items) {
    if (it.kind !== "swarm_pending") continue;
    const ids = [...(it.job_ids || []), ...(it.terminal_job_ids || [])];
    if (counted(ids)) continue;
    ids.forEach((id) => seen.add(id));
    steps.push({ kind: "run_swarm", target: it.objective || "", running: swarmPendingStatusOf(it) === "running" });
  }
  return steps;
}

type SwarmArtifact = {
  id?: string;
  task_id?: string;
  sha256?: string;
  type: string;
  headline: string;
};

type SwarmArtifactDelivery = {
  pm_artifacts: number;
  available_to_inspect: number;
  complete: boolean;
  missing: { id: string; task_id?: string }[];
};

type SwarmResultItem = {
  kind: "swarm_result";
  job_id: string;
  applied: boolean;
  files: string[];
  summary: string;
  error: string | null;
  objective?: string;
  cwd?: string;
  held_for_review?: boolean;
  analysis_ok?: boolean;
  reuse_status?: string;
  source_job_id?: string;
  reuse_reason?: string;
  invalidated_paths?: string[];
  validation_fingerprint?: string;
  environment_fingerprint?: string;
  acceptance_criteria?: string[];
  artifacts?: SwarmArtifact[];
  artifact_delivery?: SwarmArtifactDelivery;
};

export type SecretRequestItem = {
  kind: "secret_request";
  id: string;
  label: string;
  connector: string;
  field: string;
  description: string;
  sessionId: string;
  status: "pending" | "saving" | "saved" | "declined" | "error";
  error?: string;
};

export type CommandApprovalItem = {
  actionId?: string;
  approvalId?: string;
  refreshRequired?: boolean;
  kind: "command_approval";
  id: string;
  command: string;
  commandHash: string;
  sessionId: string;
  workspaceRoot: string;
  category: string;
  reason: string;
  matched: string;
  suggestedAmendment?: string;
  status: "pending" | "approving" | "approved" | "rejected" | "error";
  error?: string;
};

export type CompactionItem = {
  kind: "compaction";
  before_tokens: number;
  after_tokens: number;
  aborted?: boolean;
  reason?: string;
  message?: string;
  mode?: "extractive" | "llm" | "tool_result_aging";
  /** Set only for mode "tool_result_aging". */
  aged_results?: number;
  kept?: string[];
  dropped?: string[];
  handles?: string[];
  story?: string[];
};

export type Item =
  | { kind: "msg"; msg: Msg }
  | { kind: "card"; card: Card }
  | { kind: "thinking"; text: string; streaming?: boolean; id?: string; stream_id?: string; duration_ms?: number | null; started_at_ms?: number }
  | { kind: "tool_prep"; name: string }
  | SwarmPendingItem
  | SwarmResultItem
  | { kind: "checkpoint"; id: string; label: string; trigger: string }
  | { kind: "pending_review"; id: string; summary: string }
  | SessionNoteItem
  | CompactionItem
  | { kind: "codegraph_context"; symbols: number; query: string }
  | { kind: "vault_cite"; route: string; snippets: string[]; query?: string }
  | { kind: "command_blocked"; command: string; category: string; reason: string; matched: string }
  | CommandApprovalItem
  | SecretRequestItem
  | { kind: "auto_status"; cycle: number; snapshot: AutoBudgetSnapshot }
  | { kind: "auto_halt"; reason: string; snapshot: AutoBudgetSnapshot }
  | { kind: "auth_failure"; message: string; id?: string }
  | SteerItem
  | {
      kind: "quality_gate";
      outcome: string;
      passed: boolean;
      cmd?: string;
      attempts?: number;
      block_finish?: boolean;
      output?: string;
    }
  | { kind: "verifying"; cmd?: string; auto?: boolean }
  | {
      kind: "auto_verify";
      passed: boolean;
      command?: string;
      output_excerpt?: string;
    }
  | { kind: "verification"; passed: boolean; output?: string; cmd?: string }
  | { kind: "turn_terminal"; id?: string; cause: string; state: string; text: string };

export type GroupedItem =
  | { kind: "msg"; msg: Msg }
  | ModelSwitchItem
  | TurnChangesItem
  | { kind: "thinking"; text: string; streaming?: boolean; id?: string; stream_id?: string; duration_ms?: number | null; started_at_ms?: number }
  | SwarmPendingItem
  | SwarmResultItem
  | { kind: "checkpoint"; id: string; label: string; trigger: string }
  | { kind: "pending_review"; id: string; summary: string }
  | SessionNoteItem
  | CompactionItem
  | { kind: "codegraph_context"; symbols: number; query: string }
  | { kind: "vault_cite"; route: string; snippets: string[]; query?: string }
  | { kind: "command_blocked"; command: string; category: string; reason: string; matched: string }
  | CommandApprovalItem
  | SecretRequestItem
  | { kind: "auto_status"; cycle: number; snapshot: AutoBudgetSnapshot }
  | { kind: "auto_halt"; reason: string; snapshot: AutoBudgetSnapshot }
  | { kind: "auth_failure"; message: string; id?: string }
  | SteerItem
  | {
      kind: "quality_gate";
      outcome: string;
      passed: boolean;
      cmd?: string;
      attempts?: number;
      block_finish?: boolean;
      output?: string;
    }
  | { kind: "verifying"; cmd?: string; auto?: boolean }
  | {
      kind: "auto_verify";
      passed: boolean;
      command?: string;
      output_excerpt?: string;
    }
  | { kind: "verification"; passed: boolean; output?: string; cmd?: string }
  | { kind: "turn_terminal"; id?: string; cause: string; state: string; text: string }
  | { kind: "activity_group"; items: ActivityItem[] }
  | { kind: "turn_work"; rows: TurnWorkRow[]; endTs?: number };

/** One row inside a sealed turn's Worked for fold: a tool group or said prose. */
type TurnWorkRow =
  | { kind: "activity_group"; items: ActivityItem[] }
  | { kind: "msg"; msg: Msg };

type ActivityItem =
  | { kind: "card"; card: Card }
  | { kind: "thinking"; text: string; streaming?: boolean; id?: string; stream_id?: string; duration_ms?: number | null; started_at_ms?: number }
  | { kind: "codegraph_context"; symbols: number; query: string }
  | { kind: "vault_cite"; route: string; snippets: string[]; query?: string }
  | { kind: "checkpoint"; id: string; label: string; trigger: string }
  | SwarmPendingItem
  | SwarmResultItem
  | { kind: "msg"; msg: Msg }
  | Extract<
      Item,
      | { kind: "compaction" }
      | { kind: "command_blocked" }
      | { kind: "auto_status" }
      | { kind: "auto_halt" }
      | { kind: "quality_gate" }
      | { kind: "verifying" }
      | { kind: "auto_verify" }
      | { kind: "verification" }
    >;

/** Receipts that belong inside the activity strip, not beside the sentence. */
function isActivityTelemetry(
  item: ActivityItem | Item,
): item is Extract<
  Item,
  | { kind: "compaction" }
  | { kind: "command_blocked" }
  | { kind: "auto_status" }
  | { kind: "auto_halt" }
  | { kind: "quality_gate" }
  | { kind: "verifying" }
  | { kind: "auto_verify" }
  | { kind: "verification" }
> {
  return (
    item.kind === "compaction"
    || item.kind === "command_blocked"
    || item.kind === "auto_status"
    || item.kind === "auto_halt"
    || item.kind === "quality_gate"
    || item.kind === "verifying"
    || item.kind === "auto_verify"
    || item.kind === "verification"
  );
}

function compactionRowChrome(it: Extract<Item, { kind: "compaction" }>): {
  label: string;
  title: string;
} {
  const tokens = `${it.before_tokens} → ${it.after_tokens}${it.mode ? ` · ${it.mode}` : ""}`;
  if (it.aborted) {
    const label = it.message
      || (it.reason ? `Compaction aborted (${it.reason})` : "Compaction aborted");
    return { label, title: it.reason ? `${tokens} · ${it.reason}` : tokens };
  }
  const counts = compactionKeptDroppedLine(it.kept, it.dropped);
  return {
    label: compactionSuccessLabel(it),
    title: counts ? `${tokens} · ${counts}` : tokens,
  };
}

function CompactionReceipt({
  it,
  fold,
}: {
  it: Extract<Item, { kind: "compaction" }>;
  fold?: boolean;
}) {
  const chrome = compactionRowChrome(it);
  const handles = it.handles || [];
  if (fold) {
    return (
      <div>
        <div title={chrome.title} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none font-mono">
          <span>{chrome.label}</span>
        </div>
        {handles.length > 0 ? (
          <span className="text-ui-10 text-faint/70 font-mono" title={handles.join(" · ")}>
            {handles.length} handle{handles.length === 1 ? "" : "s"}
          </span>
        ) : null}
      </div>
    );
  }
  const counts = !it.aborted ? compactionKeptDroppedLine(it.kept, it.dropped) : undefined;
  const story = it.story || [];
  const hasSummary = Boolean(counts) || handles.length > 0 || story.length > 0;
  const shrank = !it.aborted && it.before_tokens > 0 && it.after_tokens >= 0;
  return (
    <SystemEventRow
      testId="compaction-event"
      icon={it.aborted ? AlertTriangle : Minimize2}
      tone={it.aborted ? "warn" : "quiet"}
      label={chrome.label}
      detail={shrank ? `${compactTokens(it.before_tokens)} to ${compactTokens(it.after_tokens)} tokens` : undefined}
      title={chrome.title}
      moreLabel={hasSummary ? "View summary" : undefined}
      more={hasSummary ? (
        <div className="flex flex-col gap-1 font-mono break-words" data-testid="compaction-summary">
          {counts ? <div>{counts}</div> : null}
          {handles.length > 0 ? <div className="text-faint/90">{handles.join(" · ")}</div> : null}
          {story.map((line) => <div key={line}>{line}</div>)}
        </div>
      ) : undefined}
    />
  );
}

function VaultCiteChip({
  it,
  fold,
}: {
  it: Extract<Item, { kind: "vault_cite" }>;
  fold?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const first = (it.snippets[0] || "").trim();
  const snippet = first.length > 72 ? `${first.slice(0, 70)}…` : first;
  const title = [it.query, ...it.snippets].filter(Boolean).join("\n");
  return (
    <button
      type="button"
      title={title}
      onClick={() => setOpen((v) => !v)}
      className={
        fold
          ? "flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/70 select-none bg-transparent border-0 p-0 cursor-pointer text-left"
          : "flex items-center gap-1.5 py-0.5 text-ui-10 text-accent/70 w-fit my-0.5 select-none bg-transparent border-0 p-0 cursor-pointer text-left"
      }
    >
      <History size={9} className={fold ? "text-faint/60" : "text-accent/70"} />
      <span>
        {vaultCiteChipLabel()}
        {snippet ? ` -- ${snippet}` : ""}
      </span>
      {open && it.snippets.length > 1 ? (
        <span className="block text-ui-10 text-faint font-mono whitespace-pre-wrap">
          {it.snippets.slice(1).join("\n")}
        </span>
      ) : null}
    </button>
  );
}


/**
 * Assistants that belong inside the investigation fold for this turn.
 *
 * Fold workerStream / isPlan / channel=progress plus legacy native updates
 * with structural tool provenance. Spoken assistant prose (the white streamed
 * answer) stays a top-level Bubble after seal — never reparented merely because
 * a later card or swarm exists.
 *
 * Open-loop absorption applies ONLY to the current turn — the span after
 * the last user message. Prior turns use the sealed rule for foldable
 * narration that still has later investigation activity. Without that
 * scope, a live turn would re-fold every historical finale into its
 * Explored group, then peel those finales back out on seal.
 */
function isPlanOrProgressAssistant(msg: Msg): boolean {
  return Boolean(msg.isPlan) || msg.channel === "progress";
}

/** Activity-strip narration only — never spoken assistant prose. */
function isFoldableAssistantNarration(msg: Msg): boolean {
  return Boolean(msg.workerStream) || isPlanOrProgressAssistant(msg);
}

function isOperatorProgressBoundary(item: Item): boolean {
  return (
    (item.kind === "msg" && item.msg.role === "user")
    || item.kind === "command_approval"
    || item.kind === "secret_request"
    || item.kind === "auth_failure"
    || item.kind === "pending_review"
    || item.kind === "session_note"
    || item.kind === "steer"
    || item.kind === "turn_terminal"
  );
}

/** Live/final answer stays a top-level Bubble — never absorbed into ActivityGroup. */
export function isLiveAnswerAssistant(msg: Msg): boolean {
  if (isFoldableAssistantNarration(msg)) return false;
  if (msg.channel === "answer") return true;
  return msg.streaming === true;
}

type LaterActivity = {
  laterCardOrSwarm: boolean;
  laterThinking: boolean;
  laterAssistant: boolean;
};

/**
 * One reverse pass: for each index, the activity after it up to the next
 * operator boundary (`later`), and whether any investigation activity
 * follows it anywhere (`activityFrom`). Grouping runs on every streamed
 * token, so per-message forward scans made it quadratic in transcript length.
 */
function investigationTables(items: Item[]): { later: LaterActivity[]; activityFrom: boolean[] } {
  const n = items.length;
  const later: LaterActivity[] = new Array(n);
  const activityFrom: boolean[] = new Array(n + 1);
  activityFrom[n] = false;
  let acc: LaterActivity = { laterCardOrSwarm: false, laterThinking: false, laterAssistant: false };
  for (let j = n - 1; j >= 0; j--) {
    later[j] = acc;
    const row = items[j];
    const investigation = row.kind === "card" || row.kind === "thinking"
      || row.kind === "swarm_result" || row.kind === "swarm_pending";
    activityFrom[j] = investigation || activityFrom[j + 1];
    if (isOperatorProgressBoundary(row)) {
      acc = { laterCardOrSwarm: false, laterThinking: false, laterAssistant: false };
    } else {
      acc = {
        laterCardOrSwarm: acc.laterCardOrSwarm || row.kind === "card" || row.kind === "swarm_result" || row.kind === "swarm_pending",
        laterThinking: acc.laterThinking || row.kind === "thinking",
        laterAssistant: acc.laterAssistant || (row.kind === "msg" && row.msg.role === "assistant"),
      };
    }
  }
  return { later, activityFrom };
}

export function collectIntermediateAssistantItems(
  items: Item[],
  agentLoopOpen: boolean,
): Set<Item> {
  const intermediateItems = new Set<Item>();
  let lastUserIdx = -1;
  for (let i = 0; i < items.length; i++) {
    const row = items[i];
    if (row.kind === "msg" && row.msg.role === "user") lastUserIdx = i;
  }
  const currentTurnStart = lastUserIdx >= 0 ? lastUserIdx + 1 : 0;

  const { later: laterByIndex, activityFrom } = investigationTables(items);
  let turnStart = 0;
  let seenCardInTurn = false;
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    if (item.kind === "msg" && item.msg.role === "user") {
      turnStart = i + 1;
      seenCardInTurn = false;
      continue;
    }
    // Card-before-this-row within the turn; read before counting row i.
    const seenCardBefore = seenCardInTurn;
    if (item.kind === "card") seenCardInTurn = true;
    if (item.kind !== "msg" || item.msg.role !== "assistant") continue;

    // Only narration tagged as plan/progress (or a worker stream) folds; it
    // is foldable from its first paint. Plain prose is never re-filed into a
    // fold after it painted as a Bubble, even when a tool card follows it:
    // that read as an answer flashing and then vanishing into the collapse.
    if (!isFoldableAssistantNarration(item.msg)) continue;

    // workerStream always belongs in the activity strip (open or sealed).
    // ActivityGroup renders them via Bubble's capped ticker (not muted
    // <pre>) when the fold is open — never force-open for them.
    if (item.msg.workerStream) {
      intermediateItems.add(item);
      continue;
    }

    const foldActivity = activityFrom[turnStart];

    // Open-loop absorption is current-turn only (see docstring).
    const openAbsorb = agentLoopOpen && i >= currentTurnStart;
    if (openAbsorb && (foldActivity || item.msg.streaming === true)) {
      intermediateItems.add(item);
      continue;
    }

    const later = laterByIndex[i];

    if (!seenCardBefore) {
      // Sealed pre-tool sticky outside — except explicit plan/progress
      // narration, which folds into the investigation when tools/swarm/
      // thinking follow (Cursor-like chrome; final answers stay standalone).
      if (later.laterCardOrSwarm || later.laterThinking) {
        intermediateItems.add(item);
      }
      continue;
    }
    // Sealed / prior turns: fold plan/progress when investigation still
    // continues after it. A later tool/swarm_result always counts. Later
    // thinking alone is not enough (Cursor late-reasoning after a true finale
    // must not bury the answer inside Explored) — but thinking PLUS a later
    // assistant means planning→Thought→answer, so the planning line folds.
    if (later.laterCardOrSwarm || (later.laterThinking && later.laterAssistant)) {
      intermediateItems.add(item);
    }
  }
  return intermediateItems;
}

export function groupAgentActivity(items: Item[], intermediateItems: Set<Item>): GroupedItem[] {
  // The feed is a conversation, not an event log. Top-level painted rows are
  // msg / question (command_approval, secret_request) / file (pending_review) /
  // activity strip. Thinking, tools, swarm, checkpoint, verify, compaction,
  // gates, and auto receipts fold into that strip. Surfaces do not reclassify
  // after first paint.
  const grouped: GroupedItem[] = [];
  let currentGroup: ActivityItem[] = [];
  let terminalSwarmItems: ActivityItem[] = [];
  const resultJobIds = new Set(
    items
      .filter((item): item is Extract<Item, { kind: "swarm_result" }> => item.kind === "swarm_result")
      .map((item) => item.job_id),
  );

  // Spoken prose ends the strip: activity after it opens a new group below
  // it, so a live turn reads prose, group, prose, group in stream order.
  const flush = () => {
    const activityItems = [...currentGroup, ...terminalSwarmItems];
    if (activityItems.length > 0) {
      grouped.push({ kind: "activity_group", items: activityItems });
      currentGroup = [];
      terminalSwarmItems = [];
    }
  };

  const pushActivity = (item: ActivityItem) => {
    currentGroup.push(item);
  };

  let seenUser = false;
  // Replayed reasoning (a second thinking row with the same text) must not
  // paint again: with folds split by prose it would land in its own Thought
  // fold under the answer.
  let turnThoughts = new Set<string>();
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    if (item.kind === "thinking" && (!item.text || !item.text.trim())) continue;
    if (item.kind === "thinking") {
      const thought = item.text.trim();
      if (turnThoughts.has(thought)) continue;
      turnThoughts.add(thought);
    }
    // tool_prep is busy-footer only -- never a transcript row.
    if (item.kind === "tool_prep") continue;
    // A plan update shows on the plan card, not as a tool row.
    if (item.kind === "card" && item.card.kind === PLAN_TOOL_KIND) continue;

    if (item.kind === "msg") {
      if (item.msg.role === "user") {
        seenUser = true;
        turnThoughts = new Set<string>();
      }
      // Spoken-prose "Working..." fallback is not a message. Empty session
      // used to paint three of these as stacked Bubbles.
      if (item.msg.role === "assistant" && isWorkingEllipsisFallback(item.msg.text)) {
        continue;
      }
      if (item.msg.role === "assistant" && isTrivialAssistantCrumb(item.msg.text)) {
        continue;
      }
      // [swarm FAILED for: ...] / [swarm result for: ...] stay swarm chrome.
      if (item.msg.role === "assistant" && /^\[swarm (FAILED|result) for:/i.test(String(item.msg.text || "").trim())) {
        pushActivity(item);
        continue;
      }
      // Explicit plan/progress and structurally proven legacy native updates
      // fold into the investigation box. Ordinary/final prose stays standalone.
      if (item.msg.role === "assistant" && intermediateItems.has(item)) {
        pushActivity(item);
      } else {
        flush();
        grouped.push(item);
      }
    } else if (item.kind === "turn_terminal") {
      flush();
      grouped.push(item);
    } else if (item.kind === "swarm_result") {
      // Durable swarm receipts live inside the activity strip alongside tools
      // and reasoning — same fold as swarm_pending / checkpoint / verify.
      pushActivity(item);
    } else if (item.kind === "checkpoint") {
      pushActivity(item);
    } else if (item.kind === "pending_review" || item.kind === "session_note") {
      // Operator receipts (DiffReview hold, nested-session report) stay
      // top-level so a collapsed investigation fold cannot bury them.
      flush();
      grouped.push(item);
    } else if (item.kind === "swarm_pending") {
      const status = item.status || (item.resolved ? "done" : "running");
      // Phantom done rows that land before the first user message are leftovers.
      if (!seenUser && status !== "running") continue;
      if (status === "waiting") {
        // A gate question for the user: top level, never buried in a fold.
        flush();
        grouped.push(item);
        continue;
      }
      if (status === "running") {
        // Keep the live swarm pill inside the current Investigating fold with
        // surrounding tool cards / reasoning.
        pushActivity(item);
        continue;
      }
      // A done one-job pill whose result is in the transcript (maybe after a
      // steer, in a later fold) is that result: it does not paint twice.
      if (item.job_ids.length === 1 && (item.terminal_job_ids || []).some((jobId) => resultJobIds.has(jobId))) continue;
      const uncoveredJobIds = (item.job_ids || []).filter((jobId) => !resultJobIds.has(jobId));
      if (uncoveredJobIds.length === 0) continue;
      // Terminal lifecycle metadata is part of the investigation, but is
      // deferred so it cannot interrupt the chronological tool chain.
      terminalSwarmItems.push(
        uncoveredJobIds.length === item.job_ids.length
          ? item
          : { ...item, job_ids: uncoveredJobIds },
      );
    } else if (item.kind === "compaction") {
      // A system event: one divider row, never folded into the tool strip.
      flush();
      grouped.push(item);
    } else if (isActivityTelemetry(item)) {
      pushActivity(item);
    } else if (
      item.kind === "command_approval"
      || item.kind === "secret_request"
      || item.kind === "auth_failure"
      || item.kind === "steer"
    ) {
      flush();
      grouped.push(item);
    } else if (item.kind === "card" || item.kind === "thinking" || item.kind === "codegraph_context" || item.kind === "vault_cite") {
      // Cards, reasoning, codegraph/vault chips: all collect into the one box.
      pushActivity(item);
    }
  }

  flush();
  return grouped;
}

/** A row that starts a turn: a user message, or a nested-session report
 *  (the parent's wake turn answers it). */
function isTurnStartRow(row: GroupedItem): boolean {
  return (row.kind === "msg" && row.msg.role === "user") || row.kind === "session_note";
}

/**
 * One finished turn: everything but the final answer goes under one Worked
 * for fold (Cursor). The final answer is the last assistant message of the
 * turn and paints below the fold. An explicit `channel: "answer"` message
 * and operator rows (questions, steers, reviews, terminal chips) stay top
 * level and split the fold. A lone tool group is its own Worked for fold.
 */
function wrapTurnSpan(span: GroupedItem[]): GroupedItem[] {
  // A terminal row (Stop, interrupt, failure) means the turn has no single
  // answer: its last prose is often a "let me also..." line, so no prose folds
  // and rows keep stream order.
  const unfinished = span.some((row) => row.kind === "turn_terminal");
  let finalIdx = -1;
  for (let k = span.length - 1; k >= 0 && !unfinished; k--) {
    const row = span[k];
    if (row.kind === "msg" && row.msg.role === "assistant") {
      finalIdx = k;
      break;
    }
  }
  const out: GroupedItem[] = [];
  let run: TurnWorkRow[] = [];
  let heldFinal: GroupedItem | null = null;
  // A steer (a user message sent while the turn worked) and a compaction
  // divider must not split the turn's one Worked for fold, and must stay
  // visible, so they paint after the fold and before the final answer.
  let heldEvents: GroupedItem[] = [];
  const closeRun = () => {
    const groups = run.filter((row) => row.kind === "activity_group").length;
    if (groups > 0 && run.length >= 2) {
      // The busy clock runs until the final answer, so the saved time of
      // that answer ends the turn's work after a reload.
      const endTs = heldFinal?.kind === "msg" ? heldFinal.msg.ts : undefined;
      out.push({ kind: "turn_work", rows: run, ...(endTs != null ? { endTs } : {}) });
    } else {
      out.push(...run);
    }
    run = [];
    out.push(...heldEvents);
    heldEvents = [];
    if (heldFinal) {
      out.push(heldFinal);
      heldFinal = null;
    }
  };
  span.forEach((row, k) => {
    if (k === finalIdx) {
      heldFinal = row;
      return;
    }
    if (row.kind === "activity_group") {
      run.push(row);
      return;
    }
    if (row.kind === "msg" && row.msg.role === "assistant" && row.msg.channel !== "answer" && !unfinished) {
      run.push({ kind: "msg", msg: row.msg });
      return;
    }
    if ((row.kind === "steer" || row.kind === "compaction") && !unfinished) {
      heldEvents.push(row);
      return;
    }
    closeRun();
    out.push(row);
  });
  closeRun();
  return out;
}

/**
 * Insert a model-switch divider before each user turn whose pilot model
 * differs from the turn before it. Turns without a recorded model keep the
 * last known one.
 */
export function insertModelSwitches(grouped: GroupedItem[]): GroupedItem[] {
  let last = "";
  const out: GroupedItem[] = [];
  for (const row of grouped) {
    if (row.kind === "msg" && row.msg.role === "user" && row.msg.model) {
      const model = row.msg.model;
      if (last && model !== last) out.push({ kind: "model_switch", from: last, to: model });
      last = model;
    }
    out.push(row);
  }
  return out;
}

const FILE_WRITE_KINDS = new Set(["write_file", "edit_file", "hash_edit"]);

/** The `+++ b/<path>` header of a unified patch. */
function patchTargetPath(patch: string): string {
  const m = /^\+\+\+ b\/(.+)$/m.exec(patch);
  return m ? m[1] : "";
}

/**
 * Files the turn's agent file writes changed, with summed line counts, and
 * the turn's first restore point (taken before its first write). Null when
 * the turn wrote no file with a diff receipt.
 */
export function turnChanges(span: GroupedItem[]): TurnChangesItem | null {
  const files = new Map<string, TurnChangedFile>();
  let checkpointId: string | null = null;
  for (const row of span) {
    if (row.kind !== "activity_group") continue;
    for (const it of row.items) {
      if (it.kind === "checkpoint") {
        if (checkpointId === null && it.id) checkpointId = it.id;
        continue;
      }
      if (it.kind !== "card" || !FILE_WRITE_KINDS.has(it.card.kind || "") || it.card.result?.error) continue;
      const diff = parseEditDiff(it.card.result?.diff);
      if (!diff) continue;
      const path = patchTargetPath(diff.patch) || it.card.goal;
      const prev = files.get(path);
      files.set(path, {
        path,
        added: (prev?.added ?? 0) + diff.added,
        removed: (prev?.removed ?? 0) + diff.removed,
        patches: [...(prev?.patches ?? []), { patch: diff.patch, truncated: diff.truncated }],
      });
    }
  }
  if (files.size === 0) return null;
  return { kind: "turn_changes", files: [...files.values()], checkpointId, canUndo: false };
}

/**
 * Wrap each finished turn in its Worked for fold, and close a turn that
 * wrote files with its changed-files footer. The live turn (the span after
 * the last user message while the agent loop is open) stays in stream
 * order: prose, Explored group, prose, Exploring group. Only the newest
 * footer offers Undo, and only while no turn is open.
 */
export function wrapSealedTurns(grouped: GroupedItem[], liveTurnOpen: boolean): GroupedItem[] {
  const out: GroupedItem[] = [];
  let lastChanges = -1;
  let i = 0;
  while (i < grouped.length) {
    if (isTurnStartRow(grouped[i])) {
      out.push(grouped[i]);
      i += 1;
      continue;
    }
    let j = i;
    while (j < grouped.length && !isTurnStartRow(grouped[j])) j += 1;
    const span = grouped.slice(i, j);
    if (j === grouped.length && liveTurnOpen) out.push(...span);
    else {
      out.push(...wrapTurnSpan(span));
      const changes = turnChanges(span);
      if (changes) {
        lastChanges = out.length;
        out.push(changes);
      }
    }
    i = j;
  }
  const newest = out[lastChanges];
  if (!liveTurnOpen && newest?.kind === "turn_changes") out[lastChanges] = { ...newest, canUndo: true };
  return out;
}

/** Items that groupAgentActivity skips or Bubble would not paint. */
function msgItemPaints(msg: Msg): boolean {
  if (msg.role === "user") {
    return msg.text.trim().length > 0 || Boolean(msg.images?.length);
  }
  const text = assistantTextForMeasure(msg.text);
  return text.trim().length > 0;
}

function groupedItemPaints(it: GroupedItem): boolean {
  if (it.kind === "msg") return msgItemPaints(it.msg);
  if (it.kind === "activity_group") return it.items.length > 0;
  if (it.kind === "turn_work") return it.rows.length > 0;
  return true;
}

/** Count transcript rows that would actually mount — excludes Working... crumbs
 *  and empty assistant pollution so TranscriptEmptyState matches the feed. */
// Keyed on array identity: transcript arrays are replaced, never mutated, and
// parents that re-render per keystroke call this for every retained pane.
const paintableCountCache = new WeakMap<readonly Item[], number>();

export function countPaintableTranscriptItems(items: Item[]): number {
  const cached = paintableCountCache.get(items);
  if (cached !== undefined) return cached;
  const intermediateItems = collectIntermediateAssistantItems(items, false);
  const grouped = groupAgentActivity(items, intermediateItems);
  let count = 0;
  for (const row of grouped) {
    if (groupedItemPaints(row)) count += 1;
  }
  paintableCountCache.set(items, count);
  return count;
}

/** Fingerprint for exact-duplicate failed run_swarm / swarm_result routing chrome.
 *  Shared across paired ActionCard + terminal swarm_result for the same
 *  error/objective so one retry lifecycle collapses to a single chrome row. */
function failedRoutingFingerprint(it: ActivityItem): string | null {
  if (it.kind === "swarm_result") {
    if (it.applied || it.held_for_review || it.analysis_ok) return null;
    const err = String(it.error || "").trim();
    if (!err) return null;
    return `${err}\n${String(it.objective || "").trim()}`;
  }
  if (it.kind === "card") {
    const kind = String(it.card.kind || "").toLowerCase();
    if (kind !== "run_swarm" && kind !== "run_parallel") return null;
    const err = String(it.card.result?.error || "").trim();
    if (!err || it.card.running) return null;
    return `${err}\n${String(it.card.goal || "").trim()}`;
  }
  return null;
}

/**
 * Collapse exact-duplicate failed run_swarm routing cards / swarm_result rows
 * inside one investigation fold. Distinct failures stay visible; successes
 * are never merged.
 */
export function collapseDuplicateFailedRoutingItems(
  items: ActivityItem[],
): { items: ActivityItem[]; duplicateCounts: number[] } {
  const out: ActivityItem[] = [];
  const duplicateCounts: number[] = [];
  const indexByFingerprint = new Map<string, number>();

  for (const it of items) {
    const fp = failedRoutingFingerprint(it);
    if (!fp) {
      out.push(it);
      duplicateCounts.push(1);
      continue;
    }
    const existing = indexByFingerprint.get(fp);
    if (existing === undefined) {
      indexByFingerprint.set(fp, out.length);
      out.push(it);
      duplicateCounts.push(1);
    } else {
      duplicateCounts[existing] += 1;
      // Prefer terminal swarm_result chrome over the paired ActionCard so the
      // shared failure body stays visible without expanding a tool row.
      if (it.kind === "swarm_result" && out[existing].kind === "card") {
        out[existing] = it;
      }
    }
  }
  return { items: out, duplicateCounts };
}

// PERF: Stable per-item keys for the transcript map. Array-index keys forced
// React to reconcile every sibling whenever the list changed (streaming,
// grouping); a stable identity lets React skip untouched rows. We derive the
// key from the item's underlying object identity where possible (msg objects
// keep stable references across renders because setItems only appends), and
// fall back to content + index only when no object identity is available.
const __transcriptKeys = new WeakMap<object, string>();
let __transcriptKeySeq = 0;
function objKey(obj: object): string {
  let k = __transcriptKeys.get(obj);
  if (!k) {
    k = `k${__transcriptKeySeq++}`;
    __transcriptKeys.set(obj, k);
  }
  return k;
}
// Persist Investigated-toggle open state across remounts. Card patches used to
// replace the lead item's object identity, which changed the React key, remounted
// ActivityGroup, and reset useState(false) -- the "blinks itself closed" bug.
// Session-prefixed keys (`sessionId::groupId`) so keep-alive panes do not
// share open/closed prefs. clearActivityFoldPrefs() remains for tests.
const __activityOpen = new Map<string, boolean>();
// Last live Worked for wall-clock, keyed by groupId (or by turnWorkMemoryKey
// for a whole turn). Prior folds must not inherit the next turn's busy timer
// or fall back to a 1s thinking slice.
const __sealedWorkMs = new Map<string, number>();

/** Memory key for a turn's busy clock: the turn's first tool group. */
function turnWorkMemoryKey(sessionId: string | undefined, firstGroupCanon: string): string {
  return sessionFoldPrefKey(sessionId, `turn:${firstGroupCanon}`);
}
// Reasoning expand preference (user click) survives remounts / live→idle flips.
const __thinkingExpanded = new Map<string, boolean>();
const __swarmDoneFoldOpen = new Map<string, boolean>();
// Alias every durable member of an investigation onto one canon key so a
// thinking-only group does not remount when the first tool card arrives (and
// the reverse). Streaming used to key off objKey(thinking) which changed every
// token and remounted the fold -- expand clicked shut, inner scroll stuck at top.
const __activityGroupCanon = new Map<string, string>();

/**
 * Drop module-global fold prefs when the active session changes. Stable card /
 * thinking ids can collide across sessions; leaking prefs made session B open
 * with session A's expand state.
 */
export function clearActivityFoldPrefs(): void {
  __activityOpen.clear();
  __thinkingExpanded.clear();
  __swarmDoneFoldOpen.clear();
  __activityGroupCanon.clear();
  __sealedWorkMs.clear();
}

/**
 * Investigation folds default CLOSED (Cursor/Hermes). Only an explicit user
 * toggle (sticky in ``prefs``) opens them — never live tools/reasoning.
 */
/** Prefix fold prefs so two mounted sessions cannot share one toggle. */
export function sessionFoldPrefKey(sessionId: string | undefined, groupId: string): string {
  const sid = String(sessionId || "").trim();
  return sid ? `${sid}::${groupId}` : groupId;
}

export function resolveActivityGroupOpen(
  groupId: string,
  prefs: Map<string, boolean> = __activityOpen,
): boolean {
  if (prefs.has(groupId)) return Boolean(prefs.get(groupId));
  return false;
}

/**
 * REASONING / thinking rows default CLOSED. Live streaming must not auto-expand;
 * the user opens individual blocks when they want the body.
 */
export function resolveThinkingExpanded(
  blockId: string,
  prefs: Map<string, boolean> = __thinkingExpanded,
): boolean {
  if (prefs.has(blockId)) return Boolean(prefs.get(blockId));
  return false;
}

/**
 * Index of the current-turn investigation fold in a grouped transcript, or -1
 * when the latest user message has no activity_group yet.
 *
 * Live/spinning chrome must fence on this — never "last group in the whole
 * transcript" — so submitting a new prompt cannot reopen a prior Explored fold.
 */
export function liveActivityGroupIndex(grouped: GroupedItem[]): number {
  let lastUserIdx = -1;
  for (let i = 0; i < grouped.length; i++) {
    const g = grouped[i];
    if (g.kind === "msg" && g.msg.role === "user") lastUserIdx = i;
  }
  for (let i = grouped.length - 1; i > lastUserIdx; i--) {
    if (grouped[i].kind === "activity_group") return i;
  }
  return -1;
}

/**
 * Investigating chrome is live-fold only. A prior fold may still hold a
 * stale ``running`` card or leftover swarm_pending after a steer flush
 * splits the turn — those must not keep a second Investigating spinner.
 */
export function activityFoldInvestigating(opts: {
  isLiveFold: boolean;
  anyRunning: boolean;
  liveThinking: boolean;
  pausePoint: boolean;
  swarmPendingRunning: boolean;
  loopOpen: boolean;
  hasFoldContent: boolean;
}): boolean {
  if (!opts.isLiveFold) return false;
  return (
    opts.anyRunning
    || opts.liveThinking
    || (
      !opts.pausePoint
      && (
        opts.swarmPendingRunning
        || (opts.loopOpen && opts.hasFoldContent)
      )
    )
  );
}

/** Stable id for a sealed turn's Worked for fold: its first tool group. */
function turnWorkStableId(rows: TurnWorkRow[], fallbackIndex: number): string {
  const first = rows.find((row) => row.kind === "activity_group");
  return first && first.kind === "activity_group"
    ? activityGroupStableId(first.items, fallbackIndex)
    : `turn-${fallbackIndex}`;
}

/** Stable React key for one investigation fold. Exported for unit tests. */
export function activityGroupStableId(items: ActivityItem[], fallbackIndex: number): string {
  // Collect durable members (thinking ids first so a live reasoning stream that
  // later grows tool cards keeps the same canon). ALWAYS suffix the group index:
  // duplicate card ids in a corrupted/replayed transcript must not share one
  // React key (that remounts one group across every sibling).
  const members: string[] = [];
  for (const it of items) {
    if (it.kind === "thinking" && it.id) members.push(`t:${it.id}`);
  }
  for (const it of items) {
    if (it.kind === "card" && it.card?.id) members.push(`c:${it.card.id}`);
  }
  for (const it of items) {
    if (it.kind === "checkpoint") members.push(`k:${it.id}`);
    if (it.kind === "swarm_result") members.push(`s:${it.job_id}`);
  }

  let canon: string | undefined;
  for (const m of members) {
    const hit = __activityGroupCanon.get(m);
    if (hit) {
      canon = hit;
      break;
    }
  }
  if (!canon) {
    canon = members[0]
      ? `grp-${members[0]}`
      : items[0]
        ? `grp-${objKey(items[0])}`
        : `grp-${fallbackIndex}`;
  }
  for (const m of members) __activityGroupCanon.set(m, canon);
  // Canon alone is the open-state id. Do NOT suffix fallbackIndex here —
  // when a turn finishes (hoist/regroup) group indices shift, and an
  // index-suffixed id remounted every prior fold as "new" → default-open.
  return canon;
}

/** Viewport identity must survive disk hydration creating new message objects. */
export function transcriptViewportKeys(items: readonly GroupedItem[]): string[] {
  const occurrences = new Map<string, number>();
  return items.map((item, index) => {
    let key = stableItemKey(item, index);
    if (item.kind === "msg" && !(item.msg.id || "").trim()) {
      let hash = 2166136261;
      for (let i = 0; i < item.msg.text.length; i++) {
        hash = Math.imul(hash ^ item.msg.text.charCodeAt(i), 16777619);
      }
      key = `message-${item.msg.role}-${item.msg.text.length}-${hash >>> 0}`;
    }
    const occurrence = occurrences.get(key) ?? 0;
    occurrences.set(key, occurrence + 1);
    return `${key}:${occurrence}`;
  });
}

/**
 * React and virtualizer keys for the grouped rows. Built without the row's
 * position (an occurrence count separates rows that share a base key), so a
 * row inserted or dropped above does not remount every row below it.
 */
export function transcriptRowKeys(items: readonly GroupedItem[]): string[] {
  const occurrences = new Map<string, number>();
  return items.map((item) => {
    const base = stableItemKey(item, 0);
    const n = occurrences.get(base) ?? 0;
    occurrences.set(base, n + 1);
    return n ? `${base}:${n}` : base;
  });
}

export function stableItemKey(it: GroupedItem, i: number): string {
  switch (it.kind) {
    case "msg": {
      const msgId = (it.msg.id || "").trim() || `msg-${objKey(it.msg)}`;
      return transcriptBlockRowId(msgId, messageBlockId(it.msg));
    }
    case "activity_group":
      // React key keeps the index so duplicate-card corruption cannot collide;
      // ActivityGroup's groupId (open map) stays on the canon alone.
      return `${activityGroupStableId(it.items, i)}#${i}`;
    case "turn_work":
      return `work-${turnWorkStableId(it.rows, i)}`;
    case "swarm_result":
      return `swres-${it.job_id}`;
    case "swarm_pending":
      return `swpen-${(it.job_ids || []).join("_") || i}`;
    case "checkpoint":
      return `ckpt-${it.id}`;
    case "pending_review":
      return `prev-${it.id}`;
    case "session_note":
      return sessionNoteKey(it);
    case "compaction":
      return `cmp-${it.aborted ? "abort" : "ok"}-${it.before_tokens}-${it.after_tokens}-${it.reason || it.mode || i}`;
    case "codegraph_context":
      return `cg-${i}-${it.symbols}`;
    case "vault_cite":
      return `vault-${i}-${it.route}`;
    case "command_blocked":
      return `blk-${i}-${it.category}`;
    case "command_approval":
      return `cmd-approval-${it.commandHash}`;
    case "auto_status":
      return `auto-status-${it.cycle}`;
    case "auto_halt":
      return `auto-halt-${i}-${(it.reason || "").slice(0, 24)}`;
    case "auth_failure":
      return `auth-${it.id || i}`;
    case "steer":
      return `steer-${i}`;
    case "model_switch":
      return `model-switch-${i}-${it.to}`;
    case "turn_changes":
      return `turn-changes-${it.checkpointId || i}`;
    case "turn_terminal":
      return it.id ? `turn-term-${it.id}` : `turn-term-${i}-${it.cause}-${it.state}`;
    case "quality_gate":
      return `qg-${i}-${it.outcome}-${it.passed ? "ok" : "fail"}`;
    case "verifying":
      return `verifying-${i}-${it.auto ? "auto" : "manual"}`;
    case "auto_verify":
      return `auto-verify-${i}-${it.passed ? "ok" : "fail"}`;
    case "verification":
      return `verification-${i}-${it.passed ? "ok" : "fail"}`;
    case "thinking":
      return it.id
        ? transcriptBlockRowId(it.id, "think")
        : `think-${i}`;
    default:
      return `item-${i}`;
  }
}

// PERF: Long sessions grow the transcript without bound, and every displayed
// group is an expensive subtree (markdown + syntax highlight + tool cards).
// Virtualize the muted four-surface feed (msg / question / file / activity fold)
// with @tanstack/react-virtual. Pretext (prepare once per row id+text+font,
// layout per width) sizes prose without DOM reflow; measureElement runs only
// after mount settle for code/images/mermaid Pretext cannot model. Parent
// stick-to-bottom (nextFeedPinState hysteresis in Conversation) still owns
// pin/unpin — this list only reports total height via the spacer.
const FEED_VIRTUAL_OVERSCAN = 8;

/** Fold/thought height changes bubble here so the virtualizer remmeasures. */
export const FEED_ROW_REMEASURE_EVENT = "marionette:feed-row-remeasure";

export function requestFeedRowRemeasure(from: EventTarget | null | undefined): void {
  if (!from || typeof (from as Element).dispatchEvent !== "function") return;
  (from as Element).dispatchEvent(
    new CustomEvent(FEED_ROW_REMEASURE_EVENT, { bubbles: true }),
  );
}

/** One virtual row: Pretext estimate always; DOM measure after settle + fold remmeasure. */
const VirtualTranscriptRow = memo(
  forwardRef<HTMLDivElement, {
    virtualRow: VirtualItem;
    scrollMargin: number;
    item: GroupedItem;
    rowId: string;
    viewportKey: string;
    feedSettled: boolean;
    measureDom: (element: HTMLElement) => void;
    /** Arrived from the live tail: measure in the first layout pass, before paint. */
    paintedLive: boolean;
    children: ReactNode;
  }>(function VirtualTranscriptRow(
    {
      virtualRow,
      scrollMargin,
      item,
      rowId,
      viewportKey,
      feedSettled,
      measureDom,
      paintedLive,
      children,
    },
    forwardedRef,
  ) {
  const rowRef = useRef<HTMLDivElement>(null);
  const [mountSettled, setMountSettled] = useState(false);
  const attachDom = shouldAttachDomMeasure(item, feedSettled);
  const remasureNow = paintedLive || shouldRemeasureImmediately(item);
  const measureSignal = rowMeasureSignal(item);
  const keepMeasure = attachDom || remasureNow || item.kind === "activity_group" || item.kind === "turn_work";

  useLayoutEffect(() => {
    if (!keepMeasure) {
      setMountSettled(false);
      return;
    }
    // Stream tokens + Investigating collapse must remasure this frame.
    if (remasureNow) {
      setMountSettled(true);
      return;
    }
    setMountSettled(false);
    let inner = 0;
    const tick = () => {
      inner += 1;
      if (inner >= 2) {
        setMountSettled(true);
        return;
      }
      requestAnimationFrame(tick);
    };
    const outer = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(outer);
  }, [keepMeasure, remasureNow, rowId]);

  useLayoutEffect(() => {
    const el = rowRef.current;
    if (!el) return;
    // Collapse / expand must remasure so the fold pushes following rows
    // (TanStack translateY uses the last measured height until remasure).
    // Every stream token height change also remasures via measureSignal.
    const onRemeasure = () => {
      measureDom(el);
    };
    el.addEventListener(FEED_ROW_REMEASURE_EVENT, onRemeasure);
    if (keepMeasure && (mountSettled || remasureNow)) {
      measureDom(el);
    }
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(onRemeasure) : null;
    ro?.observe(el);
    return () => {
      el.removeEventListener(FEED_ROW_REMEASURE_EVENT, onRemeasure);
      ro?.disconnect();
    };
  }, [keepMeasure, remasureNow, mountSettled, measureDom, rowId, measureSignal]);

  const setRowRef = useCallback(
    (el: HTMLDivElement | null) => {
      rowRef.current = el;
      if (typeof forwardedRef === "function") forwardedRef(el);
      else if (forwardedRef) forwardedRef.current = el;
    },
    [forwardedRef],
  );

  return (
    <div
      ref={setRowRef}
      data-viewport-key={viewportKey}
      data-index={virtualRow.index}
      data-row-index={virtualRow.index}
      data-testid="transcript-virtual-row"
      data-dom-measure={attachDom ? "1" : "0"}
      className="transcript-virtual-row absolute top-0 left-0 w-full pb-1 select-none"
      style={{
        transform: `translateY(${virtualRow.start - scrollMargin}px)`,
      }}
    >
      {children}
    </div>
  );
  }),
);

/**
 * A live-tail row. It records the height it is painted at so that when the
 * turn ends and it moves into the virtual list, its first frame there already
 * has its real height instead of an estimate corrected frames later.
 */
function LiveTailRow({
  rowIndex,
  item,
  rowId,
  viewportKey,
  heights,
  feedInnerWidth,
  children,
}: {
  rowIndex: number;
  item: GroupedItem;
  rowId: string;
  viewportKey: string;
  heights: TranscriptRowHeightCache;
  feedInnerWidth: number;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const record = () => heights.recordMeasuredHeight(item, rowId, feedInnerWidth, el.getBoundingClientRect().height);
    record();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(record) : null;
    ro?.observe(el);
    return () => ro?.disconnect();
  }, [heights, item, rowId, feedInnerWidth]);
  return (
    <div ref={ref} data-viewport-key={viewportKey} data-row-index={rowIndex} className="pb-1">
      {children}
    </div>
  );
}

/** The process id and command a command card reveals, or null for other cards. */
function cardCommandTarget(card: Card): { id: string; command: string } | null {
  const cliInput = resolveCardCliInput(card);
  const resultCommand = String(card.result?.command || "").trim();
  const inputKey = toolInputFieldKey(card.kind || "");
  const commandKv = inputKey === "command" && resultCommand ? resultCommand : cliInput;
  const { linkKind, value } = classifyActionGoal(card.kind || "", commandKv || cliInput);
  const id = String(card.result?.job_id || "").trim() || String(card.id || "").trim();
  return linkKind === "command" && id && value ? { id, command: value } : null;
}

/** Bind run_command cards even when Investigating is collapsed (Hermes procId). */
/** Registers a command card; returns the index id, or null for non-command cards. */
function indexCardCommandSession(card: Card, sessionId?: string): string | null {
  const target = cardCommandTarget(card);
  if (!target) return null;
  const { id, command: value } = target;
  const jobId = String(card.result?.job_id || "").trim();
  const cardId = String(card.id || "").trim();
  if (jobId && cardId && jobId !== cardId) dismissAgentCommandSession(cardId);
  const rawStatus = String(card.result?.status || "").trim().toLowerCase();
  const exitCode =
    typeof card.result?.exit_code === "number"
      ? card.result.exit_code
      : typeof card.result?.exit_code === "string" && /^-?\d+$/.test(card.result.exit_code.trim())
        ? Number(card.result.exit_code.trim())
        : null;
  const state =
    rawStatus.includes("fail")
    || rawStatus.includes("error")
    || rawStatus.includes("cancel")
    || rawStatus.includes("timeout")
    || rawStatus.includes("truncat")
    || (exitCode != null && exitCode !== 0)
      ? "failed"
      : card.running || rawStatus.includes("run") || rawStatus.includes("pend")
        ? "running"
        : "done";
  registerAgentCommandSession({
    id,
    command: value,
    output: String(card.result?.output || ""),
    state,
    sessionId,
  });
  return id;
}

// Cards are replaced, never mutated, on update. The effect below runs on every
// stream frame, so skip a card already indexed for this session unless the
// index has since evicted or dismissed it (re-registering restores it).
const indexedCards = new WeakMap<Card, { scope: string; id: string | null }>();

function indexTranscriptCommandSessions(items: Item[], sessionId?: string): void {
  const scope = sessionId ?? "";
  for (const it of items) {
    if (it.kind !== "card") continue;
    const seen = indexedCards.get(it.card);
    if (seen && seen.scope === scope && (seen.id === null || lookupAgentCommandSessionById(seen.id))) continue;
    indexedCards.set(it.card, { scope, id: indexCardCommandSession(it.card, sessionId) });
  }
}

function AuthFailureBanner({
  message,
  id,
  onRetry,
}: {
  message: string;
  id?: string;
  onRetry?: () => void;
}) {
  const diagnostic = useMemo(
    () => authFailureDiagnostic(message, { jobId: id }),
    [message, id],
  );
  const correlationId = diagnostic.correlationId || getCorrelationId();

  useEffect(() => {
    publishDiagnostic(diagnostic);
  }, [diagnostic]);

  const handleRetry = () => {
    focusSettingsPage("providers");
    window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "settings" }));
    if (!onRetry) return;
    void executeDiagnosticRecovery(
      diagnostic,
      onRetry,
    );
  };

  return (
    <div
      role="alert"
      className="flex items-start gap-2 py-2.5 px-3.5 rounded-lg bg-risk/10 border border-risk/50 text-ui-12 text-risk w-full max-w-full my-1.5 shadow-sm"
    >
      <XCircle size={15} className="text-risk shrink-0 mt-0.5" />
      <span className="min-w-0 flex-1">
        <span className="font-semibold text-risk">Provider auth failure.</span>{" "}
        <span className="text-risk/90">
          The provider rejected the credential. The model and the prompt are not the cause.
          Fix the account in Settings &gt; Accounts, then run it again.
        </span>
        {message ? (
          <code className="block mt-1 text-ui-10.5 text-risk/80 font-mono break-all whitespace-pre-wrap">
            {message}
          </code>
        ) : null}
        {correlationId ? (
          <div className="mt-1.5">
            <TraceCopy correlationId={correlationId} />
          </div>
        ) : null}
        <div className="mt-2">
          <button
            type="button"
            onClick={handleRetry}
            className="rounded-md border border-risk/40 bg-risk/10 px-2.5 py-1 text-ui-11 font-medium text-risk hover:bg-risk/20 transition"
          >
            Open Settings &gt; Accounts
          </button>
        </div>
      </span>
    </div>
  );
}

// PERF: Memoized transcript renderer. Its props are intentionally free of the
// composer `input` (or any per-keystroke state), so React.memo lets typing skip
// re-rendering the whole transcript. Only transcript-affecting state (items,
// status, compactingStatus, editingIndex, auto, plan) plus stable callbacks are
// passed in; all callbacks are useCallback-stabilized in the parent so the memo
// comparison holds.
export type TranscriptFindApi = {
  /** Searchable text per grouped row (row-index aligned; "" if not searchable). */
  rowTexts: () => string[];
  /** Bring a grouped row into view, centered. */
  revealRow: (index: number) => void;
};

export type TranscriptListProps = {
  items: Item[];
  status: "idle" | "thinking" | "executing" | "done" | "error" | "streaming" | "awaiting_swarm";
  compactingStatus: string | null;
  editingIndex: number | null;
  auto: boolean;
  plan: boolean;
  /** Wall-clock ms since the current busy turn began (for elapsed on the footer). */
  busyElapsedMs?: number | null;
  modelLabel?: string | null;
  waitHint?: string | null;
  /** Waiting-on-provider clock; defaults to busyElapsedMs when omitted. */
  providerElapsedMs?: number | null;
  /**
   * Sticky open-turn latch from Conversation (true until assistant_done / Stop).
   * Keeps mid-turn narration folded into Investigating between tool batches.
   */
  turnOpen?: boolean;
  /**
   * Conversation's pending-job hold — OR'd into agentLoopOpen so fold /
   * absorption / footer match StatusPill through idle flaps / switch rearm.
   */
  holdSwarmAwait?: boolean;
  /** When false, rich rows defer measureElement until session/scroll settle glue ends. */
  feedSettled?: boolean;
  scrollContainerRef: React.RefObject<HTMLDivElement | null>;
  /** Conversation jump-to-latest / stick-to-bottom: virtualizer-aware end scroll. */
  scrollToEndRef?: React.MutableRefObject<(() => void) | null>;
  /** Cmd/Ctrl+F: searchable row text and reveal-by-row for the find bar. */
  findApiRef?: React.MutableRefObject<TranscriptFindApi | null>;
  viewportRef?: React.MutableRefObject<TranscriptViewportHandle | null>;
  onEditMessage: (idx: number, originalText: string, messageId?: string) => void;
  onExecuteSend: (msg: string, useAuto: boolean, usePlan?: boolean) => void;
  onImageClick: (url: string) => void;
  onSetCard: (id: string, patch: Partial<Card>) => void;
  onExecutePlan: (planText: string) => void;
  onCommandApproval: (item: CommandApprovalItem, decision: boolean | "amendment") => void;
  onSecretRequest?: (item: SecretRequestItem, decision: { action: "save"; value: string } | { action: "dismiss" }) => void;
  /** Relaunch the failed turn after provider auth recovery (Settings still opens). */
  onAuthFailureRetry?: () => void;
  /** Active harness chat — stamps command-index rows so the composer rail stays session-owned. */
  sessionId?: string;
};

export const TranscriptList = memo(function TranscriptList({
  items,
  status,
  compactingStatus,
  editingIndex,
  auto,
  plan,
  busyElapsedMs: busyElapsedMsProp,
  modelLabel: modelLabelProp,
  waitHint: waitHintProp,
  providerElapsedMs: providerElapsedMsProp,
  turnOpen: turnOpenProp,
  holdSwarmAwait: holdSwarmAwaitProp,
  feedSettled: feedSettledProp,
  scrollContainerRef,
  scrollToEndRef,
  findApiRef,
  viewportRef,
  onEditMessage,
  onExecuteSend,
  onImageClick,
  onSetCard,
  onExecutePlan,
  onCommandApproval,
  onSecretRequest,
  onAuthFailureRetry,
  sessionId,
}: TranscriptListProps) {
  const busyElapsedMs = busyElapsedMsProp ?? null;
  const modelLabel = modelLabelProp ?? "";
  const waitHint = waitHintProp ?? null;
  const providerElapsedMs = providerElapsedMsProp ?? null;
  const turnOpen = turnOpenProp ?? false;
  const holdSwarmAwait = holdSwarmAwaitProp ?? false;
  const feedSettled = feedSettledProp ?? true;
  // Match Conversation's latch — awaiting_swarm plus holdSwarmAwait so
  // Investigating / mid-turn absorption / footer stay armed through idle flaps.
  useEffect(() => {
    indexTranscriptCommandSessions(items, sessionId);
  }, [items, sessionId]);

  const agentLoopOpen = isAgentLoopOpen(turnOpen, status) || holdSwarmAwait;
  // Pause-point: StatusPill prefers Still working… — seal sticky Investigating
  // and keep the busy footer visible instead of hiding under fold chrome.
  // holdSwarmAwait alone must not seal mid-turn: only when the pilot is idle.
  const pilotBusy =
    turnOpen
    || status === "thinking"
    || status === "executing"
    || status === "streaming";
  const pausePoint =
    status === "awaiting_swarm" || (holdSwarmAwait && !pilotBusy);

  // Derived from items alone: status flips and busy-clock ticks re-render this
  // (uncompiled) component without changing the transcript.
  const { intermediateItems, grouped } = useMemo(() => {
    const intermediate = collectIntermediateAssistantItems(items, agentLoopOpen);
    return {
      intermediateItems: intermediate,
      grouped: insertModelSwitches(wrapSealedTurns(groupAgentActivity(items, intermediate), agentLoopOpen)),
    };
  }, [items, agentLoopOpen]);
  const viewportKeys = useMemo(() => transcriptViewportKeys(grouped), [grouped]);
  const rowKeys = useMemo(() => transcriptRowKeys(grouped), [grouped]);
  const rawIndexByMsg = useMemo(() => {
    const index = new Map<Msg, number>();
    items.forEach((raw, i) => { if (raw.kind === "msg" && !index.has(raw.msg)) index.set(raw.msg, i); });
    return index;
  }, [items]);
  const lastActivityGroupIdx = liveActivityGroupIndex(grouped);
  // Only the group at the foot of the live turn is Exploring. Once prose
  // streams below it, it reads Explored, and the next tool opens a new group.
  const liveFoldIdx = agentLoopOpen && lastActivityGroupIdx >= 0
    && !grouped.slice(lastActivityGroupIdx + 1).some((row) => row.kind === "msg")
    ? lastActivityGroupIdx
    : -1;
  const liveTurnStart = (() => {
    for (let k = grouped.length - 1; k >= 0; k--) if (isTurnStartRow(grouped[k])) return k + 1;
    return 0;
  })();
  // The current turn's busy clock is its Worked for (live, and sealed until
  // the next prompt). Remember it so the fold keeps it after the next prompt.
  const currentTurnWorkKey = (() => {
    for (const row of grouped.slice(liveTurnStart)) {
      if (row.kind === "activity_group") {
        return turnWorkMemoryKey(sessionId, activityGroupStableId(row.items, liveTurnStart));
      }
      if (row.kind === "turn_work") {
        return turnWorkMemoryKey(sessionId, turnWorkStableId(row.rows, liveTurnStart));
      }
    }
    return null;
  })();
  useEffect(() => {
    if (currentTurnWorkKey && busyElapsedMs != null && busyElapsedMs > 0) {
      __sealedWorkMs.set(currentTurnWorkKey, Math.max(__sealedWorkMs.get(currentTurnWorkKey) ?? 0, busyElapsedMs));
    }
  }, [currentTurnWorkKey, busyElapsedMs]);
  const rememberedTurnMs = (firstGroupCanon: string): number | null => {
    const key = turnWorkMemoryKey(sessionId, firstGroupCanon);
    return maxKnown(
      __sealedWorkMs.get(key) ?? null,
      key === currentTurnWorkKey && busyElapsedMs != null && busyElapsedMs > 0 ? busyElapsedMs : null,
    );
  };
  const { head: virtualGrouped, tail: liveTailGrouped, tailStartIndex } =
    partitionTranscriptLiveTail(grouped, {
      lastLiveActivityIdx: lastActivityGroupIdx,
      agentLoopOpen,
    });

  // Virtualizer scroll parent is the feed column (composer is a sibling). The
  // list sits below empty-state / padding, so scrollMargin tracks that offset.
  // scrollEpoch re-renders once feedRef attaches / resizes so getScrollElement
  // is observed (refs alone do not trigger React updates).
  const listAnchorRef = useRef<HTMLDivElement>(null);
  const virtualizedOnceRef = useRef(false);
  const [scrollMargin, setScrollMargin] = useState(0);
  const [scrollEpoch, setScrollEpoch] = useState(0);
  useLayoutEffect(() => {
    const scrollEl = scrollContainerRef.current;
    if (!scrollEl) return;
    setScrollEpoch((n) => n + 1);
    const onResize = () => {
      // Alt-tab / occlusion often reports 0x0. Bumping epoch then would
      // remount the unvirtualized list and snap the feed to the top.
      if (isOccludedScrollParentSize(scrollEl.clientHeight, scrollEl.offsetHeight)) {
        return;
      }
      setScrollEpoch((n) => n + 1);
    };
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(onResize) : null;
    ro?.observe(scrollEl);
    return () => ro?.disconnect();
  }, [scrollContainerRef]);
  useLayoutEffect(() => {
    const scrollEl = scrollContainerRef.current;
    const anchor = listAnchorRef.current;
    if (!scrollEl || !anchor) return;
    const syncMargin = () => {
      const next =
        anchor.getBoundingClientRect().top -
        scrollEl.getBoundingClientRect().top +
        scrollEl.scrollTop;
      setScrollMargin((prev) => (Math.abs(prev - next) > 0.5 ? next : prev));
    };
    syncMargin();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(syncMargin) : null;
    ro?.observe(scrollEl);
    ro?.observe(anchor);
    return () => ro?.disconnect();
  }, [scrollContainerRef, grouped.length, scrollEpoch]);

  const [rowHeightCache] = useState(createTranscriptRowHeightCache);
  const feedInnerWidth = useMemo(() => {
    const w = scrollContainerRef.current?.clientWidth ?? 600;
    return transcriptFeedInnerWidth(w);
  }, [scrollContainerRef, scrollEpoch]);

  const rowVirtualizer = useVirtualizer({
    count: virtualGrouped.length,
    getScrollElement: () => scrollContainerRef.current,
    estimateSize: (index) => {
      const item = virtualGrouped[index];
      if (!item) return TRANSCRIPT_ROW_FALLBACK_PX;
      const rowId = rowKeys[index] ?? stableItemKey(item, index);
      const folded = item.kind === "turn_work"
        && !resolveActivityGroupOpen(sessionFoldPrefKey(sessionId, `work:${turnWorkStableId(item.rows, index)}`));
      return rowHeightCache.estimateRowHeight(item, rowId, feedInnerWidth, { folded });
    },
    overscan: FEED_VIRTUAL_OVERSCAN,
    scrollMargin,
    getItemKey: (index) => rowKeys[index] ?? stableItemKey(virtualGrouped[index]!, index),
  });
  const measureVirtualRowDom = useCallback(
    (element: HTMLElement) => measureAfterCommit(rowVirtualizer, element),
    [rowVirtualizer],
  );
  const scrollToEnd = useCallback(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    el.scrollTop = scrollToFeedEnd(el.scrollHeight, el.clientHeight);
  }, [scrollContainerRef, grouped.length, liveTailGrouped.length]);
  useLayoutEffect(() => {
    if (!scrollToEndRef) return;
    scrollToEndRef.current = scrollToEnd;
    return () => {
      if (scrollToEndRef.current === scrollToEnd) {
        scrollToEndRef.current = null;
      }
    };
  }, [scrollToEnd, scrollToEndRef]);

  useEffect(() => {
    if (!findApiRef) return;
    const api: TranscriptFindApi = {
      rowTexts: () => grouped.map(searchableRowText),
      revealRow: (index) => {
        if (index < tailStartIndex) {
          rowVirtualizer.scrollToIndex(index, { align: "center" });
          return;
        }
        scrollContainerRef.current
          ?.querySelector(`[data-row-index="${index}"]`)
          ?.scrollIntoView({ block: "center" });
      },
    };
    findApiRef.current = api;
    return () => {
      if (findApiRef.current === api) findApiRef.current = null;
    };
  }, [findApiRef, grouped, rowVirtualizer, scrollContainerRef, tailStartIndex]);
  useLayoutEffect(() => {
    if (!viewportRef) return;
    const rows = () => {
      const el = scrollContainerRef.current;
      if (!el) return [];
      const top = el.getBoundingClientRect().top;
      return Array.from(el.querySelectorAll<HTMLElement>("[data-viewport-key]")).map((row) => {
        const box = row.getBoundingClientRect();
        return {
          key: row.dataset.viewportKey ?? "",
          start: box.top - top + el.scrollTop,
          end: box.bottom - top + el.scrollTop,
        };
      });
    };
    viewportRef.current = {
      capture: (pinned) => captureSessionViewport(pinned, scrollContainerRef.current?.scrollTop ?? 0, rows),
      restore: (saved) => {
        const el = scrollContainerRef.current;
        if (!el) return;
        let start: number | null = null;
        if (saved.kind === "anchor" && saved.key !== null) {
          const row = rows().find((row) => row.key === saved.key);
          if (row) start = row.start;
          else {
            const index = viewportKeys.findIndex((key) => key === saved.key);
            if (index >= 0 && index < virtualGrouped.length) start = rowVirtualizer.getOffsetForIndex(index, "start")?.[0] ?? null;
          }
        }
        const offset = sessionViewportOffset(saved, start, el.scrollHeight, el.clientHeight, false);
        if (offset !== null) el.scrollTop = offset;
      },
    };
    return () => { viewportRef.current = null; };
  }, [viewportRef, scrollContainerRef, rowVirtualizer, virtualGrouped.length, viewportKeys]);
  void scrollEpoch;

  // Find the last assistant message inside the original items array
  let lastAssistantRawIdx = -1;
  for (let idx = items.length - 1; idx >= 0; idx--) {
    const itm = items[idx];
    if (itm.kind === "msg") {
      const msgItm = itm as { kind: "msg"; msg: Msg };
      if (msgItm.msg.role === "assistant") {
        lastAssistantRawIdx = idx;
        break;
      }
    }
  }

  // Find the last user message text
  let lastUserText = "";
  for (let idx = items.length - 1; idx >= 0; idx--) {
    const itm = items[idx];
    if (itm.kind === "msg") {
      const msgItm = itm as { kind: "msg"; msg: Msg };
      if (msgItm.msg.role === "user") {
        lastUserText = msgItm.msg.text;
        break;
      }
    }
  }

  // Only the newest fold AFTER the latest user message may be live. Prior
  // turns stay sealed even while turnOpen/busy — otherwise a new prompt
  // reactivates the previous Investigating pill until turn-2 tools land.

  const renderGroupedItem = (i: number) => {
    const it = grouped[i];
    if (!it) return null;
    const key = rowKeys[i] ?? stableItemKey(it, i);
    if (it.kind === "msg") {
      const rawIdx = rawIndexByMsg.get(it.msg) ?? -1;

      let prevMsg: Msg | null = null;
      for (let j = i - 1; j >= 0; j--) {
        const prevItem = grouped[j];
        if (prevItem.kind === "msg") {
          prevMsg = prevItem.msg;
          break;
        }
      }
      const isFirstInRun = !prevMsg || prevMsg.role !== "assistant";
      const isIntermediate = intermediateItems.has(it as Item);

      const onEdit = it.msg.role === "user" ? () => onEditMessage(rawIdx, it.msg.text, it.msg.id) : undefined;
      const isEditing = editingIndex === rawIdx;

      const isLastAssistant = rawIdx === lastAssistantRawIdx;
      const isNotBusy = !agentLoopOpen && (status === "idle" || status === "done" || status === "error");
      const onRegenerate = (isLastAssistant && isNotBusy && lastUserText)
        ? () => { onExecuteSend(lastUserText, auto, plan); }
        : undefined;

      return (
        <Bubble
          key={key}
          msg={it.msg}
          showLabel={it.msg.role === "assistant" ? isFirstInRun : false}
          isIntermediate={isIntermediate}
          onExecutePlan={(planText) => onExecutePlan(planText)}
          onEdit={onEdit}
          isEditing={isEditing}
          onRegenerate={onRegenerate}
          onImageClick={(url) => onImageClick(url)}
        />
      );
    } else if (it.kind === "swarm_pending") {
      return (
        <SwarmPendingPill
          key={key}
          jobIds={it.job_ids || []}
          objective={it.objective || ""}
          status={it.status || (it.resolved ? "done" : "running")}
        />
      );
    } else if (it.kind === "swarm_result") {
      return (
        <SwarmResultCard
          key={key}
          jobId={it.job_id}
          applied={it.applied}
          files={it.files}
          summary={it.summary}
          error={it.error}
          objective={it.objective}
          cwd={it.cwd}
          heldForReview={it.held_for_review}
          analysisOk={it.analysis_ok}
          reuseStatus={it.reuse_status}
          sourceJobId={it.source_job_id}
          reuseReason={it.reuse_reason}
          invalidatedPaths={it.invalidated_paths}
          artifacts={it.artifacts}
          artifactDelivery={it.artifact_delivery}
        />
      );
    } else if (it.kind === "checkpoint") {
      return (
        <div
          key={key}
          className="flex items-center gap-1.5 py-1 px-3 rounded-full bg-panel2/15 border border-edge/20 text-ui-10 text-faint w-fit my-1 select-none"
          role="status"
          aria-label={`restore point created: ${it.label}`}
        >
          <History size={11} className="text-accent" aria-hidden />
          <span>restore point created: {it.label} ({it.id.slice(0, 8)})</span>
        </div>
      );
    } else if (it.kind === "session_note") {
      return <SessionNoteRow key={key} item={it} />;
    } else if (it.kind === "pending_review") {
      return (
        <button
          type="button"
          key={key}
          data-testid="pending-review-receipt"
          onClick={() => focusReviewTabAndRefresh()}
          title="Open Review tab"
          className="flex items-center gap-1.5 py-1 px-3 rounded-full bg-accent/10 border border-accent/25 text-ui-10 text-accent w-fit my-1 select-none cursor-pointer hover:bg-accent/15 transition-colors"
        >
          <Eye size={11} className="text-accent shrink-0" />
          <span>review ready: {it.summary} ({it.id.slice(0, 12)})</span>
        </button>
      );
    } else if (it.kind === "codegraph_context") {
      return (
        <div key={key} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-accent/70 w-fit my-0.5 select-none" title={it.query ? `CodeGraph consulted for: ${it.query}` : "CodeGraph consulted"}>
          <Share2 size={9} className="text-accent/70" />
          <span>CodeGraph consulted{it.symbols > 0 ? ` -- ${it.symbols} symbols` : ""}</span>
        </div>
      );
    } else if (it.kind === "vault_cite") {
      return <VaultCiteChip key={key} it={it} />;
    } else if (it.kind === "command_blocked") {
      const blocked = commandBlockedPresentation(it);
      return (
        <div
          key={key}
          className="flex items-start gap-1.5 py-1 px-3 rounded-full bg-panel2/10 border border-risk/25 text-ui-10.5 text-muted w-fit max-w-full my-1 select-none"
          title={it.matched ? `matched: ${it.matched}` : "Full-auto did not execute this command"}
        >
          <span className="font-medium shrink-0 text-risk/80">{blocked.label}</span>
          <span className="min-w-0">
            <span className="text-faint">{blocked.detail}</span>
            {it.command ? (
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  openAgentCommand(it.command, { id: it.command, run: false });
                }}
                title="Reveal command"
                className="block mt-0.5 max-w-full text-left text-ui-10 text-accent/80 hover:underline underline-offset-2 font-mono truncate bg-transparent border-0 p-0 cursor-pointer"
              >
                {it.command}
              </button>
            ) : null}
          </span>
        </div>
      );
    } else if (it.kind === "command_approval") {
      const refreshRequired = (it.status === "pending" || it.status === "error")
        && (!it.approvalId || !it.actionId || it.refreshRequired);
      const decisionPending = !refreshRequired && (it.status === "pending" || it.status === "error");
      const statusCopy = commandApprovalStatusCopy(it.status);
      const amendment = (it.suggestedAmendment || "").trim();
      return (
        <div
          key={key}
          role="alert"
          className="w-full max-w-2xl rounded-md border border-edge bg-panel2/40 px-3.5 py-3 text-ui-11 text-txt my-1.5"
        >
          <div className="flex items-start gap-2">
            <XCircle size={15} className="mt-0.5 shrink-0 text-risk/80" />
            <div className="min-w-0 flex-1">
              <div className="font-medium text-txt">Command needs approval</div>
              <div className="mt-0.5 text-muted">
                Full-auto did not run this command.{" "}
                {it.reason || it.category || "Safety policy requires an explicit decision."}
              </div>
              {(it.category || it.matched) ? (
                <div className="mt-1 text-ui-10 text-faint font-mono">
                  {it.category ? <span>category: {it.category}</span> : null}
                  {it.category && it.matched ? <span> · </span> : null}
                  {it.matched ? <span>matched: {it.matched}</span> : null}
                </div>
              ) : null}
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  openAgentCommand(it.command, { id: it.command, run: false });
                }}
                title="Reveal command"
                className="mt-2 block w-full max-h-28 overflow-auto rounded border border-edge bg-panel/60 p-2 font-mono text-ui-10.5 text-accent/85 hover:underline underline-offset-2 whitespace-pre-wrap break-all select-text text-left cursor-pointer"
              >
                {visibleCommand(it.command)}
              </button>
              {amendment ? (
                <div className="mt-1.5 text-ui-10 text-muted">
                  Suggested safer rewrite:{" "}
                  <span className="font-mono text-accent/85">{visibleCommand(amendment)}</span>
                </div>
              ) : null}
              {it.error ? <div className="mt-1.5 text-risk/90">{it.error}</div> : null}
              <div className="mt-2 flex flex-wrap items-center gap-2">
                {decisionPending ? (
                  <>
                    <button
                      type="button"
                      onClick={() => onCommandApproval(it, true)}
                      className="rounded-md border border-edge bg-panel px-2.5 py-1 font-medium text-txt hover:border-accent/40"
                    >
                      Approve once and retry
                    </button>
                    {amendment ? (
                      <button
                        type="button"
                        onClick={() => onCommandApproval(it, "amendment")}
                        className="rounded-md border border-edge bg-panel px-2.5 py-1 font-medium text-txt hover:border-accent/40"
                      >
                        Approve suggested amendment
                      </button>
                    ) : null}
                    <button
                      type="button"
                      onClick={() => onCommandApproval(it, false)}
                      className="rounded-md border border-edge bg-panel2/60 px-2.5 py-1 text-muted hover:text-txt"
                    >
                      Reject
                    </button>
                  </>
                ) : (
                  <span className="text-faint">{refreshRequired ? "Refresh this conversation to decide this approval." : statusCopy}</span>
                )}
              </div>
            </div>
          </div>
        </div>
      );
    } else if (it.kind === "secret_request") {
      const pending = it.status === "pending" || it.status === "error";
      return (
        <div
          key={key}
          data-testid="secret-request-card"
          className="w-full max-w-2xl rounded-md border border-edge bg-panel2/40 px-3.5 py-3 text-ui-11 text-txt my-1.5"
        >
          <div className="font-medium text-txt">{it.label}</div>
          {it.description ? <div className="mt-0.5 text-muted">{it.description}</div> : null}
          {pending ? (
            <form
              className="mt-2 flex flex-col gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget;
                const input = form.elements.namedItem("secret") as HTMLInputElement | null;
                const value = input?.value || "";
                if (!value.trim()) return;
                onSecretRequest?.(it, { action: "save", value });
                if (input) input.value = "";
              }}
            >
              <input
                name="secret"
                type="password"
                autoComplete="off"
                placeholder={`Paste your ${it.label}`}
                className="w-full rounded border border-edge bg-panel px-2 py-1.5 text-ui-12 text-txt"
              />
              {it.error ? <div className="text-risk/90">{it.error}</div> : null}
              <div className="flex items-center gap-2">
                <button
                  type="submit"
                  className="rounded-md border border-edge bg-panel px-2.5 py-1 font-medium text-txt hover:border-accent/40"
                >
                  Save securely
                </button>
                <button
                  type="button"
                  onClick={() => onSecretRequest?.(it, { action: "dismiss" })}
                  className="rounded-md border border-edge bg-panel2/60 px-2.5 py-1 text-muted hover:text-txt"
                >
                  Dismiss
                </button>
              </div>
              <div className="flex items-center gap-1 text-ui-10.5 text-muted">
                <Shield className="h-3 w-3" aria-hidden="true" />
                Stored securely, never shown to your Bot.
              </div>
            </form>
          ) : (
            <div className="mt-2 text-faint">{it.status === "saved" ? "Stored securely" : it.status === "declined" ? "Declined" : it.status}</div>
          )}
        </div>
      );
    } else if (it.kind === "auto_status") {
      const status = autoStatusPresentation(it.cycle, it.snapshot);
      return (
        <div
          key={key}
          className="flex items-center gap-1.5 py-1 px-3 rounded-full bg-panel2/10 border border-edge/10 text-ui-10.5 text-faint w-fit my-1 select-none font-mono"
          title="AutoBudget progress — not a completion or compaction receipt"
        >
          <span>{status.label}</span>
          {status.detail ? <span className="text-muted/80">· {status.detail}</span> : null}
        </div>
      );
    } else if (it.kind === "auto_halt") {
      const halt = autoHaltPresentation(it.reason, it.snapshot);
      return (
        <div
          key={key}
          className={`flex items-center gap-1.5 py-1 px-3 rounded-full border text-ui-10.5 w-fit my-1 select-none font-mono ${
            halt.metObjective
              ? "bg-panel2/15 border-edge/20 text-muted"
              : "bg-panel2/10 border-edge/15 text-faint"
          }`}
          title={it.reason || "Full-auto ended"}
        >
          <span className={halt.metObjective ? "text-good/80" : "text-muted"}>{halt.label}</span>
          <span className="text-faint">· {halt.detail}</span>
        </div>
      );
    } else if (it.kind === "auth_failure") {
      return (
        <AuthFailureBanner
          key={key}
          message={it.message}
          id={it.id}
          onRetry={onAuthFailureRetry}
        />
      );
    } else if (it.kind === "compaction") {
      return <CompactionReceipt key={key} it={it} />;
    } else if (it.kind === "steer") {
      return <SteerNote key={key} item={it} onImageClick={onImageClick} />;
    } else if (it.kind === "turn_changes") {
      return <TurnChangesFooter key={key} item={it} />;
    } else if (it.kind === "model_switch") {
      return (
        <SystemEventRow
          key={key}
          testId="model-switch-event"
          icon={Repeat}
          label="Model switched"
          detail={`${shortPilotModelLabel(it.from)} to ${shortPilotModelLabel(it.to)}`}
          title={`${it.from} → ${it.to}`}
        />
      );
    } else if (it.kind === "quality_gate") {
      const gate = qualityGatePresentation(it);
      const toneClass =
        gate.tone === "good"
          ? "bg-panel2/15 border-edge/20 text-muted"
          : gate.tone === "risk"
            ? "bg-risk/10 border-risk/30 text-risk/90"
            : gate.tone === "warn"
              ? "bg-warn/10 border-warn/25 text-warn/90"
              : "bg-panel2/10 border-edge/15 text-faint";
      const labelClass =
        gate.tone === "good"
          ? "text-good/80"
          : gate.tone === "risk"
            ? "text-risk/90"
            : gate.tone === "warn"
              ? "text-warn/90"
              : "text-muted";
      return (
        <div
          key={key}
          role="status"
          title={it.output ? it.output.slice(0, 400) : gate.label}
          className={`flex items-center gap-1.5 py-1 px-3 rounded-full border text-ui-10.5 w-fit my-1 select-none font-mono ${toneClass}`}
        >
          <span className={labelClass}>{gate.label}</span>
          {gate.detail ? <span className="text-faint">· {gate.detail}</span> : null}
        </div>
      );
    } else if (it.kind === "verifying" || it.kind === "auto_verify" || it.kind === "verification") {
      const receipt = verificationReceiptPresentation(
        it.kind === "verifying"
          ? { kind: "verifying", cmd: it.cmd, auto: it.auto }
          : it.kind === "auto_verify"
            ? { kind: "auto_verify", passed: it.passed, command: it.command }
            : { kind: "verification", passed: it.passed, cmd: it.cmd },
      );
      const toneClass =
        receipt.tone === "good"
          ? "bg-panel2/15 border-edge/20 text-muted"
          : receipt.tone === "risk"
            ? "bg-risk/10 border-risk/30 text-risk/90"
            : receipt.tone === "busy"
              ? "bg-panel2/15 border-edge/20 text-faint animate-pulse"
              : "bg-panel2/10 border-edge/15 text-faint";
      const labelClass =
        receipt.tone === "good"
          ? "text-good/80"
          : receipt.tone === "risk"
            ? "text-risk/90"
            : "text-muted";
      const excerpt =
        it.kind === "auto_verify"
          ? it.output_excerpt
          : it.kind === "verification"
            ? it.output
            : undefined;
      return (
        <div
          key={key}
          role="status"
          title={excerpt ? excerpt.slice(0, 400) : receipt.label}
          className={`flex items-center gap-1.5 py-1 px-3 rounded-full border text-ui-10.5 w-fit my-1 select-none font-mono ${toneClass}`}
        >
          <span className={labelClass}>{receipt.label}</span>
          {receipt.detail ? <span className="text-faint">· {receipt.detail}</span> : null}
        </div>
      );
    } else if (it.kind === "thinking") {
      return (
        <ThinkingBlock
          key={key}
          blockId={it.id || key}
          text={it.text}
          live={Boolean(it.streaming)}
        />
      );
    } else if (it.kind === "turn_terminal") {
      return (
        <div
          key={key}
          role="status"
          data-testid="turn-terminal-chip"
          data-cause={it.cause}
          data-state={it.state}
          className="flex items-center gap-1.5 py-1 px-3 rounded-md border border-edge/50 text-ui-10.5 w-fit my-1 select-none font-mono text-muted"
        >
          <span>{it.text}</span>
        </div>
      );
    } else if (it.kind === "activity_group") {
      const canon = activityGroupStableId(it.items, i);
      const inLiveTurn = agentLoopOpen && i >= liveTurnStart;
      return (
        <ActivityGroup
          key={key}
          groupId={sessionFoldPrefKey(sessionId, canon)}
          items={it.items}
          isLiveFold={i === liveFoldIdx}
          loopOpen={i === liveFoldIdx}
          pausePoint={pausePoint && i === liveFoldIdx}
          busyElapsedMs={i === liveFoldIdx ? busyElapsedMs : null}
          sealedTitle={inLiveTurn ? "explored" : "worked"}
          rememberedTurnMs={rememberedTurnMs(canon)}
          modelLabel={i === liveFoldIdx ? modelLabel : null}
          onToggleCard={(card) => onSetCard(card.id, { open: !card.open })}
        />
      );
    } else if (it.kind === "turn_work") {
      const canon = turnWorkStableId(it.rows, i);
      return (
        <TurnWorkFold
          key={key}
          foldId={sessionFoldPrefKey(sessionId, `work:${canon}`)}
          rows={it.rows}
          endTs={it.endTs}
          rememberedMs={rememberedTurnMs(canon)}
          renderRow={(row, k) => {
            if (row.kind === "msg") {
              return (
                <Bubble
                  key={row.msg.id || objKey(row.msg)}
                  msg={row.msg}
                  showLabel={false}
                  onImageClick={(url) => onImageClick(url)}
                />
              );
            }
            const rowCanon = activityGroupStableId(row.items, k);
            return (
              <ActivityGroup
                key={rowCanon}
                groupId={sessionFoldPrefKey(sessionId, rowCanon)}
                items={row.items}
                sealedTitle="explored"
                onToggleCard={(card) => onSetCard(card.id, { open: !card.open })}
              />
            );
          }}
        />
      );
    }
    return null;
  };

  const virtualItems = rowVirtualizer.getVirtualItems();
  // jsdom / pre-layout: scroll parent missing or unsized → mount full flow so
  // presentation tests keep working without faking a 40-row window.
  // Once sized, stay virtual even if alt-tab reports a 0-height parent —
  // flipping back remounts every bubble and snaps the feed to the top.
  const scrollParentSized = Boolean(
    scrollContainerRef.current &&
      !isOccludedScrollParentSize(
        scrollContainerRef.current.clientHeight,
        scrollContainerRef.current.offsetHeight,
      ),
  );
  if (scrollParentSized) virtualizedOnceRef.current = true;
  const useVirtualWindow = shouldUseVirtualTranscriptWindow({
    scrollParentSized,
    alreadyVirtualized: virtualizedOnceRef.current,
  });
  const list = useVirtualWindow ? (
    <div
      ref={listAnchorRef}
      data-testid="transcript-virtual-list"
      className="relative w-full"
      style={{ height: rowVirtualizer.getTotalSize() }}
    >
      {virtualItems.map((virtualRow) => {
          const item = virtualGrouped[virtualRow.index]!;
          const rowId = rowKeys[virtualRow.index]!;
          return (
            <VirtualTranscriptRow
              key={virtualRow.key}
              virtualRow={virtualRow}
              viewportKey={viewportKeys[virtualRow.index] ?? ""}
              scrollMargin={scrollMargin}
              item={item}
              rowId={rowId}
              feedSettled={feedSettled}
              measureDom={measureVirtualRowDom}
              paintedLive={rowHeightCache.wasPaintedLive(rowId)}
            >
              {renderGroupedItem(virtualRow.index)}
            </VirtualTranscriptRow>
          );
        })}
    </div>
  ) : (
    <div
      ref={listAnchorRef}
      data-testid="transcript-virtual-list"
      className="relative flex flex-col gap-1 w-full"
    >
      {grouped.map((_, i) => {
        const key = rowKeys[i]!;
        return (
          <div key={key} data-viewport-key={viewportKeys[i]} data-row-index={i} className="transcript-virtual-row pb-1 select-none">
            {renderGroupedItem(i)}
          </div>
        );
      })}
    </div>
  );
  const liveTailList = useVirtualWindow && liveTailGrouped.length > 0 ? (
    <div
      data-testid="transcript-live-tail"
      className="relative flex flex-col gap-1 w-full"
    >
      {liveTailGrouped.map((_, i) => {
        const idx = tailStartIndex + i;
        const key = rowKeys[idx]!;
        return (
          <LiveTailRow
            key={key}
            rowIndex={idx}
            item={grouped[idx]!}
            rowId={key}
            viewportKey={viewportKeys[idx] ?? ""}
            heights={rowHeightCache}
            feedInnerWidth={feedInnerWidth}
          >
            {renderGroupedItem(idx)}
          </LiveTailRow>
        );
      })}
    </div>
  ) : null;

  const busyProgress = deriveBusyProgress(items, status, busyElapsedMs, {
    modelLabel,
    waitHint,
    providerElapsedMs,
  });
  // Latch the step/timer line to the open agent loop. Do not hide it just
  // because a card or stream is already on screen — that gap is the flicker
  // between tool calls (and while the current tool is still running).
  // The Exploring fold's live line owns the busy cue while it is the tail row.
  const showBusyFooter =
    (shouldShowBusyFooter(items, status, agentLoopOpen) && !(liveFoldIdx >= 0 && !pausePoint))
    || pausePoint;
  const showStall = quietWorkingCueVisible(
    items,
    status,
    Boolean(compactingStatus),
    showBusyFooter,
    agentLoopOpen,
  );

  return (
    <SwarmLinkSessionContext.Provider value={sessionId}>
    <div
      role="log"
      aria-live="polite"
      aria-relevant="additions"
      aria-atomic="false"
      data-testid="transcript-log"
    >
      {list}
      {liveTailList}
      {compactingStatus && (
        <div className="flex items-center gap-1.5 py-1 px-3 rounded-full bg-panel2/15 border border-edge/20 text-ui-11 text-faint w-fit my-1 select-none animate-pulse">
          <Loader2 size={11} className="animate-spin text-accent" />
          <span>{compactingStatus}</span>
        </div>
      )}
      {showBusyFooter && !compactingStatus && (
        <div
          className="flex items-center gap-1.5 py-1 text-ui-12 text-muted select-none mt-1 pl-0.5 min-w-0"
          title={busyProgress.runningGoal || busyProgress.label}
        >
          <Loader2 size={12} className="animate-spin text-muted shrink-0" />
          <span className="truncate font-mono text-ui-11.5 tracking-tight">
            {busyProgress.label || "Still working…"}
          </span>
        </div>
      )}
      {showStall && (
        <div
          className="flex items-center gap-1.5 py-1 text-ui-12 text-muted/90 select-none mt-1 pl-0.5 min-w-0"
          data-testid="stream-stall"
        >
          <Loader2 size={12} className="animate-spin text-faint shrink-0" />
          <span className="truncate font-mono text-ui-11.5 tracking-tight">
            Still working…
          </span>
        </div>
      )}
    </div>
    </SwarmLinkSessionContext.Provider>
  );
});


function cleanAssistantText(text: string): string {
  const lines = text.split("\n");
  const cleaned: string[] = [];
  let inTraceback = false;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const stripped = line.trim();

    if (stripped.startsWith("USER: (") || stripped.includes("completed with exit code")) {
      continue;
    }
    if (stripped.match(/^\s*Traceback\s*\(most\s+recent\s+call\s+last\):/i)) {
      inTraceback = true;
      continue;
    }
    if (inTraceback) {
      if (stripped === "") {
        continue;
      }
      if (line.startsWith(" ") || line.startsWith("\t")) {
        continue;
      }
      inTraceback = false;
      continue;
    }
    if (stripped.includes("During handling of the above exception") || stripped.includes("The above exception was the direct cause")) {
      continue;
    }
    cleaned.push(line);
  }

  let result = cleaned.join("\n").trim();
  result = result.replace(/\n{3,}/g, "\n\n");
  // Empty after strip, or the spoken-prose "Working..." placeholder itself —
  // never paint that string (it leaked as three stacked Bubbles on a fresh
  // idle session when crumbs already held the fallback).
  if (!result || isWorkingEllipsisFallback(result)) return "";
  // Status headlines / ****-glued title frames belong in fold chrome — never as
  // a spoken Bubble. Keep intentional markdown (**emphasis**) in real prose.
  if (isAssistantStatusOnly(result)) return "";
  return result;
}

function isGateSuppressed(card: Card): boolean {
  const err = card.result?.error;
  return typeof err === "string" && err.startsWith("(SUPPRESSED");
}

function getCardMeta(card: Card): string | null {
  if (card.running) return null;
  const parts: string[] = [];

  const duration = card.result?.duration_ms;
  if (typeof duration === "number") {
    parts.push(`${duration}ms`);
  }


  if (isGateSuppressed(card)) {
    // Swarm/delegate gate blocked this call -- not a tool failure. Label it
    // honestly so a broad-ask turn doesn't look like a wall of red errors.
    parts.push("blocked");
  } else if (card.result?.error) {
    parts.push("error");
  } else if (typeof card.result?.exit_code === "number") {
    parts.push(`exit ${card.result.exit_code}`);
  } else if (card.result?.artifacts && card.result.artifacts.length > 0) {
    const headline = card.result.artifacts[0].headline || "";
    
    const readMatch = headline.match(/Read (\d+) chars/i);
    if (readMatch) {
      parts.push(`${readMatch[1]} chars`);
    } else {
      const writeMatch = headline.match(/Wrote (\d+) bytes/i);
      if (writeMatch) {
        parts.push(`${writeMatch[1]} B`);
      } else {
        const exitMatch = headline.match(
          /(?:^exit\s+(-?\d+)\b|Command exited with (-?\d+))/i,
        );
        if (exitMatch) {
          parts.push(`exit ${exitMatch[1] || exitMatch[2]}`);
        }
      }
    }
  }

  return parts.length > 0 ? parts.join(" · ") : null;
}

/** Summed known duration of thought slices; 0 when none reports one. */
function thoughtDurationMs(thoughts: ReadonlyArray<{ duration_ms?: number | null }>): number {
  return thoughts.reduce((sum, t) => (
    typeof t.duration_ms === "number" && Number.isFinite(t.duration_ms) ? sum + Math.max(0, t.duration_ms) : sum
  ), 0);
}

function ActivityGroup({
  items,
  onToggleCard,
  groupId,
  loopOpen: loopOpenProp,
  pausePoint: pausePointProp,
  isLiveFold: isLiveFoldProp,
  busyElapsedMs: busyElapsedMsProp,
  sealedTitle: sealedTitleProp,
  rememberedTurnMs: rememberedTurnMsProp,
  modelLabel: modelLabelProp,
}: {
  items: ActivityItem[];
  onToggleCard: (card: Card) => void;
  groupId: string;
  /** True while this is the current turn's fold and the agent loop is still open. */
  loopOpen?: boolean;
  /**
   * awaiting_swarm / holdSwarmAwait pause — StatusPill says Still working…;
   * do not keep a sticky Investigating spinner over settled tools.
   */
  pausePoint?: boolean;
  /** True only for the live-index fold. Prior folds never show Investigating. */
  isLiveFold?: boolean;
  /** Wall-clock ms for the live busy turn — seeds Worked for when sealing. */
  busyElapsedMs?: number | null;
  /**
   * Sealed headline: "worked" (Worked for {duration}) when this group is the
   * whole turn; "explored" (Explored {counts}) when prose or other groups of
   * the same turn sit beside it.
   */
  sealedTitle?: "worked" | "explored";
  /** The turn's remembered busy clock, for a group that is the whole turn. */
  rememberedTurnMs?: number | null;
  /** Pilot model the live line names while the turn waits on it. */
  modelLabel?: string | null;
}) {
  const modelLabel = modelLabelProp ?? "";
  const sealedTitle = sealedTitleProp ?? "worked";
  const rememberedTurnMs = rememberedTurnMsProp ?? null;
  const loopOpen = loopOpenProp ?? false;
  const pausePoint = pausePointProp ?? false;
  const isLiveFold = isLiveFoldProp ?? false;
  const busyElapsedMs = busyElapsedMsProp ?? null;
  // Investigation chrome stays collapsed by default (Cursor/Hermes). The
  // headline still tracks Investigating / Explored while closed; the user
  // opens the fold when they want the step list. Seed from the module map so
  // a remount does not yank an explicit toggle mid-stream.
  const swarmPendingItems = items.filter((it) => it.kind === "swarm_pending");
  const runningSwarmKeys = swarmPendingItems
    .filter((it) => {
      const status = swarmPendingStatusOf(it);
      return status === "running" || status === "waiting";
    })
    .map((it) => String(it.job_ids?.[0] || "").trim())
    .filter(Boolean);
  const swarmPendingRunning = swarmPendingItems.some((it) => swarmPendingStatusOf(it) === "running");

  const [open, setOpen] = useState(() => resolveActivityGroupOpen(groupId));
  const foldRootRef = useRef<HTMLDivElement>(null);
  const toggleOpen = () => {
    setOpen((v) => {
      const next = !v;
      __activityOpen.set(groupId, next);
      return next;
    });
  };
  useLayoutEffect(() => {
    requestFeedRowRemeasure(foldRootRef.current);
  }, [open]);

  const cards = items.filter((it) => it.kind === "card") as { kind: "card"; card: Card }[];
  const cgItems = items.filter((it) => it.kind === "codegraph_context") as { kind: "codegraph_context"; symbols: number; query: string }[];
  const checkpointItems = items.filter((it) => it.kind === "checkpoint") as { kind: "checkpoint"; id: string; label: string; trigger: string }[];
  const swarmResults = items.filter((it) => it.kind === "swarm_result") as SwarmResultItem[];
  // Recount incrementally from visible top-level cards AND nested worker rows
  // so Explored / Investigating tracks the investigation timeline the user sees.
  const nestedRows = cards.flatMap((c) => c.card.actions || []);
  const actionCount = cards.length + nestedRows.length;
  // A swarm with no run_swarm card (its pill or its result) is a step too.
  const swarmSteps = foldSwarmSteps(items);
  const stepCount = actionCount + swarmSteps.length;
  // Ignore stale ``running`` when a terminal result body is already present —
  // otherwise every Explored group force-opens on seal and spinners never die.
  const anyRunning = cards.some((c) => cardEffectivelyRunning(c.card));
  const runningCard = [...cards].reverse().find((c) => cardEffectivelyRunning(c.card))?.card;
  const runningNested = runningCard
    ? undefined
    : [...nestedRows].reverse().find((a) => a.status === "running");
  const focusCard = headlineFocusCard(
    cards.map((c) => c.card),
    runningCard,
    (card) => resolveCardCliInput(card) || "",
  );
  const runningKind = anyRunning || runningNested
    ? focusCard?.kind || runningNested?.kind || ""
    : "";
  // The live line ends with an ellipsis at its own width (.live-wheel).
  const runningGoal = shortenGoal(
    resolveCardCliInput(focusCard || {}) || runningNested?.goal || "",
    120,
  );
  const narrationMsgs = items.filter(
    (it) => it.kind === "msg" && (it as { kind: "msg"; msg: Msg }).msg.text.trim()
  ) as { kind: "msg"; msg: Msg }[];
  const thinkingItems = items.filter(
    (it) => it.kind === "thinking" && (it as { kind: "thinking"; text: string }).text.trim()
  ) as { kind: "thinking"; text: string; streaming?: boolean; id?: string; duration_ms?: number | null }[];
  const liveThinking = thinkingItems.some((t) => t.streaming);
  // Keep Investigating across gaps between tool steps (loop still open).
  // Cursor CLI often streams reasoning before any tool_call event — treat
  // live thinking + open loop as Investigating so the fold is not blank until
  // tools flush at the end of the agent subprocess.
  // A running swarm_pending is itself live investigation chrome.
  // Pause-point (awaiting_swarm / hold): seal sticky Investigating so the fold
  // shows Explored while StatusPill / busy footer own Still working….
  // Prior folds (steer-flushed leftover running / swarm cards) stay Explored.
  const durableJobRunning = cards.some(
    (c) => cardHasDurableJob(c.card) && cardEffectivelyRunning(c.card),
  );
  const investigating = activityFoldInvestigating({
    isLiveFold,
    anyRunning,
    liveThinking,
    pausePoint,
    swarmPendingRunning,
    loopOpen,
    hasFoldContent: actionCount > 0 || thinkingItems.length > 0 || swarmPendingItems.length > 0,
  });

  // A group with NO tool actions, no narration AND no reasoning (just a lone
  // CodeGraph chip from the per-step auto-injection) would render a misleading
  // "0 steps" box -- suppress it. But folded intermediate narration OR a reasoning
  // trace must still show (collapsed), so reasoning never silently vanishes from
  // the step list the way it used to.
  const telemetryItems = items.filter(isActivityTelemetry);
  if (actionCount === 0 && narrationMsgs.length === 0 && thinkingItems.length === 0 && checkpointItems.length === 0 && swarmResults.length === 0 && swarmPendingItems.length === 0 && telemetryItems.length === 0) {
    return null;
  }

  const narrationPreview = narrationMsgs.length
    ? narrationMsgs[narrationMsgs.length - 1].msg.text.trim().split("\n", 1)[0]
    : (thinkingItems.length
        ? thinkingItems[thinkingItems.length - 1].text.trim().split("\n", 1)[0]
        : "");

  // Cursor-style kind buckets ("3 files, 1 search") for Explored / Investigating.
  // The newest step takes the live verb, so a finished swarm sorts first
  // and a running one last.
  const headlineSteps = [
    ...swarmSteps.filter((step) => !step.running),
    ...cards.map((c) => ({ kind: c.card.kind || "action", target: resolveCardCliInput(c.card) })),
    ...nestedRows.map((a) => ({ kind: a.kind || "action", target: a.goal })),
    ...swarmSteps.filter((step) => step.running),
  ];
  const stepHeadline = stepCount > 0
    ? activityHeadline(headlineSteps, actionCount > 0 || swarmSteps.some((step) => step.running))
    : "Thinking";
  const liveLine = liveActivityLine({ runningKind, runningGoal, liveThinking, modelLabel });
  // The live line under the fold shows the newest step. Its row joins the
  // list only when the next step replaces it, so no step paints twice.
  const liveLineShown = investigating && actionCount > 0;
  const liveLineCard = liveLineShown && runningCard ? focusCard : undefined;
  const liveLineThinking = liveLineShown && !runningKind && liveThinking;
  // The running command lives only in the live line, so the line opens it.
  const liveLineTarget = liveLineCard ? cardCommandTarget(liveLineCard) : null;
  const liveLineOpen = liveLineTarget
    ? () => openAgentCommand(liveLineTarget.command, {
      id: liveLineTarget.id,
      output: String(liveLineCard?.result?.output || ""),
      run: false,
    })
    : undefined;
  // A running command can leave the turn and keep running (Claude Code's
  // "run in background"). The backend resolves the card id to the job.
  const liveLineBackground = liveLineTarget && liveLineCard?.running
    ? () => moveProcessToBackground(liveLineTarget.id)
    : undefined;
  const isLiveLineCard = (card: Card) =>
    liveLineCard != null && (card === liveLineCard || (Boolean(card.id) && card.id === liveLineCard.id));

  const { items: displayItems, duplicateCounts } = collapseDuplicateFailedRoutingItems(items);

  const renderInner = (it: (typeof displayItems)[number], idx: number) => {
    const dupCount = duplicateCounts[idx] || 1;
    if (it.kind === "card") {
      return (
        <ActionCard
          key={it.card.id || `card-${idx}`}
          card={it.card}
          onToggle={() => onToggleCard(it.card)}
          duplicateCount={dupCount}
          activityGroupOpen={open}
        />
      );
    }
    if (it.kind === "thinking") {
      const blockId = it.id || `${groupId}-think-${idx}`;
      return (
        <ThinkingBlock
          key={blockId}
          blockId={blockId}
          text={it.text}
          live={Boolean(it.streaming)}
          durationMs={typeof it.duration_ms === "number" ? it.duration_ms : null}
        />
      );
    }
    if (it.kind === "msg") {
      // Folded plan/progress / micro-narration stays ordinary regular text —
      // Markdown emphasis (`**Plan:**`) must not reappear as bold after expand.
      // workerStream keeps Bubble's capped live ticker (not muted <pre>).
      if (!it.msg.text || !it.msg.text.trim()) return null;
      if (it.msg.workerStream) {
        return (
          <Bubble
            key={it.msg.id || objKey(it.msg)}
            msg={it.msg}
            isIntermediate
          />
        );
      }
      return (
        <div key={it.msg.id || objKey(it.msg)} className="text-ui-12 text-muted/90 py-0.5 leading-relaxed">
          <pre className="whitespace-pre-wrap font-sans font-normal text-ui-12 leading-relaxed text-muted/90 m-0">
            {normalizePlainTextNarration(it.msg.text)}
          </pre>
        </div>
      );
    }
    if (it.kind === "codegraph_context") {
      return (
        <div key={`cg-${idx}-${it.symbols}`} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/70 select-none" title={it.query ? `CodeGraph consulted for: ${it.query}` : "CodeGraph consulted"}>
          <Share2 size={9} className="text-faint/60" />
          <span>CodeGraph consulted{it.symbols > 0 ? ` -- ${it.symbols} symbols` : ""}</span>
        </div>
      );
    }
    if (it.kind === "vault_cite") {
      return <VaultCiteChip key={`vault-${idx}-${it.route}`} it={it} fold />;
    }
    if (it.kind === "checkpoint") {
      return (
        <div
          key={`ckpt-${it.id}`}
          className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none"
          role="status"
          aria-label={`restore point created: ${it.label}`}
        >
          <History size={10} className="text-faint/70" aria-hidden />
          <span title={it.id}>Restore point · {it.label}</span>
        </div>
      );
    }
    // pending_review stays top-level in groupAgentActivity (not folded here).
    if (it.kind === "swarm_result") {
      return (
        <SwarmResultCard
          key={`swres-${it.job_id}`}
          jobId={it.job_id}
          applied={it.applied}
          files={it.files}
          summary={it.summary}
          error={it.error}
          objective={it.objective}
          cwd={it.cwd}
          heldForReview={it.held_for_review}
          analysisOk={it.analysis_ok}
          reuseStatus={it.reuse_status}
          sourceJobId={it.source_job_id}
          reuseReason={it.reuse_reason}
          invalidatedPaths={it.invalidated_paths}
          artifacts={it.artifacts}
          artifactDelivery={it.artifact_delivery}
          duplicateCount={dupCount}
        />
      );
    }
    if (it.kind === "swarm_pending") {
      return (
        <SwarmPendingPill
          key={`swarm-pending-${(it.job_ids || []).join(",")}-${idx}`}
          jobIds={it.job_ids || []}
          objective={it.objective || ""}
          status={it.status || (it.resolved ? "done" : "running")}
          hasResultCard={swarmResults.length > 0}
        />
      );
    }
    if (it.kind === "compaction") {
      // Tokens are hover, not a peer of the sentence. Hide the row entirely
      // when the strip already has tools — the fold title carries the hover.
      if (actionCount > 0 && !it.aborted) return null;
      return <CompactionReceipt key={`compact-${idx}`} it={it} fold />;
    }
    if (it.kind === "command_blocked") {
      const blocked = commandBlockedPresentation(it);
      return (
        <div key={`blocked-${idx}`} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none">
          <span>{blocked.label}{blocked.detail ? ` · ${blocked.detail}` : ""}</span>
        </div>
      );
    }
    if (it.kind === "auto_status") {
      const status = autoStatusPresentation(it.cycle, it.snapshot);
      return (
        <div key={`auto-status-${idx}`} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none font-mono">
          <span>{status.label}{status.detail ? ` · ${status.detail}` : ""}</span>
        </div>
      );
    }
    if (it.kind === "auto_halt") {
      const halt = autoHaltPresentation(it.reason, it.snapshot);
      return (
        <div key={`auto-halt-${idx}`} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none font-mono">
          <span>{halt.label} · {halt.detail}</span>
        </div>
      );
    }
    if (it.kind === "quality_gate") {
      const gate = qualityGatePresentation(it);
      return (
        <div key={`gate-${idx}`} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none font-mono" title={it.output ? it.output.slice(0, 400) : gate.label}>
          <span>{gate.label}{gate.detail ? ` · ${gate.detail}` : ""}</span>
        </div>
      );
    }
    if (it.kind === "verifying" || it.kind === "auto_verify" || it.kind === "verification") {
      const receipt = verificationReceiptPresentation(
        it.kind === "verifying"
          ? { kind: "verifying", cmd: it.cmd, auto: it.auto }
          : it.kind === "auto_verify"
            ? { kind: "auto_verify", passed: it.passed, command: it.command }
            : { kind: "verification", passed: it.passed, cmd: it.cmd },
      );
      return (
        <div key={`verify-${idx}`} className="flex items-center gap-1.5 py-0.5 text-ui-10 text-faint/80 select-none font-mono">
          <span>{receipt.label}{receipt.detail ? ` · ${receipt.detail}` : ""}</span>
        </div>
      );
    }
    return null;
  };

  // Always use the Investigating / Worked for collapsible — even for tiny
  // tool-only groups. Inline always-open rows used to burn scroll space and
  // disagreed with Cursor/Hermes (collapsed until the user opens them).

  const sealedWorkMs = (() => {
    const { durationMs, rememberMs } = resolveSealedWorkMs({
      fromItems: maxKnown(activityWorkDurationMs(items), turnSpanMs(items)),
      busyElapsedMs,
      isLiveFold,
      rememberedMs: maxKnown(__sealedWorkMs.get(groupId) ?? null, rememberedTurnMs),
      hasVisibleWork: actionCount > 0 || thinkingItems.length > 0,
    });
    if (rememberMs != null) __sealedWorkMs.set(groupId, rememberMs);
    return durationMs;
  })();

  const quietSummary = (() => {
    if (investigating) {
      // Work-fold chrome owns Exploring — never spoken-prose Working...
      return workFoldLabel({ live: true, headline: stepHeadline });
    }
    if (!isLiveFold && durableJobRunning) return "job still running";
    if (sealedTitle === "explored" && (stepCount > 0 || thinkingItems.length > 0)) {
      // A sealed fold whose swarm still runs keeps the live verb for it.
      return stepCount > 0 ? activityHeadline(headlineSteps, swarmPendingRunning) : thoughtFoldLabel({ durationMs: activityWorkDurationMs(items) });
    }
    // Sealed turn: Cursor-style Worked for {duration} — not Explored counts.
    if (actionCount > 0 || thinkingItems.length > 0 || swarmResults.length > 0 || swarmPendingItems.length > 0) {
      if (actionCount === 0 && thinkingItems.length === 0 && swarmSteps.length > 0) {
        return activityHeadline(swarmSteps, swarmPendingRunning);
      }
      return workFoldLabel({ live: false, durationMs: sealedWorkMs });
    }
    if (telemetryItems.length > 0 && actionCount === 0 && thinkingItems.length === 0) {
      const first = telemetryItems[0];
      if (first.kind === "compaction") {
        return first.aborted ? "Compaction aborted" : compactionSuccessLabel(first);
      }
      if (first.kind === "quality_gate") return qualityGatePresentation(first).label;
      if (first.kind === "auto_halt") return autoHaltPresentation(first.reason, first.snapshot).label;
      if (first.kind === "verifying" || first.kind === "auto_verify" || first.kind === "verification") {
        return verificationReceiptPresentation(
          first.kind === "verifying"
            ? { kind: "verifying", cmd: first.cmd, auto: first.auto }
            : first.kind === "auto_verify"
              ? { kind: "auto_verify", passed: first.passed, command: first.command }
              : { kind: "verification", passed: first.passed, cmd: first.cmd },
        ).label;
      }
      if (first.kind === "command_blocked") return commandBlockedPresentation(first).label;
      if (first.kind === "auto_status") return autoStatusPresentation(first.cycle, first.snapshot).label;
    }
    const preview = normalizeReasoningPreview(narrationPreview, 72);
    // Never let clean_say / Bubble "Working..." leach into fold chrome.
    if (preview && !isWorkingEllipsisFallback(preview)) return preview;
    return workFoldLabel({ live: false, durationMs: sealedWorkMs });
  })();
  const compactionHover = (() => {
    const compact = telemetryItems.find((row) => row.kind === "compaction");
    return compact && compact.kind === "compaction" ? compactionRowChrome(compact).title : "";
  })();
  const liveGoal = String(runningCard?.goal || "").trim();
  const foldTitle = [
    investigating
      ? (liveGoal && !isWorkingEllipsisFallback(liveGoal) ? liveGoal : quietSummary)
      : quietSummary,
    compactionHover,
  ]
    .filter(Boolean)
    .join(" · ");

  // No timer and no other sealed title → hide the Worked for row entirely.
  if (!investigating && !String(quietSummary || "").trim()) {
    return null;
  }

  // A sealed reasoning-only group beside prose would read "Thought" over a
  // "Thought" row. The row alone is the group. A whole-turn group keeps its
  // Worked for clock, and a live group keeps its node as cards append.
  const reasoningOnly = !investigating
    && sealedTitle === "explored"
    && thinkingItems.length > 0
    && actionCount === 0
    && narrationMsgs.length === 0
    && checkpointItems.length === 0
    && swarmResults.length === 0
    && swarmPendingItems.length === 0
    && telemetryItems.length === 0;
  if (reasoningOnly) {
    const thoughtMs = thoughtDurationMs(thinkingItems);
    const blockId = thinkingItems[0].id || `${groupId}-think-0`;
    return (
      <div className="my-0.5 w-full" ref={foldRootRef} data-testid="activity-fold">
        <ThinkingBlock
          key={blockId}
          blockId={blockId}
          text={joinThoughtFoldText(thinkingItems.map((t) => t.text))}
          live={false}
          durationMs={thoughtMs > 0 ? thoughtMs : null}
          row
        />
      </div>
    );
  }

  return (
    <div className="my-0.5 w-full" ref={foldRootRef} data-testid="activity-fold" data-worked-for={!investigating ? "1" : undefined}>
      <FoldHeader
        label={quietSummary}
        title={foldTitle}
        open={open}
        live={investigating}
        onToggle={toggleOpen}
        extras={
          <>
            {cgItems.length > 0 && (
              <span className="ml-0.5 text-ui-10 text-faint/40">+ CodeGraph</span>
            )}
            {checkpointItems.length > 0 && (
              <span className="ml-0.5 text-ui-10 text-faint/40">+ {checkpointItems.length} restore point{checkpointItems.length === 1 ? "" : "s"}</span>
            )}
          </>
        }
      />
      {open && (
        <div className="flex flex-col gap-px mt-0.5 w-full" data-testid="activity-rows">
          {partitionActivityRows(displayItems, (row) => ({
            isThinking: row.kind === "thinking",
            isTerminalSwarmPending: row.kind === "swarm_pending" && (
              (row.status || (row.resolved ? "done" : "running")) !== "running"
            ),
          })).map((row) => {
            if (row.kind === "thought") {
              const thoughts = row.items.filter(
                (it): it is Extract<ActivityItem, { kind: "thinking" }> =>
                  it.kind === "thinking" && !(liveLineThinking && it.streaming),
              );
              const first = thoughts[0];
              if (!first) return null;
              const durationMs = thoughtDurationMs(thoughts);
              return (
                <ThinkingBlock
                  key={first.id || `${groupId}-think-${row.indexes[0]}`}
                  blockId={first.id || `${groupId}-think-${row.indexes[0]}`}
                  text={joinThoughtFoldText(thoughts.map((t) => t.text))}
                  live={thoughts.some((t) => t.streaming)}
                  durationMs={durationMs > 0 ? durationMs : null}
                  row
                />
              );
            }
            if (row.kind === "swarms") {
              const foldKey = `swarm-done-fold-${row.indexes[0]}`;
              return (
                <SwarmDoneFold
                  key={foldKey}
                  foldId={`${groupId}-${foldKey}`}
                  items={row.items}
                  indexes={row.indexes}
                  renderInner={renderInner}
                />
              );
            }
            if (row.item.kind === "card" && isLiveLineCard(row.item.card)) return null;
            return renderInner(row.item, row.index);
          })}
        </div>
      )}
      {liveLineShown ? (
        <LiveActivityLine text={liveLine.text} timed={liveLine.modelWait} onOpen={liveLineOpen} onBackground={liveLineBackground} />
      ) : null}
      {/* A closed live fold still shows the workers of its running swarm. */}
      {investigating && !open
        ? runningSwarmKeys.map((key) => <SwarmWorkerRows key={key} swarmKey={key} running />)
        : null}
    </div>
  );
}

/** The verb of fold chrome paints brighter than its counts or duration. */
function splitFoldLabel(label: string): [string, string] {
  const text = String(label || "").trim();
  const lead = /^(Worked for|Exploring|Explored|Editing|Edited|Running|Ran|Thought)\s+/.exec(text);
  return lead ? [lead[1], text.slice(lead[0].length)] : [text, ""];
}

/**
 * One-line fold chrome (Cursor): "Explored 3 files, 1 search" with the verb
 * brighter than the counts, and the chevron after the text, shown on hover
 * or while open. A live label shimmers.
 */
function FoldHeader({
  label,
  title,
  open,
  live,
  onToggle,
  extras,
}: {
  label: string;
  title?: string;
  open: boolean;
  live: boolean;
  onToggle: () => void;
  extras?: ReactNode;
}) {
  const [lead, rest] = splitFoldLabel(label);
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      className="transcript-fold-chrome group/fold flex items-center gap-1 py-0.5 text-ui-12 font-sans font-normal text-left w-fit max-w-full min-w-0 select-none bg-transparent border-0 p-0 cursor-pointer"
    >
      <span className="truncate normal-case" title={title || label}>
        <span className={live ? "fold-shimmer text-muted" : "text-muted/90 group-hover/fold:text-txt/90 transition-colors"}>{lead}</span>
        {rest ? <span className="text-faint/60 group-hover/fold:text-faint/80 transition-colors"> {rest}</span> : null}
      </span>
      {extras}
      <ChevronDown
        size={11}
        aria-hidden
        className={`shrink-0 text-faint/55 transition ${open ? "opacity-100" : "-rotate-90 opacity-0 group-hover/fold:opacity-100"}`}
      />
    </button>
  );
}

/**
 * The live status line under an Exploring fold. A new line rolls in from
 * below while the old one rolls up and out (the wheel), and the live text
 * shimmers. Reduced motion shows the swap without movement (index.css).
 */
function LiveActivityLine({ text, timed = false, onOpen, onBackground }: {
  text: string;
  timed?: boolean;
  onOpen?: () => void;
  onBackground?: () => Promise<unknown>;
}) {
  const [moving, setMoving] = useState(false);
  const [lines, setLines] = useState<{ current: string; previous: string | null; turn: number; swapping: boolean; since: number }>(
    () => ({ current: text, previous: null, turn: 0, swapping: false, since: Date.now() }),
  );
  const elapsed = useLineElapsed(timed, lines.since);
  if (lines.current !== text) {
    // An unfocused window pauses every animation (html.app-idle in index.css).
    // A swap paused at its first frame sits below the box at opacity 0, so
    // the live line looked empty. Unfocused, swap at once without motion.
    const animate = !document.documentElement.classList.contains("app-idle");
    setLines({ current: text, previous: animate ? lines.current : null, turn: lines.turn + 1, swapping: animate, since: Date.now() });
  }
  useEffect(() => {
    if (!lines.swapping) return;
    // Drop the swap classes when the swap ends, so a swap the idle pause
    // froze halfway still settles visible, and refocus does not replay it.
    const id = window.setTimeout(() => {
      setLines((cur) => (cur.turn === lines.turn ? { ...cur, previous: null, swapping: false } : cur));
    }, WHEEL_SWAP_MS);
    return () => window.clearTimeout(id);
  }, [lines.turn, lines.swapping]);
  const wheel = (
    <div className={`live-wheel text-ui-12 font-sans${onBackground ? " flex-1 min-w-0" : ""}`} data-testid="live-activity-line" role="status" aria-live="polite">
      {lines.previous != null ? (
        <span key={`out-${lines.turn}`} className="live-wheel-out text-faint/70" aria-hidden>
          {lines.previous}
        </span>
      ) : null}
      <span key={`in-${lines.turn}`} className={`fold-shimmer text-faint/80 ${lines.swapping ? "live-wheel-in" : ""}`} title={lines.current}>
        {onOpen ? (
          <button
            type="button"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              onOpen();
            }}
            title="Reveal running command"
            className="max-w-full truncate bg-transparent border-0 p-0 text-left text-inherit cursor-pointer hover:underline underline-offset-2"
          >
            {lines.current}
          </button>
        ) : lines.current}
        {elapsed ? <span className="tabular-nums" data-testid="live-activity-elapsed"> · {elapsed}</span> : null}
      </span>
    </div>
  );
  if (!onBackground) return wheel;
  return (
    <div className="flex items-center">
      {wheel}
      <button
        type="button"
        disabled={moving}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setMoving(true);
          onBackground().catch(() => undefined).finally(() => setMoving(false));
        }}
        title="Keep this command running and let the pilot continue"
        className="ml-2 shrink-0 bg-transparent border-0 p-0 text-ui-10.5 text-faint underline-offset-2 hover:text-muted hover:underline disabled:opacity-40 disabled:cursor-default focus:outline-none focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        data-testid="live-activity-background"
      >
        {moving ? "Moving..." : "Run in background"}
      </button>
    </div>
  );
}

/**
 * Seconds a model wait line has shown, as "4s". The clock starts when the
 * line text changes, so each wait counts from its own start.
 */
function useLineElapsed(timed: boolean, since: number): string {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!timed) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [timed, since]);
  if (!timed) return "";
  const ms = now - since;
  return ms >= 1000 ? formatBusyElapsed(ms) : "";
}

/** A write command's Run button waits this long for its confirm click. */
const RUN_CONFIRM_MS = 4000;

/** Drop the outgoing line just after the 200ms base swap in index.css ends. */
const WHEEL_SWAP_MS = 220;

/**
 * A finished turn's Worked for fold. Everything the turn did except its final
 * answer sits here in stream order: said prose and Explored groups.
 */
function TurnWorkFold({
  foldId,
  rows,
  endTs,
  rememberedMs,
  renderRow,
}: {
  foldId: string;
  rows: TurnWorkRow[];
  endTs?: number;
  rememberedMs: number | null;
  renderRow: (row: TurnWorkRow, index: number) => ReactNode;
}) {
  const [open, setOpen] = useState(() => resolveActivityGroupOpen(foldId));
  const rootRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    requestFeedRowRemeasure(rootRef.current);
  }, [open]);
  const items = rows.flatMap((row) => (row.kind === "activity_group" ? row.items : []));
  const fromItems = maxKnown(activityWorkDurationMs(items), turnSpanMs(items, endTs));
  const durationMs = maxKnown(fromItems, rememberedMs) ?? 1000;
  return (
    <div className="my-0.5 w-full" ref={rootRef} data-testid="turn-work-fold" data-worked-for="1">
      <FoldHeader
        label={workedForLabel(durationMs)}
        open={open}
        live={false}
        onToggle={() => {
          setOpen((v) => {
            const next = !v;
            __activityOpen.set(foldId, next);
            return next;
          });
        }}
      />
      {open && (
        <div className="flex flex-col gap-1 mt-1 w-full">
          {rows.map((row, k) => renderRow(row, k))}
        </div>
      )}
    </div>
  );
}


/** Collapsed swarm-lifecycle receipts. Expand shows one SwarmPendingPill per job. */
function SwarmDoneFold({
  foldId,
  items,
  indexes,
  renderInner,
}: {
  foldId: string;
  items: ActivityItem[];
  indexes: number[];
  renderInner: (it: ActivityItem, idx: number) => ReactNode;
}) {
  const [open, setOpen] = useState(() => {
    if (__swarmDoneFoldOpen.has(foldId)) return Boolean(__swarmDoneFoldOpen.get(foldId));
    return false;
  });
  const rootRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    requestFeedRowRemeasure(rootRef.current);
  }, [open]);

  const pendings = items.filter(
    (it): it is SwarmPendingItem => it.kind === "swarm_pending",
  );
  const statuses = pendings.map((it) => it.status || (it.resolved ? "done" : "running"));
  const outcome: "done" | "failed" | "partial" = statuses.every((s) => s === "failed")
    ? "failed"
    : statuses.every((s) => s === "done" || s === "ended")
      ? "done"
      : "partial";
  const label = swarmDoneFoldLabel(pendings.length, outcome);

  return (
    <div className="flex flex-col w-full py-0.5 min-w-0" ref={rootRef} data-testid="swarm-done-fold">
      <button
        type="button"
        onClick={() => {
          setOpen((v) => {
            const next = !v;
            __swarmDoneFoldOpen.set(foldId, next);
            return next;
          });
        }}
        aria-expanded={open}
        className="transcript-fold-chrome flex items-center gap-1.5 text-faint/65 hover:text-muted/90 transition font-sans font-normal text-ui-12 text-left w-full min-w-0 select-none"
        title={open ? "Collapse swarm receipts" : "Expand swarm receipts"}
      >
        {open ? <ChevronDown size={11} className="text-faint/55 shrink-0" /> : <ChevronRight size={11} className="text-faint/55 shrink-0" />}
        <span className="shrink-0">{label}</span>
      </button>
      {open && (
        <div className="mt-0.5 pl-2.5 ml-1 border-l border-edge/40 flex flex-col gap-0.5 w-full min-w-0">
          {items.map((it, i) => renderInner(it, indexes[i] ?? i))}
        </div>
      )}
    </div>
  );
}


/**
 * Quiet collapsed-reasoning preview: first line only, strip markdown emphasis
 * markers so `**Plan**` / `*italic*` never leak into the Cursor-like row.
 */
export function normalizeReasoningPreview(text: string, maxLen = 160): string {
  const first = String(text || "").trim().split("\n", 1)[0] || "";
  // Strip Markdown chrome for collapsed previews — keep ordinary * math/globs
  // (2*3*4, a*b*c) and snake_case identifiers intact. Also collapse Codex
  // `title****title` bold-glue so two headlines never leak literal asterisks.
  const cleaned = first
    .replace(/!\[([^\]]*)\]\([^)]+\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/~~([^~]+)~~/g, "$1")
    // Left-flanking single *emphasis* only (space/start before opener).
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1$2")
    .replace(/\*\*|__/g, "")
    .replace(/^#{1,6}\s+/, "")
    .replace(/\s+/g, " ")
    .trim();
  if (cleaned.length <= maxLen) return cleaned;
  return cleaned.slice(0, maxLen).trimEnd();
}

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

function ThinkingBlock({
  text,
  live: liveProp,
  blockId,
  durationMs: durationMsProp,
  row: rowProp,
}: {
  text: string;
  live?: boolean;
  blockId: string;
  durationMs?: number | null;
  /** Flat row inside an activity fold: "Thought 3s", no preview. */
  row?: boolean;
}) {
  const row = rowProp ?? false;
  const live = liveProp ?? false;
  const durationMs = durationMsProp ?? null;
  // Cursor/Hermes-style compression: reasoning stays a single header line
  // by default (faint first-line preview). Expand is user-driven and sticky;
  // live streaming must not auto-open the body. Expanded bodies strip Markdown
  // chrome (no strong/headings for **Plan:**) then autolink paths/URLs so
  // clicks open the right surface. Inner scroll stick-to-bottom follows new
  // tokens only while the user stays pinned near the bottom of an expanded box.
  const [expanded, setExpanded] = useState(() => resolveThinkingExpanded(blockId));
  const bodyRef = useRef<HTMLDivElement>(null);
  const thoughtRootRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    requestFeedRowRemeasure(thoughtRootRef.current);
  }, [expanded]);
  const pinnedInnerRef = useRef(true);
  const innerReleasedByGestureRef = useRef(false);
  const prevInnerScrollTopRef = useRef<number | null>(null);

  const notifyOuterFeedUnpin = useCallback(() => {
    bodyRef.current?.dispatchEvent(
      new CustomEvent(FEED_UNPIN_BUBBLE_EVENT, { bubbles: true }),
    );
  }, []);

  const syncInnerPinFromScroll = useCallback(() => {
    const el = bodyRef.current;
    if (!el) return;
    const wasPinned = pinnedInnerRef.current;
    const next = nextFeedPinState({
      wasPinned,
      releasedByGesture: innerReleasedByGestureRef.current,
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
      prevScrollTop: prevInnerScrollTopRef.current,
      settling: false,
      repinPx: THINKING_INNER_PIN_THRESHOLD_PX,
    });
    if (wasPinned && !next.pinned) {
      notifyOuterFeedUnpin();
    }
    pinnedInnerRef.current = next.pinned;
    innerReleasedByGestureRef.current = next.releasedByGesture;
    prevInnerScrollTopRef.current = el.scrollTop;
  }, [notifyOuterFeedUnpin]);

  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el || !expanded || !live) return;
    if (pinnedInnerRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [text, expanded, live]);

  if (!text || !text.trim()) {
    return null;
  }

  const previewRaw = normalizeReasoningPreview(text);
  // Spoken-prose Working... must never appear as Thought chrome or preview.
  const preview = isWorkingEllipsisFallback(previewRaw) ? "" : previewRaw;
  const foldLabel = thoughtFoldLabel({ live, durationMs });

  return (
    <div className="flex flex-col w-full py-0.5 min-w-0" ref={thoughtRootRef} data-testid="thought-fold">
      <button
        type="button"
        onClick={() => {
          setExpanded((v) => {
            const next = !v;
            __thinkingExpanded.set(blockId, next);
            return next;
          });
        }}
        className={row
          ? "transcript-fold-chrome group/thought flex items-center gap-1 text-faint/75 hover:text-muted transition font-sans font-normal text-ui-12 text-left w-fit max-w-full min-w-0 select-none bg-transparent border-0 p-0 cursor-pointer"
          : "transcript-fold-chrome flex items-center gap-1.5 text-faint/65 hover:text-muted/90 transition font-sans font-normal text-ui-12 text-left w-full min-w-0 select-none"}
        aria-expanded={expanded}
        title={expanded ? "Collapse reasoning" : "Expand reasoning"}
      >
        {row ? (
          <>
            <span className={`shrink-0 ${live ? "fold-shimmer" : ""}`}>{foldLabel}</span>
            <ChevronRight
              size={11}
              aria-hidden
              className={`shrink-0 text-faint/50 transition ${expanded ? "rotate-90 opacity-100" : "opacity-0 group-hover/thought:opacity-100"}`}
            />
          </>
        ) : (
          <>
            {expanded ? <ChevronDown size={11} className="text-faint/55 shrink-0" /> : <ChevronRight size={11} className="text-faint/55 shrink-0" />}
            <span className="shrink-0">{foldLabel}</span>
            {!expanded && preview ? (
              <span className="ml-0.5 truncate text-faint/50">{preview}</span>
            ) : null}
          </>
        )}
      </button>
      {expanded && (
        <div
          ref={bodyRef}
          onScroll={syncInnerPinFromScroll}
          onWheel={(e) => {
            // Keep wheel deltas inside this capped pane so the outer transcript
            // does not steal scroll while the user reads a long live thought.
            const el = bodyRef.current;
            if (!el) return;
            const atTop = el.scrollTop <= 0;
            const atBottom =
              el.scrollHeight - el.scrollTop - el.clientHeight <= 1;
            if (shouldStopNestedWheelBubble(e.deltaY, atTop, atBottom)) {
              e.stopPropagation();
            }
            if (shouldUnpinInnerOnWheel(e.deltaY)) {
              innerReleasedByGestureRef.current = true;
              if (pinnedInnerRef.current) {
                pinnedInnerRef.current = false;
                notifyOuterFeedUnpin();
              }
            }
          }}
          className="mt-0.5 pl-2.5 ml-1 border-l-2 border-edge/40 overflow-y-auto overscroll-contain text-faint/85 text-ui-11 leading-[1.65] max-w-[92%] max-h-[34dvh] [&_p]:my-1 [&_p]:text-ui-11 [&_p]:leading-[1.65] [&_p]:text-faint/85"
        >
          <Markdown text={normalizePlainTextNarration(text)} />
        </div>
      )}
    </div>
  );
}

// Recursively pull the raw text out of a React node tree. react-markdown hands
// a fenced block's `children` as an ARRAY of nodes (one per line/segment) once
// it spans multiple lines, so String(children) stringifies the array and emits
// ",[object Object]," garbage. Walk the tree and concatenate real text instead
// so multi-line copies (e.g. shell command blocks) come out verbatim.
function nodeToText(node: any): string {
  if (node == null || node === false) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(nodeToText).join("");
  if (typeof node === "object" && node.props) return nodeToText(node.props.children);
  return "";
}

function lookupLiveCommand(command: string, indexVersion: number) {
  // indexVersion is the useSyncExternalStore snapshot. Naming it here keeps
  // React Compiler from treating the module-Map lookup as a pure function of
  // `command` alone (first paint is always miss; cards register in useEffect).
  return indexVersion >= 0 ? lookupAgentCommandSession(command) : null;
}

function FencedCodeBlock({ className, children, ...props }: any) {
  const commandIndexVersion = useCommandIndexVersion();
  const [copied, setCopied] = useState(false);
  const codeText = nodeToText(children).replace(/\n$/, "");
  const lines = codeText.split("\n");
  const pathLines = lines.filter((ln) => pathTokenInCodeLine(ln)).length;
  // Directory trees / file lists: make paths open in the editor on click.
  const clickableTree = pathLines >= 2 || (lines.length <= 4 && pathLines >= 1);
  const liveCommand = !clickableTree && lines.length === 1
    ? lookupLiveCommand(codeText, commandIndexVersion)
    : null;

  const handleCopy = () => copyText(codeText, () => {
    setCopied(true);
    setTimeout(() => setCopied(false), 1200);
  });

  const revealLiveCommand = (e: React.MouseEvent) => {
    if (!liveCommand) return;
    e.preventDefault();
    e.stopPropagation();
    openAgentCommand(liveCommand.command, {
      id: liveCommand.id,
      output: liveCommand.output,
      run: false,
    });
  };

  return (
    <div className="relative group/code my-2">
      {liveCommand ? (
        <button
          type="button"
          onClick={revealLiveCommand}
          title="Reveal running command"
          className={`${className || ""} block w-full text-left bg-panel/80 border border-accent/20 rounded-md p-3 pr-10 overflow-x-auto font-mono text-[0.719rem] leading-[1.55] text-accent/90 hover:underline underline-offset-2 cursor-pointer m-0 whitespace-pre`}
        >
          {children}
        </button>
      ) : clickableTree ? (
        <pre
          className={`${className || ""} block bg-panel/80 border border-accent/20 rounded-md p-3 pr-10 overflow-x-auto font-mono text-[0.719rem] leading-[1.55] text-txt/90 m-0 whitespace-pre`}
          {...props}
        >
          {lines.map((line, i) => {
            const tok = pathTokenInCodeLine(line);
            if (!tok) {
              return <span key={i}>{line}{i < lines.length - 1 ? "\n" : ""}</span>;
            }
            return (
              <span key={i}>
                {tok.before}
                <button
                  type="button"
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    openAgentFile(tok.path);
                  }}
                  title={`Open ${tok.path}`}
                  className="text-accent/90 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0 font-inherit"
                >
                  {tok.path}
                </button>
                {tok.after}
                {i < lines.length - 1 ? "\n" : ""}
              </span>
            );
          })}
        </pre>
      ) : (
        <code className={`${className || ""} block bg-panel/80 border border-accent/20 rounded-md p-3 pr-10 overflow-x-auto font-mono text-[0.719rem] leading-[1.55] text-txt/90 whitespace-pre`} {...props}>
          {children}
        </code>
      )}
      <button
        onClick={handleCopy}
        data-quote="skip"
        className="absolute right-2 top-2 p-1 rounded bg-panel2/80 hover:bg-panel2 text-faint hover:text-muted border border-edge opacity-0 group-hover/code:opacity-100 focus-visible:opacity-100 transition-opacity"
        title="Copy code"
        aria-label="Copy code"
      >
        {copied ? <Check size={12} className="text-good" /> : <Copy size={12} />}
      </button>
    </div>
  );
}

function useCommandIndexVersion(): number {
  return useSyncExternalStore(
    subscribeAgentCommandIndex,
    getAgentCommandIndexVersion,
    getAgentCommandIndexVersion,
  );
}

// Route a clicked markdown link to the right surface instead of a raw
// new-window navigation: http(s) opens an in-app Browser tab, a file-ish path
// opens in the editor, and everything else is blocked (no javascript: in Electron).
function MarkdownLink({ href, children }: any) {
  const openSwarmJob = useOpenSwarmJob();
  const kind = classifyTranscriptHref(href || "");
  if (kind === "none") {
    return <span>{children}</span>;
  }
  const open = (event: React.MouseEvent) => {
    if (looksLikeJobId(href)) { event.preventDefault(); event.stopPropagation(); openSwarmJob(href); }
    else openAgentLink(href, event);
  };
  return (
    <a
      href={href}
      onClick={open}
      onAuxClick={(e) => { if (e.button === 1) open(e); }}
      title={href}
      className="text-accent/90 no-underline hover:underline underline-offset-2 decoration-accent/40 cursor-pointer break-words"
    >
      {children}
    </a>
  );
}

function MarkdownCode({ className, children, ...props }: any) {
  // Only code reads the command index; subscribing here (not at the tree
  // root) keeps a new command from remounting every bubble on screen.
  const commandIndexVersion = useCommandIndexVersion();
  const isInline = !className;
  if (isInline) {
    const raw = nodeToText(children).trim();
    if (looksLikePathInlineCode(raw)) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            openAgentFile(raw);
          }}
          title={`Open ${raw}`}
          data-quote="code"
          className="bg-accent/[0.08] px-1 py-[1px] rounded text-[0.9em] font-mono text-accent/90 hover:underline underline-offset-2 cursor-pointer"
        >
          {children}
        </button>
      );
    }
    if (isExternalUrl(raw)) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            openAgentUrl(raw);
          }}
          title="Open in browser"
          data-quote="code"
          className="bg-accent/[0.08] px-1 py-[1px] rounded text-[0.9em] font-mono text-accent/90 hover:underline underline-offset-2 cursor-pointer"
        >
          {children}
        </button>
      );
    }
    const liveCommand = lookupLiveCommand(raw, commandIndexVersion);
    if (liveCommand) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            openAgentCommand(liveCommand.command, {
              id: liveCommand.id,
              output: liveCommand.output,
              run: false,
            });
          }}
          title="Reveal running command"
          data-quote="code"
          className="bg-accent/[0.08] px-1 py-[1px] rounded text-[0.9em] font-mono text-accent/90 hover:underline underline-offset-2 cursor-pointer"
        >
          {children}
        </button>
      );
    }
    return (
      <code className="bg-panel2/60 px-1 py-[1px] rounded text-[0.9em] font-mono text-txt/90" {...props}>
        {children}
      </code>
    );
  }
  return (
    <FencedCodeBlock
      className={className}
      {...props}
    >
      {children}
    </FencedCodeBlock>
  );
}

// Module scope on purpose: react-markdown uses these as element types, so a
// per-render object would remount the whole tree whenever the bubble re-renders.
const MARKDOWN_COMPONENTS = {
  h1: ({ children }: any) => <h1 className="text-sm font-semibold text-txt mt-3 mb-1.5 border-b border-edge pb-0.5">{children}</h1>,
  h2: ({ children }: any) => <h2 className="text-[0.8125rem] font-semibold text-txt mt-3 mb-1.5">{children}</h2>,
  h3: ({ children }: any) => <h3 className="text-[0.75rem] font-semibold text-muted mt-2 mb-1">{children}</h3>,
  p: ({ children }: any) => <p className="font-normal text-[0.8125rem] leading-[1.7] my-2 first:mt-0 last:mb-0">{children}</p>,
  strong: ({ children }: any) => <strong className="font-semibold text-txt">{children}</strong>,
  em: ({ children }: any) => <em className="italic text-txt/90">{children}</em>,
  ul: ({ children }: any) => <ul className="list-disc pl-4 my-2 space-y-1 text-txt/90 font-normal">{children}</ul>,
  ol: ({ children }: any) => <ol className="list-decimal pl-4 my-2 space-y-1 text-txt/90 font-normal">{children}</ol>,
  li: ({ children }: any) => <li className="font-normal text-[0.8125rem] leading-[1.65]">{children}</li>,
  blockquote: ({ children }: any) => (
    <blockquote className="border-l-2 border-edge pl-2.5 my-2 text-muted italic bg-panel2/30 rounded-r-sm py-1">
      {children}
    </blockquote>
  ),
  a: MarkdownLink,
  img: ({ src, alt }: any) => (
    <img
      src={src}
      alt={alt || ""}
      loading="lazy"
      onClick={() => { if (src) openAgentImage(src); }}
      className="max-w-full h-auto rounded-md border border-edge/40 my-2 cursor-zoom-in"
    />
  ),
  table: ({ children }: any) => (
    <div className="overflow-x-auto my-1.5 border border-edge rounded bg-panel/40">
      <table className="min-w-full text-left text-[0.719rem] border-collapse">{children}</table>
    </div>
  ),
  thead: ({ children }: any) => (
    <thead className="bg-panel2/80 border-b border-edge font-semibold text-muted">{children}</thead>
  ),
  tbody: ({ children }: any) => (
    <tbody className="divide-y divide-edge/40">{children}</tbody>
  ),
  tr: ({ children }: any) => (
    <tr className="hover:bg-panel2/20 odd:bg-transparent even:bg-panel2/10">{children}</tr>
  ),
  th: ({ children }: any) => (
    <th className="px-2 py-1 border-r border-edge/30 last:border-r-0 font-semibold">{children}</th>
  ),
  td: ({ children }: any) => (
    <td className="px-2 py-1 border-r border-edge/30 last:border-r-0 text-txt/90">{children}</td>
  ),
  hr: () => <hr className="border-edge/60 my-2" />,
  code: MarkdownCode,
  pre: ({ children }: any) => <div className="my-1" data-quote="code-block">{children}</div>
};

const REMARK_PLUGINS = [remarkGfm];
const REHYPE_PLUGINS = [rehypeHighlight];
const REHYPE_PLUGINS_CARET = [rehypeHighlight, rehypeStreamCaret];

const markdownUrlTransform = (url: string, key: string, node: { tagName: string }) => (
  key === "href" && node.tagName === "a" && /^file:/i.test(url) && parseFileHref(url)
    ? fileMarkdownHref(url)
    : defaultUrlTransform(url)
);

// Pretty tree only. Streaming passes finished blocks here one at a time.
// `caret` marks the block still streaming: the caret goes inside its last text.
const PrettyMarkdown = memo(function PrettyMarkdown({ text, caret = false }: { text: string; caret?: boolean }) {
  return (
    <ReactMarkdown
      urlTransform={markdownUrlTransform}
      remarkPlugins={REMARK_PLUGINS}
      rehypePlugins={caret ? REHYPE_PLUGINS_CARET : REHYPE_PLUGINS}
      components={MARKDOWN_COMPONENTS}
    >
      {autolinkAgentText(text || "")}
    </ReactMarkdown>
  );
});

// Streaming and sealed text render the same per-block tree, so sealing only
// drops the caret: no remount, no re-highlight, no reflow at assistant_done.
// Finished top-level blocks are memo hits frame to frame; only the block still
// growing re-parses (one tree over the whole text re-highlighted every earlier
// code block on every token, O(n^2) over an answer).
function BlockMarkdown({ text, streaming }: { text: string; streaming: boolean }) {
  const buf = streaming
    ? splitStreamingMarkdown(text || "")
    : { flushed: text || "", hold: "", open: null };
  const caret = streaming ? <span className={STREAM_CARET_CLASS} aria-hidden="true" /> : null;
  const blocks = splitMarkdownBlocks(buf.flushed);
  // The caret always rides inside the last text, never beside a block.
  const caretInBlocks = streaming && !buf.open && !buf.hold && blocks.length > 0;
  const pretty = blocks.map((block, i) => (
    <PrettyMarkdown key={i} text={block} caret={caretInBlocks && i === blocks.length - 1} />
  ));
  // Never paint flushed-as-markdown plus a sibling lag <span>. That remounts
  // the trailing sentence as <p> then <span> then <p> again — the blink.
  if (buf.open) {
    return (
      <>
        {pretty}
        <pre
          data-md-pending
          data-lang={buf.open.lang || undefined}
          className="block bg-panel/80 border border-accent/20 rounded-md p-3 overflow-x-auto font-mono text-[0.719rem] leading-[1.55] text-txt/90 my-2 whitespace-pre"
        >
          {buf.open.body + buf.hold}
          {caret}
        </pre>
      </>
    );
  }
  return (
    <>
      {pretty}
      {buf.hold ? (
        <span data-md-hold className="font-mono">{buf.hold}{caret}</span>
      ) : null}
      {blocks.length === 0 && !buf.hold ? caret : null}
    </>
  );
}

// Memoized so a streaming bubble only re-parses when the text actually changes.
// The typewriter re-renders the parent every animation frame; without this the
// full remark/rehype pipeline would run each frame even when no character was
// added. Restores formatted-while-streaming without the old ~40% CPU cost.
export const Markdown = memo(function Markdown({
  text,
  streaming: streamingProp,
}: {
  text: string;
  streaming?: boolean;
}) {
  return <BlockMarkdown text={text} streaming={streamingProp ?? false} />;
});

function useProseClamp(text: string, clampPx: number) {
  const [expanded, setExpanded] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setOverflowing(el.scrollHeight > clampPx + 4);
  }, [text, clampPx]);
  return {
    ref,
    overflowing,
    expanded,
    collapsed: overflowing && !expanded,
    toggle: () => setExpanded((open) => !open),
  };
}

/**
 * Pasted prose past TRANSCRIPT_USER_CLAMP_PX fades and offers Show more.
 * Each quote block folds by itself, so a long quote does not hide its reply.
 * A reply sits directly below its quote. `literal` says which lines are quotes.
 */
function ClampedProse({
  text,
  literal,
  fadeClassName,
}: {
  text: string;
  literal?: string;
  fadeClassName: string;
}) {
  return quoteSegments(literal ?? text, text).map((segment, index) => (
    <ClampedSegment key={index} segment={segment} first={index === 0} fadeClassName={fadeClassName} />
  ));
}

/** The space above a part: a new quote or the composer text starts a new unit. */
function segmentSpace(kind: QuoteSegment["kind"], first: boolean): string | undefined {
  switch (kind) {
    case "quote":
      return first ? "mt-1.5 mb-1" : "mt-3 mb-1";
    case "reply":
      return undefined;
    case "text":
      return first ? undefined : "mt-3";
    default: {
      const _exhaustive: never = kind;
      return _exhaustive;
    }
  }
}

function ClampedSegment({
  segment,
  first,
  fadeClassName,
}: {
  segment: QuoteSegment;
  first: boolean;
  fadeClassName: string;
}) {
  const quote = segment.kind === "quote";
  const clampPx = quote ? TRANSCRIPT_QUOTE_CLAMP_PX : TRANSCRIPT_USER_CLAMP_PX;
  const clamp = useProseClamp(segment.text, clampPx);
  return (
    <div
      data-testid="transcript-clamp"
      data-collapsed={clamp.collapsed ? "1" : "0"}
      data-part={segment.kind}
      className={segmentSpace(segment.kind, first)}
    >
      <div className="relative">
        <div
          ref={clamp.ref}
          data-testid="transcript-clamp-body"
          className="overflow-hidden whitespace-pre-wrap break-words"
          style={clamp.collapsed ? { maxHeight: clampPx } : undefined}
        >
          {quote ? (
            // The text of a quote is Markdown of the message it came from.
            <blockquote
              data-testid="message-quote"
              className="whitespace-normal border-l-2 border-edge2 pl-2.5 text-muted"
            >
              <Markdown text={segment.text} streaming={false} />
            </blockquote>
          ) : segment.text}
        </div>
        {clamp.collapsed ? (
          <div className={`pointer-events-none absolute inset-x-0 bottom-0 h-8 bg-gradient-to-t to-transparent ${fadeClassName}`} />
        ) : null}
      </div>
      {clamp.overflowing ? (
        <button
          type="button"
          onClick={clamp.toggle}
          className="mt-1 flex items-center gap-0.5 text-ui-11 text-muted/90 hover:text-txt transition-colors select-none"
        >
          {clamp.expanded
            ? (<><ChevronUp size={12} /> Show less</>)
            : (<><ChevronDown size={12} /> Show more</>)}
        </button>
      ) : null}
    </div>
  );
}

/** Tag under a mid-turn user message: why it is not a new turn. */
function steerTagLabel(mode: SteerItem["mode"]): string {
  return mode === "interrupt" ? "stopped the turn and sent" : "sent while working";
}

function SteerNote({
  item,
  onImageClick,
}: {
  item: SteerItem;
  onImageClick?: (url: string) => void;
}) {
  // A steer is a user message sent mid-turn: same bubble as a user message,
  // with a small tag. The tag is generated content, so it stays out of
  // copied text.
  return (
    <div className="flex flex-col items-end gap-0.5 my-1 w-full">
      <div
        data-testid="steer-note"
        data-mode={item.mode === "interrupt" ? "interrupt" : "steer"}
        className="transcript-msg-body select-text font-normal rounded-xl px-3 py-1 min-w-0 max-w-[85%] text-ui-13 leading-relaxed whitespace-pre-wrap break-words border bg-accent2 text-txt border-edge/30"
      >
        <ClampedProse text={item.text} literal={item.literal} fadeClassName="from-accent2" />
        <MessageAttachments images={item.images} documents={item.documents} onImageClick={onImageClick} />
      </div>
      <span
        data-testid="steer-tag"
        data-label={steerTagLabel(item.mode)}
        className="px-1 text-ui-10 text-faint select-none before:content-[attr(data-label)]"
      />
    </div>
  );
}

function MessageAttachments({
  images,
  documents,
  onImageClick,
}: {
  images?: Msg["images"];
  documents?: Msg["documents"];
  onImageClick?: (url: string) => void;
}) {
  if (!images?.length && !documents?.length) return null;
  return (
    <div data-testid="message-attachments" className="flex flex-wrap items-center gap-2 mt-2 select-none">
      {images?.map((img, idx) => (
        <TranscriptImage
          key={`${img.path || img.name}-${idx}`}
          path={img.path}
          name={img.name}
          previewUrl={img.previewUrl}
          onImageClick={onImageClick}
        />
      ))}
      {documents?.map((doc, idx) => (
        <span
          key={`${doc.name}-${idx}`}
          data-testid="message-document"
          title={doc.name}
          className="inline-flex items-center gap-1 max-w-[16rem] rounded-md border border-edge bg-panel px-2 py-1 text-ui-11 font-sans text-muted"
        >
          <FileText size={12} className="shrink-0" />
          <span className="truncate">{doc.name}</span>
        </span>
      ))}
    </div>
  );
}

/** A pilot error whose fix is in Settings > Accounts gets a button to go there. */
export function accountsErrorLink(text: string): boolean {
  return text.startsWith("[error]") && text.includes("Settings > Accounts");
}

function Bubble({
  msg,
  showLabel,
  isIntermediate,
  onExecutePlan,
  onEdit,
  isEditing,
  onRegenerate,
  onImageClick
}: {
  msg: Msg;
  showLabel?: boolean;
  isIntermediate?: boolean;
  onExecutePlan?: (text: string) => void;
  onEdit?: () => void;
  isEditing?: boolean;
  onRegenerate?: () => void;
  onImageClick?: (url: string) => void;
}) {
  const [executed, setExecuted] = useState(false);
  const [copied, setCopied] = useState(false);
  const isUser = msg.role === "user";
  const displayedText = isUser ? msg.text : cleanAssistantText(msg.text);

  // Keep the ephemeral worker-stream window pinned to its latest tokens so it
  // reads as a live ticker rather than scrolling the whole page.
  const workerScrollRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (msg.workerStream && workerScrollRef.current) {
      workerScrollRef.current.scrollTop = workerScrollRef.current.scrollHeight;
    }
  }, [displayedText, msg.workerStream]);

  const handleCopy = () => copyText(displayedText, () => {
    setCopied(true);
    setTimeout(() => setCopied(false), 1200);
  });

  // A swarm worker's live token stream: a compact, height-capped, auto-scrolling
  // preview (fades older lines at the top) instead of an unbounded bubble. It is
  // ephemeral -- the finalizers drop it once the swarm's artifacts land.
  if (!isUser && msg.workerStream) {
    if (!displayedText.trim()) return null;
    return (
      <div className="flex flex-col items-start gap-0.5 my-1 w-full">
        <span className="flex items-center gap-1.5 text-ui-10 uppercase tracking-wider text-faint px-0.5 select-none font-mono">
          <Loader2 size={10} className="animate-spin text-faint/70" /> worker streaming
        </span>
        <div
          ref={workerScrollRef}
          className="w-full max-w-[95%] max-h-[7.5rem] overflow-y-auto overscroll-contain pl-2.5 border-l-2 border-edge/40 text-ui-10.5 leading-[1.7] text-faint/70 whitespace-pre-wrap font-mono"
          style={{
            maskImage: "linear-gradient(to bottom, transparent 0%, black 24%, black 100%)",
            WebkitMaskImage: "linear-gradient(to bottom, transparent 0%, black 24%, black 100%)",
          }}
        >
          {displayedText}
        </div>
      </div>
    );
  }

  if (isUser) {
    return (
      <div className="flex flex-col items-end gap-0.5 my-1 w-full group relative">
        {showLabel && (
          <span className="text-ui-10 uppercase tracking-wider text-faint px-1 select-none font-semibold mt-1">you</span>
        )}
        <div className="flex items-center gap-1.5 min-w-0 max-w-[85%] relative pr-1">
          <div className="absolute right-full top-1/2 -translate-y-1/2 flex items-center gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
            <button
              type="button"
              onClick={handleCopy}
              className="p-1 rounded hover:bg-panel2 text-faint hover:text-muted border border-transparent hover:border-edge"
              title="Copy message"
              aria-label="Copy message"
            >
              {copied ? <Check size={12} className="text-good" /> : <Copy size={12} />}
            </button>
            {onEdit && (
              <button
                type="button"
                onClick={onEdit}
                className="p-1 rounded hover:bg-panel2 text-faint hover:text-muted border border-transparent hover:border-edge"
                title="Edit message"
                aria-label="Edit message"
              >
                <Pencil size={12} />
              </button>
            )}
          </div>
          <div className={`transcript-msg-body select-text font-normal rounded-xl px-3 py-1 min-w-0 max-w-full text-ui-13 leading-relaxed whitespace-pre-wrap break-words border transition-colors ${
            isEditing
              ? "bg-accent/10 text-txt border-accent"
              : "bg-accent2 text-txt border-edge/30"
          }`}>
            <ClampedProse
              text={displayedText}
              literal={msg.literal}
              fadeClassName={isEditing ? "from-accent/10" : "from-accent2"}
            />
            <MessageAttachments images={msg.images} documents={msg.documents} onImageClick={onImageClick} />
          </div>
        </div>
      </div>
    );
  }

  // NOTE: intermediate narration (assistant prose followed by a tool card or
  // more prose in the same turn) MUST stay visible -- hiding it (the old
  // `return null`) is exactly what made streamed text vanish the moment a tool
  // fired. We keep the full text -> tool -> text -> tool thought chain on screen;
  // `isIntermediate` now only tones styling down slightly, never hides.
  // Empty / pollution-only assistant crumbs stay hidden — never "Working...".
  if (!displayedText.trim()) return null;

  const showExecuteButton = msg.isPlan && !executed && onExecutePlan;

  return (
    <div className={`flex flex-col items-start gap-0.5 my-1 w-full group relative${isIntermediate ? " pl-2 border-l border-edge/40" : ""}`}>
      {showLabel && (
        <span className="text-ui-10 uppercase tracking-wider text-faint px-0.5 select-none font-semibold mt-1">pilot</span>
      )}
      <div className={`transcript-msg-body select-text font-normal text-[0.8125rem] leading-[1.7] break-words min-w-0 max-w-[95%] py-0.5 w-full relative pr-14 ${isIntermediate ? "text-txt/75" : "text-txt/95"}`}>
        {/* Plan/progress stays ordinary text; final answers keep Markdown
            so code fences / lists render for the user-facing reply.
            Explicit font-normal: spoken body must not inherit semibold from chrome. */}
        {isPlanOrProgressAssistant(msg) ? (
          <pre className="whitespace-pre-wrap font-sans font-normal text-[0.8125rem] leading-[1.7] m-0">
            {normalizePlainTextNarration(displayedText)}
          </pre>
        ) : (
          <Markdown text={displayedText} streaming={Boolean(msg.streaming)} />
        )}
        
        {/* Assistant copy & regenerate buttons */}
        <div className="absolute right-0 top-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity flex items-center gap-1 select-none">
          {onRegenerate && (
            <button
              onClick={onRegenerate}
              className="p-1 rounded hover:bg-panel2 text-faint hover:text-muted transition border border-transparent hover:border-edge"
              title="Regenerate response"
              aria-label="Regenerate response"
            >
              <RefreshCw size={13} />
            </button>
          )}
          <button
            onClick={handleCopy}
            className="p-1 rounded hover:bg-panel2 text-faint hover:text-muted transition border border-transparent hover:border-edge"
            title="Copy message"
            aria-label="Copy message"
          >
            {copied ? <Check size={13} className="text-good" /> : <Copy size={13} />}
          </button>
        </div>

        {accountsErrorLink(displayedText) && (
          <div className="mt-1.5">
            <button
              type="button"
              data-testid="open-accounts"
              onClick={() => {
                focusSettingsPage("providers");
                window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "settings" }));
              }}
              className="rounded-md border border-risk/40 bg-risk/10 px-2.5 py-1 text-ui-11 font-medium text-risk hover:bg-risk/20 transition-colors"
            >
              Open Settings &gt; Accounts
            </button>
          </div>
        )}

        {showExecuteButton && (
          <div className="mt-2 flex items-center gap-2">
            <button
              onClick={() => {
                setExecuted(true);
                onExecutePlan(msg.text);
              }}
              className="bg-accent text-black/90 rounded-md px-3 h-[26px] text-ui-12 font-semibold hover:brightness-110 flex items-center gap-1.5 transition shadow-sm"
            >
              <Play size={11} fill="currentColor" />
              <span>Execute this plan</span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function ActionCard({
  card,
  onToggle,
  duplicateCount: duplicateCountProp,
  activityGroupOpen: activityGroupOpenProp,
}: {
  card: Card;
  onToggle: () => void;
  /** Exact-duplicate failed routing collapses within one investigation. */
  duplicateCount?: number;
  /**
   * True when this card is painted inside an open Investigating / Explored
   * fold. Nested worker rows must be visible then — counts already include
   * them, so a second forced-closed layer would lie about the timeline.
   */
  activityGroupOpen?: boolean;
}) {
  const duplicateCount = duplicateCountProp ?? 1;
  const activityGroupOpen = activityGroupOpenProp ?? false;
  const openSwarmJob = useOpenSwarmJob();
  // Prefer the real CLI input (path/command/query), recovering from nested
  // goals / artifact headlines when the stream left ``goal`` empty.
  const cliInput = resolveCardCliInput(card);
  const inputKey = toolInputFieldKey(card.kind || "");
  const resultCommand = String(card.result?.command || "").trim();
  const commandKv =
    inputKey === "command" && resultCommand ? resultCommand : cliInput;
  const multiGoals = Array.isArray(card.goals) && card.goals.length > 1
    ? card.goals.map((g) => shortenGoal(g, 40)).join(" · ")
    : "";
  const rawGoal = multiGoals || commandKv || cliInput;
  // Model-junk goals ("null | wc -l") and kind restatements read as noise.
  const goalPreview = isRedundantToolGoal(card.kind || "", rawGoal) ? "" : shortenGoal(rawGoal, 72);
  const meta = getCardMeta(card);
  const nested = Array.isArray(card.actions) ? card.actions : [];
  const effectivelyRunning = cardEffectivelyRunning(card);
  const verb = toolVerb(card.kind || "", effectivelyRunning);
  // One expand level: open ActivityGroup OR expanded parent card reveals
  // nested worker tools as a flat chronological list (not double-collapsed).
  const showNested = nested.length > 0 && (card.open || activityGroupOpen);
  const resultOutput = String(card.result?.output || card.result?.output_preview || "");
  const spillUri = String(card.result?.spill_uri || "").trim();
  const outputSpilled = Boolean(card.result?.output_spilled || spillUri);
  const spillChars =
    typeof card.result?.output_chars === "number" && card.result.output_chars > 0
      ? card.result.output_chars
      : null;
  const hasExitCode = typeof card.result?.exit_code === "number";
  const editDiff = parseEditDiff(card.result?.diff);
  // A file write with a diff shows the diff. The row names the file, and
  // the path, cwd and artifact receipt only repeat it.
  const diffBody = Boolean(editDiff?.patch);
  const nonZeroExit = hasExitCode && card.result!.exit_code !== 0;

  // Hermes tool-row spec: monochrome. Success is SILENT (no glyph -- the row
  // reads as done without a checkmark); only running (spinner) and hard error
  // (destructive) carry a leading glyph. Gate suppressions are muted "blocked",
  // not red -- they are intentional harness redirects, not tool failures.
  const suppressed = isGateSuppressed(card);
  const isErr = (!!card.result?.error || nonZeroExit) && !suppressed;
  const { linkKind, value: goalValue } = classifyActionGoal(card.kind || "", rawGoal);
  const goalTip = goalValue.length > 500 ? `${goalValue.slice(0, 500)}...` : goalValue;
  const commandJobId = String(card.result?.job_id || "").trim();
  const commandCardId = String(card.id || "").trim();
  const commandRevealId = commandJobId || commandCardId || goalValue;
  const commandRevealOutput = String(card.result?.output || "");

  // Bind this card's process id the way Hermes keys background terminals
  // by procId, so command links in chat and the Processes pane find it.
  useEffect(() => {
    if (linkKind !== "command" || !commandRevealId || !goalValue) return;
    if (commandJobId && commandCardId && commandJobId !== commandCardId) {
      dismissAgentCommandSession(commandCardId);
    }
    registerAgentCommandSession({
      id: commandRevealId,
      command: goalValue,
      output: commandRevealOutput,
      state: isErr ? "failed" : effectivelyRunning ? "running" : "done",
    });
  }, [commandCardId, commandJobId, commandRevealId, commandRevealOutput, effectivelyRunning, goalValue, isErr, linkKind]);

  const openCommandReveal = (command: string) => {
    const cmd = (command || "").trim();
    if (!cmd) return;
    openAgentCommand(cmd, {
      id: commandRevealId || cmd,
      output: card.result?.output || "",
      run: false,
    });
  };

  const onGoalClick = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (linkKind === "file") openAgentFile(goalValue);
    else if (linkKind === "url") openAgentUrl(goalValue);
    else if (linkKind === "command") openCommandReveal(goalValue);
    else if (linkKind === "image") openAgentImage(goalValue);
    else if (linkKind === "workspace") openAgentWorkspace(goalValue);
    else if (linkKind === "job") openSwarmJob(goalValue);
    else if (linkKind === "spill") openAgentSpill(goalValue);
  };

  // A command that deletes, moves, or writes needs a second click to run.
  const runRisk = linkKind === "command" && goalValue ? commandRisk(goalValue) : "read";
  const [confirmRun, setConfirmRun] = useState(false);
  useEffect(() => {
    if (!confirmRun) return;
    const id = window.setTimeout(() => setConfirmRun(false), RUN_CONFIRM_MS);
    return () => window.clearTimeout(id);
  }, [confirmRun]);
  const onRunCommand = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (runRisk === "write" && !confirmRun) {
      setConfirmRun(true);
      return;
    }
    setConfirmRun(false);
    openAgentCommand(goalValue, { run: true });
  };

  return (
    <div className="flex flex-col w-full select-none">
      <div className="flex items-center justify-between w-full py-px rounded-sm text-left text-ui-12 font-sans font-normal group transition-colors">
        <div className="flex items-center gap-1 min-w-0 flex-1">
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={card.open}
            className="flex items-center gap-1 min-w-0 shrink-0 text-left bg-transparent border-0 p-0 cursor-pointer font-sans font-normal text-ui-12"
          >
            {isErr ? (
              <span className="w-1.5 h-1.5 mr-0.5 rounded-full bg-risk/70 shrink-0" aria-label="failed" title="failed" />
            ) : suppressed ? (
              <span className="w-1.5 h-1.5 mr-0.5 rounded-full bg-faint/45 shrink-0" aria-label="suppressed" title="suppressed" />
            ) : null}
            <span
              className={`shrink-0 font-normal ${effectivelyRunning ? "fold-shimmer text-muted" : isErr ? "text-risk/80" : suppressed ? "text-faint/70" : "text-muted/85 group-hover:text-txt/90"}`}
              aria-label={effectivelyRunning ? `${verb} (running)` : undefined}
            >
              {verb}
            </span>
            {duplicateCount > 1 ? (
              <span className="shrink-0 text-faint/55 tabular-nums" title={`${duplicateCount} identical failures`}>
                ×{duplicateCount}
              </span>
            ) : null}
          </button>
          {goalPreview && linkKind !== "none" && goalValue ? (
            <button
              type="button"
              onClick={onGoalClick}
              className="text-faint/60 hover:text-accent/85 hover:underline underline-offset-2 truncate min-w-0 font-normal cursor-pointer bg-transparent border-0 p-0 text-ui-12 font-sans text-left"
              title={
                linkKind === "file"
                  ? `Open ${goalValue}`
                  : linkKind === "url"
                  ? `Open in browser: ${goalTip}`
                  : linkKind === "image"
                  ? "View image"
                  : linkKind === "workspace"
                  ? `Open workspace: ${goalTip}`
                  : linkKind === "job"
                  ? "Open in Jobs"
                  : linkKind === "spill"
                  ? "Open spilled output"
                  : `Reveal command output: ${goalTip}`
              }
            >
              {goalPreview}
            </button>
          ) : goalPreview ? (
            <button
              type="button"
              onClick={onToggle}
              className="text-faint/60 truncate min-w-0 font-normal bg-transparent border-0 p-0 text-ui-12 font-sans text-left cursor-pointer"
              title={rawGoal}
            >
              {goalPreview}
            </button>
          ) : null}
          {editDiff ? <EditDiffCounts added={editDiff.added} removed={editDiff.removed} /> : null}
          <ChevronRight
            size={11}
            aria-hidden
            className={`text-faint/50 transition shrink-0 ${card.open ? "rotate-90 opacity-100" : "opacity-0 group-hover:opacity-100"}`}
          />
        </div>

        <div className={`flex items-center gap-2 shrink-0 text-ui-10 text-faint/50 select-none tabular-nums ml-2 group-hover:opacity-100 focus-within:opacity-100 transition-opacity ${confirmRun ? "opacity-100" : "opacity-0"}`}>
          {linkKind === "command" && goalValue && (
            <button
              type="button"
              onClick={onRunCommand}
              data-testid="command-run"
              data-risk={runRisk}
              className={`inline-flex items-center gap-0.5 px-1 py-0.5 rounded border cursor-pointer bg-transparent text-ui-10 font-sans ${
                confirmRun
                  ? "border-risk/50 text-risk hover:bg-risk/10"
                  : "border-edge/35 hover:bg-panel2/40 hover:text-txt"
              }`}
              title={runRisk === "write"
                ? "This command changes files, git state, or processes. Click, then confirm, to run it in the terminal."
                : "Run in terminal"}
            >
              {confirmRun ? <AlertTriangle size={9} aria-hidden /> : <Play size={9} aria-hidden />}
              {confirmRun ? "Confirm run" : runRisk === "write" ? "Run…" : "Run"}
            </button>
          )}
          {meta && <span>{meta}</span>}
        </div>
      </div>

      {showNested && (
        <div className="mt-0.5 ml-5 pl-2 border-l border-edge/50 space-y-0.5">
          {nested.map((action) => {
            const nestedLabel = toolRowLabel(action.kind || "");
            const nestedGoal = shortenGoal(action.goal || "", 52);
            const nestedErr = Boolean(action.error) || action.status === "failed";
            const nestedLink = classifyActionGoal(action.kind || "", action.goal || "");
            const nestedClickable = nestedLink.linkKind !== "none" && !!nestedLink.value;
            return (
              <div
                key={action.action_id}
                className="flex items-center gap-2 py-0.5 px-1 text-ui-11 font-sans font-normal text-faint/80"
                data-testid="nested-worker-action"
                data-action-id={action.action_id}
                data-status={action.status}
              >
                <div className="flex items-center justify-center w-3 h-3 shrink-0">
                  {action.status === "running" && effectivelyRunning ? (
                    <Loader2 size={10} className="animate-spin text-faint/60" />
                  ) : nestedErr ? (
                    <span className="w-1 h-1 rounded-full bg-risk/70" aria-label="failed" title="failed">
                      <span className="sr-only">failed</span>
                    </span>
                  ) : null}
                </div>
                <span className={`shrink-0 ${nestedErr ? "text-risk/80" : "text-faint/75"}`}>
                  {nestedLabel}
                </span>
                {nestedGoal && nestedClickable ? (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      const v = nestedLink.value;
                      if (nestedLink.linkKind === "file") openAgentFile(v);
                      else if (nestedLink.linkKind === "url") openAgentUrl(v);
                      else if (nestedLink.linkKind === "command") openAgentCommand(v, { id: v, run: false });
                      else if (nestedLink.linkKind === "image") openAgentImage(v);
                      else if (nestedLink.linkKind === "workspace") openAgentWorkspace(v);
                      else if (nestedLink.linkKind === "job") openSwarmJob(v);
                      else if (nestedLink.linkKind === "spill") openAgentSpill(v);
                    }}
                    className="truncate text-accent/75 hover:underline underline-offset-2 bg-transparent border-0 p-0 text-left cursor-pointer font-sans text-ui-11"
                    title={action.goal}
                  >
                    {nestedGoal}
                  </button>
                ) : nestedGoal ? (
                  <span className="truncate text-faint/65" title={action.goal}>
                    {nestedGoal}
                  </span>
                ) : null}
                {typeof action.duration_ms === "number" && action.status !== "running" ? (
                  <span className="ml-auto tabular-nums text-faint/40 shrink-0">
                    {action.duration_ms < 1000
                      ? `${action.duration_ms}ms`
                      : `${(action.duration_ms / 1000).toFixed(1)}s`}
                  </span>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      {card.open && (
        <div className="mt-1 ml-5 pl-3 border-l border-edge/50 py-1.5 pr-3 bg-panel2/25 rounded-r-sm text-ui-11 max-w-full text-txt/85 space-y-1 font-sans">
          {/* Never render an empty key row — that was the "goal" with no value. */}
          {commandKv && !diffBody ? (
            <KV
              k={inputKey}
              v={commandKv}
              linkKind={classifyActionGoal(card.kind || "", commandKv).linkKind}
              onCommandClick={() => openCommandReveal(commandKv)}
            />
          ) : null}
          {Array.isArray(card.goals) && card.goals.length > 1 && (
            <div className="space-y-0.5">
              {card.goals.map((g, i) => (
                <KV
                  key={`goal-${i}`}
                  k={`g${i + 1}`}
                  v={g}
                  linkKind={classifyActionGoal(card.kind || "", g).linkKind}
                />
              ))}
            </div>
          )}
          {card.cwd && !diffBody && <KV k="cwd" v={card.cwd} linkKind="workspace" />}
          {editDiff?.patch ? <EditDiffPatch patch={editDiff.patch} truncated={editDiff.truncated} /> : null}
          {hasExitCode ? (
            <KV k="exit" v={String(card.result!.exit_code)} />
          ) : null}
          {card.result?.error && (
            <div className={`mt-1 font-sans ${suppressed ? "text-faint/80" : "text-risk"}`}>
              {suppressed ? card.result.error : `error: ${card.result.error}`}
            </div>
          )}
          {resultOutput.trim() ? (
            <ClickableProcessOutput text={resultOutput} />
          ) : null}
          {outputSpilled && spillUri ? (
            <button
              type="button"
              data-testid="spill-output-peek"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                openAgentSpill(spillUri);
              }}
              className="mt-1 inline-flex items-center gap-1 text-accent/85 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0 font-sans text-ui-11"
              title={`Open full spilled output (${spillUri})`}
            >
              {spillChars != null
                ? `Full output (${spillChars.toLocaleString()} chars)`
                : "Full output"}
            </button>
          ) : null}
          {card.result && !card.result.error && !diffBody && (
            <>
              {card.result.job_id && (
                <KV
                  k="job"
                  v={card.result.job_id || ""}
                  linkKind={looksLikeJobId(card.result.job_id) ? "job" : undefined}
                />
              )}
              {spillUri && looksLikeSpillUri(spillUri) ? (
                <KV k="spill" v={spillUri} linkKind="spill" />
              ) : null}
              {/* Dispatch-only ack (backgrounded run_implement/run_parallel): show
                  its status/message; the rich artifact fields aren't present yet. */}
              {Array.isArray(card.result.types) ? (
                <KV k="found" v={`${card.result.num ?? 0} artifacts · ${card.result.types.join(", ")}`} />
              ) : (card.result.message || card.result.status) ? (
                <KV k="status" v={card.result.message || card.result.status || ""} />
              ) : null}
              {(card.result.adapter === "demo" || card.result.adapter === "refused-demo") && (
                <div className="text-warn text-ui-10 mt-1 font-sans">
                  demo substrate refused -- not real codebase analysis
                </div>
              )}
              {/* Never render demo placeholder findings as audit results. */}
              {card.result.adapter !== "demo" && card.result.adapter !== "refused-demo" &&
                (card.result.artifacts || []).map((a, i) => (
                <div key={i} className="flex gap-2 py-0.5 border-t border-edge/30 mt-1 items-center font-sans">
                  <span className="text-ui-9 uppercase px-1.5 rounded bg-panel2 text-faint h-fit leading-none py-0.5 border border-edge/50">{a.type}</span>
                  <span className="text-txt/80 truncate">{a.headline}</span>
                </div>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  );
}
function ClickableProcessOutput({ text }: { text: string }) {
  const segments = tokenizeClickableOutput(text);
  return (
    <pre
      className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all font-mono text-ui-10 leading-snug text-txt/85 bg-panel/60 border border-edge/40 rounded px-2 py-1.5"
      data-testid="run-command-output"
    >
      {segments.map((seg, i) => {
        if (seg.kind === "url") {
          return (
            <button
              key={i}
              type="button"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                openAgentUrl(seg.href);
              }}
              title="Open in browser"
              className="text-accent/90 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0 font-inherit"
            >
              {seg.text}
            </button>
          );
        }
        if (seg.kind === "spill") {
          return (
            <button
              key={i}
              type="button"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                openAgentSpill(seg.uri);
              }}
              title="Open spilled output"
              className="text-accent/90 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0 font-inherit"
            >
              {seg.text}
            </button>
          );
        }
        if (seg.kind === "file") {
          return (
            <button
              key={i}
              type="button"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                openAgentFile(seg.path);
              }}
              title={`Open ${seg.path}`}
              className="text-accent/90 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0 font-inherit"
            >
              {seg.text}
            </button>
          );
        }
        return <span key={i}>{seg.text}</span>;
      })}
    </pre>
  );
}

const KV = ({
  k,
  v,
  linkKind,
  onCommandClick,
}: {
  k: string;
  v: string;
  linkKind?: AgentLinkKind;
  onCommandClick?: () => void;
}) => {
  const openSwarmJob = useOpenSwarmJob();
  const clickable =
    linkKind === "file"
    || linkKind === "url"
    || linkKind === "command"
    || linkKind === "image"
    || linkKind === "workspace"
    || linkKind === "job"
    || linkKind === "spill";
  return (
    <div className="flex gap-2 mb-0.5">
      <span className="text-muted w-14 shrink-0">{k}</span>
      {clickable && v ? (
        <button
          type="button"
          className="break-all text-left text-accent/85 hover:underline underline-offset-2"
          data-testid={
            linkKind === "job"
              ? "job-id-link"
              : linkKind === "spill"
                ? "spill-uri-link"
                : undefined
          }
          title={
            linkKind === "job"
              ? "Open in Jobs"
              : linkKind === "spill"
                ? "Open spilled output"
                : undefined
          }
          onClick={(e) => {
            e.stopPropagation();
            if (linkKind === "file") openAgentFile(v);
            else if (linkKind === "url") openAgentUrl(v);
            else if (linkKind === "image") openAgentImage(v);
            else if (linkKind === "workspace") openAgentWorkspace(v);
            else if (linkKind === "job") openSwarmJob(v);
            else if (linkKind === "spill") openAgentSpill(v);
            else if (onCommandClick) onCommandClick();
            else openAgentCommand(v, { id: v, run: false });
          }}
        >
          {v}
        </button>
      ) : (
        <span className="break-all">{v}</span>
      )}
    </div>
  );
};

/** Clickable job-id chips for swarm_pending pills (tracker deep-link). */
function SwarmJobIdChips({ jobIds }: { jobIds: string[] }) {
  const openSwarmJob = useOpenSwarmJob();
  const ids = jobIds.map((id) => String(id || "").trim()).filter(Boolean);
  if (ids.length === 0) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <span>(</span>
      {ids.map((id, i) => (
        <span key={id} className="inline-flex items-center gap-1">
          {i > 0 ? <span>,</span> : null}
          {looksLikeJobId(id) ? (
            <button
              type="button"
              data-testid="swarm-pending-job-chip"
              title="Open in Jobs"
              className="font-mono text-accent/85 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                openSwarmJob(id);
              }}
            >
              {id}
            </button>
          ) : (
            <span className="font-mono">{id}</span>
          )}
        </span>
      ))}
      <span>)</span>
    </span>
  );
}

function SwarmPendingPill({
  jobIds,
  objective,
  status,
  hasResultCard = false,
}: {
  jobIds: string[];
  objective: string;
  status: SwarmPendingStatus;
  /** A result card beside the pill shows the workers of a finished swarm. */
  hasResultCard?: boolean;
}) {
  const truncatedObj = objective.length > 60 ? objective.slice(0, 60) + "..." : objective;
  const label = status === "failed"
    ? "swarm failed"
    : status === "partial"
      ? "swarm partial"
      : status === "ended"
        ? "swarm ended"
        : status === "done"
          ? "swarm done"
          : status === "waiting"
            ? "swarm waiting"
            : "swarm running";
  const shell =
    status === "failed"
      ? "bg-risk/10 border-risk/30 text-risk/80"
      : status === "partial"
        ? "bg-warn/10 border-warn/30 text-warn"
        : status === "ended"
          ? "bg-panel2/15 border-edge/20 text-faint"
          : status === "done"
            ? "bg-panel2/20 border-edge/30 text-faint"
            : status === "waiting"
              ? "bg-panel2/60 border-warn/30 text-warn"
              : "bg-panel2/60 border-edge/60 text-muted";
  const dot =
    status === "failed"
      ? "bg-risk/50"
      : status === "partial" || status === "waiting"
        ? "bg-warn/50"
        : status === "done"
          ? "bg-good/40"
          : "bg-faint/40";
  const swarmKey = String(jobIds[0] || "").trim();
  const running = status === "running" || status === "waiting";
  return (
    <div className="flex flex-col">
      <div
        data-testid="swarm-pending-pill"
        data-status={status}
        className={`flex items-center gap-1.5 py-1 px-3 rounded-full border text-ui-11 w-fit my-1 select-none ${shell}`}
      >
        {status === "running"
          ? <Loader2 size={11} className="animate-spin text-accent" />
          : <span className={`w-1.5 h-1.5 rounded-full ${dot}`} />}
        <span className="inline-flex items-center gap-1 flex-wrap">
          <span>{label}: {truncatedObj}</span>
          <SwarmJobIdChips jobIds={jobIds} />
        </span>
      </div>
      {swarmKey && (running || !hasResultCard) ? <SwarmWorkerRows swarmKey={swarmKey} running={running} /> : null}
    </div>
  );
}

// A swarm outcome in the transcript. Previously this dumped the entire worker
// summary as full-width green/red monospace text -- a "wall" that read as noise
// on a finished run. Now it's a compact status line (icon + verb + objective +
// file count) that stays collapsed by default; the full summary, file chips,
// and any error live behind a click. Status color is confined to the icon,
// label, and border so the body text stays readable instead of tinted.
function reuseStatusLabel(status?: string): string | null {
  const s = (status || "").trim().toLowerCase();
  if (s === "reused") return "prior validation reused";
  if (s === "partial") return "partially revalidated";
  if (s === "invalidated") return "prior validation invalidated";
  return null;
}

function visibleReuseReason(reason?: string): string {
  const value = (reason || "").trim();
  return value === "first_pass" || value === "no_reusable_candidate" ? "" : value;
}

function visibleSwarmSummary(summary: string): string {
  const value = (summary || "").trim();
  return /^\d+\s+findings\s+via\s+.+\(\d+\s+artifacts?\)$/i.test(value)
    ? ""
    : value;
}

/** Bounded relative-path summary for partial reuse honesty (no secrets). */
function formatInvalidatedPaths(paths?: string[], limit = 6): string {
  const clean = (paths || [])
    .map((p) => String(p || "").replace(/\\/g, "/").trim())
    .filter(Boolean)
    .slice(0, limit);
  if (!clean.length) return "";
  const more = (paths || []).length - clean.length;
  return more > 0 ? `${clean.join(", ")} (+${more} more)` : clean.join(", ");
}

function SwarmJobIdButton({
  jobId,
  className,
}: {
  jobId: string;
  className?: string;
}) {
  const openSwarmJob = useOpenSwarmJob();
  const id = (jobId || "").trim();
  if (!id) return null;
  if (!looksLikeJobId(id)) {
    return <span className={className}>{id}</span>;
  }
  return (
    <button
      type="button"
      data-testid="swarm-result-job-link"
      title="Open in Jobs"
      className={`font-mono text-accent/85 hover:underline underline-offset-2 cursor-pointer bg-transparent border-0 p-0 ${className || ""}`}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        openSwarmJob(id);
      }}
    >
      {id}
    </button>
  );
}

function SwarmResultCard({ jobId, applied, files, summary, error, objective, cwd, heldForReview, analysisOk, reuseStatus, sourceJobId, reuseReason, invalidatedPaths, artifacts, artifactDelivery, duplicateCount: duplicateCountProp }: {
  jobId?: string;
  applied: boolean;
  files: string[];
  summary: string;
  error: string | null;
  objective?: string;
  cwd?: string;
  heldForReview?: boolean;
  analysisOk?: boolean;
  reuseStatus?: string;
  sourceJobId?: string;
  reuseReason?: string;
  invalidatedPaths?: string[];
  artifacts?: SwarmArtifact[];
  artifactDelivery?: SwarmArtifactDelivery;
  duplicateCount?: number;
}) {
  const duplicateCount = duplicateCountProp ?? 1;
  const [open, setOpen] = useState(false);
  const openSwarmJob = useOpenSwarmJob();
  const [artifactsOpen, setArtifactsOpen] = useState(false);
  const obj = objective ? (objective.length > 70 ? objective.slice(0, 70) + "..." : objective) : "swarm";
  const reuseLabel = reuseStatusLabel(reuseStatus);
  const reuseReasonLabel = visibleReuseReason(reuseReason);
  const pathSummary = formatInvalidatedPaths(invalidatedPaths);
  const primaryJobId = (jobId || "").trim();
  const displaySummary = visibleSwarmSummary(summary);
  // Operator honesty: held_for_review / analysis_ok are successful non-applies —
  // never paint them as "swarm done" (applied) or "swarm failed".
  const tone: "applied" | "held" | "analysis" | "failed" = applied
    ? "applied"
    : error
      ? "failed"
      : heldForReview
        ? "held"
        : analysisOk
          ? "analysis"
          : "failed";
  const label =
    tone === "applied"
      ? "swarm done"
      : tone === "held"
        ? "held for review"
        : tone === "analysis"
          ? "analysis done"
          : "swarm failed";
  const borderClass =
    tone === "applied"
      ? "border-good/30"
      : tone === "held"
        ? "border-accent/30"
        : tone === "analysis"
          ? "border-edge/50"
          : "border-risk/30";
  const labelClass =
    tone === "applied"
      ? "text-good"
      : tone === "held"
        ? "text-accent"
        : tone === "analysis"
          ? "text-muted"
          : "text-risk";
  // Full-swarm rejection reasons (e.g. environment_changed) must surface even
  // when the status is merely "fresh" — never drop the gate reason in the UI.
  const hasBody = !!(
    displaySummary
    || (tone === "failed" && error)
    || (applied && files.length > 0)
    || tone === "held"
    || tone === "analysis"
    || primaryJobId
    || sourceJobId
    || reuseReasonLabel
    || pathSummary
    || reuseLabel
    || artifactDelivery
  );

  return (
    <div
      className={`rounded-md border w-fit max-w-full my-1 overflow-hidden select-none bg-panel/40 ${borderClass}`}
      data-testid="swarm-result-card"
      data-outcome={tone}
    >
      <button
        type="button"
        onClick={() => {
          // Post-hydrate, pending_review receipts are gone; held cards are the
          // durable Review re-entry (same focus+refresh as the SSE receipt).
          if (tone === "held") focusReviewTabAndRefresh();
          if (hasBody) setOpen((v) => !v);
        }}
        className={`flex items-center gap-2 px-2.5 py-1.5 text-ui-11 w-full text-left transition-colors ${hasBody ? "hover:bg-panel2/40 cursor-pointer" : "cursor-default"}`}
        title={tone === "held" ? "Open Review tab" : (objective || undefined)}
      >
        {tone === "applied"
          ? <CheckCircle2 size={13} className="text-good shrink-0" />
          : tone === "held"
            ? <Eye size={13} className="text-accent shrink-0" />
            : tone === "analysis"
              ? <CheckCircle2 size={13} className="text-muted shrink-0" />
              : <XCircle size={13} className="text-risk shrink-0" />}
        <span className={`font-medium shrink-0 ${labelClass}`}>
          {label}
          {tone === "failed" && duplicateCount > 1 ? ` ×${duplicateCount}` : ""}
        </span>
        {reuseLabel && (
          <span
            className="text-ui-9 font-mono text-muted bg-panel2/70 border border-edge/50 px-1.5 py-0.5 rounded shrink-0"
            title={pathSummary || reuseReasonLabel || sourceJobId || reuseLabel}
          >
            {reuseLabel}
          </span>
        )}
        <span className="text-muted truncate">{obj}</span>
        <span className="flex-1 min-w-[8px]" />
        {tone === "applied"
          ? (files.length > 0
            ? <span className="text-faint shrink-0 tabular-nums">{files.length} file{files.length === 1 ? "" : "s"}</span>
            : displaySummary
              ? <span className="text-faint shrink-0 truncate max-w-[45%]">{displaySummary}</span>
              : null)
          : tone === "held"
            ? <span className="text-accent/70 shrink-0 truncate max-w-[45%]">awaiting review</span>
            : tone === "analysis"
              ? <span className="text-faint shrink-0 truncate max-w-[45%]">{displaySummary || "findings"}</span>
              : <span className="text-risk/70 shrink-0 truncate max-w-[45%]">{error || "error"}</span>}
        {hasBody && (open
          ? <ChevronDown size={12} className="text-faint shrink-0" />
          : <ChevronRight size={12} className="text-faint shrink-0" />)}
      </button>
      {primaryJobId ? (
        <div className="px-2.5">
          <SwarmWorkerRows swarmKey={primaryJobId} running={false} />
        </div>
      ) : null}

      {open && hasBody && (
        <div className="px-2.5 pb-2 pt-1.5 border-t border-edge/30 flex flex-col gap-1.5">
          {primaryJobId ? (
            <div className="text-ui-10 text-muted font-mono leading-relaxed break-words inline-flex items-center gap-1.5 flex-wrap">
              <span>job</span>
              <SwarmJobIdButton jobId={primaryJobId} />
            </div>
          ) : null}
          {objective ? (
            <div className="text-ui-10 leading-relaxed text-muted whitespace-normal break-words">
              <span className="text-faint">goal </span>{objective}
            </div>
          ) : null}
          {cwd ? (
            <div className="text-ui-10 leading-relaxed text-muted font-mono whitespace-normal break-words">
              <span className="text-faint font-sans">cwd </span>{cwd}
            </div>
          ) : null}
          {(reuseLabel || reuseReasonLabel || sourceJobId) && (
            <div className="text-ui-10 text-muted font-mono leading-relaxed break-words inline-flex items-center gap-1 flex-wrap">
              <span>{reuseLabel || "validation"}</span>
              {sourceJobId ? (
                <>
                  <span>from</span>
                  <SwarmJobIdButton jobId={sourceJobId} />
                </>
              ) : null}
              {reuseReasonLabel ? <span>({reuseReasonLabel})</span> : null}
            </div>
          )}
          {artifactDelivery ? (
            <div
              className={`rounded border p-2 space-y-2 ${
                artifactDelivery.complete
                  ? "border-edge/40 bg-panel2/20"
                  : "border-warn/40 bg-warn/5"
              }`}
              data-testid="swarm-delivery-receipt"
            >
              <button
                type="button"
                data-testid="swarm-delivery-toggle"
                aria-expanded={artifactsOpen}
                onClick={(event) => {
                  event.stopPropagation();
                  setArtifactsOpen((value) => !value);
                }}
                className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 text-left text-ui-10 text-muted hover:text-txt"
              >
                {artifactsOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                <span>Artifacts <strong className="text-txt font-medium">{artifactDelivery.pm_artifacts}</strong></span>
                <span>
                  Available to inspect{" "}
                  <strong className="text-txt font-medium">
                    {artifactDelivery.available_to_inspect}/{artifactDelivery.pm_artifacts}
                  </strong>
                </span>
              </button>
              {!artifactDelivery.complete ? (
                <div className="text-ui-10 text-warn space-y-0.5" data-testid="swarm-delivery-warning">
                  <div>Synthesis continued with incomplete PM evidence.</div>
                  {(artifactDelivery.missing || []).map((row) => (
                    <div key={`${row.id}:${row.task_id || ""}`} className="font-mono break-words">
                      {row.id} · {row.task_id || "unknown task"}
                    </div>
                  ))}
                </div>
              ) : null}
              {artifactsOpen && Array.isArray(artifacts) && artifacts.length > 0 ? (
                <div className="max-h-72 overflow-auto space-y-1">
                  {artifacts.map((artifact, index) => (
                    <button
                      key={artifact.id || index}
                      type="button"
                      data-testid="swarm-artifact-link"
                      data-artifact-id={artifact.id || ""}
                      data-artifact-sha256={artifact.sha256 || ""}
                      onClick={() => primaryJobId && openSwarmJob(primaryJobId, artifact.id)}
                      className="block w-full rounded border border-edge/30 bg-panel/30 px-2 py-1.5 text-left hover:bg-panel2/35 transition-colors"
                      title={artifact.id ? `Inspect ${artifact.id} in Jobs` : "Inspect job artifacts"}
                    >
                      <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-ui-9">
                        <span className="uppercase text-faint">{artifact.type}</span>
                        {artifact.id ? <span className="font-mono text-accent/80 break-all">{artifact.id}</span> : null}
                      </span>
                      <span className="mt-1 block text-ui-10.5 leading-relaxed text-muted whitespace-normal break-words">
                        {artifact.headline}
                      </span>
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
          {Array.isArray(invalidatedPaths) && invalidatedPaths.length > 0 && (
            <div className="flex flex-col gap-1">
              <div className="text-ui-10 text-muted font-mono">invalidated paths</div>
              <div className="flex flex-wrap gap-1">
                {invalidatedPaths.map((p) => {
                  const path = String(p || "").trim();
                  if (!path) return null;
                  return (
                    <button
                      key={path}
                      type="button"
                      onClick={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        openAgentFile(path);
                      }}
                      className="text-ui-9 font-mono text-accent/85 bg-panel2/60 border border-edge/50 rounded px-1 py-0.5 hover:underline underline-offset-2 cursor-pointer"
                      title={`Open ${path}`}
                    >
                      {path.replace(/\\/g, "/")}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          {applied && files.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {files.map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => openAgentFile(f)}
                  className="text-ui-9 font-mono text-accent/85 bg-panel2/60 border border-edge/50 rounded px-1 py-0.5 hover:underline underline-offset-2 cursor-pointer"
                  title={`Open ${f}`}
                >
                  {f}
                </button>
              ))}
            </div>
          )}
          {!applied && error && (
            <div className="text-ui-10 text-risk/90 font-mono whitespace-pre-wrap leading-relaxed break-words">{error}</div>
          )}
          {displaySummary && (
            <div className="text-ui-10.5 text-muted whitespace-pre-wrap leading-relaxed break-words">{displaySummary}</div>
          )}
        </div>
      )}
    </div>
  );
}
