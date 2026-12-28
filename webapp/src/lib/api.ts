import { jobRefQuery } from './publicJobRef';
import type { PublicJobRef } from './publicJobRef';
import { parseCancellationResult, type JobControlSelection, type CancellationRequest, type CancellationView, type TaskBinding } from "./jobControl";
// Typed harness API -- thin wrappers over the transport seam.
import { getActiveDiagnostic, clearDiagnostic } from "./operationalDiagnosticBus";
import { normalizeContextUsage } from "../components/conversation/contextUsageColors";
import { dropComposerDraft, noteSessionSeals } from "../components/conversation/composerDraftCache";
import {
  getJSON,
  getJSONSoft,
  postJSON,
  stream,
  withToken,
  uploadFile,
  chatEventsPath,
  sessionEventsPath,
  type StreamEvent,
  type ChatEventReplay as TransportChatEventReplay,
  type StoreEventsSince as TransportStoreEventsSince,
} from "./transport";
import {
  buildSessionSearchQuery,
  normalizeSessionSearchHits,
  type SessionSearchHit,
} from "./sessionSearch";
import type { SessionExportPayload } from "./sessionExport";
import { pluginInstallPayload } from "./pluginSourceUrls";

export type CommandApprovalDecision = {
  sessionId: string;
  workspaceRoot: string;
  commandHash: string;
  actionId: string;
  approvalId: string;
};

function commandApprovalBody(decision: CommandApprovalDecision) {
  return {
    session_id: decision.sessionId,
    workspace_root: decision.workspaceRoot,
    command_hash: decision.commandHash,
    approval_protocol: 1,
    expected_action_id: decision.actionId,
    expected_approval_id: decision.approvalId,
  };
}

export type { ChatEventFrame, StoreEvent } from "./transport";
export type { SessionSearchHit } from "./sessionSearch";

/** Mid-turn SSE ring replay payload (miss fields from GET /api/chat/events). */
export type ChatEventReplay = TransportChatEventReplay & {
  missed?: boolean;
  available?: boolean;
  code?: "ring_miss" | "generation_mismatch" | string;
};

/** Unified store cursor payload (GET /api/session/events). */
export type StoreEventsSince = TransportStoreEventsSince;

export type WorktreeCleanup = {
  removed: string[]; count: number; remaining: number;
  skipped: { path: string; reason: string }[];
};

export type Config = {
  session_id?: string | null;
  driver: string; reach: string; budget: number;
  models?: string[];
  /** Friendly names keyed by ``provider:model`` spec. Wire specs stay unchanged. */
  model_labels?: Record<string, string>;
  preflight?: string | null;
  repo?: string;
  swarm_adapter?: string;
  edit_engine?: "agentic" | "native";
  agentic_ready?: boolean;
  /** Full stack key or CURSOR_API_KEY — swarms/implement can run. */
  workers_ready?: boolean;
  /** Any keyed harness provider, including Pilot-only cursor-cli. */
  pilot_ready?: boolean;
  reasoning_effort?: ReasoningEffort;
  /** Per-model-spec reasoning-effort support map (keyed by "provider:model"). */
  reasoning_support?: Record<string, boolean>;
  /** Silent key-bootstrap failures from startup (server kept running). */
  key_bootstrap_issues?: { step: string; message: string }[];
  /** Marionette version of the checkout the backend runs from. */
  package_version?: string;
  /** Full git commit of that checkout, or "" when unknown. */
  checkout_sha?: string;
  /** Installed puppetmaster-ai version, or "" when unknown. */
  puppetmaster_version?: string;
};
export type ReasoningEffort = "none" | "low" | "medium" | "high" | "xhigh" | "max";
export type Settings = {
  driver: string;
  reach: string;
  budget: number;
  models: string[];
  model_labels?: Record<string, string>;
  auto_distill: boolean;
  reviewEditsBeforeApply?: boolean;
  autoVerify?: boolean;
  autoCommandGuard?: boolean;
  browserRealProfile?: boolean;
  hash_edit_enabled?: boolean;
  /** User opted into Jev. Off by default; never required. */
  jev_enabled?: boolean;
  /** Opt-in plus a stored OpenRouter key. Idle when opted in without a key. */
  jev_ready?: boolean;
  commandTimeout?: string;
  maxPilotSteps?: string;
  maxOutputTokens?: string;
  pilotToolBudget?: string;
  autoMaxTokens?: string;
  workerTokenBudget?: string;
  reasoning_effort?: ReasoningEffort;
  /** Worker effort. "auto": the pilot picks it for each dispatch. */
  swarm_reasoning_effort?: ReasoningEffort | "auto";
  compactionResidual?: "summary" | "hybrid" | "catalog";
  outputStyle?: "off" | "ste";
  wiki_auto?: boolean;
  state_dir: string;
  repo: string;
  has_api_key?: boolean;
  api_key_masked?: string;
  key_env_var?: string;
  preflight_ok?: boolean;
  bedrock?: BedrockStatus;
};

export type BedrockStatus = {
  configured: boolean;
  has_key: boolean;
  auth_mode?: string;
  masked?: string;
  has_bearer?: boolean;
  has_access_key?: boolean;
  has_session_token?: boolean;
  region?: string;
  aws_region?: string;
  bedrock_region?: string;
  model_id?: string;
  disconnected?: boolean;
};

/** Optional env probes — missing tools are prerequisites, not product failures. */
export type EnvironmentReadinessItem = {
  available: boolean;
  path?: string | null;
  remedy?: string;
};

export type EnvironmentReadiness = {
  browser: EnvironmentReadinessItem;
  python_analyzer: EnvironmentReadinessItem;
  typescript_analyzer: EnvironmentReadinessItem;
  workspace_root?: string;
};

export type AgentPlugin = {
  id: string;
  name: string;
  version: string;
  description: string;
  path: string;
  enabled: boolean;
  namespace: string;
  skill_count: number;
  mcp_count: number;
  diagnostics?: { scope: string; message: string }[];
  error?: string;
};

export type BedrockCredentials = {
  AWS_BEARER_TOKEN_BEDROCK?: string;
  AWS_ACCESS_KEY_ID?: string;
  AWS_SECRET_ACCESS_KEY?: string;
  AWS_SESSION_TOKEN?: string;
  AWS_REGION?: string;
  BEDROCK_REGION?: string;
  BEDROCK_MODEL_ID?: string;
};

export type PoolEntryPublic = {
  id: string;
  label: string;
  auth_type: string;
  source: string;
  priority: number;
  last_status?: string;
  last_error_code?: number | null;
  last_error_message?: string | null;
  request_count?: number;
  masked?: string;
  has_refresh?: boolean;
  /** False while the provider refuses the credential or a cooldown runs. */
  usable: boolean;
  /** True for the credential that the next request takes. */
  first: boolean;
};

export type AuthPoolPublic = {
  provider: string;
  /** The name of the Accounts row that owns the pool. */
  name?: string;
  strategy: string;
  oauth_capable?: boolean;
  /** In the order the pilot tries them. */
  entries: PoolEntryPublic[];
};

/** A provider that takes one more API key in its pool. */
export type PoolKeyProvider = { provider: string; name: string };

/** One state per account row (harness/accounts.py STATES). */
export type AccountState =
  | "signed_in"
  | "api_key"
  | "expired"
  | "rejected"
  | "limited"
  | "off"
  | "not_set"
  | "not_installed";

export type AccountMethod = "sign_in" | "api_key" | "cli_login";

/** The one primary action of a row; "" when the row works. */
export type AccountAction = "" | "sign_in" | "add_key" | "cli_login" | "turn_on" | "install";

/** Latest live probe of a row. */
export type AccountCheck = {
  ok: boolean;
  status: number | null;
  message: string;
  at: number;
};

export type AccountRow = {
  provider: string;
  name: string;
  state: AccountState;
  account: string;
  detail: string;
  action: AccountAction;
  methods: AccountMethod[];
  check: AccountCheck | null;
};

export type AccountReply = { row?: AccountRow; error?: string };

/** Latest live check of one stored credential. */
export type PoolEntryCheck = AccountCheck & { entry_id: string };

export type AuthPoolsResponse = {
  pools: AuthPoolPublic[];
  strategies?: string[];
  providers?: string[];
  key_providers?: PoolKeyProvider[];
};

export type PendingReviewHunk = {
  id: string;
  /** Server-assigned stable decision identity (content fingerprint + dup ordinal). */
  decision_id?: string;
  header: string;
  lines: string[];
  status: "pending" | "accept" | "reject";
};

export type PendingReviewFile = {
  path: string;
  hunks: PendingReviewHunk[];
};

export type PendingReview = {
  id: string;
  job_id: string;
  objective: string;
  files: PendingReviewFile[];
  created_at: number;
  /** Set when the last apply attempt failed; review stays pending for retry. */
  error?: string;
};
export type Task = {
  binding?: TaskBinding;
  id: string;
  role: string;
  instruction: string;
  status: string;
  adapter: string;
  /** Routed/driver model id when known (never bare agentic/native). */
  model?: string;
  completed_at?: string | null;
  /** Measured/estimated tokens for this worker (from usage arts). */
  tokens?: number;
  /** Usage-priced cost, or routing estimate while usage is absent. */
  est_cost_usd?: number;
  /** provider | live | static | default — how this task's dollars were derived. */
  cost_provenance?: "provider" | "live" | "static" | "default";
  /** True when the dollar figure is not a full provider receipt. */
  estimated?: boolean;
  /** Pre-run routing forecast — never spend. */
  route_forecast_usd?: number;
  error?: string;
  failure_stage?: string;
  failure_reason?: string;
  applied?: boolean;
  retryable?: boolean;
};
export type Job = {
  canonical_aliases?: string[];
  local_ref?: { job_id: string; incarnation: string };
  parent_ref?: { job_id: string; incarnation: string };
  metadata_key?: string;
  metadata_only?: boolean;
  cancellation_view?: CancellationView;
  read_status?: "unavailable";
  unavailable_fields?: ("artifacts" | "tasks")[];
  id: string;
  job_ref?: PublicJobRef;
  goal: string;
  /** running | completed | partial | failed | cancelled | timed_out | … */
  status: string;
  /** Harness chat that dispatched this job, when stamped. */
  session_id?: string;
  role?: string;
  adapter?: string;
  /** "harness" (Marionette-dispatched) or "cli" (Cursor MCP / terminal PM). */
  source?: "harness" | "cli" | string;
  /** True when this live row was merged from a foreign Puppetmaster store. */
  cross_project?: boolean;
  /** Puppetmaster project store that owns a CLI-merged row. */
  cli_state_dir?: string;
  /** Deepest task-payload cwd (workspace the job actually ran in). */
  cwd?: string;
  /** marionette | visibility_only — whether Marionette owns economic totals. */
  accounting_scope?: "marionette" | "visibility_only" | string;
  /** False when an admitted job must not bill Marionette meters (owned-but-unbilled). */
  accounting_owned?: boolean;
  created_at?: string | null;
  updated_at?: number | string | null;
  tokens?: number;
  est_cost_usd?: number;
  /** Measured provider/live spend when split from estimated (financial receipt). */
  measured_cost_usd?: number | null;
  /** Estimated/unpriced spend when split from measured (financial receipt). */
  estimated_cost_usd?: number | null;
  /** provider | live | static | default — how this job's dollars were derived. */
  cost_provenance?: "provider" | "live" | "static" | "default";
  /** True when the dollar figure is not a full provider receipt. */
  estimated?: boolean;
  /** Pre-run routing forecast — never spend. */
  route_forecast_usd?: number;
  financial_receipt?: Record<string, unknown>;
  model?: string;
  /** Prompt-cache hits on this job's usage-bearing artifacts. */
  tokens_cached?: number;
  /** Router baseline-vs-chosen savings for this job (balanced/cheap). */
  routing_saved_usd?: number;
  /** actual_usage | estimated | unknown — how routing decision value was measured. */
  routing_savings_basis?: "actual_usage" | "estimated" | "unknown";
  /** Model-selection value: worker usage at frontier baseline vs chosen model. */
  delegation_saved_usd?: number;
  /** actual_usage | unknown — how delegation value was measured. */
  delegation_savings_basis?: "actual_usage" | "estimated" | "unknown";
  /** Swarm prompt-cache savings priced from this job's usage x registry. */
  cache_saved_usd?: number;
  /** actual_usage | unknown — whether all cached tokens on this job were priced. */
  swarm_cache_savings_basis?: "actual_usage" | "estimated" | "unknown";
  /** Cache-read tokens on this job that have no trustworthy list rate. */
  swarm_cache_unpriced_tokens?: number;
  tool_output_tokens_saved?: number;
  tool_output_savings_usd?: number;
  tool_output_compactions?: number;
  task_count?: number;
  tasks?: Task[];
  /** Bounded nested worker tool rows (kind/goal/status only). */
  actions?: Array<{
    action_id: string;
    kind?: string;
    goal?: string;
    status?: string;
    duration_ms?: number | null;
    error?: string;
  }>;
  // /api/jobs sends an artifact COUNT; embedded views may send the full list.
  // Use the /api/artifacts endpoint to fetch details for a job.
  artifacts?: Artifact[] | number;
  // False on /api/swarm/live (slim routing+verdicts for in-progress and terminal).
  // Expand fetches /api/artifacts and flips this true.
  artifacts_complete?: boolean;
  // Puppetmaster's canonical artifact-quality verdict, computed from full raw artifacts.
  outcome?: {
    quality: "ok" | "degraded" | "empty" | "blocked" | string;
    trustworthy: boolean;
    reasons: string[];
    blocking_failures?: string[];
  };
  /** Validation reuse: fresh | reused | partial | invalidated (optional/backcompat). */
  reuse_status?: "fresh" | "reused" | "partial" | "invalidated" | string;
  /** Prior job whose findings were reused or partially reverified. */
  source_job_id?: string;
  /** Compact/truncated source validation fingerprint. */
  validation_fingerprint?: string;
  /** Compact/truncated volatile environment fingerprint. */
  environment_fingerprint?: string;
  /** Evidence paths invalidated for a partial reverify. */
  invalidated_paths?: string[];
  /** Explicit gate reason (fingerprint_match, subset_invalidated, ...). */
  reuse_reason?: string;
  /** Optional explicit acceptance criteria preserved from the dispatch. */
  acceptance_criteria?: string[];
  /** Background run_command / command-batch jobs (never a provider-swarm role). */
  job_kind?: "run_command" | "run_command_batch" | string;
  /** Pilot action id that registered this background command job. */
  action_id?: string;
  /** Secret-free sha256 fingerprint of the command string. */
  command_fingerprint?: string;
  /** Redacted/bounded command text safe for display. */
  command_preview?: string;
  /** Wall-clock start (seconds) when the command job was registered. */
  started_at?: number | string | null;
  /** Parent command-batch id when this row is a batch child. */
  batch_id?: string;
  /** Index within the parent command batch. */
  batch_index?: number;
  /** Aggregate batch: durable child job ids. */
  child_job_ids?: string[];
  /** Aggregate batch: secret-free child projections. */
  children?: Array<{
    job_id?: string;
    index?: number;
    command_fingerprint?: string;
    command_preview?: string;
    status?: string;
    exit_code?: number | string;
    terminal_receipt?: {
      status?: string;
      summary?: string;
      exit_code?: number | string;
      finished_at?: number;
    } | null;
  }>;
  child_count?: number;
  max_concurrency?: number;
  mixed_terminal?: boolean;
  /** Implement parallel_wave: mixed success+failure needs review. */
  review_required?: boolean;
  worker_provenance?: {
    failure_stage?: string;
    failure_reason?: string;
    http_status?: number | null;
    retry_after?: string;
    provider_request_id?: string;
    pm_job_id?: string;
    task_ids?: string[];
    provider?: string;
    model?: string;
    retryable?: boolean;
    retry_count?: number;
    partial_patch?: boolean;
    applied?: boolean;
    held_for_review?: boolean;
    event_names?: string[];
    files?: string[];
    error?: string;
  };
  failure_stage?: string;
  failure_reason?: string;
  retryable?: boolean;
  retry_count?: number;
  /** Durable terminal receipt once the command or wave settles. */
  terminal_receipt?: {
    status?: string;
    run_status?: string;
    exit_code?: number | string;
    summary?: string;
    finished_at?: number;
    output_chars?: number;
    spill_uri?: string;
    output_spilled?: boolean;
    child_statuses?: Record<string, number>;
    mixed_terminal?: boolean;
    review_required?: boolean;
    child_job_ids?: string[];
    terminal_job_ids?: string[];
    recovery?: string;
    had_launch_checkpoint?: boolean;
    children?: Array<{
      id?: string;
      goal?: string;
      status?: string;
      error?: string;
      failure_stage?: string;
      failure_reason?: string;
      model?: string;
      provider?: string;
      applied?: boolean;
      held_for_review?: boolean;
      retryable?: boolean;
      retry_count?: number;
      files?: string[];
    }>;
  } | null;
  /**
   * Wave 4 launch fact persisted before the child process can start.
   * Secret-free (fingerprint / action ids only).
   */
  launch_checkpoint?: {
    at?: number;
    phase?: string;
    running_at?: number;
    action_id?: string;
    command_fingerprint?: string;
    batch_id?: string;
  } | null;
  /** Restart/reattach recovery classification for command jobs. */
  recovery_state?: string;
  /** spill:// URI when stdout exceeded the inline capture budget. */
  spill_uri?: string;
  /** Bounded stdout preview when spilled or truncated. */
  output_preview?: string;
  /** Process exit code when known (number or numeric string from the wire). */
  exit_code?: number | string;
};
export type Artifact = {
  id?: string;
  type: string;
  headline: string;
  confidence?: number;
  created_by?: string;
  // Present on ROUTING (and some worker) artifacts so the GUI can group
  // router + router-fallback pairs into one display row per task.
  task_id?: string;
  model?: string;
  est_cost_usd?: number;
  role?: string;
  rejected?: { model: string; reason: string }[];
  detail?: any;
  // ROUTING pin/route attribution. Fail closed in the tracker when missing:
  // never claim "Router pick" without an attested policy.
  policy?: string;
  provider?: string;
  adapter?: string;
  /** Provider wire slug when distinct from registry `model` (ROUTING). */
  adapter_model_name?: string;
  // Present only for patch artifacts: the list of touched files and a parsed
  // diffstat so job cards can show "3 files +40 -12" instead of truncated text.
  files?: string[] | null;
  diffstat?: { files: number; insertions: number; deletions: number } | null;
  // Verification verdicts: "result" is failed/blocked/pass, "failure" is the
  // machine class (no_model, billing_or_quota, ...). Used to render a swarm
  // whose every worker fast-failed as a failed run, not a green "done".
  result?: string;
  failure?: string;
  /** Lightweight parent-job pointer for finding/risk/decision (no spend fields). */
  execution_ref?: {
    job_id: string;
    task_id?: string;
    terminal_artifact_id?: string;
  };
  reuse_status?: "fresh" | "reused" | "partial" | "invalidated" | string;
  source_job_id?: string;
  validation_fingerprint?: string;
};
// Job.artifacts is a count in /api/jobs but a full list in /swarm/live; this
// narrows to the embedded list (empty when the payload only carried a count).
export function jobArtifactList(j: Job): Artifact[] {
  return Array.isArray(j.artifacts) ? j.artifacts : [];
}
export type SwarmLive = {
  read_status?: "unavailable";
  session: {
    read_status?: "unavailable";
    job_coverage?: { expected: number | null; read: number };
    tokens_used: number;
    est_cost_usd: number;
    cost_source?: "provider" | "estimated" | "mixed" | "plan_estimated";
    /** live | static | default — how display rates were resolved. */
    price_source?: "live" | "static" | "default" | "unknown";
    /** True when spend is not a full provider receipt. */
    estimated?: boolean;
    driver?: string;
    tokens_cached?: number;
    /** Pilot prompt-input tokens (exclusive of worker-folded split). */
    pilot_input_tokens?: number;
    /** Pilot-only prompt-cache read tokens (exclusive of swarm store jobs). */
    pilot_cache_read_tokens?: number;
    /** Pilot cache-read / pilot input. Omitted when input denominator unknown. */
    pilot_cache_hit_ratio?: number | null;
    /** Swarm store-job prompt-input tokens (authoritative per-task dedupe). */
    swarm_input_tokens?: number;
    /** Swarm store-job prompt-cache read tokens (authoritative per-task dedupe). */
    swarm_cache_read_tokens?: number;
    /** Swarm cache-read / swarm input. Omitted when input denominator unknown. */
    swarm_cache_hit_ratio?: number | null;
    /** Combined pilot+swarm prompt-input tokens (no output). */
    prompt_input_tokens?: number;
    /** Combined pilot+swarm prompt-cache read tokens. */
    prompt_cache_read_tokens?: number;
    /** Combined cache-read / prompt input when both lane denominators are complete. */
    prompt_cache_hit_ratio?: number | null;
    cache_savings_usd?: number;
    /** Uncapped catalog/list-price cache value (grows with cached tokens). */
    cache_savings_gross_usd?: number;
    /** catalog | capped | unknown — how reconciled cache savings were attributed. */
    cache_savings_basis?: "catalog" | "capped" | "unknown";
    routing_saved_usd?: number;
    /** actual_usage | estimated | unknown — how routing decision value was measured. */
    routing_savings_basis?: "actual_usage" | "estimated" | "unknown";
    routing_tokens_compared?: number;
    delegation_saved_usd?: number;
    /** actual_usage | unknown — how delegation value was measured. */
    delegation_savings_basis?: "actual_usage" | "estimated" | "unknown";
    delegation_tokens_compared?: number;
    cache_saved_usd_swarm?: number;
    /** actual_usage | unknown — how swarm cache savings were priced. */
    swarm_cache_savings_basis?: "actual_usage" | "estimated" | "unknown";
    /** Swarm cache-read tokens that could not be priced (honest unknown basis). */
    swarm_cache_unpriced_tokens?: number;
    tool_output_tokens_saved?: number;
    tool_output_savings_usd?: number;
    tool_output_compactions?: number;
  };
  jobs: Job[];
};
export type WorkspaceInfo = {
  repo: string;
  branch: string;
  is_git: boolean;
  /** True when `.git` exists but HEAD has no commits yet. */
  head_unborn?: boolean;
  codegraph_status: string;
  recents?: string[];
  home?: string;
  /** Set while a nested session is open: its worktree and that worktree's
   *  branch. ``repo`` and ``branch`` stay on the parent project. */
  session_repo?: string;
  session_branch?: string;
};

export type Workspace = {
  name: string;
  branch: string;
  active: boolean;
  dirty?: boolean;
  /** Sibling worktree path when this branch is checked out elsewhere. */
  worktree_path?: string;
};
export type SessionForkPreview = { revision: string; boundaries: { event_id: number; label: string; role: string }[] };

/** Child link on a nested session row (see docs/design/nested-sessions.md). */
export type NestStatus = "working" | "done" | "failed" | "stopped";
export type SessionNest = { parent_id: string; name: string; todo?: string; status?: NestStatus; report?: string; branch?: string; worktree?: string; updated?: number };
/** A child of the asked-about session, with live status. */
export type NestedChild = { id: string; title: string; name: string; status: NestStatus; report: string; todo: string; branch: string; worktree: string; updated: number };
export type Session = { sealed?: boolean; nest?: SessionNest; forked_from?: { parent_id: string; at_event_id: number; revision?: string }; id: string; title: string; title_user?: boolean; created: number; active?: boolean; archived?: boolean; repo?: string; branch?: string; workspace_root?: string; input_tokens?: number; output_tokens?: number; cache_read_tokens?: number; estimated_cost_usd?: number; preview?: string; updated?: number; pilot_preferences?: { driver?: string; reasoning_effort?: ReasoningEffort } };

export type AdviceReceipt = {
  session_id: string;
  request_id: string;
  question: string;
  snapshot_sha256: string;
  status: "pending" | "running" | "cancelling" | "cancelled" | "succeeded" | "failed" | "interrupted";
  model: string;
  answer: string;
  error: string;
  created_at: number;
  wire_calls: number;
  tools_enabled: false;
  usage: { tokens_in: number | null; tokens_out: number | null; cost_usd: number | null; cost_source: string; usage_source: string };
};

export type SessionGoal = {
  text: string;
  status: "active" | "paused" | "complete" | "cleared" | string;
  created_at?: number;
  updated_at?: number;
  token_count?: number;
  elapsed_seconds?: number;
  continuation_count?: number;
  token_budget?: number | null;
};

export type DeliveryMode = "auto" | "steer" | "follow_up" | "interrupt";

export type TurnInputMode = "start_or_steer" | "start_if_idle" | "steer";

export type SessionLoopMode = "interval" | "self_paced";

export type SessionLoop = {
  enabled: boolean;
  mode?: SessionLoopMode | null;
  prompt?: string;
  interval_seconds?: number | null;
  until?: number | null;
  last_response_digest?: string | null;
};

export type SessionState = {
  state: "idle" | "thinking" | "awaiting_swarm";
  pending_swarms: boolean;
  // Explicit self-edit restart latch (armed by persist/restart). Plain GETs
  // peek; only ?consume_resume=1 clears it (Conversation resume schedule).
  resume_pending?: boolean;
  // Per-session runner liveness from SessionRunnerRegistry (multi-session Phase B).
  // "attaching" = deferred cold pilot build (not a user turn — no thinking chrome).
  runners?: Record<string, "running" | "idle" | "attaching" | "missing">;
  // Active VIEW session id — StatusBar must not treat background runners as
  // the active view thinking.
  active_view_id?: string | null;
  // Sticky session GOAL (chip-ready); distinct from Schedule.objective / Job.goal.
  goal?: SessionGoal;
  todos?: SessionTodoSnapshot;
  // Nested sessions: change counter, children of the asked-about session,
  // and its parent when it is a child.
  nest?: { rev: number; children?: NestedChild[]; parent_id?: string };
};

export type SessionTodoStatus = "pending" | "in_progress" | "completed" | "abandoned" | "blocked";

export type SessionTodoItem = {
  content: string;
  status: SessionTodoStatus;
  blocker?: string;
  /** Nested session that owns this step. */
  session?: string;
  session_name?: string;
};

export type SessionTodoPhase = {
  name: string;
  tasks: SessionTodoItem[];
};

export type SessionTodoSnapshot = {
  op?: string | null;
  phases: SessionTodoPhase[];
  storage?: string;
  next?: string | null;
};

export type SwarmResultData = {
  job_id: string;
  applied: boolean;
  files: string[];
  summary: string;
  error: string | null;
  objective?: string;
  /** Patch parked in DiffReview — not a failed apply. */
  held_for_review?: boolean;
  /** Findings-accepted analysis with no patch — not a failed apply. */
  analysis_ok?: boolean;
  reuse_status?: "fresh" | "reused" | "partial" | "invalidated" | string;
  source_job_id?: string;
  validation_fingerprint?: string;
  environment_fingerprint?: string;
  invalidated_paths?: string[];
  reuse_reason?: string;
  acceptance_criteria?: string[];
};

export type SwarmResultEvent = {
  kind: "swarm_result";
  data: SwarmResultData;
};

export type SwarmResultsResponse = {
  results: SwarmResultEvent[];
};

export type PlatformAdapter = {
  name: string;
  enabled: boolean;
  implement_capable: boolean;
  available: boolean;
  note: string;
};

export type GitStatus = {
  gh_available: boolean;
  gh_user: string | null;
  wiki_repo: string | null;
  connected: boolean;
  html_url: string | null;
};

export type GitConnectResponse = GitStatus & {
  device_code?: string;
  user_code?: string;
  verification_uri?: string;
  interval?: number;
  expires_in?: number;
  error?: string;
};

export type GitPollResponse = GitStatus & {
  status?: string;
  error?: string;
};

export type Worktree = {
  path: string;
  branch: string;
  head: string;
  is_main: boolean;
  locked: boolean;
};

export type Hook = {
  id: string;
  event: string;
  /** The server parses a submitted string into argv, so stored hooks are a list.
   *  Pre-parse records on disk may still be a bare string. */
  command: string | string[];
  enabled: boolean;
};

/** One display/edit line for a hook command, whichever shape it was stored in. */
export function hookCommandText(command: Hook["command"]): string {
  return Array.isArray(command) ? command.join(" ") : command;
}

export type ScheduleInfo = {
  interval_seconds?: number;
  id: string;
  name: string;
  objective: string;
  cron: string;
  repo?: string;
  swarm_adapter?: string;
  driver?: string;
  delivery_mode?: string;
  enabled: boolean;
  timezone?: string;
  timezone_mode?: "host_local" | "iana";
  revision?: number;
  display_status?: string;
  last_status?: string;
  last_run_at?: number;
  last_fire_at?: number;
  next_fires?: string[];
  max_tokens?: number;
  max_seconds?: number;
  max_swarms?: number;
  missed_policy?: string;
  continuity_digest?: string;
  notepad?: string;
  monitor_mode?: boolean;
  failure_deliver?: "route" | "suppress" | string;
};

export type ScheduleWrite = Pick<ScheduleInfo, "name" | "objective" | "cron"> & {
  interval_seconds?: number;
  request_id?: string;
  repo: string;
  timezone?: string;
  enabled?: boolean;
  swarm_adapter?: string;
  driver?: string;
  max_tokens?: number;
  max_seconds?: number;
  max_swarms?: number;
  missed_policy?: string;
  notepad?: string;
  monitor_mode?: boolean;
  failure_deliver?: string;
};

export type ScheduleRun = {
  session_id?: string;
  result_text?: string;
  usage_receipt?: { cost_usd?: number | null; source?: string; tokens_in?: number; tokens_out?: number };
  id: string;
  schedule_id?: string;
  status: string;
  halt_reason?: string;
  started_at?: number;
  ended_at?: number;
  cycles?: number;
  tokens_used?: number;
  swarms_used?: number;
};

export type ProviderInfo = {
  name: string;
  display_name?: string;
  env_var: string;
  base_url: string;
  has_key: boolean;
  masked?: string;
  api_mode: string;
  has_env?: boolean;
  disconnected?: boolean;
  worker_capability?: "full_stack" | "pilot_only" | "platform_worker";
  worker_capability_label?: string;
  worker_capability_hint?: string;
};

export type ProviderKeyResult = {
  ok: boolean;
  provider: string;
  has_key: boolean;
  masked: string;
};

export type ProbeModel = {
  id: string;
};

export type ProbeResult = {
  provider: string;
  models: ProbeModel[];
  source: "live" | "static";
  error?: string;
};

export type RegistryModel = {
  id: string;
  adapter: string;
  adapter_model_name?: string;
  capability_score: number;
  tags?: string[];
  input_per_mtok_usd?: number;
  output_per_mtok_usd?: number;
  notes?: string;
};

export type RolesConfig = {
  roles: Record<string, number>;
  policies: string[];
  routing_policy: string;
  overrides: Record<string, number>;
};

export type PilotValidateResult = {
  valid: boolean;
  resolved_model_id: string | null;
  provider: string | null;
  reason: string;
};

export type RecommendResult = {
  pilot: string;
  pilot_driver: string;
  roles: Record<string, string>;
};

/** One group of ledger rows (a route, purpose, job, or the plan/local totals). */
export type LedgerBucket = {
  calls: number;
  tokens: number;
  input_uncached: number;
  cache_read: number;
  cache_write: number;
  output: number;
  cache_hit: number | null;
  /** Cash that left the wallet (plan and local rows contribute $0). */
  cash_usd: number;
  /** The same calls at the provider's list rate (rows with a published rate). */
  list_usd: number;
  list_unpriced_calls: number;
  unpriced_calls: number;
  reported_calls: number;
};

export type LedgerBilling = "metered" | "plan" | "local";

/** The session's usage ledger view (harness.usage_ledger.summary). */
export type LedgerView = {
  session_id: string;
  calls: number;
  spent_usd: number;
  spent_exact: boolean;
  spent_confidence: "none" | "reported" | "computed" | "mixed";
  unpriced_calls: number;
  tokens: number;
  cache_hit: number | null;
  plan: LedgerBucket;
  local: LedgerBucket;
  by_route: Array<LedgerBucket & { billing: LedgerBilling; provider: string; model: string }>;
  by_purpose: Record<string, LedgerBucket>;
  by_job: Record<string, LedgerBucket>;
  since: number | null;
  reconcile?: {
    openrouter?: {
      day: { ledger_usd: number; account_usd: number; unrecorded_usd: number };
      month: { ledger_usd: number; account_usd: number; unrecorded_usd: number };
    } | null;
  };
};

export type UsageData = {
  /** The active session's usage ledger (every recorded call, priced at call time). */
  ledger?: LedgerView;
  session: {
    nominal_cost_usd?: number;
    plan_billing?: boolean;
    accounting_scope?: 'conversation';
    list_price_complete?: boolean;
    read_status?: "unavailable";
    job_coverage?: { expected: number | null; read: number };
    tokens_used: number;
    est_cost_usd: number;
    /** provider = billed usage.cost; estimated = token*catalog; mixed = both; plan_estimated = subscription credits (no API receipt). */
    cost_source?: "provider" | "estimated" | "mixed" | "plan_estimated";
    /** live = OpenRouter rates; static = eval catalog; default = hardcoded 0.5/2.0. */
    price_source?: "live" | "static" | "default" | "unknown";
    /** True when spend is not a full provider receipt (or rates defaulted). */
    estimated?: boolean;
    driver: string;
    price_in: number;
    price_out: number;
    /** Locked cumulative spend per pilot that actually ran. */
    pilot_by_model?: Array<{
      model: string;
      est_cost_usd: number;
      tokens_used?: number;
      tokens_in?: number;
      tokens_out?: number;
      tokens_cached?: number;
    }>;
    /** App-run swarm jobs, priced from store usage (not the locked pilot). */
    swarm_by_model?: Array<{
      model: string;
      est_cost_usd: number;
      tokens_used?: number;
      calls?: number;
    }>;
    swarm_cost_usd?: number;
    tokens_cached?: number;
    /** Pilot prompt-input tokens (exclusive of worker-folded split). */
    pilot_input_tokens?: number;
    /** Pilot-only prompt-cache read tokens (exclusive of swarm store jobs). */
    pilot_cache_read_tokens?: number;
    /** Pilot cache-read / pilot input. Omitted/null when input denominator unknown. */
    pilot_cache_hit_ratio?: number | null;
    /** Swarm store-job prompt-input tokens (authoritative per-task dedupe). */
    swarm_input_tokens?: number;
    /** Swarm store-job prompt-cache read tokens (authoritative per-task dedupe). */
    swarm_cache_read_tokens?: number;
    /** Swarm cache-read / swarm input. Omitted/null when input denominator unknown. */
    swarm_cache_hit_ratio?: number | null;
    /** Combined pilot+swarm prompt-input tokens (no output). */
    prompt_input_tokens?: number;
    /** Combined pilot+swarm prompt-cache read tokens. */
    prompt_cache_read_tokens?: number;
    /** Combined cache-read / prompt input when both lane denominators are complete. */
    prompt_cache_hit_ratio?: number | null;
    cache_savings_usd?: number;
    /** Uncapped catalog/list-price cache value (grows with cached tokens). */
    cache_savings_gross_usd?: number;
    /** catalog = uncapped estimate; capped = limited to provider spend; unknown = provider net ≤ 0. */
    cache_savings_basis?: "catalog" | "capped" | "unknown";
    /** Router baseline-vs-chosen list-price value (balanced/cheap policies only). */
    routing_saved_usd?: number;
    /** actual_usage | estimated | unknown — how routing decision value was measured. */
    routing_savings_basis?: "actual_usage" | "estimated" | "unknown";
    /** Tokens used in actual-usage routing counterfactuals. */
    routing_tokens_compared?: number;
    /** Model-selection value: worker usage at frontier baseline vs chosen model. */
    delegation_saved_usd?: number;
    /** actual_usage | unknown — how delegation value was measured. */
    delegation_savings_basis?: "actual_usage" | "estimated" | "unknown";
    /** Tokens used in delegation/model-selection counterfactuals. */
    delegation_tokens_compared?: number;
    /** Swarm prompt-cache savings priced from usage artifacts x registry. */
    cache_saved_usd_swarm?: number;
    /** actual_usage | unknown — how swarm cache savings were priced. */
    swarm_cache_savings_basis?: "actual_usage" | "estimated" | "unknown";
    /** Swarm cache-read tokens that could not be priced (honest unknown basis). */
    swarm_cache_unpriced_tokens?: number;
    tool_output_tokens_saved?: number;
    tool_output_savings_usd?: number;
    tool_output_compactions?: number;
    history_compactions?: number;
    history_tokens_saved?: number;
    /** Cache-bust tokens from history compaction journal (telemetry). */
    history_cache_bust_tokens?: number;
    /** Anti-thrash events from history compaction journal (telemetry). */
    history_thrash_events?: number;
    /** Measured summarizer USD only — never inferred from tokens. */
    history_compaction_cost_usd?: number;
    spill_count?: number;
    spill_chars?: number;
    evals_recorded?: number;
    evals_failed?: number;
    memory_layers?: Record<string, { bytes?: number; entries?: number; components?: Record<string, number> }>;
    compaction_advice?: {
      level?: string;
      hot_ratio?: number;
      l1_bytes?: number;
      l3_reclaimed_bytes?: number;
      reasons?: string[];
      needs_intervention?: boolean;
      warning_reason?: string;
      budget_kind?: "absolute" | "percent" | "l1" | "";
      budget_tokens?: number;
    };
    history_compaction_ran?: boolean;
    /** estimated — AGNT standing floor / TTL fields (HARNESS_STANDING_ECONOMICS). */
    standing_economics_basis?: "estimated";
    standing_system_tokens?: number;
    standing_tool_tokens?: number;
    standing_floor_tokens?: number;
    standing_floor_cost_usd?: number;
    standing_floor_cost_cached_usd?: number;
    prompt_cache_ttl_ms?: number;
    prompt_cache_age_ms?: number;
    prompt_cache_expires_in_ms?: number;
    prompt_cache_state?: "warm" | "expired";
  };
  // Lifetime running total for the active chat session (persisted across
  // app restarts/updates, unlike `session` which is boot-scoped).
  session_total?: Partial<UsageData['session']> & {
    read_status?: "unavailable";
    session_id?: string;
    est_cost_usd: number;
    input_tokens: number;
    output_tokens: number;
  } | null;
  jobs: {
    job_id: string;
    tokens: number;
    est_cost_usd: number;
    cost_provenance?: "provider" | "live" | "static" | "default";
    estimated?: boolean;
  }[];
};

export type EconomicsScope = "repo" | "window30" | "all_projects" | "conversation";

export type EconomicsJobRow = {
  job_id?: string;
  status?: string;
  source?: string;
  accounting_owned?: boolean;
  accounting_scope?: "marionette" | "visibility_only" | string;
  models?: Array<{
    model_id?: string;
    billing?: string;
    calls?: number;
    tokens_in?: number;
    tokens_out?: number;
  }>;
  billing?: string[];
  tokens?: number | null;
  actual_marginal_usd?: number | null;
  measured_cost_usd?: number | null;
  estimated_cost_usd?: number | null;
  priced_tasks?: number | null;
  unpriced_tasks?: number | null;
  measured_runs?: number | null;
  estimated_runs?: number | null;
  cost_basis?: string | null;
  counterfactual?: {
    reference_model_id?: string;
    reference_priced?: boolean;
    naive_cost_usd?: number | null;
    actual_cost_usd?: number | null;
    avoided_usd?: number | null;
  } | null;
  typed_artifacts?: number | null;
  tokens_per_typed_artifact?: number | null;
  degraded_rate?: number | null;
  degraded_tasks?: number | null;
};

export type EconomicsData = {
  repo?: string;
  scope?: EconomicsScope | string;
  /** Where PM savings were aggregated. Conversation jobs use repo-lifetime savings. */
  savings_scope?: EconomicsScope | string;
  window_days?: number | null;
  all_projects?: boolean;
  available?: boolean;
  error?: string;
  savings?: {
    jobs_considered?: number;
    routing?: {
      saved_usd?: number;
      baseline_usd?: number;
      plan_routed_tasks?: number;
    };
    routing_pct_cheaper?: number;
    codegraph?: {
      dollars_saved_est?: number;
    };
    counterfactual?: {
      reference_model_id?: string;
      avoided_usd?: number | null;
    } | null;
  } | null;
  counterfactual?: {
    reference_model_id?: string;
    reference_priced?: boolean;
    naive_cost_usd?: number | null;
    actual_cost_usd?: number | null;
    avoided_usd?: number | null;
    tasks?: number;
    jobs?: number;
    measured_cost_usd?: number | null;
    estimated_cost_usd?: number | null;
    spend_basis?: "measured_usage_x_registry_price" | "estimated" | "mixed" | "plan" | string;
    label?: string;
  } | null;
  counterfactual_source?: "job_financial_reports" | "routing_report" | "unavailable" | string;
  counterfactual_status?: "ok" | "routing_report" | "incomplete" | "mixed_reference" | "receipt_mismatch" | "unavailable" | string;
  recent_jobs?: EconomicsJobRow[];
  recent_jobs_total?: number;
  owned_jobs_considered?: number;
  owned_actual_marginal_usd?: number | null;
  owned_avoided_usd?: number | null;
  labels?: Record<string, string>;
};

export type Checkpoint = {
  id: string;
  label: string;
  trigger: string;
  timestamp: number;
  head: string | null;
  session_id?: string;
  repo_hash?: string;
};

export type CheckpointDiffFile = {
  path: string;
  status: "modified" | "added" | "removed";
};

export type CheckpointDiff = {
  ok: boolean;
  diff: string;
  files: CheckpointDiffFile[];
  truncated: boolean;
  error?: string;
};

export type ModelCatalogEntry = {
  provider: string;
  provider_display: string;
  model: string;
  name?: string;
  spec: string;
  available: boolean;
  enabled: boolean;
  context_window?: number | null;
  pricing?: { prompt?: number; completion?: number } | null;
  price_in?: number | null;
  price_out?: number | null;
  source?: string | null;
  status?: string | null;
  provider_metadata?: Record<string, unknown> | null;
  error?: string | null;
};

export type ModelCatalogResponse = {
  catalog: ModelCatalogEntry[];
  all: ModelCatalogEntry[];
  enabled: string[];
};

export type LocalModelCommand =
  | { type: "probe"; url: string; api_key?: string; accept_lan?: boolean; accept_remote?: boolean }
  | {
      type: "save_external";
      url: string;
      api_key?: string;
      accept_lan?: boolean;
      accept_remote?: boolean;
      model?: string;
      name?: string;
      context_length?: number;
    }
  | { type: "install"; target?: "runtime" | "model" | "all"; model_id: string }
  | { type: "cancel"; target?: "runtime" | "model" | "all" }
  | { type: "start" }
  | { type: "stop" }
  | { type: "restart" }
  | { type: "remove"; target: "model" | "runtime" | "all"; endpoint_id?: string }
  | { type: "activate"; spec: string }
  | { type: "verify_tool_calling"; spec: string }
  | { type: "set_policy"; idle_timeout_minutes: number }
  | { type: "set_context"; endpoint_id: string; context_length: number }
  | { type: "set_sampling"; endpoint_id: string; model: string; sampling: LocalSampling };

/** Per-model request sampling overrides; an absent field defers to the server default. */
export type LocalSampling = {
  temperature?: number;
  top_p?: number;
  frequency_penalty?: number;
  reasoning_budget_tokens?: number;
};

export const LOCAL_TOOL_CALLING_STATUSES = [
  "unverified",
  "verified",
  "unsupported",
  "error",
] as const;

export type LocalToolCallingStatus = (typeof LOCAL_TOOL_CALLING_STATUSES)[number];

export type LocalToolCalling = {
  status: LocalToolCallingStatus;
  reason?: string;
  checked_at?: number | null;
};

export function isLocalToolCallingStatus(value: unknown): value is LocalToolCallingStatus {
  return typeof value === "string" && (LOCAL_TOOL_CALLING_STATUSES as readonly string[]).includes(value);
}

export function parseLocalToolCalling(value: unknown): LocalToolCalling {
  if (typeof value !== "object" || value === null) {
    return { status: "unverified", reason: "", checked_at: null };
  }
  const raw = value as Record<string, unknown>;
  const status = isLocalToolCallingStatus(raw.status) ? raw.status : "unverified";
  const reason = typeof raw.reason === "string" ? raw.reason : "";
  const checkedAt = raw.checked_at;
  const checked_at = typeof checkedAt === "number" && Number.isFinite(checkedAt) ? checkedAt : null;
  return { status, reason, checked_at };
}

export type LocalCatalogModel = {
  id: string;
  name: string;
  quant?: string;
  size?: number;
  context_length?: number;
  min_ram_gb?: number;
  min_disk_bytes?: number;
  source?: string;
  trust?: string;
};

export type LocalModelHardware = {
  os: string;
  arch: string;
  platform_key: string;
  ram_bytes?: number | null;
  disk_free_bytes?: number | null;
  accelerator: string;
  supported: boolean;
  unsupported_reason?: string;
  min_ram_gb?: number;
  runtime_available?: boolean;
};

export type LocalModelDownload = {
  filename?: string;
  bytes?: number;
  total?: number;
  phase?: string;
};

export type LocalManagedLifecycle = {
  idle_timeout_minutes: number;
  idle_timeout_enabled: boolean;
  active_requests: number;
  last_activity_at: number | null;
  idle_deadline_at: number | null;
  idle_remaining_seconds: number | null;
  observed_at: number;
  lifecycle_error: string | null;
} & (
  | { residency: "stopped"; stop_reason: "inactivity" | null }
  | { residency: "running" | "starting" | "stopping" | "unknown" | "error"; stop_reason: null }
);

export type LocalManagedState = LocalManagedLifecycle & {
  runtime: { status: string; path?: string; error?: string | null; platform?: string; release?: string };
  model: { status: string; id?: string; path?: string; error?: string | null };
  process?: {
    pid?: number | null;
    port?: number | null;
    host?: string;
    healthy?: boolean;
    context_length?: number | null;
  } | null;
  downloads?: Record<string, LocalModelDownload>;
  usable?: boolean;
  spec?: string;
};

export type LocalExternalEndpoint = {
  id: string;
  name?: string;
  vendor: string;
  base_url: string;
  models: string[];
  selected_model?: string;
  context_length?: number | null;
  has_key?: boolean;
  lan_accepted?: boolean;
  remote_accepted?: boolean;
  kind?: string;
  requires_key?: boolean;
  last_error?: string | null;
  healthy?: boolean;
  tool_calling?: unknown;
  sampling?: Record<string, LocalSampling>;
};

export type LocalModelsSnapshot = {
  hardware: LocalModelHardware;
  catalog: {
    runtime_release?: string;
    runtime?: { filename?: string; size?: number; platform?: string; backend?: string } | null;
    models?: LocalCatalogModel[];
    model?: { id?: string; name?: string; size?: number; quant?: string; context_length?: number } | null;
  };
  managed: LocalManagedState;
  externals: LocalExternalEndpoint[];
  active_spec?: string;
  usable_specs?: string[];
  event_cursor?: number;
  events?: LocalModelEvent[];
  error?: string;
  code?: string;
};

export type LocalModelEvent = {
  cursor: number;
  kind: string;
  data?: Record<string, unknown>;
  ts?: number;
};

export type LocalModelStreamFrame = {
  kind: string;
  cursor?: number;
  snapshot?: LocalModelsSnapshot;
  data?: Record<string, unknown>;
  ts?: number;
};

export type LocalModelProbeResult = {
  ok: boolean;
  url: string;
  vendor: string;
  models: string[];
  context_length?: number | null;
  kind?: string;
  requires_lan?: boolean;
  requires_remote?: boolean;
  error?: string;
  code?: string;
};

export type CodegraphStatus = {
  indexed: boolean;
  status: "ready" | "indexing" | "unsupported" | "needs_scope" | "none";
  reason?: string | null;
  preflight?: {
    verdict?: string;
    reason?: string;
    suggested_roots?: string[];
    suggested_excludes?: string[];
  } | null;
  suggested_action?: {
    kind?: string;
    path?: string;
    excludes?: string[];
  } | null;
  nodes: number | null;
  edges: number | null;
  files: number | null;
  languages: string[] | null;
  last_indexed: string | null;
  repo: string;
};

export type WikiGraphData = {
  configured: boolean;
  status: "ok" | "not_configured" | "error" | "needs_auth";
  nodes: { id: string; title: string; section?: string; tags?: string[] }[];
  edges: { source: string; target: string }[];
  error?: string;
  base_url?: string;
  hint?: string;
  viewer_tier?: string;
  viewer_is_owner?: boolean;
  needs_owner_token?: boolean;
  page_count?: number;
};

/** Lightweight wiki strip payload (counts only; no full graph). */
export type WikiStatusData = {
  configured: boolean;
  status: "ok" | "not_configured" | "error" | "needs_auth";
  page_count: number;
  link_count: number;
  error?: string;
  retryable?: boolean;
  base_url?: string;
  hint?: string;
  viewer_tier?: string;
  viewer_is_owner?: boolean;
  needs_owner_token?: boolean;
};

export type ContextCategory = {
  name: string;
  tokens: number;
};

export type ContextUsageResponse = {
  total: number;
  limit: number;
  /** Context size that starts automatic compaction (75% of the window or less). */
  compaction_trigger_tokens?: number;
  categories: ContextCategory[];
  tool_output_tokens_saved?: number;
  tool_output_savings_usd?: number;
  tool_output_compactions?: number;
  history_compactions?: number;
  history_tokens_saved?: number;
  spill_count?: number;
  spill_chars?: number;
  compaction_advice?: {
    level?: string;
    needs_intervention?: boolean;
    budget_kind?: "absolute" | "percent" | "l1" | "";
    budget_tokens?: number;
    warning_reason?: string;
    reasons?: string[];
    acked_manual_compact?: boolean;
  };
};

// Above this many characters, a chat message / autopilot objective is routed
// through POST /api/chat/stash instead of the SSE GET's query string -- see
// api.chat() for why (URL length limits silently drop large pastes).
const CHAT_STASH_THRESHOLD = 4000;

export type QueueRecovery = { kind: "legacy" | "unreadable"; path: string; content: string | null };
/**
 * A read-only GET that joins an identical request already in flight. Several
 * components ask for the same state at the same instant (a session switch
 * issued six identical /api/session/state requests).
 */
const inFlightGets = new Map<string, Promise<unknown>>();
export function sharedGet<T>(path: string): Promise<T> {
  const existing = inFlightGets.get(path);
  if (existing) return existing as Promise<T>;
  const request = getJSON<T>(path).finally(() => {
    if (inFlightGets.get(path) === request) inFlightGets.delete(path);
  });
  inFlightGets.set(path, request);
  return request;
}

export type InputDocument = { ref: string; name?: string } | { path: string; name?: string; sha256?: string; byte_length?: number };
export type InputSubmission = { original_text?: string; session_id?: string; documents?: InputDocument[]; retry_key?: string; input_id?: string; handoff_token?: string };

function inputQuery(input: InputSubmission): string {
  const query = new URLSearchParams();
  if (input.original_text !== undefined) query.set("original_text", input.original_text);
  if (input.documents?.length) query.set("documents", JSON.stringify(input.documents));
  if (input.session_id) query.set("session_id", input.session_id);
  if (input.retry_key) query.set("retry_key", input.retry_key);
  if (input.input_id) query.set("input_id", input.input_id);
  if (input.handoff_token) query.set("handoff_token", input.handoff_token);
  return query.size ? `&${query}` : "";
}

export type InputAttachment = {
  ref: string;
  kind: "image" | "document";
  name: string;
  byte_length: number;
  sha256: string;
};
export type InputReceipt = {
  id: string;
  original_text: string;
  delivery_text?: string;
  attachments: InputAttachment[];
  model: string;
  retry_key?: string;
  payload_digest: string;
  created_at: number;
  status: "accepted" | "delivering" | "injected" | "dropped" | "uncertain";
  reason: string;
  held: boolean;
};
export type ServerQueueItem = {
  id: string;
  input_id?: string;
  text: string;
  images?: string[];
  documents?: string[];
  model?: string;
};
export type QueueReadResult =
  | { ok: true; state?: "ready"; available?: true; session_id: string; items: ServerQueueItem[]; recovery: QueueRecovery[]; receipts?: InputReceipt[]; steers?: ServerQueueItem[]; held_items?: ServerQueueItem[] }
  | { ok: true; state: "loading"; available: false; session_id: string }
  | { ok: false; state?: "error"; available?: false; session_id: string; code: string; error: string; recovery: QueueRecovery[] };

function notedSessions(rows: Session[]): Session[] {
  if (Array.isArray(rows)) noteSessionSeals(rows);
  return rows;
}

export const api = {
  providers: () => getJSON<ProviderInfo[]>("/api/providers"),
  probeProvider: (provider: string) => postJSON<ProbeResult>("/api/providers/probe", { provider }),
  setProviderKey: (provider: string, api_key: string) => postJSON<ProviderKeyResult>("/api/providers/key", { provider, api_key }),
  clearProviderKey: (provider: string) => postJSON<ProviderKeyResult>("/api/providers/key", { provider, action: "clear" }),
  setProviderEnabled: (provider: string, enabled: boolean) =>
    postJSON<ProviderKeyResult>("/api/providers/key", { provider, action: enabled ? "enable" : "disable" }),
  getBedrockStatus: () => getJSON<BedrockStatus>("/api/bedrock"),
  setBedrockCredentials: (creds: BedrockCredentials) =>
    postJSON<BedrockStatus & { ok?: boolean }>("/api/bedrock", creds),
  clearBedrockCredentials: () =>
    postJSON<BedrockStatus & { ok?: boolean }>("/api/bedrock", { clear: true }),
  getAccounts: () => getJSON<{ accounts: AccountRow[] }>("/api/accounts"),
  probeAccount: (provider: string) => postJSON<AccountReply>("/api/accounts/probe", { provider }),
  signOutAccount: (provider: string) => postJSON<AccountReply>("/api/accounts/sign-out", { provider }),
  getAuthPools: () => getJSON<AuthPoolsResponse>("/api/auth/pools"),
  getAuthPool: (provider: string) =>
    getJSON<AuthPoolPublic>(`/api/auth/pools?provider=${encodeURIComponent(provider)}`),
  addAuthPoolKey: (provider: string, api_key: string, label?: string) =>
    postJSON<AuthPoolPublic & { ok?: boolean; entry_id?: string }>("/api/auth/pools/add", {
      provider,
      type: "api_key",
      api_key,
      label: label || "",
    }),
  removeAuthPoolEntry: (provider: string, entry_id: string) =>
    postJSON<AuthPoolPublic & { ok?: boolean }>("/api/auth/pools/remove", {
      provider,
      entry_id,
    }),
  checkAuthPoolEntry: (provider: string, entry_id: string) =>
    postJSON<AuthPoolPublic & { ok?: boolean; check?: PoolEntryCheck; error?: string }>("/api/auth/pools/check", {
      provider,
      entry_id,
    }),
  setAuthPoolStrategy: (provider: string, strategy: string) =>
    postJSON<AuthPoolPublic & { ok?: boolean }>("/api/auth/pools/strategy", {
      provider,
      strategy,
    }),
  resetAuthPool: (provider: string) =>
    postJSON<AuthPoolPublic & { ok?: boolean }>("/api/auth/pools/reset", { provider }),
  startAuthOAuth: (provider: string, label?: string) =>
    postJSON<{
      ok?: boolean;
      session_id: string;
      provider: string;
      user_code?: string;
      verification_uri?: string;
      verification_uri_complete?: string;
      auth_url?: string;
      flow?: string;
      interval?: number;
      expires_in?: number;
      hint?: string;
      error?: string;
    }>("/api/auth/oauth/start", { provider, label: label || "" }),
  pollAuthOAuth: (session_id: string, provider?: string) =>
    postJSON<{
      status: "pending" | "done" | "error";
      provider?: string;
      entry_id?: string;
      label?: string;
      error?: string;
      user_code?: string;
      verification_uri?: string;
      entries?: PoolEntryPublic[];
    }>("/api/auth/oauth/poll", { session_id, provider: provider || "" }),
  completeAuthOAuth: (session_id: string, code: string, provider = "anthropic") =>
    postJSON<{
      status: "pending" | "done" | "error";
      provider?: string;
      entry_id?: string;
      label?: string;
      error?: string;
      entries?: PoolEntryPublic[];
      row?: AccountRow;
    }>("/api/auth/oauth/complete", { session_id, code, provider }),
  cancelAuthOAuth: (session_id: string, provider?: string) =>
    postJSON<{ ok?: boolean; status?: string; cleared?: boolean; error?: string }>(
      "/api/auth/oauth/cancel",
      { session_id, provider: provider || "" },
    ),
  getCursorCliStatus: (opts?: { refresh?: boolean }) =>
    postJSON<{
      ok?: boolean;
      installed?: boolean;
      authenticated?: boolean;
      binary?: string | null;
      label?: string;
      error?: string;
      install_hint?: string;
      auth_kind?: string;
    }>("/api/auth/cursor-cli/status", { refresh: !!opts?.refresh }),
  startCursorCliLogin: (opts?: { workspace?: string }) =>
    postJSON<{
      ok?: boolean;
      launched?: boolean;
      command?: string;
      hint?: string;
      error?: string;
      install_hint?: string;
      poll_interval?: number;
      expires_in?: number;
      auth_kind?: string;
      workspace?: string | null;
    }>("/api/auth/cursor-cli/login", {
      workspace: opts?.workspace || "",
      workspace_root: opts?.workspace || "",
    }),
  trustCursorCliWorkspace: (opts?: { workspace?: string }) =>
    postJSON<{
      ok?: boolean;
      trusted?: boolean;
      workspace?: string | null;
      error?: string;
    }>("/api/auth/cursor-cli/trust", {
      workspace: opts?.workspace || "",
      workspace_root: opts?.workspace || "",
    }),
  logoutCursorCli: () =>
    postJSON<{ ok?: boolean; error?: string }>("/api/auth/cursor-cli/logout", {}),
  getCursorCliModels: () =>
    postJSON<{ ok?: boolean; models?: { id: string }[]; auth_kind?: string; error?: string }>(
      "/api/auth/cursor-cli/models",
      {},
    ),
  getClaudeCliStatus: (opts?: { refresh?: boolean }) =>
    postJSON<{
      ok?: boolean;
      installed?: boolean;
      authenticated?: boolean;
      binary?: string | null;
      label?: string;
      error?: string;
      install_hint?: string;
      auth_kind?: string;
      billing?: string;
    }>("/api/auth/claude-cli/status", { refresh: !!opts?.refresh }),
  startClaudeCliLogin: (opts?: { workspace?: string }) =>
    postJSON<{
      ok?: boolean;
      launched?: boolean;
      command?: string;
      hint?: string;
      error?: string;
      install_hint?: string;
      poll_interval?: number;
      expires_in?: number;
      auth_kind?: string;
      workspace?: string | null;
    }>("/api/auth/claude-cli/login", {
      workspace: opts?.workspace || "",
      workspace_root: opts?.workspace || "",
    }),
  logoutClaudeCli: () =>
    postJSON<{ ok?: boolean; error?: string }>("/api/auth/claude-cli/logout", {}),
  getClaudeCliModels: () =>
    postJSON<{ ok?: boolean; models?: { id: string }[]; auth_kind?: string; error?: string }>(
      "/api/auth/claude-cli/models",
      {},
    ),
  getRegistry: () => getJSON<{ models: RegistryModel[] }>("/api/registry"),
  saveRegistry: (models: RegistryModel[]) => postJSON<{ ok: boolean; models: RegistryModel[] }>("/api/registry", { models }),
  getRoles: () => getJSON<RolesConfig>("/api/roles"),
  saveRoles: (payload: { overrides: Record<string, number>; routing_policy?: string }) =>
    postJSON<{ ok: boolean; overrides: Record<string, number>; routing_policy: string }>("/api/roles", payload),
  validatePilot: (driver: string) => postJSON<PilotValidateResult>("/api/pilot/validate", { driver }),
  recommend: () => getJSON<RecommendResult>("/api/registry/recommend"),

  config: (sessionId?: string | null) => sharedGet<Config>(sessionId
    ? `/api/config?session_id=${encodeURIComponent(sessionId)}` : "/api/config"),
  diagnostics: () => getJSON<{
    ok?: boolean;
    correlation_id?: string;
    checks?: { status: string; name: string; detail?: string }[];
    diagnostic?: Record<string, unknown> | null;
  }>("/api/diagnostics"),
  getUsage: () => getJSON<UsageData>("/api/usage"),
  getEconomics: (
    scope: EconomicsScope | string = "repo",
    period?: 30 | "30" | "all",
  ) => {
    const params = new URLSearchParams();
    params.set("scope", String(scope));
    if (period === 30 || period === "30") params.set("period", "30");
    return getJSONSoft<EconomicsData>(`/api/economics?${params.toString()}`);
  },
  settings: () => getJSON<Settings>("/api/settings"),
  updateSettings: (partial: Partial<Settings> & { api_key?: string; clear_api_key?: boolean }) => postJSON<Settings>("/api/settings", partial),
  jobs: (repoRoot?: string) => {
    const path = repoRoot
      ? `/api/jobs?repo=${encodeURIComponent(repoRoot)}`
      : "/api/jobs";
    return getJSON<Job[]>(path);
  },
  dashboard: (jobId?: string, repoRoot?: string, jobRef?: PublicJobRef) => {
    const params = new URLSearchParams();
    if (jobId) params.set("job", jobId);
    if (repoRoot) params.set("repo", repoRoot);
    if (jobRef) for (const [key, value] of Object.entries(jobRefQuery(jobRef))) params.set(key, value);
    const qs = params.toString();
    return getJSONSoft<{
      ok: boolean;
      reused?: boolean;
      host?: string;
      port?: number;
      url?: string;
      embed_url?: string;
      job_id?: string | null;
      error?: string;
      detail?: string;
    }>(withToken(qs ? `/api/dashboard?${qs}` : "/api/dashboard"));
  },
  swarmLive: (repoRoot?: string) => {
    let path = withToken("/api/swarm/live");
    if (repoRoot) {
      path += `${path.includes("?") ? "&" : "?"}repo=${encodeURIComponent(repoRoot)}`;
    }
    return getJSON<SwarmLive>(path);
  },
  swarmCancel: (selection: JobControlSelection | string) => {
    if (typeof selection !== "string" && selection.version !== 1) {
      return Promise.reject(new Error("Use a bound cancellation request with a retained request ID."));
    }
    if (typeof selection !== "string" && selection.source === "local"
      && Object.hasOwn(selection, "local_incarnation")
      && (typeof selection.local_incarnation !== "string" || !/^[a-zA-Z0-9_-]{1,128}$/.test(selection.local_incarnation))) {
      return Promise.reject(new Error("Native stop requires the captured process incarnation."));
    }
    const captured = typeof selection === "string" ? selection
      : { ...selection, job_ref: { ...selection.job_ref } };
    return postJSON<{ ok: boolean; job_id?: string; error?: string }>(withToken("/api/swarm/cancel"),
      typeof captured === "string" ? { job_id: captured } : { selection: captured },
      typeof captured === "string" ? undefined : { sessionId: captured.session_id, repo: captured.repo });
  },
  requestCancellation: (request: CancellationRequest) => {
    const captured: CancellationRequest = structuredClone(request);
    return postJSON<unknown>(withToken("/api/swarm/cancel"), captured,
      { sessionId: captured.selection.session_id, repo: captured.selection.repo })
      .then(value => parseCancellationResult(value, captured));
  },
  cancellationReceipt: (request: CancellationRequest) => {
    request = structuredClone(request);
    const s = request.selection;
    const query = new URLSearchParams({ ...jobRefQuery(s.job_ref), source: s.source, repo: s.repo,
      session_id: s.session_id, request_id: request.request_id });
    return getJSON<unknown>(`/api/swarm/cancellation-receipt?${query}`,
      { sessionId: s.session_id, repo: s.repo }).then(value => parseCancellationResult(value, request));
  },
  artifacts: (jobId: string) => getJSON<Artifact[]>(`/api/artifacts?job_id=${encodeURIComponent(jobId)}`),
  workspaces: (repoRoot?: string) => {
    const path = repoRoot
      ? `/api/workspaces?repo=${encodeURIComponent(repoRoot)}`
      : "/api/workspaces";
    return getJSON<Workspace[]>(path);
  },
  switchWorkspace: (name: string, opts?: { allow_dirty?: boolean }) =>
    postJSON<{
      ok: boolean;
      active?: string;
      error?: string;
      dirty?: boolean;
      dirty_paths?: string[];
      worktree_busy?: boolean;
      worktree_path?: string;
    }>(
      "/api/workspaces/switch",
      { name, allow_dirty: !!opts?.allow_dirty },
    ),
  createWorkspace: (name: string, branch?: string) =>
    postJSON<{ ok: boolean; active?: string; error?: string }>(
      "/api/workspaces/create",
      { name, branch },
    ),
  sessions: (repoRoot?: string) => {
    const path = repoRoot
      ? `/api/sessions?repo=${encodeURIComponent(repoRoot)}`
      : "/api/sessions";
    return getJSON<Session[]>(path).then(notedSessions);
  },
  sessionsBank: (opts?: { query?: string; limit?: number; archivedOnly?: boolean }) => {
    const params = new URLSearchParams({ all: "1" });
    if (opts?.query) params.set("q", opts.query);
    if (opts?.limit != null) params.set("limit", String(opts.limit));
    if (opts?.archivedOnly) params.set("archived", "1");
    return getJSON<Session[]>(`/api/sessions?${params.toString()}`).then(notedSessions);
  },
  /** FTS5 session recall (Wave D). Empty query returns [] without calling the API. */
  searchSessions: async (query: string, limit = 20): Promise<SessionSearchHit[]> => {
    const qs = buildSessionSearchQuery(query, limit);
    if (!qs) return [];
    const raw = await getJSON<unknown>(`/api/sessions/search?${qs}`);
    return normalizeSessionSearchHits(raw);
  },
  previewSessionFork: (sessionId: string) =>
    postJSON<SessionForkPreview>("/api/session/fork", { session_id: sessionId, preview: true }, { failureKind: "action" }),
  forkSession: (args: { session_id: string; event_id: number; revision: string; request_id: string }) =>
    postJSON<Session>("/api/session/fork", args, { failureKind: "action" }),
  sessionTranscript: (session: string) =>
    getJSON<{ history: any[]; display?: any[]; job_ids?: string[]; ring?: unknown; sealed?: boolean }>(withToken(`/api/sessions/transcript?session=${encodeURIComponent(session)}`))
      .then((res) => {
        if (typeof res?.sealed === "boolean") noteSessionSeals([{ id: session, sealed: res.sealed }]);
        return res;
      }),
  /** Session runners/state. Pass ``consumeResume`` only from the Conversation
   * resume-kick path — plain polls must peek so they cannot steal the latch.
   * ``rearmResume`` restores the latch after a consume abandoned by switch.
   * ``sessionId`` scopes peek/consume/rearm to the latch owner (required for
   * resume_pending honesty across view switches). */
  getSessionState: (opts?: {
    consumeResume?: boolean;
    rearmResume?: boolean;
    sessionId?: string;
  }) => {
    const params = new URLSearchParams();
    if (opts?.rearmResume) params.set("rearm_resume", "1");
    else if (opts?.consumeResume) params.set("consume_resume", "1");
    if (opts?.sessionId) params.set("session_id", opts.sessionId);
    const qs = params.toString();
    const path = qs ? `/api/session/state?${qs}` : "/api/session/state";
    // consume/rearm change server state; only plain peeks may share a request.
    const peek = !opts?.consumeResume && !opts?.rearmResume;
    return peek ? sharedGet<SessionState>(withToken(path)) : getJSON<SessionState>(withToken(path));
  },
  getSessionGoal: (sessionId: string) =>
    getJSON<{ ok: boolean; goal: SessionGoal }>(withToken(`/api/session/goal?session_id=${encodeURIComponent(sessionId)}`)),
  getAdvice: (sessionId: string) =>
    getJSON<{ session_id: string; receipts: AdviceReceipt[] }>(`/api/session/advice?session_id=${encodeURIComponent(sessionId)}`),
  advise: (sessionId: string, requestId: string, question: string) =>
    postJSON<{ receipt: AdviceReceipt }>("/api/session/advise", { session_id: sessionId, request_id: requestId, question }),
  cancelAdvice: (sessionId: string, requestId: string) =>
    postJSON<{ receipt: AdviceReceipt }>("/api/session/advice/cancel", { session_id: sessionId, request_id: requestId }),
  createRoutine: (sessionId: string, requestId: string, prompt: string, every: string) =>
    postJSON<ScheduleInfo>("/api/session/routine", { session_id: sessionId, request_id: requestId, prompt, every }),
  setSessionGoal: (sessionId: string, text: string, tokenBudget?: number) =>
    postJSON<{ ok: boolean; goal: SessionGoal }>("/api/session/goal", {
      action: "set",
      session_id: sessionId,
      text,
      ...(tokenBudget != null ? { token_budget: tokenBudget } : {}),
    }),
  pauseSessionGoal: (sessionId: string) =>
    postJSON<{ ok: boolean; goal: SessionGoal }>("/api/session/goal", { action: "pause", session_id: sessionId }),
  resumeSessionGoal: (sessionId: string) =>
    postJSON<{ ok: boolean; goal: SessionGoal }>("/api/session/goal", { action: "resume", session_id: sessionId }),
  completeSessionGoal: (sessionId: string) =>
    postJSON<{ ok: boolean; goal: SessionGoal }>("/api/session/goal", { action: "complete", session_id: sessionId }),
  clearSessionGoal: (sessionId: string) =>
    postJSON<{ ok: boolean; goal: SessionGoal }>("/api/session/goal", { action: "clear", session_id: sessionId }),
  getSessionLoop: () =>
    getJSON<{ ok: boolean; loop: SessionLoop }>(withToken("/api/session/loop")),
  startSessionLoop: (
    mode: SessionLoopMode,
    prompt: string,
    intervalSeconds?: number,
    until?: number,
  ) =>
    postJSON<{ ok: boolean; loop: SessionLoop; error?: string; code?: string }>(
      "/api/session/loop",
      {
        action: "start",
        mode,
        prompt,
        ...(intervalSeconds != null ? { interval_seconds: intervalSeconds } : {}),
        ...(until != null ? { until } : {}),
      },
    ),
  stopSessionLoop: () =>
    postJSON<{ ok: boolean; loop: SessionLoop }>("/api/session/loop", { action: "stop" }),
  sessionTodo: (body: { command: string; session_id?: string }) =>
    postJSON<{
      ok: boolean;
      mutated?: boolean;
      tree?: string;
      markdown?: string;
      notice?: string;
      path?: string;
      usage?: string;
      error?: string;
      todos?: SessionTodoSnapshot;
    }>("/api/session/todo", body),
  refinePropose: (body: {
    text?: string;
    kind?: string;
    scope?: string;
    command?: string;
  }) =>
    postJSON<{
      ok: boolean;
      proposed?: {
        id: string;
        text?: string;
        kind?: string;
        scope?: string;
        category?: string;
      };
      history?: unknown[];
      usage?: string;
      error?: string;
    }>("/api/refine", body),
  refineHistory: () =>
    getJSON<{ ok: boolean; history: unknown[] }>(withToken("/api/refine/history")),
  refineProposeAccept: (id: string) =>
    postJSON<{ ok: boolean; error?: string }>("/api/refine/propose/accept", { id }),
  refineProposeDismiss: (id: string) =>
    postJSON<{ ok: boolean; error?: string }>("/api/refine/propose/dismiss", { id }),
  refineProposeRollback: () =>
    postJSON<{ ok: boolean; error?: string }>("/api/refine/propose/rollback", {}),
  /** Hard-stop a turn. Pass sessionId to target a background runner without view attach. */
  interruptSession: (sessionId?: string) =>
    postJSON<{
      ok: boolean;
      notices?: Array<{ message?: string; reason?: string; count?: number }>;
    }>(
      "/api/session/interrupt",
      sessionId ? { session_id: sessionId } : {},
    ),
  rewindSession: (userOrdinal: number, opts?: { text?: string; input_id?: string }) =>
    postJSON<{
      ok: boolean;
      prefill?: string;
      notice?: string;
      removed_count?: number;
      error?: string;
      code?: string;
      workspace_restored?: boolean;
      checkpoint_id?: string | null;
      restored_files?: string[];
    }>("/api/session/rewind", {
      user_ordinal: userOrdinal,
      ...(opts?.text ? { text: opts.text } : {}),
      ...(opts?.input_id ? { input_id: opts.input_id } : {}),
    }),
  restoreRewind: () =>
    postJSON<{
      ok: boolean;
      display?: any[];
      history?: any[];
      error?: string;
      code?: string;
      workspace_restored?: boolean;
    }>("/api/session/rewind/restore", {}),
  getSwarmResults: () => getJSON<SwarmResultsResponse>(withToken("/api/session/swarm-results")),
  createSession: (title?: string) =>
    postJSON<Session>("/api/sessions/create", { title }).then((row) => {
      if (typeof row?.id === "string") noteSessionSeals([row]);
      return row;
    }),
  switchSession: (id: string) => postJSON("/api/sessions/switch", { id }),
  attachSession: (id: string) =>
    postJSON<{ ok: boolean; id?: string; active?: string; runners?: Record<string, string> }>(
      "/api/sessions/attach",
      { id },
    ),
  detachSession: (id: string) =>
    postJSON<{ ok: boolean; detached?: string; was_active_view?: boolean; runners?: Record<string, string> }>(
      "/api/sessions/detach",
      { id },
    ),
  listSessionRunners: () =>
    getJSON<{ ok: boolean; active_view_id?: string | null; runners?: { session_id: string; status: string; title?: string; active_view?: boolean }[] }>(
      withToken("/api/sessions/runners"),
    ),
  relocateSession: (workspaceRoot: string, opts?: { sessionId?: string; title?: string }) =>
    postJSON<{
      ok: boolean;
      active?: string;
      repo?: string;
      workspace_root?: string;
      session?: Session;
      error?: string;
      codegraph?: string;
    }>("/api/sessions/relocate", {
      workspace_root: workspaceRoot,
      session_id: opts?.sessionId,
      title: opts?.title,
    }),
  // POST rather than DELETE: the packaged Electron preload only bridges
  // getJSON/postJSON, so a DELETE falls through to an unroutable fetch.
  deleteSession: (id: string) =>
    postJSON<{ ok: boolean; active: string | null }>("/api/sessions/delete", { id }, { failureKind: "action" })
      .then((res) => {
        if (res.ok) dropComposerDraft(id);
        return res;
      }),
  submitSecret: (body: { session_id: string; connector: string; field: string; value: string }) =>
    postJSON<{ ok: boolean; provided: boolean; connector: string; field: string; resume?: boolean }>("/api/secrets/submit", body),
  dismissSecret: (body: { session_id: string; connector: string; field: string }) =>
    postJSON<{ ok: boolean; provided: boolean; connector: string; field: string; resume?: boolean }>("/api/secrets/dismiss", body),
  collabHeartbeat: (body: { session_id: string; id: string; label?: string }) =>
    postJSON<{
      ok: boolean;
      session_id: string;
      peer: { id: string; label: string; last_seen: number };
      ttl: number;
      error?: string;
    }>("/api/collab/presence/heartbeat", body),
  collabPresence: (sessionId: string) =>
    getJSON<{
      session_id: string;
      peers: { id: string; label: string; last_seen: number }[];
      ttl: number;
      error?: string;
    }>(`/api/collab/presence?session_id=${encodeURIComponent(sessionId)}`),
  secretPresence: (opts: { session_id?: string; connector?: string; field?: string }) => {
    const qs = new URLSearchParams();
    if (opts.session_id) qs.set("session_id", opts.session_id);
    if (opts.connector) qs.set("connector", opts.connector);
    if (opts.field) qs.set("field", opts.field);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return getJSON<{ present?: boolean; state?: string; connectors?: Record<string, Record<string, string>> }>(`/api/secrets/presence${suffix}`);
  },
  approveCommand: (decision: CommandApprovalDecision) =>
    postJSON<{
      ok: boolean;
      decision: "approved";
      session_id: string;
      workspace_root: string;
      command_hash: string;
      retry_command: string;
    }>("/api/commands/approve", commandApprovalBody(decision), { failureKind: "action" }),
  approveCommandAmendment: (decision: CommandApprovalDecision) =>
    postJSON<{
      ok: boolean;
      decision: "approved_amendment";
      session_id: string;
      workspace_root: string;
      command_hash: string;
      original_command_hash: string;
      retry_command: string;
    }>("/api/commands/approve-amendment", commandApprovalBody(decision), { failureKind: "action" }),
  rejectCommand: (decision: CommandApprovalDecision) =>
    postJSON<{ ok: boolean; decision: "rejected"; command_hash: string }>(
      "/api/commands/reject",
      commandApprovalBody(decision),
      { failureKind: "action" },
    ),
  clearSessions: () =>
    postJSON<{ ok: boolean; deleted: number; active: string | null }>(withToken("/api/sessions/clear"), {}),
  /** Persist archive flag (distinct from inbox Settle triage). */
  archiveSession: (id: string, archived: boolean) => postJSON<{ ok: boolean }>("/api/sessions/archive", { session: id, archived }),
  archiveStatus: () => getJSON<{
    ok: boolean;
    archive_db: string;
    chats: number;
    backup_dir: string;
    vault_present: boolean;
  }>("/api/archive/status"),
  ingestChatArchive: () => postJSON<{
    ok: boolean;
    ingested: number;
    skipped_unchanged: number;
    errors: number;
    backup_dir: string;
    archive_db: string;
  }>("/api/archive/ingest", {}),
  pruneChatArchive: () => postJSON<{
    ok: boolean;
    pruned: number;
    skipped: number;
    archive_db: string;
  }>("/api/archive/prune", {}),
  renameSession: (id: string, title: string) => postJSON<{ ok: boolean }>("/api/sessions/rename", { session: id, title }),
  swapPilot: (model: string, sessionId: string) => getJSON(withToken(`/api/pilot?model=${encodeURIComponent(model)}&session_id=${encodeURIComponent(sessionId)}`)),
  setPilotPreferences: (sessionId: string, preferences: Pick<Config, "reasoning_effort">) =>
    postJSON<{ ok: boolean; session_id: string }>("/api/session/pilot-preferences", { session_id: sessionId, ...preferences }),
  uploadImage: async (file: File | Blob): Promise<{ path: string; name: string }> => {
    let fileObj: File;
    if (file instanceof File) {
      fileObj = file;
    } else {
      const ext = file.type.split("/")[1] || "png";
      fileObj = new File([file], `image-${Date.now()}.${ext}`, { type: file.type });
    }
    const saved = await uploadFile(fileObj);
    if (!saved || saved.length === 0) {
      throw new Error("Upload failed");
    }
    return saved[0];
  },
  // Compatibility locator for saved images. Protected image locators must be
  // rendered through ImageResource/TranscriptImage so the transport supplies
  // authentication and endpoint identity. Never put credentials in the URL.
  imageUrl: (path: string, opts?: { retry?: number }): string => {
    let rel = withToken("/api/image?path=" + encodeURIComponent(path));
    if (opts?.retry != null && opts.retry > 0) {
      rel += `&_r=${opts.retry}`;
    }
    if (typeof window !== "undefined") {
      const port = (window as any).__HARNESS_PORT__;
      if (port) return `http://127.0.0.1:${port}${rel}`;
    }
    return rel;
  },
  chat: (message: string, onEvent: (e: StreamEvent) => void, onDone?: () => void, onError?: (e: any) => void, plan: boolean = false, images?: string[], submission: InputSubmission = {}) => {
    // The chat stream is an SSE GET (EventSource is GET-only), so the message
    // normally rides in the URL query string. A large paste (e.g. a huge
    // transcript) can push that URL past the HTTP request-line limit and the
    // request gets silently rejected -- the message never reaches the backend
    // and never appears in the chat. Route anything sizeable through a POST
    // "stash" first (see harness /api/chat/stash) and hand the stream only a
    // short id via ?mid= instead. Small messages keep the original, simpler
    // query-param path unchanged.
    const imagesStr = images && images.length > 0 ? images.join("|") : "";
    const needsStash = encodeURIComponent(message).length + encodeURIComponent(imagesStr).length + inputQuery(submission).length > CHAT_STASH_THRESHOLD;
    let cancelled = false;
    let cancelStream: (() => void) | null = null;
    const startStream = (url: string) => {
      if (cancelled) return;
      cancelStream = stream(url + inputQuery(needsStash ? { ...submission, documents: undefined, original_text: undefined } : submission), onEvent, onDone, onError, submission.session_id);
    };
    if (needsStash) {
      postJSON<{ id: string }>("/api/chat/stash", { message, images: images || [], ...submission })
        .then((res) => {
          startStream(`/api/chat?mid=${encodeURIComponent(res.id)}${plan ? "&plan=true" : ""}`);
        })
        .catch((e) => { if (!cancelled) onError?.(e); });
    } else {
      let url = `/api/chat?message=${encodeURIComponent(message)}${plan ? "&plan=true" : ""}`;
      if (imagesStr) {
        url += `&images=${encodeURIComponent(imagesStr)}`;
      }
      startStream(url);
    }
    return () => {
      cancelled = true;
      cancelStream?.();
    };
  },
  // Keep-alive continuation: generate a pilot turn off existing history (no new
  // user message). Fired when a background swarm finishes so the pilot assesses
  // the result and continues on its own -- even without autopilot.
  resume: (onEvent: (e: StreamEvent) => void, onDone?: () => void, onError?: (e: any) => void, session?: string | null) =>
    stream(`/api/chat?resume=true${session ? `&session_id=${encodeURIComponent(session)}` : ""}`, onEvent, onDone, onError, session),
  /** Mid-turn SSE reattach: replay retained frames since ``since`` cursor. */
  chatEvents: (opts?: { session?: string; since?: number; generation?: number }) =>
    getJSON<ChatEventReplay>(chatEventsPath(opts || {})),
  /**
   * Unified session store cursor (``read_events_since``).
   * Returns stream + runners (+ ring_miss) events after ``since`` and the new cursor.
   */
  readEventsSince: (opts?: { session?: string; since?: number; generation?: number }) =>
    getJSON<StoreEventsSince>(sessionEventsPath(opts || {})),
  /**
   * Live ring watch for mid-turn reattach (``?watch=1``).
   * Returns cancel(); on open miss the transport errors so callers fall back
   * to the unified session-event cursor.
   */
  chatEventsLive: (
    opts: { session?: string; since?: number; generation?: number },
    onEvent: (e: StreamEvent) => void,
    onDone?: () => void,
    onError?: (e: any) => void,
  ) => stream(chatEventsPath({ ...opts, watch: true }), onEvent, onDone, onError),
  mcp: () => getJSON<{ servers: any[]; tools: any[] }>("/api/mcp"),
  mcpCatalog: () => getJSON<{ catalog: Record<string, any> }>("/api/mcp/catalog"),
  mcpAdd: (name: string, command?: string, args?: string[], env?: Record<string, string>, url?: string) => {
    // A stdio server spawns a local process, so the backend requires an explicit
    // confirm. Setting it here records that a human clicked Add in the MCP pane;
    // a model-initiated add must pass confirm itself and is audited (mcp.stdio_add).
    const payload = url ? { name, url } : { name, command, args, env, confirm: true };
    return postJSON<{ ok: boolean; tools?: number; error?: string }>("/api/mcp/add", payload);
  },
  mcpRemove: (name: string) => postJSON<{ ok: boolean }>("/api/mcp/remove", { name }),
  mcpStart: (name: string) => postJSON<{ ok: boolean; tools?: number; error?: string }>("/api/mcp/start", { name }),
  mcpStop: (name: string) => postJSON<{ ok: boolean }>("/api/mcp/stop", { name }),
  mcpRefresh: (name: string) =>
    postJSON<{ ok: boolean; tools?: number; error?: string }>("/api/mcp/refresh", { name }),
  plugins: () => getJSON<{ plugins: AgentPlugin[]; error?: string }>("/api/plugins"),
  pluginInstall: (source: string, opts?: { force?: boolean }) =>
    postJSON<{ ok: boolean; plugin?: AgentPlugin; error?: string }>(
      "/api/plugins/install",
      { ...pluginInstallPayload(source), force: Boolean(opts?.force) },
    ),
  pluginEnable: (id: string) =>
    postJSON<{ ok: boolean; plugin?: AgentPlugin; error?: string }>("/api/plugins/enable", { id }),
  pluginDisable: (id: string) =>
    postJSON<{ ok: boolean; plugin?: AgentPlugin; error?: string }>("/api/plugins/disable", { id }),
  /** Optional browser + analyzer probes (not product failures when missing). */
  environmentReadiness: (opts?: { refresh?: boolean }) =>
    getJSON<EnvironmentReadiness>(
      opts?.refresh
        ? "/api/environment/readiness?refresh=1"
        : "/api/environment/readiness",
    ),
  skills: () => getJSON<any[]>("/api/skills"),
  skillDistill: () => postJSON<{ skill?: any; rules?: any }>("/api/skills/distill", {}),
  wikiIngestPrepared: (pages: any[]) => postJSON<{ ok: boolean; ingested: number }>("/api/wiki/ingest-prepared", { pages }),
  modelCatalog: (opts?: { refresh?: boolean }) =>
    getJSON<ModelCatalogResponse>(
      opts?.refresh ? "/api/models/catalog?refresh=1" : "/api/models/catalog",
    ),
  toggleModel: (spec: string, enabled: boolean) =>
    postJSON<{ ok: boolean; enabled: string[]; driver?: string; driver_changed?: boolean }>(
      "/api/models/toggle",
      { spec, enabled },
    ),
  setEnabledModels: (enabled: string[]) =>
    postJSON<{ ok: boolean; enabled: string[]; driver?: string; driver_changed?: boolean }>(
      "/api/models/set",
      { enabled },
    ),
  rules: () => getJSON<any[]>("/api/rules"),
  ruleAdd: (text: string, scope?: string) =>
    postJSON<{ ok: boolean; slug: string; text: string; scope: string; state: string; source: string }>(
      "/api/rules/add", { text, scope: scope || "global" }),
  ruleUpdate: (slug: string, patch: { text?: string; scope?: string }) =>
    postJSON<{ ok: boolean; slug: string; text: string; scope: string; state: string }>(
      "/api/rules/update", { slug, ...patch }),
  ruleRemove: (slug: string) => postJSON<{ ok: boolean }>("/api/rules/remove", { slug }),
  ruleApprove: (slug: string) => postJSON<{ ok: boolean }>("/api/rules/approve", { slug }),
  ruleReject: (slug: string) => postJSON<{ ok: boolean }>("/api/rules/reject", { slug }),
  skillAdd: (name: string, description: string, body: string) =>
    postJSON<{ ok: boolean; slug: string; name: string; state: string; source: string }>(
      "/api/skills/add", { name, description, body }),
  skillUpdate: (slug: string, patch: { name?: string; description?: string; body?: string }) =>
    postJSON<{ ok: boolean; slug: string; name: string; description: string; state: string }>(
      "/api/skills/update", { slug, ...patch }),
  skillRemove: (slug: string) => postJSON<{ ok: boolean }>("/api/skills/remove", { slug }),
  skillApprove: (slug: string) => postJSON<{ ok: boolean }>("/api/skills/approve", { slug }),
  skillReject: (slug: string) => postJSON<{ ok: boolean }>("/api/skills/reject", { slug }),
  memory: () => getJSON<{ memory: { id: string; text: string; category: string; created_at: number; source: string }[]; total_chars: number; limit: number }>("/api/memory"),
  memoryGraph: (q?: string) =>
    getJSON<{ nodes: { id: string; text?: string; category?: string; created_at?: number; source?: string; kind?: string }[]; edges: { id: string; source: string; target: string; rel: string; created_at: number }[] }>(
      q && q.trim()
        ? `/api/memory/graph?q=${encodeURIComponent(q.trim())}`
        : "/api/memory/graph",
    ),
  memoryGraphAddEdge: (source: string, target: string, rel: string) =>
    postJSON<{ id: string; source: string; target: string; rel: string; created_at: number }>(
      "/api/memory/graph/edge",
      { source, target, rel },
    ),
  memoryAdd: (text: string, category?: string) => postJSON<{ id: string; text: string; category: string }>("/api/memory/add", { text, category }),
  memoryRemove: (id: string) => postJSON<{ ok: boolean }>("/api/memory/remove", { id }),
  memoryProposeAccept: (id: string) =>
    postJSON<{ ok: boolean; id?: string; text?: string; category?: string; error?: string }>(
      "/api/memory/propose/accept",
      { id },
    ),
  memoryProposeDismiss: (id: string) =>
    postJSON<{ ok: boolean; error?: string }>("/api/memory/propose/dismiss", { id }),
  auto: (objective: string, onEvent: (e: StreamEvent) => void, onDone?: () => void, onError?: (e: any) => void, images?: string[], submission: InputSubmission = {}) => {
    // Same URL-length hazard as chat() (autopilot objective can be a large
    // pasted brief) -- route big ones through the stash, small ones inline.
    // Image paths ride alongside the objective (query or stash) so autopilot
    // turns get the same attachments the chat path already supports.
    const imagesStr = images && images.length > 0 ? images.join("|") : "";
    const needsStash = encodeURIComponent(objective).length + encodeURIComponent(imagesStr).length + inputQuery(submission).length > CHAT_STASH_THRESHOLD;
    let cancelled = false;
    let cancelStream: (() => void) | null = null;
    const startStream = (url: string) => {
      if (cancelled) return;
      cancelStream = stream(url + inputQuery(needsStash ? { ...submission, documents: undefined, original_text: undefined } : submission), onEvent, onDone, onError, submission.session_id);
    };
    if (needsStash) {
      postJSON<{ id: string }>("/api/chat/stash", { message: objective, images: images || [], ...submission })
        .then((res) => {
          startStream(`/api/auto?mid=${encodeURIComponent(res.id)}`);
        })
        .catch((e) => { if (!cancelled) onError?.(e); });
    } else {
      let url = `/api/auto?objective=${encodeURIComponent(objective)}`;
      if (imagesStr) {
        url += `&images=${encodeURIComponent(imagesStr)}`;
      }
      startStream(url);
    }
    return () => {
      cancelled = true;
      cancelStream?.();
    };
  },
  /** Authenticated JSON envelope. The desktop must not navigate to /api/sessions/export. */
  exportSession: (sessionId: string) =>
    getJSON<SessionExportPayload>(
      `/api/sessions/export?session=${encodeURIComponent(sessionId)}&format=json`,
    ),

  getWorktrees: (repo?: string) => getJSON<{ repo: string; worktrees: Worktree[]; max: number }>(`/api/worktrees${repo ? `?repo=${encodeURIComponent(repo)}` : ""}`),
  addWorktree: (branch: string, base?: string, repo?: string) => postJSON<Worktree & { cleanup?: WorktreeCleanup }>("/api/worktrees/add", { branch, base, repo }),
  removeWorktree: (path: string, force?: boolean, repo?: string) => postJSON<{ ok: boolean }>("/api/worktrees/remove", { path, force, repo }),
  pruneWorktrees: (repo?: string) => postJSON<{ ok: boolean }>("/api/worktrees/prune", { repo }),
  pruneEditBranches: (repo?: string) =>
    postJSON<{ ok: boolean; deleted: string[]; count: number; skipped?: { branch?: string; path: string; reason: string }[] }>("/api/worktrees/prune-edit-branches", { repo }),
  setWorktreeMax: (max: number, repo?: string) => postJSON<{ ok: boolean; cleanup?: WorktreeCleanup }>("/api/worktrees/max", { max, repo }),

  openWorkspace: (path: string) => postJSON<{ ok: boolean; repo: string; branch: string; is_git: boolean; codegraph: "indexing" | "ready" | "unsupported" | "needs_scope" | "none" | "pending"; active_session?: string; created_session?: boolean }>("/api/workspace/open", { path }),
  forgetWorkspace: (path: string) => postJSON<{ ok: boolean; recents: string[]; cleared_active?: boolean; repo?: string }>("/api/workspace/forget", { path }),
  getWorkspace: () => sharedGet<WorkspaceInfo>("/api/workspace"),
  getWorkspaceFiles: () =>
    getJSON<{
      files: string[];
      folders?: string[];
      truncated?: boolean;
      total?: number;
      capped?: number;
      folders_truncated?: boolean;
      folders_total?: number;
      folders_capped?: number;
    }>(withToken("/api/workspace/files")),
  searchSymbols: (q: string) => getJSON<{ symbols: { name: string; kind: string; path: string; line: number }[]; status?: string }>(withToken("/api/workspace/symbols?q=" + encodeURIComponent(q))),
  resolveFile: (path: string) =>
    getJSONSoft<{
      ok?: boolean;
      path?: string;
      exact?: boolean;
      error?: string;
      candidates?: string[];
      read_only?: boolean;
    }>("/api/file/resolve?path=" + encodeURIComponent(path), { failureKind: "lookup" }),
  readFile: (path: string) =>
    getJSONSoft<{
      ok: boolean;
      path?: string;
      content?: string;
      truncated?: boolean;
      read_only?: boolean;
      read_only_reason?: string;
      error?: string;
      binary?: boolean;
      name?: string;
      size?: number;
      mime?: string;
      ext?: string;
      sqlite_tables?: string[];
    }>("/api/file/read?path=" + encodeURIComponent(path)),
  /** Read-only peek of spilled tool stdout (``spill://session/tool_call``). */
  readSpill: (uri: string) =>
    getJSONSoft<{
      ok: boolean;
      uri?: string;
      content?: string;
      chars?: number;
      truncated?: boolean;
      error?: string;
    }>("/api/spill/read?uri=" + encodeURIComponent(uri)),
  /** Absolute URL for PDF/image/HTML iframe or <img> preview (header auth in Electron). */
  fileRawUrl: (path: string): string => {
    const rel = withToken("/api/file/raw?path=" + encodeURIComponent(path));
    if (typeof window !== "undefined") {
      const port = (window as any).__HARNESS_PORT__;
      if (port) return `http://127.0.0.1:${port}${rel}`;
    }
    return rel;
  },
  writeFile: (path: string, content: string) => postJSON<{ ok: boolean; bytes?: number; error?: string }>("/api/file/write", { path, content }),
  deleteFile: (path: string) =>
    postJSON<{ ok: boolean; path?: string; error?: string }>("/api/file/delete", { path }),
  renameFile: (args: { path: string; new_name: string } | { from: string; to: string }) =>
    postJSON<{ ok: boolean; from?: string; to?: string; error?: string }>("/api/file/rename", args),
  mkdir: (path: string) =>
    postJSON<{ ok: boolean; path?: string; error?: string }>("/api/file/mkdir", { path }),
  inlineEdit: (path: string, selection: string, instruction: string, prefix: string, suffix: string, language: string) => postJSON<{ ok: boolean; edit?: string; error?: string }>("/api/inline-edit", { path, selection, instruction, prefix, suffix, language }),
  compactSession: () =>
    postJSON<{
      ok: boolean;
      compacted?: boolean;
      before_tokens: number;
      after_tokens: number;
      error?: string;
      reason?: string;
      mode?: string;
      kept?: string[];
      dropped?: string[];
      handles?: string[];
      story?: string[];
    }>("/api/session/compact", {}, { failureKind: "action" }),
  stripSessionImages: () =>
    postJSON<{ ok: boolean; stripped?: number; error?: string }>(
      "/api/session/images-strip",
      {},
    ),
  getPrivacy: () =>
    getJSON<{ ok: boolean; forbidden_patterns: string[]; error?: string }>("/api/privacy"),
  setPrivacy: (body: { action?: string; pattern?: string; patterns?: string[] }) =>
    postJSON<{ ok: boolean; forbidden_patterns?: string[]; error?: string }>(
      "/api/privacy",
      body,
    ),
  steerSession: (
    text: string,
    images?: string[],
    deliveryMode?: DeliveryMode,
    opts?: InputSubmission & { turnInputMode?: TurnInputMode; expectedTurnId?: string; sessionId?: string | null },
  ) =>
    postJSON<{ ok: boolean; action?: string; kind?: string; code?: string; input_id?: string }>(
      "/api/session/steer",
      {
        text,
        original_text: opts?.original_text,
        documents: opts?.documents,
        retry_key: opts?.retry_key,
        images: images && images.length ? images : undefined,
        ...(deliveryMode ? { delivery_mode: deliveryMode } : {}),
        ...(opts?.sessionId ? { session_id: opts.sessionId } : {}),
        ...(opts?.turnInputMode ? { turn_input_mode: opts.turnInputMode } : {}),
        ...(opts?.expectedTurnId ? { expected_turn_id: opts.expectedTurnId } : {}),
      },
      { failureKind: "action" },
    ),
  // PROMPT QUEUE: a "playlist" of full user prompts that each run as their own
  // complete turn one after the previous fully finishes. Distinct from steer
  // (a mid-turn interrupt on the CURRENT running turn). Items can be edited /
  // removed / reordered before they run.
  queueList: (sessionId: string) => getJSON<QueueReadResult>(withToken(`/api/session/queue?session_id=${encodeURIComponent(sessionId)}`), { failureKind: "action" }),
  queueAdd: (text: string, images?: string[], session_id?: string | null, submission: InputSubmission = {}) => postJSON<{ ok: boolean; item: ServerQueueItem }>("/api/session/queue", { text, images: images || [], session_id, ...submission }, { failureKind: "action" }),
  queueHandoff: (id: string, session_id: string) => postJSON<{ ok: true; item: ServerQueueItem & { input_id: string; handoff_token: string } } | { ok: false; error: string }>("/api/session/queue", { handoff: id, session_id }, { failureKind: "action" }),
  queueRemove: (id: string, session_id?: string | null) => postJSON<{ ok: boolean; id: string }>("/api/session/queue", { id, session_id }, { failureKind: "action" }),
  queueSendNow: (id: string, session_id: string) => postJSON<{ ok: boolean; interrupted: boolean; item: ServerQueueItem; steer?: boolean }>("/api/session/queue", { send_now: id, session_id }, { failureKind: "action" }),
  queueReorder: (ids: string[], session_id?: string | null) => postJSON<{ ok: boolean; items: { id: string; text: string; images?: string[]; model?: string }[] }>("/api/session/queue/reorder", { ids, session_id }, { failureKind: "action" }),
  queueClear: (session_id?: string | null) => postJSON<{ ok: boolean; cleared: number }>("/api/session/queue", { clear: true, session_id }, { failureKind: "action" }),
  getContextUsage: async (sessionId: string) => {
    const prior = getActiveDiagnostic();
    const response = await getJSON<
      | ({ available: true; session_id: string } & ContextUsageResponse)
      | { available: false; session_id: string; reason: "building" | "no_runner" }
    >(`/api/context/usage?session_id=${encodeURIComponent(sessionId)}`, {
      sessionId, operation: "context_usage",
    });
    if (response.available && response.session_id === sessionId && normalizeContextUsage(response)
      && prior?.scope === "transport" && prior.operation === "context_usage"
      && prior.sessionId === sessionId && getActiveDiagnostic()?.id === prior.id) {
      clearDiagnostic(prior);
    }
    return response;
  },

  getCheckpoints: () => getJSON<Checkpoint[]>(withToken("/api/checkpoints")),
  restoreCheckpoint: (id: string) => postJSON<{ ok: boolean; restored_files: string[]; auto_snapshot_id: string }>("/api/checkpoints/restore", { id }),
  snapshotCheckpoint: (label: string) => postJSON<{ ok: boolean; id: string }>("/api/checkpoints/snapshot", { label }),
  getCheckpointDiff: (id: string) => getJSON<CheckpointDiff>(withToken(`/api/checkpoints/diff?id=${encodeURIComponent(id)}`)),

  getHooks: () => getJSON<{ hooks: Hook[]; events: string[] }>("/api/hooks"),
  addHook: (event: string, command: string) => postJSON<Hook>("/api/hooks/add", { event, command }),
  updateHook: (id: string, patch: { enabled?: boolean; command?: string }) => postJSON<Hook>("/api/hooks/update", { id, ...patch }),
  removeHook: (id: string) => postJSON<{ ok: boolean }>("/api/hooks/remove", { id }),

  getSchedules: () => getJSON<{ schedules: ScheduleInfo[] }>("/api/schedules"),
  addSchedule: (body: ScheduleWrite) => postJSON<ScheduleInfo>("/api/schedules/add", body, { failureKind: "action" }),
  updateSchedule: (id: string, patch: Partial<Omit<ScheduleWrite, "enabled" | "request_id">> & { revision?: number }) =>
    postJSON<ScheduleInfo>("/api/schedules/update", { ...patch, id }, { failureKind: "action" }),
  enableSchedule: (id: string, revision?: number) => postJSON<ScheduleInfo>("/api/schedules/enable", { id, revision }, { failureKind: "action" }),
  disableSchedule: (id: string, revision?: number) => postJSON<ScheduleInfo>("/api/schedules/disable", { id, revision }, { failureKind: "action" }),
  removeSchedule: (id: string) =>
    postJSON<{ ok: boolean; outcome?: string }>("/api/schedules/remove", { id }, { failureKind: "action" }),
  runScheduleNow: (id: string, revision?: number) =>
    postJSON<{ ok: boolean; run: ScheduleRun }>("/api/schedules/run-now", { id, revision }, { failureKind: "action" }),
  getScheduleHistory: (id: string, limit = 50) =>
    getJSON<{ id: string; runs: ScheduleRun[] }>(
      `/api/schedules/history?id=${encodeURIComponent(id)}&limit=${limit}`,
    ),

  getLocalModels: () => getJSON<unknown>("/api/local-models"),
  localModelCommand: (command: LocalModelCommand) =>
    postJSON<unknown>("/api/local-models", command),
  getLocalModelEvents: (since = 0) =>
    getJSON<{ ok: boolean; events: LocalModelEvent[]; cursor: number; snapshot: LocalModelsSnapshot }>(
      `/api/local-models/events?since=${encodeURIComponent(String(since))}`,
    ),
  watchLocalModelEvents: (opts: {
    since?: number;
    onEvent: (ev: unknown) => void;
    onDone?: () => void;
    onError?: (e: unknown) => void;
  }) =>
    stream(
      `/api/local-models/events?watch=1&since=${encodeURIComponent(String(opts.since ?? 0))}`,
      (ev) => {
        opts.onEvent(ev);
      },
      opts.onDone,
      opts.onError,
    ),

  getCodegraph: () => getJSON<CodegraphStatus>("/api/codegraph"),
  reindexCodegraph: () => postJSON<{ ok: boolean; status: string }>("/api/codegraph/reindex", {}),
  applyCodegraphExcludes: (excludes?: string[]) =>
    postJSON<{ ok: boolean; status: string; reason?: string }>("/api/codegraph/apply-excludes", {
      excludes: excludes || [],
    }),
  getWikiGraph: () => getJSON<WikiGraphData>("/api/wiki/graph"),
  getWikiStatus: () => getJSON<WikiStatusData>("/api/wiki/status"),
  getWikiConfig: () => getJSON<{ api_base: string; has_token: boolean }>("/api/wiki/config"),
  setWikiConfig: (api_base?: string, owner_token?: string) =>
    postJSON<{ api_base: string; has_token: boolean }>("/api/wiki/config", { api_base, owner_token }),
  disconnectWiki: () =>
    postJSON<{ api_base: string; has_token: boolean }>("/api/wiki/disconnect", {}),
  startWikiHandoff: () =>
    postJSON<{
      ok: boolean;
      nonce: string;
      return_url: string;
      setup_url: string;
    }>("/api/wiki/handoff", {}),

  getPlatform: () => getJSON<{ adapters: PlatformAdapter[] }>("/api/platform"),
  togglePlatform: (name: string, enabled: boolean) => postJSON<{ adapters: PlatformAdapter[] }>("/api/platform", { name, enabled }),

  listCommands: () => getJSON<{ commands: { name: string; description: string; scope: string }[] }>("/api/commands"),
  renderCommand: (name: string, args: string) => postJSON<{ name: string; prompt: string }>("/api/commands/render", { name, args }),

  getGitStatus: () => getJSON<GitStatus>(withToken("/api/git/status")),
  connectGit: (method: "gh" | "device") => postJSON<GitConnectResponse>("/api/git/connect", { method }),
  pollGitDevice: (device_code: string) => postJSON<GitPollResponse>("/api/git/device/poll", { device_code }),
  disconnectGit: () => postJSON<GitStatus>("/api/git/disconnect", {}),

  getReviews: () => getJSON<PendingReview[]>(withToken("/api/reviews")),
  applyReview: (id: string, decisions: Record<string, "accept" | "reject">, scope: "review" | "selected" = "review") =>
    postJSON<{ ok: boolean; applied_files: string[]; rejected_hunks: string[]; checkpoint_id: string | null; message: string }>("/api/reviews/apply", { id, decisions, scope }),
  dismissReview: (id: string) => postJSON<{ ok: boolean }>("/api/reviews/dismiss", { id }),
};
