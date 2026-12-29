import { METADATA_JOBS_FIELDS, useSharedJobMetadataFields, metadataJobs } from '../lib/jobMetadataContext';
import { inputFailureCode, inputFailureMessage } from "../lib/inputFailure";
import { imagePath, nativeFs } from "../lib/transport";
import { InputRetryKeys, receiptDraft, requireImageCapacity, type OriginalDraft } from "./conversation/inputDraft";
import { restoredPreEditDraft, restoredPreEditQuotes, sentComposerContent, stashPreEditDraft, type PreEditDraft } from "./conversation/preEditDraft";
import { useSealedDrafts } from "./conversation/useSealedDrafts";
import { addComposerQuote, clearComposerQuotes, dropComposerQuotes, loadComposerQuotes, peekComposerQuotes, setComposerQuotes, writeComposerDraft } from "./conversation/composerDraftCache";
import { composeQuotedSubmission } from "../lib/quotedInput";
import type { SessionViewport, TranscriptViewportHandle } from "./conversation/sessionViewport";
import { useEffect, useLayoutEffect, useRef, useState, useCallback, type SetStateAction } from "react";
import { api, type Config, type InputReceipt, type InputDocument, type InputSubmission, type QueueRecovery, type ReasoningEffort, type ServerQueueItem } from "../lib/api";
import { usePolling } from "../lib/usePolling";
import FileEditorPane from "./FileEditorPane";
import SessionToolsPanel, { type SessionToolsView } from "./conversation/SessionToolsPanel";
import {
  countPaintableTranscriptItems,
  type Card,
  type CommandApprovalItem,
  type SecretRequestItem,
  type Item,
} from "./TranscriptList";
import {
  deriveBusyProgress,
  latchWaitingPhaseStartedAt,
  turnHasLiveInvestigation,
} from "../lib/turnProgress";
import {
  CONTINUE_PROMPT,
  hasPartialAssistantAnswer,
  latestUserAsk,
  recoveryControlsAvailable,
  recoveryActionFor,
  recoveryDispatchAllowed,
  settleFromStaleLocalAbandon,
  settleFromStreamError,
  settleFromTransportEof,
  settleFromUserStop,
  type RecoveryContext,
  type TurnRecovery,
  type TerminalCause,
  type TurnLifecycle,
  type TurnSettle,
} from "../lib/turnTerminal";
import { refreshSessionRowsAfterFirstSend, SESSIONS_CHANGED_EVENT } from "../lib/sessionTitle";
import { notifyWorkspaceMutated } from "../lib/workspaceMutationEvents";
import { publishSessionTodos } from "../lib/sessionTodos";

import { writeTranscriptCache } from "./conversation/transcriptCache";
import { retainSessionPanes } from "./conversation/sessionPanes";
import {
  mergeTranscriptItems,
  transcriptFingerprint,
  transcriptResponseToItems,
} from "./conversation/transcriptItems";
import {
  allocateOptimisticInputId,
  optimisticUserEchoMsg,
  stampTranscriptMessageIds,
} from "./conversation/transcriptRowIdentity";
import { hoistCardsBeforeTrailingFinals, newThinkingId } from "./conversation/thinkingToolPrep";
import {
  type MentionListingCap,
  mergeSlashCommands,
  isBuiltInSlashCommand,
  slashMenu,
} from "./conversation/slashCommands";
import { readSlashMenuPrefs, recordSlashCommandUse } from "./conversation/slashMenuPrefs";
import {
  pathIsUnder,
  filterTabsAfterDelete,
  remapTabsAfterRename,
  remapActiveTabAfterRename,
} from "./conversation/tabPaths";
import {
  appendStreamingTextToItems,
} from "./conversation/streamBubbles";
import {
  derivePillStatus,
  isSwarmPausePoint,
} from "./conversation/pillStatus";
import { isAgentLoopOpen, isPilotMouthBusy, quietLocalStreamDecision } from "./conversation/runnersBusy";
import {
  appendPendingReview,
  appendStopHonestyNotice,
  appendTurnTerminal,
  applyActionResultCard,
  appendSwarmPending,
  isDurableTerminalActionResult,
  applySwarmResultToItems,
  finalizeOrphanSwarmPills,
  focusReviewTabAndRefresh,
  mergeJobActionsIntoItems,
  noticeIsStopHonesty,
  patchCardInItems,
  reconcileOrphanInvestigationCards,
  sealOpenStreamSurfaces,
  shouldApplySwarmLiveMerge,
  updateCommandApproval,
  sameCommandApproval,
  updateSecretRequest,
} from "./conversation/streamApply";
import {
  classifyLocalSlashCommand,
  composerEnterAction,
  EDIT_BUSY_PROGRESS_NOTICE,
  executeSendGate,
  appendCompactResult,
  appendCompactFailure,
  compactFailureIsNoop,
  shouldApplyCompactSettle,
  formatRenderCommandErrorMessage,
  formatSteerErrorMessage,
  formatInterruptErrorMessage,
  localSlashChromeAction,
  localSlashPaletteAction,
  runEditMessageFlow,
  runStopFlow,
  shouldBlockEmptySend,
  shouldClearSteerDraftOnResult,
  shouldSteerWhileBusy,
  documentChips,
  userOrdinalBeforeIndex,
  pilotSetupBlocksDispatch,
  type PilotSetupGate,
} from "./conversation/composerSend";
import { runCommandPaletteAction } from "../lib/commandPalette";
import { focusSettingsPage } from "./SettingsShell";
import {
  FEED_GESTURE_IDLE_MS,
  FEED_REPIN_THRESHOLD_PX,
  FEED_TAIL_EPSILON_PX,
  chooseFeedFollowFlush,
  feedResizeScrollFollowDecision,
  isAtFeedTail,
  nextFeedPinState,
  applyUserSubmitFeedPin,
  submitPinShouldAbort,
  scrollToFeedEnd,
  settleFrameResult,
  shouldShowJumpToBottom,
  shouldUnpinOnKeyboard,
  shouldUnpinOnTouchMove,
  FEED_UNPIN_BUBBLE_EVENT,
  feedWheelUnpinListenerOptions,
  shouldUnpinOnWheel,
  type FeedResizeObservationSnapshot,
  runProgrammaticScroll,
} from "./conversation/feedScroll";
import {
  ADD_TERMINAL_SELECTION_EVENT,
  appendTerminalMention,
  applyTerminalSelectionsToMessage,
  terminalLabelsFromDraft,
} from "../lib/terminalSelection";
import {
  dropTerminalLabels,
  peekTerminalSelections,
  putTerminalSelection,
} from "./conversation/terminalSelectionCache";
import { emptySessionContext } from "./conversation/TranscriptEmptyState";
import { COMPOSER_PREFILL_EVENT, eventDetailString, FOCUS_COMPOSER_EVENT } from "../lib/sessionNav";
import {
  chatColumnMountClass,
  isChatColumnActive,
  isOccludedScrollParentSize,
  restoreFeedScrollAfterFocus,
} from "./conversation/transcriptVirtualWindow";
import {
  alreadySettledOnDoneStatus,
  streamErrorText,
  streamOnDoneDecision,
  streamOnErrorDecision,
} from "./conversation/streamTerminal";
import ConversationChatColumn from "./conversation/ConversationChatColumn";
import WaitingSteers from "./conversation/WaitingSteers";
import {
  appendMentionsToInput,
  buildCodebaseInsert,
  buildFolderInsert,
  buildMentionInsert,
  buildSymbolInsert,
  clampSelectIndex,
  codebaseMentionMatches,
  codebaseQueryFromMentionSearch,
  cycleSelectIndex,
  detectComposerTrigger,
  filterMentionPaths,
  collectFilesFromDirectoryEntry,
  DROP_FOLDER_FILE_CAP,
  droppedDirectoryPlan,
  droppedPathIsDirectory,
  mentionTokenForDroppedPath,
  pathReferenceForLargeDrop,
  resolveDroppedOsPath,
  uploadErrorMessage,
  type DirectoryEntryLike,
} from "./conversation/composerInput";
import { openAgentWorkspace } from "../lib/agentLinks";
import { AUTH_FAILURE, sharedReadinessNotice, malformedBackendDiagnostic, parseBackendDiagnostic } from "../lib/operationalDiagnostic";
import { getActiveDiagnostic, publishDiagnostic } from "../lib/operationalDiagnosticBus";
import {
  executeDiagnosticRecovery,
  clearDiagnosticAfterSuccess,
  syncConversationTurnFailureDiagnostic,
} from "../lib/operationalRecovery";
import { useOperationalDiagnostic } from "../lib/useOperationalDiagnostic";
import {
  applyQueueListIdentity,
  blankQueueItemsOnSessionSwitch,
  QUEUE_LOAD_FAIL_NOTICE,
  reorderByDrag,
  shouldApplyQueueRefresh,
} from "./conversation/queueOps";
import type { ComposerAttachedImage } from "./conversation/composerAttachmentCache";
import {
  notifyPrefEnabled,
  shouldShowCompletionNotification,
  soundPrefEnabled,
} from "./conversation/completionNotify";
import { createApplyStreamEvent } from "./conversation/streamEventHandler";
import EditorTabStrip from "./conversation/EditorTabStrip";
import ComposerDock, { type MemoryProposal } from "./conversation/ComposerDock";
import ConversationHeader from "./conversation/ConversationHeader";
import { useSessionHeading } from "./conversation/useSessionHeading";
import { getSessionCache, updateSessionCache } from "../lib/sessionCache";
import ImageLightbox from "./conversation/ImageLightbox";
import SpillPreviewModal, {
  clearedSessionOverlays,
  shouldApplySpillPreview,
  type SpillPreviewState,
} from "./conversation/SpillPreviewModal";
import {
  beginChatStreamGeneration,
  chatFrameToStreamEvent,
  isTerminalStreamKind,
  recordPrimaryStreamFrame,
} from "./conversation/chatEvents";
import { useSessionSwitch } from "./conversation/useSessionSwitch";
import { IDLE_POLL_MS, setActivity } from "../lib/appActivity";
import {
  appendMemoryProposal,
  classifySwarmPollEvent,
  clearSwarmAwaitWaitHint,
  confirmedTerminalJobIds,
  noteEmptyRecoveryDrain,
  PILOT_LOOKING_HINT,
  pilotResumePollAction,
  pruneTerminalJobIds,
  sessionStateShowsAwaitingSwarm,
  shouldHoldSwarmAwaitChrome,
  SWARM_AWAIT_HINT,
  swarmResultsAwaitChromeClear,
  terminalJobIdsFromSwarmLive,
  terminalCommandJobIdsFromItems,
  pendingJobIdsAfterCommandResult,
  pendingJobIdsAfterSwarmPending,
  terminalJobIdsNeedingResultRecovery,
  triggerResumeGate,
} from "./conversation/swarmPoll";
import { armResumeKick } from "./conversation/sessionResumeLatch";
import {
  cancelStreamPaint,
  flushTypewriterBuffer,
  scheduleStreamPaint,
  startTypewriterLoop,
} from "./conversation/streamTypewriter";
import {
  chooseResolvedFilePath,
  closeTabResult,
  otherTabsHaveDirty,
  setTabDirty,
  tabHasDirty,
  upsertOpenTab,
} from "./conversation/openFileTabs";
import { normalizeContextUsage } from "./conversation/contextUsageColors";

// Metadata fields Conversation reads; other publishes (ticks, working flag)
// must not re-render this component.
const DRAFT_SAVE_DELAY_MS = 300;
const CONVERSATION_METADATA_FIELDS = [...METADATA_JOBS_FIELDS, 'followedLocal', 'actionPage', 'epoch'] as const;

// Re-export pure helpers so existing test / LeftRail import paths keep working.
export * from "./conversation/reexports";

export default function Conversation({
  config,
  activeSessionId,
  onArtifacts,
  onJobChange,
  pilotSetup,
  pendingPilotModel,
  pendingPilotReasoning,
  pilotSetupNotice,
  pilotSelectionDisabled,
  onPendingPilotModelChange,
  onPendingPilotReasoningChange,
  onSessionPilotModelChange,
}: {
  config: Config | null;
  activeSessionId: string | null;
  onArtifacts: (a: { type: string; headline: string }[]) => void;
  onJobChange: () => void;
  pilotSetup?: PilotSetupGate;
  pendingPilotModel?: string;
  pendingPilotReasoning?: ReasoningEffort;
  pilotSetupNotice?: string;
  pilotSelectionDisabled?: boolean;
  onPendingPilotModelChange?: (model: string) => void;
  onPendingPilotReasoningChange?: (level: ReasoningEffort, model: string) => void;
  onSessionPilotModelChange?: (sessionId: string, model: string) => Promise<unknown>;
}) {
  const pilotSetupRef = useRef(pilotSetup);
  pilotSetupRef.current = pilotSetup;
  const pendingInitialSendRef = useRef<{
    requestId: number;
    draft: string;
    sessionId?: string;
  } | null>(null);
  const cancelPendingInitialSend = () => {
    pendingInitialSendRef.current = null;
  };
  const { store: metadataStore, state: metadata } = useSharedJobMetadataFields(CONVERSATION_METADATA_FIELDS);
  const [items, setRenderedItems] = useState<Item[]>([]);
  // Mirror of items for session-switch cache writes without stale closures.
  const itemsRef = useRef<Item[]>([]);
  const setItems = useCallback((update: SetStateAction<Item[]>) => {
    const raw = typeof update === "function" ? update(itemsRef.current) : update;
    const next = stampTranscriptMessageIds(raw, activeSessionId);
    itemsRef.current = next;
    setRenderedItems(next);
  }, [activeSessionId]);
  // Tracks which session the visible transcript belongs to (for warm-cache save).
  const cachedSessionIdRef = useRef<string | null>(null);
  const [retainedPaneIds, setRetainedPaneIds] = useState<string[]>(() => (
    activeSessionId ? [activeSessionId] : []
  ));
  const retainedPaneIdsRef = useRef<string[]>(retainedPaneIds);
  useLayoutEffect(() => {
    const next = retainSessionPanes({
      prev: retainedPaneIdsRef.current,
      activeId: activeSessionId,
    });
    retainedPaneIdsRef.current = next;
    setRetainedPaneIds(next);
  }, [activeSessionId]);
  // Monotonic id so a slow sessionTranscript response for a prior switch is ignored.
  const transcriptLoadGenRef = useRef(0);
  // Busy-poll fingerprint: skip setItems when disk payload matches what's on screen
  // (avoids remounting the whole transcript every 1.5s = periodic blink).
  const transcriptFpRef = useRef("");
  // SSE ownership: ignore late events after detach / session switch.
  const streamSessionIdRef = useRef<string | null>(null);
  const streamGenRef = useRef(0);
  // Mid-turn reattach: last applied /api/session/events store cursor (unified).
  const lastAppliedCursorRef = useRef(0);
  // Live ?watch=1 ring cursor; distinct from the store cursor.
  const lastAppliedRingCursorRef = useRef(0);
  // Ring generation from the last successful stream event (pin subsequent polls).
  const ringGenerationRef = useRef<number | undefined>(undefined);
  // setTimeout handle for the store-event cursor poll fallback.
  const chatEventsPollTimerRef = useRef<number | null>(null);
  // Live ?watch=1 cancel; never set at the same time as the poll timer.
  const chatEventsLiveCancelRef = useRef<null | (() => void)>(null);
  // Shared live-SSE + reattach event applicator (assigned where handlers live).
  const applyStreamEventRef = useRef<(ev: { kind: string; data?: any }) => void>(() => {});
  const flushTypewriterRef = useRef<() => void>(() => {});
  const maybeRunQueuedResumeRef = useRef<() => void>(() => {});
  const maybeRunApprovedCommandRetryRef = useRef<() => void>(() => {});
  const approvedCommandRetryRef = useRef<string | null>(null);
  const maybeDrainQueueRef = useRef<() => void>(() => {});
  // Session-load effect installs the reattach starter; runners-poll calls it when
  // a turn begins without a local EventSource (e.g. Discord Bridge queue drain).
  const ensureChatEventsReattachRef = useRef<() => void>(() => {});
  const abandonStaleLocalStreamRef = useRef<() => void>(() => {});
  const replayMissedTerminalRef = useRef<(sid: string | null) => Promise<boolean>>(async () => false);
  // Last frame on the live local stream (quiet-stream watchdog).
  const lastLocalStreamEventAtRef = useRef(0);

  const clearChatEventsPoll = () => {
    if (chatEventsPollTimerRef.current != null) {
      window.clearTimeout(chatEventsPollTimerRef.current);
      window.clearInterval(chatEventsPollTimerRef.current);
      chatEventsPollTimerRef.current = null;
    }
    if (chatEventsLiveCancelRef.current) {
      const cancelLive = chatEventsLiveCancelRef.current;
      chatEventsLiveCancelRef.current = null;
      cancelLive();
    }
  };

  const [openTabs, setOpenTabs] = useState<{ path: string; isDirty: boolean; line?: number; col?: number }[]>([]);
  const [activeTab, setActiveTab] = useState<string>("chat");
  const [tabContextMenu, setTabContextMenu] = useState<{
    x: number;
    y: number;
    path: string;
  } | null>(null);
  const [repoRoot, setRepoRoot] = useState<string>("");

  const handleCloseTab = (path: string) => {
    if (tabHasDirty(openTabs, path)) {
      if (!window.confirm(`Discard unsaved changes for ${path}?`)) {
        return;
      }
    }
    const next = closeTabResult(openTabs, path, activeTab);
    setOpenTabs(next.tabs);
    setActiveTab(next.activeTab);
  };

  const handleCloseOtherTabs = (keepPath: string) => {
    if (otherTabsHaveDirty(openTabs, keepPath)) {
      if (!window.confirm("Discard unsaved changes in other tabs?")) return;
    }
    setOpenTabs((prev) => prev.filter((t) => t.path === keepPath));
    setActiveTab(keepPath);
  };

  const handleCloseAllTabs = () => {
    if (tabHasDirty(openTabs)) {
      if (!window.confirm("Discard unsaved changes in all tabs?")) return;
    }
    setOpenTabs([]);
    setActiveTab("chat");
  };

  const handleTabDirtyChange = (path: string, isDirty: boolean) => {
    setOpenTabs((prev) => setTabDirty(prev, path, isDirty));
  };

  useEffect(() => {
    const handleOpenFile = (e: CustomEvent<{ path: string; line?: number; col?: number; trusted?: boolean }>) => {
      const filePath = e.detail.path;
      if (!filePath) return;
      const line = e.detail.line;
      const col = e.detail.col;
      const trusted = !!e.detail.trusted;
      const openResolved = (resolvedPath: string) => {
        setOpenTabs((prev) => upsertOpenTab(prev, resolvedPath, line, col));
        setActiveTab(resolvedPath);
      };
      const applyChoice = (choice: ReturnType<typeof chooseResolvedFilePath>) => {
        if (!choice) return;
        if ("toast" in choice) {
          window.dispatchEvent(new CustomEvent("harness-toast", { detail: choice.toast }));
          return;
        }
        if ("external" in choice) {
          void nativeFs.openPath(choice.external).then((result) => {
            if (!result.ok) window.dispatchEvent(new CustomEvent("harness-toast", { detail: result.error }));
          });
          return;
        }
        openResolved(choice.path);
      };
      // Unresolved explicit local paths use the desktop opener; relative refs fail closed.
      // File-tree clicks are trusted and may open the given path if resolve is down.
      void api.resolveFile(filePath)
        .then((resolved) => {
          applyChoice(chooseResolvedFilePath(filePath, resolved, { trusted }));
        })
        .catch(() => {
          applyChoice(chooseResolvedFilePath(filePath, null, { trusted }));
        });
    };
    window.addEventListener("harness-open-file", handleOpenFile as EventListener);
    return () => {
      window.removeEventListener("harness-open-file", handleOpenFile as EventListener);
    };
  }, []);

  useEffect(() => {
    const handleDeleted = (e: CustomEvent<{ path: string }>) => {
      const deleted = e.detail?.path;
      if (!deleted) return;
      setOpenTabs((prev) => filterTabsAfterDelete(prev, deleted));
      setActiveTab((cur) => (pathIsUnder(cur, deleted) ? "chat" : cur));
    };
    const handleRenamed = (e: CustomEvent<{ from: string; to: string }>) => {
      const from = e.detail?.from;
      const to = e.detail?.to;
      if (!from || !to) return;
      setOpenTabs((prev) => remapTabsAfterRename(prev, from, to));
      setActiveTab((cur) => remapActiveTabAfterRename(cur, from, to));
    };
    window.addEventListener("harness-file-deleted", handleDeleted as EventListener);
    window.addEventListener("harness-file-renamed", handleRenamed as EventListener);
    return () => {
      window.removeEventListener("harness-file-deleted", handleDeleted as EventListener);
      window.removeEventListener("harness-file-renamed", handleRenamed as EventListener);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const cfg = await api.config();
        if (!cancelled) setRepoRoot(cfg.repo || "");
      } catch {
        /* ignore */
      }
    })();
    const onCfg = () => {
      void api.config().then((cfg) => setRepoRoot(cfg.repo || "")).catch(() => {});
    };
    window.addEventListener("harness-config-changed", onCfg);
    return () => {
      cancelled = true;
      window.removeEventListener("harness-config-changed", onCfg);
    };
  }, []);

  useEffect(() => {
    const onClose = (e: Event) => {
      const path = (e as CustomEvent<{ path?: string }>).detail?.path;
      if (!path) return;
      handleCloseTab(path);
    };
    window.addEventListener("harness-close-editor-tab", onClose as EventListener);
    return () => window.removeEventListener("harness-close-editor-tab", onClose as EventListener);
  }, [openTabs, activeTab]);

  const [input, setInput] = useState("");
  // Live composer text for per-session draft cache across useSessionSwitch.
  const composerInputRef = useRef("");
  useEffect(() => {
    composerInputRef.current = input;
  }, [input]);
  // Save the draft of the open session a moment after the last key, and at
  // once when the page goes away, so a reload or a restart gives it back.
  useEffect(() => {
    if (!activeSessionId) return;
    const save = () => writeComposerDraft(activeSessionId, input);
    const timer = window.setTimeout(save, DRAFT_SAVE_DELAY_MS);
    window.addEventListener("pagehide", save);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("pagehide", save);
    };
  }, [input, activeSessionId]);
  // Live session id for async queue fences (Clear All / late refresh).
  const activeSessionIdRef = useRef<string | null>(activeSessionId);
  useSealedDrafts(activeSessionIdRef, setInput);
  const [sessionTools, setSessionTools] = useState<SessionToolsView | null>(null);
  const sessionToolRequests = useRef(new Map<string, string>());
  useEffect(() => { setSessionTools(null); }, [activeSessionId]);
  const sessionEpochRef = useRef(0);
  useLayoutEffect(() => {
    activeSessionIdRef.current = activeSessionId;
    sessionEpochRef.current += 1;
  }, [activeSessionId]);
  const [status, setStatus] = useState<"idle"|"thinking"|"executing"|"done"|"error"|"streaming"|"awaiting_swarm">("idle");
  // Wall clock for the live busy footer ("running · read_file · step 3 · 2m 14s").
  // Starts when we enter a busy phase; clears on idle/done/error. A 1s tick keeps
  // the elapsed label honest without re-rendering the whole app on a fast interval.
  const [busyStartedAt, setBusyStartedAt] = useState<number | null>(null);
  const [busyNow, setBusyNow] = useState(() => Date.now());
  const busyStartedAtRef = useRef(busyStartedAt);
  busyStartedAtRef.current = busyStartedAt;
  // busyStartedAt tracks status phases; holdSwarmAwait is folded into
  // agentLoopOpen below once pendingJobIds/backendPendingSwarms exist.
  useEffect(() => {
    const busy =
      status === "thinking"
      || status === "executing"
      || status === "streaming"
      || status === "awaiting_swarm";
    if (busy) {
      const now = Date.now();
      setBusyNow(now);
      setBusyStartedAt((prev) => prev ?? now);
    } else {
      // Keep the settled duration so a just-sealed Worked for row still has a
      // real value. Recorded once here, not copied from every tick (that cost
      // a second commit of the whole conversation each second).
      const startedAt = busyStartedAtRef.current;
      if (startedAt != null) setLastBusyElapsedMs(Math.max(0, Date.now() - startedAt));
      setBusyStartedAt(null);
    }
  }, [status]);
  useEffect(() => {
    if (busyStartedAt == null) return;
    // A hidden window shows no clock: pause the 1s re-render until it returns.
    let id: number | undefined;
    const sync = () => {
      window.clearInterval(id);
      id = undefined;
      if (document.hidden) return;
      setBusyNow(Date.now());
      id = window.setInterval(() => setBusyNow(Date.now()), 1000);
    };
    sync();
    document.addEventListener("visibilitychange", sync);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [busyStartedAt]);
  const busyElapsedMs = busyStartedAt != null ? Math.max(0, busyNow - busyStartedAt) : null;
  const waitingPhaseStartedAtRef = useRef<number | null>(null);
  const [lastBusyElapsedMs, setLastBusyElapsedMs] = useState<number | null>(null);
  // Sticky until assistant_done / error / Stop — never infer end-of-turn from
  // transcript shape (mid-turn narration after tools looks like a final answer).
  // awaiting_swarm: model turn closed after background dispatch, but workers
  // still fly — Cursor-style "Still working…" until keep-alive resume.
  const [turnOpen, setTurnOpen] = useState(false);
  const [turnLifecycle, setTurnLifecycle] = useState<TurnLifecycle>("settled_complete");
  const [terminalCause, setTerminalCause] = useState<TerminalCause | null>(null);
  const [sessionSwitchPending, setSessionSwitchPending] = useState(false);
  const recoveryDispatchingRef = useRef(false);
  const recoveryContextRef = useRef<RecoveryContext | null>(null);
  const lastSettleRef = useRef<TurnSettle | null>(null);
  const [waitHint, setWaitHint] = useState<string | null>(null);
  // True while visible items belong to a prior session (or are awaiting hydrate).
  // Dims the feed and blocks send so stale A is never treated as B.
  const [transcriptStale, setTranscriptStale] = useState(false);
  const transcriptStaleRef = useRef(false);
  useEffect(() => { transcriptStaleRef.current = transcriptStale; }, [transcriptStale]);
  // True while this Conversation owns a live SSE stream for the active session.
  // Runner-poll busy chrome must not clobber local streaming status, and must
  // not force idle while SSE is still attached.
  const localStreamActiveRef = useRef(false);
  // When we return to a running session without SSE, poll transcript until the
  // runner flips idle, then finalize once.
  const runnerBusyPollGenRef = useRef(0);
  // True while composer busy chrome is driven by runners poll (no local SSE).
  const detachedBusyRef = useRef(false);
  const [auto, setAuto] = useState(false);
  const [plan, setPlan] = useState(false);
  const [distillNotice, setDistillNotice] = useState<string | null>(null);
  const [wikiPrepared, setWikiPrepared] = useState<{ pages: any[]; autoIngested: boolean } | null>(null);
  const [memoryProposals, setMemoryProposals] = useState<MemoryProposal[]>([]);
  const cancelRef = useRef<null | (() => void)>(null);
  // User hit Stop: suppress runners-poll "thinking" re-arm and keep-alive resume
  // until the next real user send (not an auto pilot_resume).
  const userStoppedRef = useRef(false);
  // Failed Stop may resume observation, but only an explicit send releases queued work.
  const stopInputHoldRef = useRef(false);
  useEffect(() => { stopInputHoldRef.current = false; }, [activeSessionId]);
  // True once this turn got a real terminal SSE event (assistant_done / error /
  // auto_halt) or the user hit Stop. When the EventSource dies without that,
  // we surface an explicit abort bubble instead of silently leaving "thinking"
  // with no answer (the "died mid-turn" hang).
  const turnSettledRef = useRef(false);
  const feedRef = useRef<HTMLDivElement>(null);
  const feedContentRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const planTurnRef = useRef(false);
  // Keep-alive: set when a background swarm finishes (pilot_resume) while a turn
  // is still streaming. The in-flight turn's onDone drains it so the pilot
  // continues automatically instead of going to sleep after dispatching work.
  const resumeQueuedRef = useRef(false);
  // Stable indirection so the always-on swarm-results poll (defined before the
  // trigger) can fire a keep-alive turn without a declaration-order dependency.
  const resumeTriggerRef = useRef<() => void>(() => {});
  // Typewriter buffer: network deltas arrive in bursts. Codex paints the
  // arrived chunk (no char drip). Hermes coalesces on a 33ms timer — not rAF
  // — so a hidden/minimized renderer cannot park the queue until refocus.
  const typeBufRef = useRef<string>("");          // undrained characters
  const typeRafRef = useRef<number | null>(null); // active paint-timer handle
  const typeDoneRef = useRef<boolean>(false);     // stream ended -> drain then stop

  // Cancel any in-flight paint timer on unmount so the loop never leaks.
  useEffect(() => {
    return () => {
      if (typeRafRef.current != null) {
        cancelStreamPaint(typeRafRef.current);
        typeRafRef.current = null;
      }
    };
  }, []);
  // PROMPT QUEUE (server-side "playlist"). These items live on the backend and are drained by the
  // harness itself at turn completion (an SSE "queued_prompt" event fires when
  // one starts running) -- so they persist across reloads and survive even if
  // this tab isn't watching. We just mirror the backend list here for display.
  const [queueItems, setQueueItems] = useState<ServerQueueItem[]>([]);
  // Ref mirror so the status-transition effect (deps [status]) reads the CURRENT
  // queue when a turn ends, not a stale snapshot, without re-running on poll.
  // Messages that the running turn did not read yet, and those that a Stop kept.
  const [waitingSteers, setWaitingSteers] = useState<ServerQueueItem[]>([]);
  const [sendingSteer, setSendingSteer] = useState("");
  const [heldItems, setHeldItems] = useState<ServerQueueItem[]>([]);
  const queueItemsRef = useRef<ServerQueueItem[]>([]);
  useEffect(() => { queueItemsRef.current = queueItems; }, [queueItems]);
  const [inputReceipts, setInputReceipts] = useState<InputReceipt[]>([]);
  const inputRetryKeys = useRef(new InputRetryKeys());
  const attemptedHandoffs = useRef(new Set<string>());
  const [queueRecovery, setQueueRecovery] = useState<QueueRecovery[]>([]);
  const [queueWriteError, setQueueWriteError] = useState<string | null>(null);
  const queueReadBlockedRef = useRef(false);
  const queueMutationPendingRef = useRef(false);
  const queueDrainPendingRef = useRef(false);
  const [queueLoadError, setQueueLoadError] = useState<string | null>(null);
  const sessionHeading = useSessionHeading(activeSessionId, config?.repo ?? "");
  const operationalDiagnostic = useOperationalDiagnostic({ sessionId: activeSessionId ?? undefined, repo: config?.repo });
  const queueFetchGenRef = useRef(0);
  const [queueDragIndex, setQueueDragIndex] = useState<number | null>(null);
  const [queueDragOverIndex, setQueueDragOverIndex] = useState<number | null>(null);

  const [pendingJobIds, setRenderedPendingJobIds] = useState<string[]>([]);
  const pendingJobIdsRef = useRef<string[]>([]);
  // Terminal evidence survives card folding/replacement until the session changes.
  const terminalJobIdsRef = useRef(new Set<string>());
  const setPendingJobIds = useCallback((update: SetStateAction<string[]>) => {
    for (const id of terminalCommandJobIdsFromItems(itemsRef.current)) {
      terminalJobIdsRef.current.add(id);
    }
    const raw = typeof update === 'function' ? update(pendingJobIdsRef.current) : update;
    const next = raw.filter(id => !terminalJobIdsRef.current.has(id));
    pendingJobIdsRef.current = next;
    setRenderedPendingJobIds(next);
    if (next.length === 0) {
      setStatus(prev => prev === 'awaiting_swarm' ? 'done' : prev);
      setWaitHint(prev => clearSwarmAwaitWaitHint(prev));
    }
  }, []);
  // Empty result-recovery drains per terminal id; bounded by RESULT_RECOVERY_DRAIN_LIMIT.
  const emptyRecoveryDrainsRef = useRef<Map<string, number>>(new Map());
  const processedSwarmJobIdsRef = useRef<Set<string>>(new Set());
  useLayoutEffect(() => {
    terminalJobIdsRef.current.clear();
    emptyRecoveryDrainsRef.current.clear();
    pendingJobIdsRef.current = [];
    setRenderedPendingJobIds([]);
  }, [activeSessionId]);
  const [backendPendingSwarms, setBackendPendingSwarms] = useState(false);
  const swarmLiveJobs = metadataJobs(metadata);
  useEffect(() => {
    if (metadata.view.kind !== 'view' || metadata.view.context.session_id !== activeSessionId) return;
    const pending = new Set(pendingJobIds);
    const knownNative = new Map(metadata.followedLocal.filter(r => pending.has(r.job_id)).map(r => [r.job_id, r]));
    for (const o of metadata.local.observations) if (o.row.session_id === activeSessionId && pending.has(o.row.local_ref.job_id) && (o.row.action_count ?? 0) > 0) knownNative.set(o.row.local_ref.job_id, o.row.local_ref);
    const selected = [...knownNative.values()].slice(0, 4);
    const knownPM = new Map(metadata.pins.filter(p => pending.has(p.selection.job_ref.job_id)).map(p => [JSON.stringify(p.selection), p.selection]));
    for (const o of metadata.observations) if (o.row.ownership.session_id === activeSessionId && pending.has(o.row.selection.job_ref.job_id)) knownPM.set(JSON.stringify(o.row.selection), o.row.selection);
    const pins = [...knownPM.values()].slice(0, 8 - selected.length);
    metadataStore.setPendingSelections(pins, selected);
  }, [metadataStore, metadata.local.observations, metadata.observations, activeSessionId, pendingJobIds]);
  useEffect(() => {
    const page = metadata.actionPage;
    if (!page || page.observation.lane !== 'actions' || metadata.view.kind !== 'view'
      || metadata.view.context.session_id !== activeSessionId || cachedSessionIdRef.current !== activeSessionId
      || !['partial', 'complete'].includes(page.observation.page.outcome)) return;
    const exact = metadata.local.observations.find(o => o.row.local_ref.job_id === page.selection.job_id
      && o.row.local_ref.incarnation === page.selection.incarnation && o.row.session_id === activeSessionId);
    const collision = metadata.observations.some(o => o.row.selection.job_ref.job_id === page.selection.job_id);
    if (!exact || collision) return;
    const epoch = metadata.epoch;
    const jobs = [{ id: page.selection.job_id, session_id: activeSessionId, actions: page.observation.rows }];
    setItems(prev => metadataStore.getSnapshot().epoch === epoch ? mergeJobActionsIntoItems(prev, jobs) : prev);
  }, [metadata.actionPage, activeSessionId, metadataStore]);


  // Hold investigation / Still working… after switch/hydrate while background
  // jobs fly, even if status briefly flaps idle before awaiting_swarm paints.
  const holdSwarmAwait = shouldHoldSwarmAwaitChrome({
    pendingJobIds,
    backendPendingSwarms,
    userStopped: userStoppedRef.current,
  });
  // Bare holdSwarmAwait keeps agentLoopOpen (investigation / Still working…).
  // The mouth is a second bit: Stop/Steer only while the pilot turn is open.
  const agentLoopOpen =
    isAgentLoopOpen(turnOpen, status) || holdSwarmAwait;
  const liveInvestigation = turnHasLiveInvestigation(items, agentLoopOpen);
  const chromeOpts = { modelLabel: config?.driver || "", waitHint };
  const chromePhase = deriveBusyProgress(items, status, busyElapsedMs, chromeOpts).phase;
  waitingPhaseStartedAtRef.current = latchWaitingPhaseStartedAt(
    waitingPhaseStartedAtRef.current,
    chromePhase,
    Date.now(),
    status,
    busyStartedAt,
  );
  const phaseElapsedMs =
    waitingPhaseStartedAtRef.current != null
      ? Math.max(0, busyNow - waitingPhaseStartedAtRef.current)
      : null;
  // Runner/SSE can briefly report idle while a card is still running (or the
  // reverse). Prefer investigation / open-turn truth for the header pill.
  // StatusPill follows agentLoopOpen (workers still visible). The mouth is
  // a second bit and may already be Send.
  const swarmPausePoint = isSwarmPausePoint({
    status,
    holdSwarmAwait,
    turnOpen,
  });
  // Mouth ≠ runner. awaiting_swarm / holdSwarmAwait keep the fold, not Stop.
  const composerBusy = isPilotMouthBusy(turnOpen, status, sessionSwitchPending);
  const turnActivity = composerBusy && !sessionSwitchPending;
  useEffect(() => {
    setActivity("turn", turnActivity);
    return () => setActivity("turn", false);
  }, [turnActivity]);
  const derivedPillStatus: string = derivePillStatus({
    transcriptStale,
    paintableCount: countPaintableTranscriptItems(items),
    answerChromeIdle: false,
    liveInvestigation,
    turnOpen,
    status,
    turnLifecycle,
    awaitingSwarm: swarmPausePoint,
    agentLoopOpen,
  });
  // Operational diagnostic is settled failure, not a live turn lifecycle.
  const pillStatus: string = (
    operationalDiagnostic
    && operationalDiagnostic.severity === "error"
    && !composerBusy
      ? "error"
      : derivedPillStatus
  );
  // Keep the busy footer clock alive while holdSwarmAwait outlives status flaps.
  useEffect(() => {
    if (holdSwarmAwait) {
      setBusyStartedAt((prev) => prev ?? Date.now());
    }
  }, [holdSwarmAwait]);

  const [attachedDocuments, setAttachedDocuments] = useState<InputDocument[]>([]);
  const attachedDocumentsRef = useRef<InputDocument[]>([]);
  useEffect(() => { attachedDocumentsRef.current = attachedDocuments; }, [attachedDocuments]);
  const [attachedImages, setAttachedImages] = useState<ComposerAttachedImage[]>([]);
  // Live composer attachments for per-session cache across useSessionSwitch.
  const attachedImagesRef = useRef<ComposerAttachedImage[]>([]);
  useEffect(() => {
    attachedImagesRef.current = attachedImages;
  }, [attachedImages]);
  const [isDragOver, setIsDragOver] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  // Refs to track every outstanding setTimeout so we can clear them on unmount
  // and avoid state-updates-after-unmount warnings.
  const timeoutsRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  const setSafeTimeout = (fn: () => void, ms: number) => {
    const id = setTimeout(() => { timeoutsRef.current.delete(id); fn(); }, ms);
    timeoutsRef.current.add(id);
    return id;
  };
  const clearSafeTimeouts = () => {
    timeoutsRef.current.forEach(clearTimeout);
    timeoutsRef.current.clear();
  };

  useEffect(() => {
    return () => {
      clearSafeTimeouts();
    };
  }, []);

  // Auto-fade upload errors after 6s so a transient failure doesn't sit in the
  // composer looking permanently broken (it used to persist until the next
  // upload attempt). Pass null to clear immediately.
  const flashUploadError = (msg: string | null) => {
    setUploadError(msg);
    if (msg) {
      setSafeTimeout(() => setUploadError((cur) => (cur === msg ? null : cur)), 6000);
    }
  };
  const [lightboxUrl, setLightboxUrl] = useState<string | null>(null);
  const [spillPreview, setSpillPreview] = useState<SpillPreviewState | null>(null);

  // Spill peek + image lightbox are Conversation-local overlays — never carry
  // session A's body/URL into B (or leave them painted after a project switch).
  useEffect(() => {
    const cleared = clearedSessionOverlays();
    setSpillPreview(cleared.spillPreview);
    setLightboxUrl(cleared.lightboxUrl);
  }, [activeSessionId]);

  // Spilled tool stdout (spill://) → read-only peek modal via /api/spill/read.
  useEffect(() => {
    const handleOpenSpill = (e: Event) => {
      const uri = String((e as CustomEvent<{ uri?: string }>).detail?.uri || "").trim();
      if (!uri) return;
      const requestSessionId = activeSessionIdRef.current;
      setSpillPreview({
        uri,
        content: "Loading…",
        chars: 0,
        truncated: false,
      });
      void api.readSpill(uri).then((res) => {
        if (!shouldApplySpillPreview({
          requestSessionId,
          activeSessionId: activeSessionIdRef.current,
        })) return;
        if (!res?.ok) {
          setSpillPreview({
            uri,
            content: "",
            chars: 0,
            truncated: false,
            error: res?.error || "Failed to read spill",
          });
          return;
        }
        setSpillPreview({
          uri: res.uri || uri,
          content: res.content || "",
          chars: typeof res.chars === "number" ? res.chars : (res.content || "").length,
          truncated: !!res.truncated,
        });
      }).catch((err: unknown) => {
        if (!shouldApplySpillPreview({
          requestSessionId,
          activeSessionId: activeSessionIdRef.current,
        })) return;
        setSpillPreview({
          uri,
          content: "",
          chars: 0,
          truncated: false,
          error: err instanceof Error ? err.message : "Failed to read spill",
        });
      });
    };
    window.addEventListener("harness-open-spill", handleOpenSpill as EventListener);
    return () => {
      window.removeEventListener("harness-open-spill", handleOpenSpill as EventListener);
    };
  }, []);

  // Agent markdown / ActionCard image clicks → lightbox (http(s), data:, or
  // uploaded/repo paths resolved via api.imageUrl).
  useEffect(() => {
    const handleOpenImage = (e: CustomEvent<{ path?: string; url?: string }>) => {
      const url = String(e.detail?.url || "").trim();
      const path = String(e.detail?.path || "").trim();
      if (url) {
        setLightboxUrl(url);
        return;
      }
      if (!path) return;
      if (/^https?:\/\//i.test(path) || path.startsWith("data:")) {
        setLightboxUrl(path);
        return;
      }
      try {
        setLightboxUrl(imagePath(path));
      } catch {
        /* ignore */
      }
    };
    window.addEventListener("harness-open-image", handleOpenImage as EventListener);
    return () => {
      window.removeEventListener("harness-open-image", handleOpenImage as EventListener);
    };
  }, []);

  // cwd / open_project → same workspace open path as WorkspaceChip.
  useEffect(() => {
    const handleOpenWorkspace = (e: CustomEvent<{ path?: string }>) => {
      const path = String(e.detail?.path || "").trim();
      if (!path) return;
      void api.openWorkspace(path)
        .then((res) => {
          if ((res as { ok?: boolean }).ok) {
            window.dispatchEvent(new Event("harness-config-changed"));
          } else {
            const err = (res as { error?: string }).error || `Could not open ${path}`;
            window.dispatchEvent(new CustomEvent("harness-toast", { detail: err }));
          }
        })
        .catch((err) => {
          const msg = err instanceof Error ? err.message : String(err || `Could not open ${path}`);
          window.dispatchEvent(new CustomEvent("harness-toast", { detail: msg }));
        });
    };
    window.addEventListener("harness-open-workspace", handleOpenWorkspace as EventListener);
    return () => {
      window.removeEventListener("harness-open-workspace", handleOpenWorkspace as EventListener);
    };
  }, []);

  // Compacting & Context breakdown states
  const [compactingStatus, setCompactingStatus] = useState<string | null>(null);
  const [showContextPanel, setShowContextPanel] = useState(false);
  const [contextUsage, setContextUsage] = useState<import("../lib/api").ContextUsageResponse | null>(null);

  // Ergonomics states
  const [allFiles, setAllFiles] = useState<string[]>([]);
  const [allFolders, setAllFolders] = useState<string[]>([]);
  const [mentionListingCap, setMentionListingCap] = useState<MentionListingCap | null>(null);
  const [mentionSearch, setMentionSearch] = useState<string | null>(null);
  const [mentionIndex, setMentionIndex] = useState<number>(-1);
  const [filteredFiles, setFilteredFiles] = useState<string[]>([]);
  const [filteredFolders, setFilteredFolders] = useState<string[]>([]);
  const [selectedFileIndex, setSelectedFileIndex] = useState<number>(0);
  const [symbolResults, setSymbolResults] = useState<{ name: string; kind: string; path: string; line: number }[]>([]);
  const [codegraphStatus, setCodegraphStatus] = useState<string | null>(null);

  const [slashSearch, setSlashSearch] = useState<string | null>(null);
  const [selectedSlashIndex, setSelectedSlashIndex] = useState<number>(0);

  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const preEditDraftRef = useRef<PreEditDraft>(null);
  const [editNotice, setEditNotice] = useState<string | null>(null);
  const [canRevertEdit, setCanRevertEdit] = useState(false);
  const [editBusy, setEditBusy] = useState(false);

  const [customCommands, setCustomCommands] = useState<{ name: string; description: string; scope: string }[]>([]);

  const allSlashCommands = mergeSlashCommands(customCommands);

  const fetchCustomCommands = () => {
    api.listCommands()
      .then((res) => {
        if (res && Array.isArray(res.commands)) {
          setCustomCommands(res.commands);
        }
      })
      .catch((err) => {
        console.error("Failed to load custom commands:", err);
      });
  };

  useEffect(() => {
    fetchCustomCommands();
  }, []);

  useEffect(() => {
    if (slashSearch !== null) {
      fetchCustomCommands();
    }
  }, [slashSearch]);

  // PROMPT QUEUE: light refresh -- on session change, on a small poll interval,
  // and after any local mutation (add/remove/reorder/clear). Soft-fail: never
  // treat an errored fetch as authoritative empty; fence by session + gen.
  const queuePollRequest = useRef<Promise<unknown> | undefined>(undefined);
  const queueLoadingSessionRef = useRef<string | null>(null);
  const queueReadySessionRef = useRef<string | null>(null);
  const refreshQueue = (forSessionId: string | null = activeSessionIdRef.current) => {
    const requestSessionId = forSessionId;
    const requestGen = ++queueFetchGenRef.current;
    if (!requestSessionId) return;
    const pending = api.queueList(requestSessionId)
      .then((res) => {
        if (!shouldApplyQueueRefresh({
          requestSessionId,
          activeSessionId: activeSessionIdRef.current,
          requestGen,
          currentGen: queueFetchGenRef.current,
        })) {
          return;
        }
        if (applyQueueListIdentity(res, requestSessionId) === "drop") {
          return;
        }
        if (res.state === "loading") {
          queueLoadingSessionRef.current = requestSessionId;
          queueReadBlockedRef.current = true;
          setQueueLoadError(null);
          if (queueReadySessionRef.current === requestSessionId) {
            queueLoadingSessionRef.current = null;
            queueReadySessionRef.current = null;
            void refreshQueue(requestSessionId);
          }
          return;
        }
        queueLoadingSessionRef.current = null;
        setQueueRecovery(res.recovery || []);
        if (res.ok) setInputReceipts(res.receipts || []);
        queueReadBlockedRef.current = !res.ok;
        if (!res.ok) {
          setQueueLoadError(res.error);
          return;
        }
        if (Array.isArray(res.items)) {
          setQueueItems(res.items);
          setWaitingSteers(res.steers || []);
          setHeldItems(res.held_items || []);
          setQueueLoadError(null);
        }
      })
      .catch((err) => {
        if (!shouldApplyQueueRefresh({
          requestSessionId,
          activeSessionId: activeSessionIdRef.current,
          requestGen,
          currentGen: queueFetchGenRef.current,
        })) {
          return;
        }
        queueReadBlockedRef.current = true;
        setQueueLoadError(err instanceof Error ? err.message : sharedReadinessNotice(QUEUE_LOAD_FAIL_NOTICE, getActiveDiagnostic()));
      });
    queuePollRequest.current = pending;
    void pending.finally(() => {
      if (queuePollRequest.current === pending) queuePollRequest.current = undefined;
    });
    return pending;
  };

  useEffect(() => {
    // Immediate honesty: blank A's playlist before the new session's refresh
    // returns — Clear All must not wipe B by accident.
    setQueueItems(blankQueueItemsOnSessionSwitch());
    setWaitingSteers([]);
    setHeldItems([]);
    setQueueLoadError(null);
    setQueueWriteError(null);
    setQueueRecovery([]);
    setInputReceipts([]);
    queueLoadingSessionRef.current = null;
    queueReadySessionRef.current = null;
    queueItemsRef.current = [];
    queueReadBlockedRef.current = true;
    setQueueDragIndex(null);
    setQueueDragOverIndex(null);
    queuePollRequest.current = undefined;
    refreshQueue(activeSessionId);

    // refreshQueue closes over refs; re-arm only when the active pilot changes.
  }, [activeSessionId]); // eslint-disable-line react-hooks/exhaustive-deps

  usePolling(() => queuePollRequest.current ?? refreshQueue(activeSessionIdRef.current), 3000, {
    scopeKey: activeSessionId ?? "",
    idleIntervalMs: IDLE_POLL_MS,
    wakeOnActivity: false,
  });

  // PROMPT QUEUE drag-to-reorder. Mirrors the tab reorder pattern in
  // RightPane.tsx (handleDragStart/handleDragOver/handleDragEnd): optimistic
  // local reorder on drop, then persist to the backend; resync from the
  // server on failure so the UI never drifts from what will actually run.
  const handleQueueDragStart = (idx: number) => {
    setQueueDragIndex(idx);
  };

  const handleQueueDragOver = (e: React.DragEvent, idx: number) => {
    e.preventDefault();
    setQueueDragOverIndex(idx);
  };

  const handleQueueDragLeave = (idx: number) => {
    if (queueDragOverIndex === idx) {
      setQueueDragOverIndex(null);
    }
  };

  const handleQueueDrop = (e: React.DragEvent, targetIdx: number) => {
    e.preventDefault();
    const fromIdx = queueDragIndex;
    setQueueDragIndex(null);
    setQueueDragOverIndex(null);
    if (fromIdx === null || fromIdx === targetIdx) return;
    moveServerQueueItem(fromIdx, targetIdx);
  };

  const moveServerQueueItem = (fromIdx: number, targetIdx: number) => {
    if (targetIdx < 0 || targetIdx >= queueItemsRef.current.length) return;
    const sid = activeSessionIdRef.current;
    const next = reorderByDrag(queueItemsRef.current, fromIdx, targetIdx);
    api.queueReorder(next.map((it) => it.id), sid)
      .then((res) => {
        if (activeSessionIdRef.current !== sid) return;
        if (!res.ok) throw new Error("Queue reorder was not saved.");
        setQueueWriteError(null);
        refreshQueue(sid);
      })
      .catch((err: unknown) => {
        if (activeSessionIdRef.current !== sid) return;
        setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Queue reorder was not saved."));
      });
  };

  const handleQueueDragEnd = () => {
    setQueueDragIndex(null);
    setQueueDragOverIndex(null);
  };

  const appendOriginal = (original: OriginalDraft) => {
    requireImageCapacity(attachedImagesRef.current.length, original.images.length);
    const images = original.images.map(image => ({ ...image, previewUrl: imagePath(image.path) }));
    attachedImagesRef.current = [...attachedImagesRef.current, ...images];
    attachedDocumentsRef.current = [...attachedDocumentsRef.current, ...original.documents];
    setAttachedImages(attachedImagesRef.current);
    setAttachedDocuments(attachedDocumentsRef.current);
    for (const item of original.items) addComposerQuote(activeSessionIdRef.current || "", item.quote, item.reply);
    setInput(draft => draft && original.text ? `${draft}\n\n${original.text}` : draft || original.text);
    inputRetryKeys.current.copied(activeSessionIdRef.current || "_draft");
    setEditingIndex(null);
    taRef.current?.focus();
  };

  const handleQueueEdit = (item: { id: string; text: string }) => {
    const sid = activeSessionIdRef.current;
    const generation = streamGenRef.current;
    const receipt = inputReceipts.find(r => r.id === item.id);
    const queued = [...queueItemsRef.current, ...heldItems].find(q => q.id === item.id);
    try {
      const original: OriginalDraft = receipt ? receiptDraft(receipt, sid || "") : {
        items: [],
        text: item.text,
        images: (queued?.images || []).map(path => ({ path, name: path.split(/[\\/]/).pop() || path, previewUrl: "" })),
        documents: (queued?.documents || []).map(ref => ({ ref })),
      };
      requireImageCapacity(attachedImagesRef.current.length, original.images.length);
      // Copy first: even if removal fails or capacity changes during the request,
      // neither the original nor an existing draft can be lost.
      appendOriginal(original);
      api.queueRemove(item.id, sid).then((res) => {
        if (activeSessionIdRef.current !== sid || streamGenRef.current !== generation) return;
        if (!res.ok) throw new Error("Queued prompt was not removed. The copy remains in your draft.");
        setQueueWriteError(null);
        refreshQueue(sid);
      }).catch((err: unknown) => {
        if (activeSessionIdRef.current !== sid || streamGenRef.current !== generation) return;
        setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Queued prompt was not removed. The copy remains in your draft."));
      });
    } catch (err) {
      setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Original could not be copied."));
    }
  };

  const handleQueueRemove = (id: string) => {
    const sid = activeSessionIdRef.current;
    api.queueRemove(id, sid).then(() => {
      if (activeSessionIdRef.current !== sid) return;
      // Not there: a turn took it before this press. The queue read shows that.
      setQueueWriteError(null);
      refreshQueue(sid);
    }).catch((err: unknown) => {
      if (activeSessionIdRef.current !== sid) return;
      setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Queued prompt was not removed."));
    });
  };

  // "Send now" under a steer: the harness ends the running step, and the turn
  // reads the steer. The stream shows it.
  const handleSteerSendNow = (id: string) => {
    const sid = activeSessionIdRef.current;
    if (!sid) return;
    setSendingSteer(id);
    api.queueSendNow(id, sid).then((res) => {
      if (activeSessionIdRef.current !== sid) return;
      if (res.steer) return;
      // The turn ended before it read the steer: the steer is the next prompt.
      userStoppedRef.current = false;
      stopInputHoldRef.current = false;
      queueItemsRef.current = [res.item, ...queueItemsRef.current.filter(it => it.id !== id)];
      setQueueItems(queueItemsRef.current);
      setWaitingSteers(rows => rows.filter(it => it.id !== id));
      maybeDrainQueueRef.current();
    }).catch((err: unknown) => {
      if (activeSessionIdRef.current !== sid) return;
      setSendingSteer("");
      if (inputFailureCode(err) !== "input_sent") setQueueWriteError(inputFailureMessage(err) || "Message was not sent.");
      refreshQueue(sid);
    });
  };

  // The arrow of a queue row: the harness ends the open turn, and this message
  // starts the next one. The end of the stream drains the queue; an idle chat drains it here.
  const handleQueueSendNow = (id: string) => {
    const sid = activeSessionIdRef.current;
    if (!sid || queueDrainPendingRef.current) return;
    // The end of the stream can come before this reply. It must not send another message.
    queueDrainPendingRef.current = true;
    api.queueSendNow(id, sid).then((res) => {
      if (activeSessionIdRef.current !== sid) return;
      if (!res.ok) throw new Error("Message was not sent.");
      userStoppedRef.current = false;
      stopInputHoldRef.current = false;
      setQueueWriteError(null);
      queueItemsRef.current = [res.item, ...queueItemsRef.current.filter(it => it.id !== id)];
      setQueueItems(queueItemsRef.current);
      setHeldItems(rows => rows.filter(it => it.id !== id));
    }).catch((err: unknown) => {
      if (activeSessionIdRef.current !== sid) return;
      setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Message was not sent."));
      refreshQueue(sid);
    }).finally(() => {
      queueDrainPendingRef.current = false;
      if (activeSessionIdRef.current === sid) maybeDrainQueueRef.current();
    });
  };

  const handleQueueClearAll = () => {
    const sid = activeSessionIdRef.current;
    api.queueClear(sid).then((res) => {
      if (activeSessionIdRef.current !== sid) return;
      if (!res.ok) throw new Error("Queue was not cleared.");
      setQueueWriteError(null);
      refreshQueue(sid);
    }).catch((err: unknown) => {
      if (activeSessionIdRef.current !== sid) return;
      setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Queue was not cleared."));
    });
  };

  const handleQueueAdd = () => {
    if (queueMutationPendingRef.current) return;
    if (!activeSessionIdRef.current) {
      setQueueWriteError("Choose a session before saving input. Your draft is retained.");
      return;
    }
    const draft = input;
    const raw = draft;
    const sessionKey = activeSessionIdRef.current || "_draft";
    // A quote item goes into the message as a blockquote with its reply, before the typed text.
    const quotes = peekComposerQuotes(sessionKey);
    const { text, original_text: literal } = composeQuotedSubmission(quotes, raw, applyTerminalSelectionsToMessage(raw, peekTerminalSelections(sessionKey)));
    if (!text.trim() && !attachedImages.length && !attachedDocuments.length) return;
    const sid = activeSessionIdRef.current;
    const images = attachedImages;
    const documents = attachedDocuments;
    const generation = streamGenRef.current;
    const queueImages = images.map((img) => img.path).filter(Boolean);
    queueMutationPendingRef.current = true;
    const retry_key = inputRetryKeys.current.forPayload(sessionKey, { text, original_text: literal, images: queueImages, documents, model: config?.driver });
    api.queueAdd(text, queueImages, sid, { original_text: literal, documents, retry_key }).then((res) => {
      if (activeSessionIdRef.current !== sid || streamGenRef.current !== generation) return;
      if (!res.ok) throw new Error("Prompt was not saved. Your draft is retained.");
      setInput((current) => current === draft ? "" : current);
      dropTerminalLabels(sessionKey, terminalLabelsFromDraft(raw));
      dropComposerQuotes(sessionKey, quotes);
      setAttachedImages((current) => current === images ? [] : current);
      setAttachedDocuments(current => current === documents ? [] : current);
      inputRetryKeys.current.accepted(sessionKey, retry_key);
      setQueueWriteError(null);
      refreshQueue(sid);
    }).catch((err: unknown) => {
      if (activeSessionIdRef.current !== sid || streamGenRef.current !== generation) return;
      setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Prompt was not saved. Your draft is retained."));
    }).finally(() => { queueMutationPendingRef.current = false; });
  };

  // Request notifications permission on mount
  useEffect(() => {
    const isNotifyEnabled = notifyPrefEnabled();
    if (isNotifyEnabled && typeof Notification !== "undefined" && Notification.permission === "default") {
      Notification.requestPermission().catch(() => {});
    }
  }, []);

  const triggerCompletionEffects = () => {
    // The finished turn changed the row's preview and age.
    window.dispatchEvent(new Event(SESSIONS_CHANGED_EVENT));
    const isNotifyEnabled = notifyPrefEnabled();
    const isSoundEnabled = soundPrefEnabled();

    const isHidden = document.hidden || !document.hasFocus();
    if (shouldShowCompletionNotification({ notifyEnabled: isNotifyEnabled, isHidden })) {
      if (typeof Notification !== "undefined") {
        if (Notification.permission === "granted") {
          new Notification("Marionette", {
            body: "Run complete",
          });
        } else if (Notification.permission !== "denied") {
          Notification.requestPermission().then((permission) => {
            if (permission === "granted") {
              new Notification("Marionette", {
                body: "Run complete",
              });
            }
          });
        }
      }
    }

    if (isSoundEnabled) {
      try {
        const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
        if (AudioCtx) {
          const ctx = new AudioCtx();
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = "sine";
          osc.frequency.setValueAtTime(587.33, ctx.currentTime);
          gain.gain.setValueAtTime(0.08, ctx.currentTime);
          gain.gain.exponentialRampToValueAtTime(0.00001, ctx.currentTime + 0.15);
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start();
          osc.stop(ctx.currentTime + 0.15);
        }
      } catch (err) {
        console.error("Failed to play completion sound:", err);
      }
    }
  };

  useEffect(() => {
    if (status === "done" || status === "error") {
      triggerCompletionEffects();
      // Refresh the context-usage badge as soon as a turn ends, so the inline
      // composer % updates live instead of only when the context panel is open
      // or clicked. (The 5s poll only runs while the panel is visible.)
      fetchContextUsage();

      // NOTE: server-side prompt-queue auto-drain is NOT done here. This effect
      // keys on `status` and status is set to "done" on the assistant_done SSE
      // event WHILE the stream is still open (cancelRef still set), then set to
      // "done" AGAIN in the terminal onDone -- which does not re-fire the effect
      // (status unchanged). So the drain lives in maybeDrainQueue(), called from
      // the stream's terminal onDone/onError callbacks, exactly like the
      // maybeRunQueuedResume() keep-alive pattern.
    }
  }, [status]);

  // Auto-scroll to the bottom ONLY when the transcript grows (new
  // messages/tool rows) or when the user is already pinned near the bottom --
  // NOT on in-place mutations like expanding a tool card. Toggling a card open
  // calls setItems (to flip card.open), which used to yank the view to the
  // bottom and force the user to scroll back up to read what they just opened.
  // Stick-to-bottom that RESPECTS the user's scroll. A scroll listener records
  // whether the view is pinned to the bottom; the transcript only auto-follows
  // the live stream while pinned. The moment the user scrolls up to read we stop
  // snapping them back -- following resumes only once they scroll back down to
  // the bottom (which re-pins). A programmatic scroll-to-bottom lands at the
  // bottom, so it never un-pins itself, and there is no fight with the stream.
  const pinnedToBottomRef = useRef(true);
  // After an upward trackpad/touch gesture, stay unpinned until the user
  // scrolls back toward the true bottom — do not re-pin from the soft
  // "near bottom" band (that fight feels like scroll stutter while streaming).
  const scrollReleasedByGestureRef = useRef(false);
  const userScrollGestureRef = useRef(false);
  const programmaticScrollRef = useRef(false);
  const programmaticScroll = (write: () => void) => runProgrammaticScroll(feedRef.current, programmaticScrollRef, write);
  const gestureIdleTimerRef = useRef<number | null>(null);
  const prevFeedScrollTopRef = useRef<number | null>(null);
  // Hermes session-switch settle: while true, height-driven follow keeps
  // scrolling to bottom until height stabilizes (or wall-clock timeout).
  // onScroll still tracks real geometry so keyboard/scrollbar unpin is not swallowed.
  const scrollSettlingRef = useRef(false);
  const [feedSettled, setFeedSettled] = useState(true);
  const [showJumpToBottom, setShowJumpToBottom] = useState(false);
  const transcriptViewportRef = useRef<TranscriptViewportHandle | null>(null);
  const sessionViewportsRef = useRef(new Map<string, SessionViewport>());
  const scrollFeedToEndRef = useRef<(() => void) | null>(null);
  const publishJumpVisibilityRef = useRef(() => {});
  publishJumpVisibilityRef.current = () => {
    const el = feedRef.current;
    const atTail = el
      ? isAtFeedTail(el.scrollHeight, el.scrollTop, el.clientHeight)
      : false;
    const distanceFromEndPx = el
      ? el.scrollHeight - el.scrollTop - el.clientHeight
      : undefined;
    if (atTail) {
      pinnedToBottomRef.current = true;
      scrollReleasedByGestureRef.current = false;
    }
    const next = shouldShowJumpToBottom({
      pinned: pinnedToBottomRef.current,
      settling: scrollSettlingRef.current,
      atTail,
      distanceFromEndPx,
    });
    setShowJumpToBottom((prev) => (prev === next ? prev : next));
  };
  const jumpToLatest = () => {
    pinnedToBottomRef.current = true;
    scrollReleasedByGestureRef.current = false;
    setShowJumpToBottom(false);
    const scrollToEnd = scrollFeedToEndRef.current;
    if (scrollToEnd) {
      programmaticScroll(() => {
        scrollToEnd();
      });
    } else if (feedRef.current) {
      const el = feedRef.current;
      programmaticScroll(() => {
        el.scrollTop = scrollToFeedEnd(el.scrollHeight, el.clientHeight);
      });
    }
  };
  useEffect(() => {
    const el = feedRef.current;
    if (!el) return;
    const clearGestureIdleTimer = () => {
      if (gestureIdleTimerRef.current != null) {
        window.clearTimeout(gestureIdleTimerRef.current);
        gestureIdleTimerRef.current = null;
      }
    };
    const snapToBottomIfNear = () => {
      const node = feedRef.current;
      if (!node) return;
      if (!isAtFeedTail(
        node.scrollHeight,
        node.scrollTop,
        node.clientHeight,
        FEED_TAIL_EPSILON_PX,
      )) {
        return;
      }
      scrollReleasedByGestureRef.current = false;
      pinnedToBottomRef.current = true;
      const maxScrollTop = scrollToFeedEnd(node.scrollHeight, node.clientHeight);
      if (Math.abs(node.scrollTop - maxScrollTop) >= FEED_TAIL_EPSILON_PX) {
        programmaticScroll(() => {
          node.scrollTop = maxScrollTop;
        });
      }
      prevFeedScrollTopRef.current = node.scrollTop;
      publishJumpVisibilityRef.current();
    };
    const endUserScrollGesture = () => {
      userScrollGestureRef.current = false;
      snapToBottomIfNear();
    };
    const markUserScrollGesture = () => {
      userScrollGestureRef.current = true;
      clearGestureIdleTimer();
      gestureIdleTimerRef.current = window.setTimeout(() => {
        gestureIdleTimerRef.current = null;
        endUserScrollGesture();
      }, FEED_GESTURE_IDLE_MS);
    };
    const applyPinState = () => {
      const next = nextFeedPinState({
        wasPinned: pinnedToBottomRef.current,
        releasedByGesture: scrollReleasedByGestureRef.current,
        scrollHeight: el.scrollHeight,
        scrollTop: el.scrollTop,
        clientHeight: el.clientHeight,
        prevScrollTop: prevFeedScrollTopRef.current,
        settling: scrollSettlingRef.current,
        repinPx: FEED_REPIN_THRESHOLD_PX,
        userGestureActive: userScrollGestureRef.current,
        inputInterrupt: userScrollGestureRef.current || scrollReleasedByGestureRef.current,
      });
      pinnedToBottomRef.current = next.pinned;
      scrollReleasedByGestureRef.current = next.releasedByGesture;
      prevFeedScrollTopRef.current = el.scrollTop;
      publishJumpVisibilityRef.current();
    };
    const onScroll = () => {
      if (programmaticScrollRef.current) {
        programmaticScrollRef.current = false;
        applyPinState();
        return;
      }
      markUserScrollGesture();
      applyPinState();
    };
    // Fast-path unpin on upward wheel/touch before the next thinking token
    // re-runs stick-to-bottom -- otherwise long reasoning streams keep yanking
    // the feed back to the end and the user cannot scroll the Thought block.
    const onWheel = (e: WheelEvent) => {
      if (e.deltaY !== 0) {
        markUserScrollGesture();
      }
      if (shouldUnpinOnWheel(e.deltaY, scrollSettlingRef.current)) {
        scrollSettlingRef.current = false;
        scrollReleasedByGestureRef.current = true;
        pinnedToBottomRef.current = false;
        publishJumpVisibilityRef.current();
      }
    };
    // The row that sent this grows after it. The feed is still at its end now,
    // so the end check comes with the new height (applyFeedResizeFollow).
    const onNestedFeedUnpin = () => {
      scrollSettlingRef.current = false;
      scrollReleasedByGestureRef.current = true;
      pinnedToBottomRef.current = false;
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (!shouldUnpinOnKeyboard(e.key)) return;
      markUserScrollGesture();
      scrollSettlingRef.current = false;
      scrollReleasedByGestureRef.current = true;
      pinnedToBottomRef.current = false;
      publishJumpVisibilityRef.current();
    };
    let touchY: number | null = null;
    const onTouchStart = (e: TouchEvent) => {
      touchY = e.touches[0]?.clientY ?? null;
    };
    const onTouchMove = (e: TouchEvent) => {
      markUserScrollGesture();
      const y = e.touches[0]?.clientY;
      if (shouldUnpinOnTouchMove(touchY, y ?? null, scrollSettlingRef.current)) {
        scrollSettlingRef.current = false;
        scrollReleasedByGestureRef.current = true;
        pinnedToBottomRef.current = false;
        publishJumpVisibilityRef.current();
      }
      touchY = y ?? touchY;
    };
    const onTouchEnd = () => {
      markUserScrollGesture();
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    // Capture phase: a nested pane can stop the wheel event, and unpin must run
    // first or stream tokens re-yank the feed.
    el.addEventListener("wheel", onWheel, feedWheelUnpinListenerOptions());
    el.addEventListener(FEED_UNPIN_BUBBLE_EVENT, onNestedFeedUnpin);
    el.addEventListener("touchstart", onTouchStart, { passive: true });
    el.addEventListener("touchmove", onTouchMove, { passive: true });
    el.addEventListener("touchend", onTouchEnd, { passive: true });
    el.addEventListener("touchcancel", onTouchEnd, { passive: true });
    el.addEventListener("keydown", onKeyDown);
    return () => {
      clearGestureIdleTimer();
      el.removeEventListener("scroll", onScroll);
      el.removeEventListener("wheel", onWheel, feedWheelUnpinListenerOptions().capture);
      el.removeEventListener(FEED_UNPIN_BUBBLE_EVENT, onNestedFeedUnpin);
      el.removeEventListener("touchstart", onTouchStart);
      el.removeEventListener("touchmove", onTouchMove);
      el.removeEventListener("touchend", onTouchEnd);
      el.removeEventListener("touchcancel", onTouchEnd);
      el.removeEventListener("keydown", onKeyDown);
    };
  }, [activeSessionId]);
  const applyFeedResizeFollow = (
    snapshot: FeedResizeObservationSnapshot | null,
  ) => {
    const el = feedRef.current;
    if (!el || !snapshot) return;
    const result = feedResizeScrollFollowDecision({
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
      offsetHeight: el.offsetHeight,
      snapshotPinned: snapshot.pinned,
      snapshotSettling: snapshot.settling,
      snapshotScrollTop: snapshot.scrollTop,
      snapshotScrollHeight: snapshot.scrollHeight,
      releasedByGesture: scrollReleasedByGestureRef.current,
      userGestureActive: userScrollGestureRef.current,
    });
    if (result.kind === "noop") {
      // A released feed follows again when its end comes back into view (an
      // open thought shuts), and shows the jump button when its end goes away.
      publishJumpVisibilityRef.current();
      return;
    }
    if (result.kind === "follow") {
      programmaticScroll(() => {
        el.scrollTop = result.scrollTop;
      });
    }
    pinnedToBottomRef.current = true;
    prevFeedScrollTopRef.current = el.scrollTop;
    publishJumpVisibilityRef.current();
  };
  useLayoutEffect(() => {
    // Session panes replace the DOM nodes while Conversation stays mounted.
    userScrollGestureRef.current = false;
    programmaticScrollRef.current = false;
    prevFeedScrollTopRef.current = null;
    const viewport = feedRef.current;
    if (!viewport) return;
    const content = feedContentRef.current;
    const scheduleFollow = () => {
      const el = feedRef.current;
      if (!el) return;
      if (isOccludedScrollParentSize(el.clientHeight, el.offsetHeight)) return;
      // Flush in the RO callback (before paint). rAF-deferred follow is the
      // stream-at-bottom lurch: tokens/chrome grow, one frame paints off-tail,
      // then we snap. chooseFeedFollowFlush documents the policy.
      void chooseFeedFollowFlush();
      applyFeedResizeFollow({
        pinned: pinnedToBottomRef.current,
        settling: scrollSettlingRef.current,
        scrollTop: el.scrollTop,
        scrollHeight: el.scrollHeight,
      });
    };
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(scheduleFollow)
        : null;
    ro?.observe(viewport);
    if (content) ro?.observe(content);
    return () => {
      ro?.disconnect();
    };
  }, [activeSessionId]);
  useEffect(() => {
    if (typeof ResizeObserver !== "undefined") return;
    const el = feedRef.current;
    if (!el) return;
    if (isOccludedScrollParentSize(el.clientHeight, el.offsetHeight)) return;
    applyFeedResizeFollow({
      pinned: pinnedToBottomRef.current,
      settling: scrollSettlingRef.current,
      scrollTop: el.scrollTop,
      scrollHeight: el.scrollHeight,
    });
  }, [items]);

  // Restore a reading anchor, or retain tail-follow for sessions left at the end.
  useLayoutEffect(() => {
    const el = feedRef.current;
    if (!el || !activeSessionId) return;
    const saved = sessionViewportsRef.current.get(activeSessionId);
    let restoring = saved?.kind === "anchor";
    let restoreFrame = 0;
    let latest: SessionViewport | undefined = saved ?? { kind: "tail" };
    const remember = () => {
      if (restoring || cachedSessionIdRef.current !== activeSessionId) return;
      latest = transcriptViewportRef.current?.capture(pinnedToBottomRef.current);
      if (latest) sessionViewportsRef.current.set(activeSessionId, latest);
    };
    const cancelRestore = () => {
      restoring = false;
      cancelAnimationFrame(restoreFrame);
      remember();
    };
    const rememberAfterScroll = () => queueMicrotask(remember);
    el.addEventListener("scroll", rememberAfterScroll, { passive: true });
    el.addEventListener("wheel", cancelRestore, { passive: true });
    el.addEventListener("touchmove", cancelRestore, { passive: true });
    el.addEventListener("pointerdown", cancelRestore, { passive: true });
    el.addEventListener("keydown", cancelRestore);
    const cleanupViewport = () => {
      cancelAnimationFrame(restoreFrame);
      el.removeEventListener("scroll", rememberAfterScroll);
      el.removeEventListener("wheel", cancelRestore);
      el.removeEventListener("touchmove", cancelRestore);
      el.removeEventListener("pointerdown", cancelRestore);
      el.removeEventListener("keydown", cancelRestore);
      if (latest) sessionViewportsRef.current.set(activeSessionId, latest);
    };
    if (saved?.kind === "anchor") {
      pinnedToBottomRef.current = false;
      scrollReleasedByGestureRef.current = true;
      scrollSettlingRef.current = false;
      setFeedSettled(true);
      setShowJumpToBottom(true);
      let restoredAt: number | null = null;
      const requestedAt = performance.now();
      const restore = () => {
        if (!restoring) return;
        if (performance.now() - requestedAt > 10000) {
          restoring = false;
          return;
        }
        // Switch hydrate runs in a passive effect; do not restore over outgoing rows.
        if (cachedSessionIdRef.current === activeSessionId && itemsRef.current.length > 0) {
          restoredAt ??= performance.now();
          programmaticScroll(() => {
            transcriptViewportRef.current?.restore(saved);
          });
          prevFeedScrollTopRef.current = el.scrollTop;
          if (performance.now() - restoredAt > 1000) {
            restoring = false;
            remember();
            return;
          }
        }
        restoreFrame = requestAnimationFrame(restore);
      };
      restoreFrame = requestAnimationFrame(restore);
      return cleanupViewport;
    }
    pinnedToBottomRef.current = true;
    scrollReleasedByGestureRef.current = false;
    prevFeedScrollTopRef.current = null;
    scrollSettlingRef.current = true;
    setFeedSettled(false);
    setShowJumpToBottom(false);
    const scrollToEnd = scrollFeedToEndRef.current;
    if (scrollToEnd) {
      programmaticScroll(() => {
        scrollToEnd();
      });
    } else {
      programmaticScroll(() => {
        el.scrollTop = scrollToFeedEnd(el.scrollHeight, el.clientHeight);
      });
    }
    let frame = 0;
    let stableFrames = 0;
    let lastHeight = el.scrollHeight;
    let rafId = 0;
    const startedAtMs = performance.now();
    const settle = () => {
      const node = feedRef.current;
      if (!node) {
        scrollSettlingRef.current = false;
        setFeedSettled(true);
        return;
      }
      if (!scrollSettlingRef.current || scrollReleasedByGestureRef.current) {
        return;
      }
      const height = node.scrollHeight;
      const step = settleFrameResult({
        height,
        lastHeight,
        stableFrames,
        frame,
        startedAtMs,
        nowMs: performance.now(),
      });
      stableFrames = step.stableFrames;
      frame = step.frame;
      lastHeight = height;
      const scrollToEnd = scrollFeedToEndRef.current;
      if (scrollToEnd) {
        programmaticScroll(() => {
          scrollToEnd();
        });
      } else {
        programmaticScroll(() => {
          node.scrollTop = height;
        });
      }
      pinnedToBottomRef.current = true;
      if (step.done) {
        scrollSettlingRef.current = false;
        setFeedSettled(true);
        publishJumpVisibilityRef.current();
        return;
      }
      rafId = requestAnimationFrame(settle);
    };
    rafId = requestAnimationFrame(settle);
    return () => {
      cleanupViewport();
      cancelAnimationFrame(rafId);
      scrollSettlingRef.current = false;
      setFeedSettled(true);
    };
  }, [activeSessionId]);

  // Alt-tab / blur can zero the feed height and reset scrollTop. Restore the
  // last offset (or re-stick to bottom if still pinned) after focus paints.
  useEffect(() => {
    let saved = 0;
    let raf1 = 0;
    let raf2 = 0;
    const remember = () => {
      const node = feedRef.current;
      if (node) saved = node.scrollTop;
    };
    const restore = () => {
      window.cancelAnimationFrame(raf1);
      window.cancelAnimationFrame(raf2);
      raf1 = window.requestAnimationFrame(() => {
        raf2 = window.requestAnimationFrame(() => {
          const node = feedRef.current;
          if (!node) return;
          programmaticScroll(() => {
            node.scrollTop = restoreFeedScrollAfterFocus({
              savedScrollTop: saved,
              pinned: pinnedToBottomRef.current,
              settling: scrollSettlingRef.current,
              scrollHeight: node.scrollHeight,
            });
          });
        });
      });
    };
    const onVisibility = () => {
      if (document.hidden) remember();
      else restore();
    };
    window.addEventListener("blur", remember);
    window.addEventListener("focus", restore);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.cancelAnimationFrame(raf1);
      window.cancelAnimationFrame(raf2);
      window.removeEventListener("blur", remember);
      window.removeEventListener("focus", restore);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  // Opening a file used to unmount the chat column; coming back remounted the
  // virtualizer at 0. Chat stays mounted (hidden). Still restore the last
  // offset in case the hide pass reported a 0-height scroll parent.
  const fileTabScrollTopRef = useRef(0);
  const prevActiveTabRef = useRef(activeTab);
  useLayoutEffect(() => {
    const prev = prevActiveTabRef.current;
    prevActiveTabRef.current = activeTab;
    const node = feedRef.current;
    if (!node) return;
    if (isChatColumnActive(prev) && !isChatColumnActive(activeTab)) {
      fileTabScrollTopRef.current = node.scrollTop;
      return;
    }
    if (!isChatColumnActive(prev) && isChatColumnActive(activeTab)) {
      programmaticScroll(() => {
        node.scrollTop = restoreFeedScrollAfterFocus({
          savedScrollTop: fileTabScrollTopRef.current,
          pinned: pinnedToBottomRef.current,
          settling: scrollSettlingRef.current,
          scrollHeight: node.scrollHeight,
        });
      });
    }
  }, [activeTab]);

  const contextUsageFetchGenRef = useRef(0);
  const contextUsageBySessionRef = useRef(new Map<string, import("../lib/api").ContextUsageResponse>());
  const fetchContextUsage = () => {
    if (!activeSessionId) return;
    const fetchSid = activeSessionId;
    const fetchGen = contextUsageFetchGenRef.current;
    return api.getContextUsage(fetchSid)
      .then((res) => {
        if (fetchGen !== contextUsageFetchGenRef.current) return;
        if (activeSessionIdRef.current !== fetchSid || res.session_id !== fetchSid) return;
        if (!res.available) {
          contextUsageBySessionRef.current.delete(fetchSid);
          setContextUsage(null);
          return;
        }
        // Fresh sessions can return partial/non-finite payloads; keep the
        // panel in its loading state rather than rendering NaN or crashing.
        const usage = normalizeContextUsage(res);
        if (!usage) {
          console.warn("Ignoring malformed context usage payload:", res);
        }
        if (usage) contextUsageBySessionRef.current.set(fetchSid, usage);
        setContextUsage(usage);
      })
      .catch((err) => console.error("Failed to fetch context usage:", err));
  };

  useEffect(() => {
    // Last-good meter for this session — do not null on switch (that blinks
    // the context chip). Fence still ignores late responses for A under B.
    contextUsageFetchGenRef.current += 1;
    setContextUsage(
      activeSessionId
        ? contextUsageBySessionRef.current.get(activeSessionId) ?? null
        : null,
    );
    fetchContextUsage();

    const h = () => fetchContextUsage();
    window.addEventListener("harness-context-changed", h);
    return () => window.removeEventListener("harness-context-changed", h);
  }, [activeSessionId]);

  // The composer chip follows a long turn live, not only at its end.
  usePolling(fetchContextUsage, 5000, { enabled: (showContextPanel || turnOpen) && !!activeSessionId });

  useSessionSwitch({
    activeSessionId,
    onArtifacts,
    clearChatEventsPoll,
    itemsRef,
    transcriptStaleRef,
    cachedSessionIdRef,
    transcriptLoadGenRef,
    transcriptFpRef,
    streamGenRef,
    streamSessionIdRef,
    lastAppliedCursorRef,
    lastAppliedRingCursorRef,
    ringGenerationRef,
    chatEventsPollTimerRef,
    chatEventsLiveCancelRef,
    applyStreamEventRef,
    flushTypewriterRef,
    maybeRunQueuedResumeRef,
    maybeDrainQueueRef,
    onRunnerReady: (sessionId) => {
      queueReadySessionRef.current = sessionId;
      if (
        queueLoadingSessionRef.current !== sessionId
        || activeSessionIdRef.current !== sessionId
      ) return;
      queueLoadingSessionRef.current = null;
      refreshQueue(sessionId);
    },
    ensureChatEventsReattachRef,
    cancelRef,
    localStreamActiveRef,
    detachedBusyRef,
    userStoppedRef,
    turnSettledRef,
    abandonStaleLocalStreamRef,
    resumeQueuedRef,
    approvedCommandRetryRef,
    runnerBusyPollGenRef,
    typeRafRef,
    typeBufRef,
    typeDoneRef,
    setItems,
    setTranscriptStale,
    setTurnOpen,
    setStatus,
    setCompactingStatus,
    setEditingIndex,
    setCanRevertEdit,
    setEditNotice,
    setEditBusy,
    setInput,
    composerInputRef,
    setAttachedImages,
    attachedImagesRef,
    attachedDocumentsRef,
    setAttachedDocuments,
    setWikiPrepared,
    setMemoryProposals,
    setDistillNotice,
    setUploadError,
    setWaitHint,
    setPendingJobIds,
    setBackendPendingSwarms,
    setSessionSwitchPending,
    clearSafeTimeouts,
    setTurnLifecycle,
    setTerminalCause,
    recoveryDispatchingRef,
    recoveryContextRef,
  });

  useEffect(() => {
    setPendingJobIds([]);
    processedSwarmJobIdsRef.current = new Set();
    setBackendPendingSwarms(false);
    if (activeSessionId) {
      // Peek first for pending_swarms / latch visibility. Consume only once we
      // commit to scheduling resume so a mid-flight switch cannot steal it.
      const requestSid = activeSessionId;
      const requestGen = transcriptLoadGenRef.current;
      const stillCurrent = () => (
        activeSessionIdRef.current === requestSid
        && transcriptLoadGenRef.current === requestGen
      );
      api.getSessionState({ sessionId: requestSid })
        .then((res) => {
          if (!stillCurrent() || !res) return;
          const awaitingSwarm = sessionStateShowsAwaitingSwarm({
            state: res.state,
            pendingSwarms: !!res.pending_swarms,
            userStopped: userStoppedRef.current,
          });
          setBackendPendingSwarms(awaitingSwarm);
          if (awaitingSwarm) {
            setTurnOpen(false);
            setStatus("awaiting_swarm");
            setWaitHint(SWARM_AWAIT_HINT);
          } else {
            setStatus((prev) => (prev === "awaiting_swarm" ? "idle" : prev));
            setWaitHint((prev) => clearSwarmAwaitWaitHint(prev));
          }
          // resume_pending is an EXPLICIT one-shot latch from the self-edit
          // restart path (backend /api/session/persist or /api/restart) -- NOT
          // "transcript ends on a user turn". Peek only here; consume happens
          // inside the delayed kick so clearSafeTimeouts / switch cannot steal it.
          if (!res.resume_pending) return;
          armResumeKick({
            getSessionState: api.getSessionState,
            resume: () => resumeTriggerRef.current(),
            stillCurrent,
            ownerStillActive: () => activeSessionIdRef.current === requestSid,
            sessionId: requestSid,
            schedule: setSafeTimeout,
          });
        })
        .catch(() => {});
    }
  }, [activeSessionId]);

  const setCard = (id: string, patch: Partial<Card>) =>
    setItems((prev) => patchCardInItems(prev, id, patch));

  useEffect(() => {
    const onFocus = () => { taRef.current?.focus(); };
    window.addEventListener(FOCUS_COMPOSER_EVENT, onFocus);
    return () => window.removeEventListener(FOCUS_COMPOSER_EVENT, onFocus);
  }, []);

  useEffect(() => {
    const onPrefill = (e: Event) => {
      const text = eventDetailString(e, "text");
      if (!text) return;
      setInput(text);
      taRef.current?.focus();
    };
    window.addEventListener(COMPOSER_PREFILL_EVENT, onPrefill);
    return () => window.removeEventListener(COMPOSER_PREFILL_EVENT, onPrefill);
  }, []);

  useEffect(() => {
    const onAdd = (e: Event) => {
      const detail = (e as CustomEvent<{ text?: string; label?: string }>).detail || {};
      const text = String(detail.text || "").trim();
      const label = String(detail.label || "").trim();
      if (!text || !label) return;
      const sid = activeSessionIdRef.current || "_draft";
      putTerminalSelection(sid, label, text);
      setInput((prev) => appendTerminalMention(prev, label));
      taRef.current?.focus();
    };
    window.addEventListener(ADD_TERMINAL_SELECTION_EVENT, onAdd as EventListener);
    return () => window.removeEventListener(ADD_TERMINAL_SELECTION_EVENT, onAdd as EventListener);
  }, []);

  // Command palette (and other chrome) can clear/compact without going through
  // the composer slash path. Clear must stay distinct from harness-new-session.
  useEffect(() => {
    const onClearTranscript = () => {
      setEditingIndex(null);
      setItems([]);
      itemsRef.current = [];
      transcriptFpRef.current = "";
      if (activeSessionId) writeTranscriptCache(activeSessionId, []);
      setTurnOpen(false);
      setWaitHint(null);
      setStatus("idle");
      setCompactingStatus(null);
    };
    const onCompactSession = () => {
      const compactSid = activeSessionIdRef.current;
      const thinkingId = newThinkingId();
      setEditingIndex(null);
      setStatus("thinking");
      setItems((p) => [
        ...p,
        {
          kind: "thinking",
          text: "Compacting session context on backend...",
          id: thinkingId,
        },
      ]);
      api.compactSession()
        .then((res) => {
          if (!shouldApplyCompactSettle({
            requestSessionId: compactSid,
            activeSessionId: activeSessionIdRef.current,
          })) return;
          setStatus("done");
          setItems((p) => appendCompactResult(
            p.filter((it) => !(it.kind === "thinking" && it.id === thinkingId)),
            res,
          ));
        })
        .catch((err) => {
          if (!shouldApplyCompactSettle({
            requestSessionId: compactSid,
            activeSessionId: activeSessionIdRef.current,
          })) return;
          setStatus(compactFailureIsNoop(err) ? "done" : "error");
          setItems((p) => appendCompactFailure(
            p.filter((it) => !(it.kind === "thinking" && it.id === thinkingId)),
            err,
          ));
        });
    };
    window.addEventListener("harness-clear-transcript", onClearTranscript);
    window.addEventListener("harness-compact-session", onCompactSession);
    return () => {
      window.removeEventListener("harness-clear-transcript", onClearTranscript);
      window.removeEventListener("harness-compact-session", onCompactSession);
    };
  }, [activeSessionId]);

  // Auto-grow textarea (Cursor-like). Keep overflow hidden until we hit the
  // max height -- overflow-y-auto on an empty/short field paints a useless
  // Windows classic scrollbar gutter inside the rounded composer. Layout
  // effect: a restored draft or prefilled edit must not paint a frame at the
  // old height and then jump.
  useLayoutEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    const contentH = ta.scrollHeight;
    const maxH = 200;
    ta.style.height = Math.min(contentH, maxH) + "px";
    ta.style.overflowY = contentH > maxH ? "auto" : "hidden";
  }, [input]);

  // Load workspace files + folders for @-mention dropdown. Keyed on the repo,
  // not the session: switching sessions inside one project re-listed the
  // whole workspace on every click. Opening the picker refreshes a list older
  // than a few seconds, so files created mid-session still show up.
  const mentionRepo = config?.repo || "";
  const mentionListedAtRef = useRef(0);
  const mentionPickerOpen = mentionSearch !== null;
  const [mentionListEpoch, setMentionListEpoch] = useState(0);
  useEffect(() => {
    if (mentionPickerOpen && Date.now() - mentionListedAtRef.current > 5000) {
      setMentionListEpoch((n) => n + 1);
    }
  }, [mentionPickerOpen]);
  useEffect(() => {
    mentionListedAtRef.current = Date.now();
    api.getWorkspaceFiles()
      .then((res) => {
        if (res && res.files) {
          setAllFiles(res.files);
          setAllFolders(Array.isArray(res.folders) ? res.folders : []);
          setMentionListingCap(
            res.truncated || res.folders_truncated
              ? {
                  ...(res.truncated ? { total: res.total, capped: res.capped } : {}),
                  ...(res.folders_truncated
                    ? { folders_total: res.folders_total, folders_capped: res.folders_capped }
                    : {}),
                }
              : null,
          );
        }
      })
      .catch((err) => {
        console.error("Failed to load workspace files:", err);
      });
  }, [mentionRepo, mentionListEpoch]);

  // Filter files + folders based on @-mention search text (capped; no full tree dump)
  useEffect(() => {
    if (mentionSearch !== null) {
      setFilteredFiles(filterMentionPaths(allFiles, mentionSearch, 10));
      setFilteredFolders(filterMentionPaths(allFolders, mentionSearch, 8));
      setSelectedFileIndex(0);
    } else {
      setFilteredFiles([]);
      setFilteredFolders([]);
    }
  }, [mentionSearch, allFiles, allFolders]);

  // Fetch symbol suggestions with debounce to avoid hammering
  useEffect(() => {
    if (mentionSearch !== null && mentionSearch.trim().length >= 1) {
      const delayDebounceFn = setTimeout(() => {
        api.searchSymbols(mentionSearch)
          .then((res) => {
            if (res) {
              setSymbolResults(res.symbols || []);
              if (res.status) {
                setCodegraphStatus(res.status);
              }
            }
          })
          .catch((err) => {
            console.error("Failed to search symbols:", err);
            setSymbolResults([]);
          });
      }, 150);

      return () => clearTimeout(delayDebounceFn);
    } else {
      setSymbolResults([]);
    }
  }, [mentionSearch]);

  const showCodebaseMention =
    mentionSearch !== null && codebaseMentionMatches(mentionSearch);
  const codebaseMentionOffset = showCodebaseMention ? 1 : 0;

  // Keep selectedFileIndex bounded within combined total mentions count
  useEffect(() => {
    const total =
      codebaseMentionOffset +
      filteredFiles.length +
      filteredFolders.length +
      symbolResults.length;
    if (selectedFileIndex >= total && total > 0) {
      setSelectedFileIndex(clampSelectIndex(selectedFileIndex, total));
    }
  }, [
    codebaseMentionOffset,
    filteredFiles,
    filteredFolders,
    symbolResults,
    selectedFileIndex,
  ]);

  const insertMention = (fileName: string) => {
    if (mentionIndex === -1) return;
    const { next, cursor } = buildMentionInsert(
      input,
      mentionIndex,
      taRef.current?.selectionStart || mentionIndex,
      fileName,
    );
    setInput(next);
    setMentionSearch(null);
    setMentionIndex(-1);

    setTimeout(() => {
      if (taRef.current) {
        taRef.current.focus();
        taRef.current.setSelectionRange(cursor, cursor);
      }
    }, 10);
  };

  const insertFolder = (folderPath: string) => {
    if (mentionIndex === -1) return;
    const { next, cursor } = buildFolderInsert(
      input,
      mentionIndex,
      taRef.current?.selectionStart || mentionIndex,
      folderPath,
    );
    setInput(next);
    setMentionSearch(null);
    setMentionIndex(-1);

    setTimeout(() => {
      if (taRef.current) {
        taRef.current.focus();
        taRef.current.setSelectionRange(cursor, cursor);
      }
    }, 10);
  };

  const insertSymbol = (symbolName: string) => {
    if (mentionIndex === -1) return;
    const { next, cursor } = buildSymbolInsert(
      input,
      mentionIndex,
      taRef.current?.selectionStart || mentionIndex,
      symbolName,
    );
    setInput(next);
    setMentionSearch(null);
    setMentionIndex(-1);

    setTimeout(() => {
      if (taRef.current) {
        taRef.current.focus();
        taRef.current.setSelectionRange(cursor, cursor);
      }
    }, 10);
  };

  const insertCodebase = () => {
    if (mentionIndex === -1) return;
    const filter =
      mentionSearch !== null
        ? codebaseQueryFromMentionSearch(mentionSearch)
        : undefined;
    const { next, cursor } = buildCodebaseInsert(
      input,
      mentionIndex,
      taRef.current?.selectionStart || mentionIndex,
      filter,
    );
    setInput(next);
    setMentionSearch(null);
    setMentionIndex(-1);

    setTimeout(() => {
      if (taRef.current) {
        taRef.current.focus();
        taRef.current.setSelectionRange(cursor, cursor);
      }
    }, 10);
  };

  const insertSlashCommand = (cmd: string) => {
    recordSlashCommandUse(cmd);
    setInput(cmd + " ");
    setSlashSearch(null);
    
    setTimeout(() => {
      if (taRef.current) {
        taRef.current.focus();
        taRef.current.setSelectionRange(cmd.length + 1, cmd.length + 1);
      }
    }, 10);
  };

  const handleInputChange = (val: string, cursorPosition: number) => {
    cancelPendingInitialSend();
    setInput(val);
    const trigger = detectComposerTrigger(val, cursorPosition);
    if (trigger.kind === "slash") {
      // A new query is a new list: start at its top match, as mentions do.
      if (trigger.query !== slashSearch) setSelectedSlashIndex(0);
      setSlashSearch(trigger.query);
      setMentionSearch(null);
      setMentionIndex(-1);
      return;
    }
    setSlashSearch(null);
    if (trigger.kind === "mention") {
      setMentionSearch(trigger.query);
      setMentionIndex(trigger.atIndex);
      return;
    }
    setMentionSearch(null);
    setMentionIndex(-1);
  };

  const handlePaste = async (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const uploadSid = activeSessionIdRef.current;
    const uploadGen = sessionEpochRef.current;
    const uploadLive = () => activeSessionIdRef.current === uploadSid && sessionEpochRef.current === uploadGen;
    const items = e.clipboardData?.items;
    if (!items) return;

    let addedCount = attachedImages.length;
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      if (item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          cancelPendingInitialSend();
          e.preventDefault(); // prevent pasting binary junk text
          if (addedCount >= 8) {
            flashUploadError("Maximum 8 images allowed per message");
            continue;
          }
          setUploadError(null);
          try {
            const uploaded = await api.uploadImage(file);
            if (!uploadLive()) return;
            const previewUrl = URL.createObjectURL(file);
            setAttachedImages((prev) => {
              if (prev.length >= 8) {
                return prev;
              }
              return [
                ...prev,
                { path: uploaded.path, name: uploaded.name, previewUrl }
              ];
            });
            addedCount++;
          } catch (err) {
            if (!uploadLive()) return;
            console.error("Failed to upload pasted image:", err);
            flashUploadError("Image upload failed");
          }
        }
      }
    }
  };

  const handleComposerDragOver = (e: React.DragEvent) => {
    if (e.dataTransfer.types.includes("Files")) {
      e.preventDefault();
      e.stopPropagation();
      try { e.dataTransfer.dropEffect = "copy"; } catch {}
      setIsDragOver(true);
    }
  };

  const handleComposerDragLeave = () => {
    setIsDragOver(false);
  };

  const handleComposerDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragOver(false);
    const uploadSid = activeSessionIdRef.current;
    const uploadGen = sessionEpochRef.current;
    const uploadLive = () => activeSessionIdRef.current === uploadSid && sessionEpochRef.current === uploadGen;
    const files = Array.from(e.dataTransfer.files);
    if (files.length === 0) return;
    cancelPendingInitialSend();
    const items = Array.from(e.dataTransfer.items || []);

    setUploadError(null);
    const repo = (config?.repo || "").replace(/\/+$/, "");
    const mentions: string[] = [];
    let addedCount = attachedImages.length;

    for (let i = 0; i < files.length; i++) {
      const file = files[i];
      const isImage = file.type.startsWith("image/");
      const osPath = resolveDroppedOsPath(file as { path?: string });
      let entry: DirectoryEntryLike | null = null;
      try {
        entry = (items[i]?.webkitGetAsEntry?.() as DirectoryEntryLike | null) || null;
      } catch {
        entry = null;
      }
      const isDirectory = !!(entry && entry.isDirectory)
        || await droppedPathIsDirectory(osPath);
      if (!uploadLive()) return;

      if (isImage) {
        // Images attach as visual context (upload + thumbnail), as before.
        if (addedCount >= 8) {
          flashUploadError("Maximum 8 images allowed per message");
          continue;
        }
        try {
          const uploaded = await api.uploadImage(file);
          if (!uploadLive()) return;
          const previewUrl = URL.createObjectURL(file);
          setAttachedImages((prev) => {
            if (prev.length >= 8) return prev;
            return [...prev, { path: uploaded.path, name: uploaded.name, previewUrl }];
          });
          addedCount++;
        } catch (err) {
          if (!uploadLive()) return;
          console.error("Failed to upload dropped image:", err);
          flashUploadError(uploadErrorMessage(err, "Image upload failed"));
        }
        continue;
      }

      if (isDirectory) {
        const plan = droppedDirectoryPlan({ osPath, repo });
        if (plan.kind === "mention") {
          mentions.push(plan.token);
          continue;
        }
        if (entry?.isDirectory) {
          try {
            const collected = await collectFilesFromDirectoryEntry(entry);
            if (!uploadLive()) return;
            if (collected.files.length > 0) {
              for (const inner of collected.files) {
                try {
                  const uploaded = await api.uploadImage(inner.file);
                  if (!uploadLive()) return;
                  setAttachedDocuments(current => [...current, { path: uploaded.path, name: uploaded.name }]);
                } catch (err) {
                  if (!uploadLive()) return;
                  console.error("Failed to upload dropped folder file:", err);
                  flashUploadError(uploadErrorMessage(err, "File upload failed"));
                }
              }
              if (collected.truncated) {
                flashUploadError(
                  `Attached the first ${DROP_FOLDER_FILE_CAP} files from that folder.`,
                );
              }
              continue;
            }
          } catch (err) {
            if (!uploadLive()) return;
            console.error("Failed to read dropped folder:", err);
          }
        }
        if (plan.kind === "open-workspace") {
          openAgentWorkspace(plan.path);
          continue;
        }
        flashUploadError("Could not open that folder.");
        continue;
      }

      // Workspace paths remain mentions; uploaded files are explicit documents
      // so receipt copies never depend on an expired upload-path mention.
      const insideToken = mentionTokenForDroppedPath({ osPath, repo });
      if (insideToken) {
        mentions.push(insideToken);
        continue;
      }
      const pathReference = pathReferenceForLargeDrop(osPath, file.size);
      if (pathReference) {
        mentions.push(pathReference);
        continue;
      }
      try {
        const uploaded = await api.uploadImage(file);
        if (!uploadLive()) return;
        setAttachedDocuments(current => [...current, { path: uploaded.path, name: uploaded.name }]);
      } catch (err) {
        if (!uploadLive()) return;
        console.error("Failed to upload dropped file:", err);
        flashUploadError(uploadErrorMessage(err, "File upload failed"));
      }
    }

    if (mentions.length > 0) {
      setInput((prev) => appendMentionsToInput(prev, mentions));
      setTimeout(() => taRef.current?.focus(), 10);
    }
  };

  const handleEditMessage = (idx: number, originalText: string, messageId?: string) => {
    if (editBusy) return;
    const edited = items[idx];
    const literalText = edited?.kind === "msg" ? edited.msg.literal : undefined;
    const userOrdinal = userOrdinalBeforeIndex(items, idx);
    const busyEdit = composerBusy;
    const editOpen = editingIndex !== null || canRevertEdit;
    if (busyEdit) {
      setEditNotice(EDIT_BUSY_PROGRESS_NOTICE);
    }
    setEditBusy(true);
    runEditMessageFlow({
      composerBusy: busyEdit,
      idx,
      userOrdinal,
      originalText,
      messageId,
      stopLocal,
      interruptSession: () => api.interruptSession(),
      rewindSession: (ordinal, target) => api.rewindSession(ordinal, target),
    })
      .then((result) => {
        if (result.kind === "interrupt_failed" || result.kind === "rewind_failed") {
          setEditNotice(result.notice);
          return;
        }
        setItems((prev) => prev.slice(0, result.truncateToIndex));
        setEditingIndex(result.truncateToIndex);
        // The quote items are part of the unsent draft. They leave the composer
        // with its text, so the edited message does not carry them. The items
        // of the old message come back into the composer with their replies.
        const editSid = activeSessionId || "";
        const stashedDraft = stashPreEditDraft(
          preEditDraftRef.current,
          editSid,
          composerInputRef.current,
          peekComposerQuotes(editSid),
          editOpen,
        );
        const sent = sentComposerContent(literalText, originalText);
        const loaded = loadComposerQuotes(editSid, sent ? sent.items : []);
        preEditDraftRef.current = { ...stashedDraft, loaded: loaded.map((item) => item.id) };
        setInput(sent ? sent.text : result.prefill);
        setCanRevertEdit(true);
        setEditNotice(result.notice);
        // Checkpoint restore mutates the worktree; refresh Files / SCM / editors.
        if (result.workspace_restored) {
          notifyWorkspaceMutated();
        }
        setTimeout(() => taRef.current?.focus(), 10);
      })
      .finally(() => setEditBusy(false));
  };

  /** An edit ended with no send: the unsent text and its quote items come back. */
  const restorePreEditDraft = () => {
    const sid = activeSessionId || "";
    setInput(restoredPreEditDraft(preEditDraftRef.current, sid));
    setComposerQuotes(sid, restoredPreEditQuotes(preEditDraftRef.current, sid, peekComposerQuotes(sid)));
    preEditDraftRef.current = null;
  };

  const handleRevertEdit = () => {
    if (editBusy) return;
    setEditBusy(true);
    api.restoreRewind()
      .then((res) => {
        if (!res?.ok) {
          setEditNotice(res?.error || "Nothing to revert.");
          return;
        }
        const restored = transcriptResponseToItems({
          display: res.display,
          history: res.history,
          session_id: activeSessionId || undefined,
        }, activeSessionId || undefined);
        setItems(restored);
        writeTranscriptCache(activeSessionId || "", restored);
        setEditingIndex(null);
        restorePreEditDraft();
        setCanRevertEdit(false);
        setEditNotice(null);
        if (res.workspace_restored) {
          notifyWorkspaceMutated();
        }
      })
      .catch((err) => {
        setEditNotice((err as Error)?.message || "Revert failed.");
      })
      .finally(() => setEditBusy(false));
  };

  const handleCancelEdit = () => {
    // Cancel always restores the stashed pre-edit branch when one exists.
    // Resubmit (Send / Resubmit button) is what restarts the agent loop.
    if (canRevertEdit) {
      handleRevertEdit();
      return;
    }
    setEditingIndex(null);
    restorePreEditDraft();
    setEditNotice(null);
  };

  const closeComposerMenus = () => {
    setMentionSearch(null);
    setMentionIndex(-1);
    setSlashSearch(null);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // An IME (Japanese, Chinese, Korean, accent or dictation composition) owns
    // Enter/Escape while composing: Enter confirms the candidate, not send.
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      if (mentionSearch !== null || slashSearch !== null) {
        closeComposerMenus();
        e.preventDefault();
        return;
      }
      if (editingIndex !== null || canRevertEdit) {
        handleCancelEdit();
        e.preventDefault();
        return;
      }
    }

    const totalMentions =
      codebaseMentionOffset +
      filteredFiles.length +
      filteredFolders.length +
      symbolResults.length;
    if (mentionSearch !== null && totalMentions > 0) {
      if (e.key === "ArrowDown") {
        setSelectedFileIndex((prev) => cycleSelectIndex(prev, 1, totalMentions));
        e.preventDefault();
        return;
      }
      if (e.key === "ArrowUp") {
        setSelectedFileIndex((prev) => cycleSelectIndex(prev, -1, totalMentions));
        e.preventDefault();
        return;
      }
      if (e.key === "Enter") {
        if (showCodebaseMention && selectedFileIndex === 0) {
          insertCodebase();
        } else {
          const idx = selectedFileIndex - codebaseMentionOffset;
          if (idx < filteredFiles.length) {
            insertMention(filteredFiles[idx]);
          } else if (idx < filteredFiles.length + filteredFolders.length) {
            const folderIdx = idx - filteredFiles.length;
            insertFolder(filteredFolders[folderIdx]);
          } else {
            const symIdx = idx - filteredFiles.length - filteredFolders.length;
            if (symbolResults[symIdx]) {
              insertSymbol(symbolResults[symIdx].name);
            }
          }
        }
        e.preventDefault();
        return;
      }
    }

    if (slashSearch !== null) {
      const matchingSlash = slashMenu(allSlashCommands, slashSearch, readSlashMenuPrefs()).items;
      if (matchingSlash.length > 0) {
        if (e.key === "ArrowDown") {
          setSelectedSlashIndex((prev) => cycleSelectIndex(prev, 1, matchingSlash.length));
          e.preventDefault();
          return;
        }
        if (e.key === "ArrowUp") {
          setSelectedSlashIndex((prev) => cycleSelectIndex(prev, -1, matchingSlash.length));
          e.preventDefault();
          return;
        }
        if (e.key === "Enter") {
          insertSlashCommand(matchingSlash[clampSelectIndex(selectedSlashIndex, matchingSlash.length)].cmd);
          e.preventDefault();
          return;
        }
      }
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      // Mouth is isPilotMouthBusy — awaiting_swarm stays Send, not Steer.
      const busy = composerBusy;
      // While a turn is running, plain Enter STEERS (redirects the current turn);
      // Cmd/Ctrl+Enter QUEUES (runs after the current turn finishes); Alt+Enter
      // INTERRUPTS (stop this turn, then run the typed prompt next). When idle,
      // Enter always sends a normal turn.
      const enterAction = composerEnterAction({
        busy,
        metaOrCtrl: e.metaKey || e.ctrlKey,
        altKey: e.altKey,
        hasText: Boolean(input.trim()) || peekComposerQuotes(activeSessionIdRef.current || "").length > 0,
      });
      if (enterAction === "noop") {
        return;
      }
      if (enterAction === "queue") {
        handleQueueAdd();
        return;
      }
      if (enterAction === "interrupt") {
        send("interrupt");
        return;
      }
      send();
    }
  };

  const handleSwarmResult = (d: any) => {
    const job_id = d.job_id;
    if (!job_id) return;
    if (d.todos && Array.isArray(d.todos.phases)) {
      const todoSid = String(d.session_id || "").trim();
      if (todoSid) publishSessionTodos(d.todos, todoSid);
    }

    // Ref is a fast path only — applySwarmResultToItems is the real idempotency
    // gate so poll/SSE/rehydrate stay safe after session-switch clears the ref.
    if (!processedSwarmJobIdsRef.current.has(job_id)) {
      processedSwarmJobIdsRef.current.add(job_id);
    }

    setItems((prevItems) => applySwarmResultToItems(prevItems, d));
    terminalJobIdsRef.current.add(job_id);
    setPendingJobIds((p) => p.filter(id => id !== job_id));
  };

  const swarmResultsPending = pendingJobIds.length > 0 || backendPendingSwarms;
  // Guarded via usePolling: each tick fires two sequential backend calls
  // (results + session state), so during a swarm this was the single heaviest
  // always-on poller. The in-flight guard keeps at most one round-trip pair
  // outstanding instead of stacking them onto an already-busy backend.
  usePolling(
    () => {
      const pollSid = activeSessionId;
      const pollGen = transcriptLoadGenRef.current;
      const metadataEpoch = metadataStore.getSnapshot().contextEpoch;
      let pollResumeFired = false;
      const deliveredThisPoll = new Set<string>();
      const applyPolledResults = (events: Awaited<ReturnType<typeof api.getSwarmResults>>['results']) => {
        events.forEach((evt) => {
          if (metadataStore.getSnapshot().contextEpoch !== metadataEpoch || !shouldApplySwarmLiveMerge({
            pollGen,
            currentGen: transcriptLoadGenRef.current,
            pollSessionId: pollSid,
            cachedSessionId: cachedSessionIdRef.current,
            activeSessionId: cachedSessionIdRef.current,
          })) {
            return;
          }
          const action = classifySwarmPollEvent(evt);
          if (action.kind === "swarm_result") {
            deliveredThisPoll.add(String(action.data.job_id));
            handleSwarmResult(action.data);
          } else if (action.kind === "swarm_pending") {
            setPendingJobIds((p) => pendingJobIdsAfterSwarmPending(p, action.jobIds, action.status));
            setItems((p) => appendSwarmPending(p, action.jobIds, action.objective, action.status));
          } else if (action.kind === "action_result") {
            const jobId = String(action.data.job_id || "").trim();
            setItems((p) => applyActionResultCard(p, action.data));
            if (jobId) {
              if (isDurableTerminalActionResult(action.data)) {
                deliveredThisPoll.add(jobId);
                terminalJobIdsRef.current.add(jobId);
              }
              setPendingJobIds(ids => pendingJobIdsAfterCommandResult(ids, action.data));
            }
          } else if (action.kind === "pending_review") {
            setItems((p) => appendPendingReview(p, action.data));
            focusReviewTabAndRefresh();
          } else if (action.kind === "pilot_resume") {
            // Background job finished while the session was idle / awaiting.
            // Backend already extended history; kick keep-alive so the pilot
            // continues ("looking…") without a user prompt. Stop must not
            // leave Looking… painted when the kick is suppressed.
            const resumeAct = pilotResumePollAction({
              userStopped: userStoppedRef.current,
              alreadyFired: pollResumeFired,
            });
            if (resumeAct === "suppress_clear_hint") {
              setWaitHint((prev) => clearSwarmAwaitWaitHint(prev));
            } else if (resumeAct === "fire_looking") {
              pollResumeFired = true;
              setWaitHint(PILOT_LOOKING_HINT);
              resumeTriggerRef.current();
            } else {
              resumeQueuedRef.current = true;
            }
          } else if (action.kind === "distilled" || action.kind === "wiki_auto") {
            const notice = action.notice;
            setDistillNotice(notice);
            setSafeTimeout(() => setDistillNotice((cur) => (cur === notice ? null : cur)), 8000);
          } else if (action.kind === "wiki_prepare") {
            setWikiPrepared({ pages: action.pages, autoIngested: false });
          } else if (action.kind === "memory_propose") {
            setMemoryProposals((prev) =>
              appendMemoryProposal(prev, {
                id: action.id,
                text: action.text,
                category: action.category,
                refine: action.refine,
              }),
            );
          }
        });
      };
      return api.getSwarmResults()
        .then((res) => {
          // Same session+gen fence as swarmLive: do not apply pilot_resume /
          // swarm_result / wiki / memory into a session we already left.
          if (metadataStore.getSnapshot().contextEpoch !== metadataEpoch || !shouldApplySwarmLiveMerge({
            pollGen,
            currentGen: transcriptLoadGenRef.current,
            pollSessionId: pollSid,
            cachedSessionId: cachedSessionIdRef.current,
            activeSessionId: cachedSessionIdRef.current,
          })) {
            return null;
          }
          applyPolledResults(res?.results || []);
          // Lifecycle metadata can request recovery; only delivered results
          // authorize pending removal. Selected native actions use the shared lane.
          return Promise.resolve(metadataStore.getSnapshot()).then((observation) => {
            if (metadataStore.getSnapshot().contextEpoch !== metadataEpoch || !shouldApplySwarmLiveMerge({
              pollGen,
              currentGen: transcriptLoadGenRef.current,
              pollSessionId: pollSid,
              cachedSessionId: cachedSessionIdRef.current,
              activeSessionId: cachedSessionIdRef.current,
            })) {
              return null;
            }
            if (observation.contextEpoch !== metadataEpoch || observation.view.kind !== 'view' || observation.view.context.session_id !== pollSid || observation.view.context.repo !== config?.repo) return api.getSessionState();
            const candidates = metadataJobs(observation).filter(j => j.read_status !== 'unavailable' && j.session_id === pollSid);
            // Raw transcript IDs cannot resolve collisions across native and PM sources.
            const jobs = candidates.filter(j => candidates.filter(other => other.id === j.id).length === 1);
            const hasActions = jobs.some(
              (j) => Array.isArray(j.actions) && j.actions.length > 0,
            );
            const terminalIds = terminalJobIdsFromSwarmLive(jobs, pollSid ?? "");
            const hasTerminal = terminalIds.length > 0;
            const recoveryIds = terminalJobIdsNeedingResultRecovery(
              pendingJobIdsRef.current,
              terminalIds,
              itemsRef.current,
            );
            const pollFenceHolds = () =>
              metadataStore.getSnapshot().contextEpoch === metadataEpoch
              && transcriptLoadGenRef.current === pollGen
              && cachedSessionIdRef.current === pollSid;
            const pruneTerminalTrackers = () => {
              if (!hasTerminal || !pollFenceHolds()) return;
              const delivered = new Set(itemsRef.current.flatMap(item => item.kind === 'swarm_result' && item.job_id ? [item.job_id] : []));
              for (const id of deliveredThisPoll) delivered.add(id);
              const confirmed = confirmedTerminalJobIds({
                terminalIds,
                deliveredJobIds: delivered,
                emptyDrains: emptyRecoveryDrainsRef.current,
              });
              for (const id of confirmed) terminalJobIdsRef.current.add(id);
              const prev = pendingJobIdsRef.current;
              const next = pruneTerminalJobIds(prev, confirmed);
              setPendingJobIds(next);
              if (pendingJobIdsRef.current.length === prev.length) return;
              setItems((items) => pollFenceHolds() ? finalizeOrphanSwarmPills(items, pendingJobIdsRef.current) : items);
            };
            // Do not drop the last pending id until the one-shot recovery
            // drain has had a chance to surface swarm_result. Otherwise
            // Investigating clears before the failed continuation exists.
            if (hasTerminal && recoveryIds.length === 0) {
              pruneTerminalTrackers();
            }
            if (hasActions || hasTerminal) {
              setItems((prev) => {
                // Re-fence inside the updater: a session switch between the
                // await and React applying this update must not mutate items.
                if (metadataStore.getSnapshot().contextEpoch !== metadataEpoch || !shouldApplySwarmLiveMerge({
                  pollGen,
                  currentGen: transcriptLoadGenRef.current,
                  pollSessionId: pollSid,
                  cachedSessionId: cachedSessionIdRef.current,
                  activeSessionId: cachedSessionIdRef.current,
                })) {
                  return prev;
                }
                return mergeJobActionsIntoItems(prev, jobs);
              });
            }
            if (recoveryIds.length > 0) {
              return api.getSwarmResults()
                .then((recovered) => {
                  if (metadataStore.getSnapshot().contextEpoch !== metadataEpoch || !shouldApplySwarmLiveMerge({
                    pollGen,
                    currentGen: transcriptLoadGenRef.current,
                    pollSessionId: pollSid,
                    cachedSessionId: cachedSessionIdRef.current,
                    activeSessionId: cachedSessionIdRef.current,
                  })) {
                    return;
                  }
                  applyPolledResults(recovered?.results || []);
                  noteEmptyRecoveryDrain(emptyRecoveryDrainsRef.current, recoveryIds.filter((id) => !deliveredThisPoll.has(id)));
                })
                .then(() => {
                  if (metadataStore.getSnapshot().contextEpoch !== metadataEpoch || !shouldApplySwarmLiveMerge({
                    pollGen,
                    currentGen: transcriptLoadGenRef.current,
                    pollSessionId: pollSid,
                    cachedSessionId: cachedSessionIdRef.current,
                    activeSessionId: cachedSessionIdRef.current,
                  })) {
                    return null;
                  }
                  pruneTerminalTrackers();
                  return api.getSessionState();
                });
            }
            return api.getSessionState();
          });
        })
        .then((stateRes) => {
          // Same fence as result merges: a late session-A state must not mutate
          // session-B busy chrome (pending_swarms / awaiting_swarm / Looking…).
          if (
            !stateRes
            || metadataStore.getSnapshot().contextEpoch !== metadataEpoch
            || !shouldApplySwarmLiveMerge({
              pollGen,
              currentGen: transcriptLoadGenRef.current,
              pollSessionId: pollSid,
              cachedSessionId: cachedSessionIdRef.current,
              activeSessionId: cachedSessionIdRef.current,
            })
          ) {
            return;
          }
          setBackendPendingSwarms(!!stateRes.pending_swarms);
          const chrome = swarmResultsAwaitChromeClear({
            pendingSwarms: !!stateRes.pending_swarms,
            localPendingJobCount: pendingJobIdsRef.current.length,
            userStopped: userStoppedRef.current,
            cancelArmed: !!cancelRef.current,
          });
          if (chrome.clearAwaitStatus) {
            setStatus((prev) => (prev === "awaiting_swarm" ? "done" : prev));
          }
          if (chrome.clearWaitHint) {
            setWaitHint((prev) => clearSwarmAwaitWaitHint(prev));
          }
        })
        .catch((err) => {
          console.error("Failed to poll swarm results:", err);
        });
    },
    2500,
    { enabled: swarmResultsPending },
  );

  // Append decoded text to the streaming assistant bubble (one state update).
  // findStreamingBubbleIdx skips thinking/codegraph decoration for mid-drain
  // typewriter, but tool/prep cards are a hard fence — post-tool deltas open
  // a new bubble below the investigation group.
  const appendStreamingText = (chunk: string) => {
    if (!chunk) return;
    setItems((p) => {
      const next = appendStreamingTextToItems(p, chunk, { isPlan: planTurnRef.current });
      // Keep itemsRef aligned inside the updater so synchronous replay /
      // flush-then-seal never reads an effect-lagged sealed turn.
      itemsRef.current = next;
      return next;
    });
  };

  // Drain the whole arrived chunk on a 33ms Hermes timer (Codex: no drip).
  const startTypewriter = () => {
    startTypewriterLoop(
      { typeBufRef, typeRafRef, typeDoneRef },
      appendStreamingText,
      scheduleStreamPaint,
    );
  };

  const flushTypewriter = () => {
    flushTypewriterBuffer(
      { typeBufRef, typeRafRef, typeDoneRef },
      appendStreamingText,
      cancelStreamPaint,
    );
  };
  flushTypewriterRef.current = flushTypewriter;

  const liveNonLocalSwarmJobIds = () =>
    pendingJobIdsRef.current.filter((id) => !id.startsWith("local-swarm-"));

  // `stopped`: the seal adds a terminal chip, so late reasoning keeps its place.
  const sealTurnItems = (items: Item[], liveIds: string[], stopped = false) =>
    reconcileOrphanInvestigationCards(
      finalizeOrphanSwarmPills(
        hoistCardsBeforeTrailingFinals(sealOpenStreamSurfaces(items), { stopped }),
        liveIds,
      ),
      liveIds,
    );

  const applyLocalTurnSettle = (settle: TurnSettle, items: Item[], liveIds: string[]) => {
    const sealed = sealTurnItems(items, liveIds, Boolean(settle.explanation));
    if (!settle.explanation) return sealed;
    return appendTurnTerminal(sealed, {
      id: `turn-term-${streamGenRef.current}`,
      cause: settle.cause,
      state: settle.lifecycle,
      text: settle.explanation,
    });
  };

  const recordTurnSettle = (settle: TurnSettle) => {
    lastSettleRef.current = settle;
    setTurnLifecycle(settle.lifecycle);
    setTerminalCause(settle.cause === "natural" ? null : settle.cause);
    syncConversationTurnFailureDiagnostic(
      settle,
      cachedSessionIdRef.current || activeSessionId || undefined,
    );
    recoveryDispatchingRef.current = false;
    if (recoveryControlsAvailable(settle.lifecycle)) {
      const sessionId = cachedSessionIdRef.current || activeSessionId || "";
      recoveryContextRef.current = sessionId
        ? { sessionId, generation: streamGenRef.current }
        : null;
    } else {
      recoveryContextRef.current = null;
    }
  };

  // The backend ring keeps every terminal it sends. Before this view calls a
  // closed or quiet stream lost, replay the ring after the last applied frame
  // and settle from the terminal it holds. Ring unavailable or no terminal:
  // false, and the caller paints the provider-EOF settle.
  replayMissedTerminalRef.current = async (sid: string | null): Promise<boolean> => {
    if (!sid) return false;
    try {
      const replay = await api.chatEvents({
        session: sid,
        since: lastAppliedRingCursorRef.current,
        generation: ringGenerationRef.current,
      });
      const frames = replay && !replay.missed && replay.ok !== false ? replay.events || [] : [];
      if (streamSessionIdRef.current !== sid) return false;
      if (!frames.some((f) => isTerminalStreamKind(f.kind, f.data))) return false;
      for (const frame of frames) {
        recordPrimaryStreamFrame({ lastAppliedRingCursorRef, ringGenerationRef }, frame);
        applyStreamEventRef.current(chatFrameToStreamEvent(frame));
      }
      return true;
    } catch {
      return false;
    }
  };

  abandonStaleLocalStreamRef.current = () => {
    if (userStoppedRef.current) return;
    const settle = settleFromStaleLocalAbandon({
      turnSettled: turnSettledRef.current,
      userStopped: userStoppedRef.current,
      hasPartialAnswer: hasPartialAssistantAnswer(itemsRef.current),
    });
    if (settle.kind === "already_settled") return;
    turnSettledRef.current = true;
    resumeQueuedRef.current = false;
    detachedBusyRef.current = false;
    clearChatEventsPoll();
    beginChatStreamGeneration({
      streamGenRef,
      lastAppliedRingCursorRef,
      ringGenerationRef,
    });
    cancelRef.current?.();
    cancelRef.current = null;
    localStreamActiveRef.current = false;
    flushTypewriter();
    setTurnOpen(false);
    setWaitHint(null);
    setStatus(settle.status);
    setCompactingStatus(null);
    recordTurnSettle(settle);
    const liveIds = liveNonLocalSwarmJobIds();
    setPendingJobIds(liveIds);
    setItems((p) => applyLocalTurnSettle(settle, p, liveIds));
    const sid = cachedSessionIdRef.current;
    if (!sid) return;
    void api.sessionTranscript(sid).then((tres) => {
      if (cachedSessionIdRef.current !== sid) return;
      const loadedItems = transcriptResponseToItems(tres, sid);
      setItems((prev) => {
        if (cachedSessionIdRef.current !== sid) return prev;
        const next = applyLocalTurnSettle(
          settle,
          mergeTranscriptItems(prev, loadedItems),
          liveIds,
        );
        const fp = transcriptFingerprint(next);
        if (fp === transcriptFpRef.current) return prev;
        transcriptFpRef.current = fp;
        itemsRef.current = next;
        writeTranscriptCache(sid, next);
        return next;
      });
      setTranscriptStale(false);
    }).catch(() => {});
  };

  // A live stream that missed assistant_done stays "active" with the answer
  // already on screen, and runner transitions are not recorded while it is
  // live, so no store event ever settles it. When it has gone quiet, ask the
  // backend; two idle answers in a row abandon it through the normal settle.
  useEffect(() => {
    let idleSamples = 0;
    let inFlight = false;
    const tick = async () => {
      if (inFlight) return;
      const base = {
        localStreamActive: localStreamActiveRef.current,
        turnSettled: turnSettledRef.current,
        userStopped: userStoppedRef.current,
        quietMs: Date.now() - lastLocalStreamEventAtRef.current,
        idleSamples,
      };
      const first = quietLocalStreamDecision(base);
      if (first.kind === "skip") { idleSamples = 0; return; }
      const sid = streamSessionIdRef.current;
      if (!sid) return;
      inFlight = true;
      try {
        const st = await api.getSessionState({ sessionId: sid });
        if (streamSessionIdRef.current !== sid) return;
        const backendIdle = st?.runners?.[sid] === "idle" && !sessionStateShowsAwaitingSwarm({
          state: st?.state,
          pendingSwarms: !!st?.pending_swarms,
          userStopped: userStoppedRef.current,
        });
        const next = quietLocalStreamDecision({
          ...base,
          quietMs: Date.now() - lastLocalStreamEventAtRef.current,
          backendIdle,
        });
        if (next.kind === "abandon") {
          idleSamples = 0;
          // The backend usually recorded the terminal we missed: replay the
          // ring after our last frame and settle from it (Done, not a lost
          // stream). Only when it holds no terminal is the stream abandoned.
          const recovered = await replayMissedTerminalRef.current(sid);
          if (recovered) {
            cancelRef.current?.();
            cancelRef.current = null;
            localStreamActiveRef.current = false;
          } else {
            abandonStaleLocalStreamRef.current();
          }
        } else if (next.kind === "count" || next.kind === "skip") {
          idleSamples = next.idleSamples;
        }
      } catch {
        // Unknown backend state: try again next tick.
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => { void tick(); }, 3000);
    return () => window.clearInterval(timer);
  }, []);



  // Shared path for live SSE and mid-turn chatEvents reattach. Callers must
  // enforce session/generation guards before invoking.
  // Item transforms live in conversation/streamApply.ts (pure); chrome/side
  // effects are wired via createApplyStreamEvent.
  const applyStreamEvent = createApplyStreamEvent({
    setCompactingStatus,
    setItems,
    setDistillNotice,
    setWikiPrepared,
    setMemoryProposals,
    setWaitHint,
    setStatus,
    setTurnOpen,
    setPendingJobIds,
    pendingJobIdsRef,
    setSafeTimeout,
    itemsRef,
    planTurnRef,
    turnSettledRef,
    userStoppedRef,
    resumeQueuedRef,
    typeBufRef,
    flushTypewriter,
    startTypewriter,
    appendStreamingText,
    setCard,
    onArtifacts,
    onJobChange,
    handleSwarmResult,
    refreshQueue,
    fetchContextUsage,
    recordTurnSettle,
    lastSettleRef,
  });
  applyStreamEventRef.current = applyStreamEvent;


  const executeSend = (msg: string, useAuto: boolean, usePlan: boolean = false, resume: boolean = false, imagesOverride?: { path: string; name: string; previewUrl: string }[], submission: InputSubmission = {}, onAccepted?: () => void) => {
    // Stale transcript = prior session still on screen while B hydrates.
    // Never send into the wrong session.
    const gate = executeSendGate({
      transcriptStale,
      resume,
      userStopped: userStoppedRef.current || stopInputHoldRef.current,
      pilotSetup: pilotSetupRef.current,
      activeSessionId: activeSessionIdRef.current,
    });
    if (gate === "stale") {
      recoveryDispatchingRef.current = false;
      return;
    }
    if (gate === "stopped_resume") {
      // Keep-alive after Stop must not re-arm the turn.
      resumeQueuedRef.current = false;
      recoveryDispatchingRef.current = false;
      return;
    }
    if (gate === "pilot_setup") {
      setEditNotice(pilotSetupNotice || "The selected pilot is not ready for this session.");
      return;
    }
    if (!resume) {
      // Real user/autopilot send clears the Stop hold so thinking can run again.
      userStoppedRef.current = false;
      stopInputHoldRef.current = false;
    }
    planTurnRef.current = usePlan;
    turnSettledRef.current = false;
    lastSettleRef.current = null;
    recoveryContextRef.current = null;
    setTurnLifecycle("running");
    setTerminalCause(null);
    // imagesOverride lets the idle queue-drain path (maybeDrainQueue) carry a
    // queued prompt's image attachments even though they were never placed in
    // the live attachedImages composer state.
    const imgsToSend = resume ? [] : (imagesOverride ? imagesOverride : [...attachedImages]);
    const imgPaths = imgsToSend.map((img) => img.path);
    const submissionSession = activeSessionIdRef.current || "_draft";
    const requestSubmission: InputSubmission = resume || submission.input_id ? { ...submission, session_id: activeSessionIdRef.current || undefined } : {
      session_id: activeSessionIdRef.current || undefined,
      ...submission,
      documents: submission.documents ?? attachedDocuments,
      retry_key: submission.retry_key ?? inputRetryKeys.current.forPayload(submissionSession, {
        text: msg, original_text: submission.original_text, images: imgPaths, documents: submission.documents ?? attachedDocuments, model: config?.driver,
      }),
    };
    if (!requestSubmission.input_id && !resume) {
      requestSubmission.input_id = allocateOptimisticInputId();
    }
    if (!resume) {
      // A resume turn carries no new user message -- the pilot is continuing off
      // a finished background job, so we don't add a user bubble or send images.
      // Echo id matches the persisted display `input_id` so hydrate does not remount.
      const echoId = String(requestSubmission.input_id || "").trim();
      // Read before the echo lands: the echo is a user row too.
      const hasPriorUserTurn = itemsRef.current.some(
        (it) => it.kind === "msg" && it.msg.role === "user",
      );
      setItems((p) => [...p, {
        kind: "msg",
        msg: optimisticUserEchoMsg({
          text: msg,
          // A queued input has its literal text in its receipt.
          literal: submission.original_text ?? inputReceipts.find((receipt) => receipt.id === echoId)?.original_text,
          images: imgsToSend,
          documents: documentChips(submission.documents ?? attachedDocuments),
          id: echoId,
          model: config?.driver || undefined,
        }),
      }]);
      pinnedToBottomRef.current = true;
      scrollReleasedByGestureRef.current = false;
      scrollSettlingRef.current = true;
      const pinSubmittedRow = (pass: "first" | "later") => {
        if (submitPinShouldAbort({
          pass,
          releasedSinceSubmit: scrollReleasedByGestureRef.current,
        })) {
          return false;
        }
        const el = feedRef.current;
        const scrollToEnd = scrollFeedToEndRef.current;
        if (scrollToEnd) {
          programmaticScroll(() => {
            scrollToEnd();
          });
        } else if (el) {
          const next = applyUserSubmitFeedPin({
            scrollHeight: el.scrollHeight,
            clientHeight: el.clientHeight,
          });
          programmaticScroll(() => {
            el.scrollTop = next.scrollTop;
          });
        }
        pinnedToBottomRef.current = true;
        return true;
      };
      queueMicrotask(() => {
        requestAnimationFrame(() => {
          const firstPinned = pinSubmittedRow("first");
          requestAnimationFrame(() => {
            pinSubmittedRow("later");
            if (firstPinned) scrollSettlingRef.current = false;
          });
        });
      });
      if (activeSessionId && msg.trim() && !hasPriorUserTurn) {
        refreshSessionRowsAfterFirstSend();
      }
    }
    setTurnOpen(true);
    setStatus("thinking");
    // Leaving swarm-await chrome: next model turn owns busy (TTFT / tools).
    setWaitHint(null);
    const streamer = resume
      ? (cb: any, done: any, err: any) => api.resume(cb, done, err, activeSessionIdRef.current)
      : useAuto
      ? (cb: any, done: any, err: any) => api.auto(msg, cb, done, err, imgPaths, requestSubmission)
      : (cb: any, done: any, err: any) => api.chat(msg, cb, done, err, usePlan, imgPaths, requestSubmission);
    clearChatEventsPoll();
    localStreamActiveRef.current = true;
    lastLocalStreamEventAtRef.current = Date.now();
    detachedBusyRef.current = false;
    const streamSid = activeSessionId;
    const streamGen = beginChatStreamGeneration({
      streamGenRef,
      lastAppliedRingCursorRef,
      ringGenerationRef,
    });
    streamSessionIdRef.current = streamSid;
    const streamLive = () =>
      streamGenRef.current === streamGen
      && streamSessionIdRef.current === streamSid
      && cachedSessionIdRef.current === streamSid;
    let admissionAcknowledged = false;
    cancelRef.current = streamer((ev: any) => {
      // Drop late events after session switch / SSE detach so tool cards from
      // session A never append onto B (bleed) or re-append onto A (infinite
      // Investigated repeats while the busy poll also replaces from disk).
      if (!streamLive()) return;
      lastLocalStreamEventAtRef.current = Date.now();
      if (!admissionAcknowledged && ev.kind === "input_receipt" && typeof ev.data?.input_id === "string"
        && ev.data.input_id && (!requestSubmission.input_id || ev.data.input_id === requestSubmission.input_id)
        && ["accepted", "delivering", "injected"].includes(ev.data.status)) {
        admissionAcknowledged = true;
        if (requestSubmission.retry_key) inputRetryKeys.current.accepted(submissionSession, requestSubmission.retry_key);
        onAccepted?.();
        refreshQueue(streamSid);
      }
      recordPrimaryStreamFrame({
        lastAppliedRingCursorRef,
        ringGenerationRef,
      }, ev);
      applyStreamEvent(ev);
    }, () => {
         if (!streamLive()) return;
         flushTypewriter();
         // Stream closed without assistant_done / error / Stop -- explicit abort
         // so the UI never looks like a silent hang after "thinking".
         const doneDec = streamOnDoneDecision({
           turnSettled: turnSettledRef.current,
           userStopped: userStoppedRef.current,
         });
         const closeStream = () => {
           cancelRef.current = null;
           localStreamActiveRef.current = false;
           setCompactingStatus(null);
           maybeRunApprovedCommandRetryRef.current();
           maybeRunQueuedResume();
           maybeDrainQueue();
           ensureChatEventsReattachRef.current();
         };
         if (doneDec.kind === "abort_error") {
           // The socket closed before this view applied a terminal. The
           // backend can still hold it (a frame it did not write or this view
           // did not get): settle from the ring when it does. Paint provider
           // EOF only when the ring has no terminal either.
           cancelRef.current = null;
           localStreamActiveRef.current = false;
           void replayMissedTerminalRef.current(streamSid).then((recovered) => {
             if (!streamLive()) return;
             if (!recovered && !turnSettledRef.current && !userStoppedRef.current) {
               const settle = settleFromTransportEof({
                 turnSettled: false,
                 userStopped: false,
                 hasPartialAnswer: hasPartialAssistantAnswer(itemsRef.current),
               });
               if (settle.kind === "settle") {
                 turnSettledRef.current = true;
                 setTurnOpen(false);
                 setWaitHint(null);
                 setStatus(settle.status);
                 recordTurnSettle(settle);
                 const liveIds = liveNonLocalSwarmJobIds();
                 setPendingJobIds(liveIds);
                 setItems((p) => applyLocalTurnSettle(settle, p, liveIds));
               }
             }
             closeStream();
           });
           return;
         }
         // Authoritative settle already won — preserve error/interrupted
         // chrome and the terminal chip. Never reseal as success.
         turnSettledRef.current = true;
         setTurnOpen(false);
         const liveIds = liveNonLocalSwarmJobIds();
         const liveJobs = liveIds.some((id) => Boolean(id));
         setPendingJobIds(liveIds);
         const lastSettle = lastSettleRef.current;
         const preserveInterrupt = lastSettle?.lifecycle === "error"
           || lastSettle?.lifecycle === "interrupted"
           || lastSettle?.lifecycle === "aborted";
         setStatus((prev) => alreadySettledOnDoneStatus({
           prev,
           liveJobs,
           userStopped: userStoppedRef.current,
         }));
         if (liveJobs && !userStoppedRef.current && !preserveInterrupt) {
           setWaitHint((prev) => prev || SWARM_AWAIT_HINT);
         } else {
           setWaitHint(null);
         }
         setItems((p) => {
           const sealed = sealTurnItems(p, liveIds, Boolean(lastSettle?.explanation));
           if (!lastSettle?.explanation) return sealed;
           return appendTurnTerminal(sealed, {
             id: `turn-term-${streamGenRef.current}`,
             cause: lastSettle.cause,
             state: lastSettle.lifecycle,
             text: lastSettle.explanation,
           });
         });
         closeStream();
       },
       (streamErr: any) => {
         if (!streamLive()) return;
         flushTypewriter();
         const errDec = streamOnErrorDecision({
           turnSettled: turnSettledRef.current,
           userStopped: userStoppedRef.current,
         });
         if (errDec.kind === "abort_error") {
           const namedCause = (streamErr as { terminal_cause?: unknown } | null)?.terminal_cause;
           const settle = settleFromStreamError(
             streamErrorText(streamErr, namedCause),
             namedCause,
           );
           turnSettledRef.current = true;
           setTurnOpen(false);
           setWaitHint(null);
           recordTurnSettle(settle);
           const liveIds = liveNonLocalSwarmJobIds();
           setPendingJobIds(liveIds);
           setItems((p) => applyLocalTurnSettle(settle, p, liveIds));
           setStatus("error");
         } else if (errDec.kind === "preserve_error_or_done") {
           // EventSource often fires onerror when the stream closes after a
           // normal assistant_done -- do not paint a false error over success.
           setTurnOpen(false);
           const liveJobs = pendingJobIdsRef.current.some(
             (id) => id && !id.startsWith("local-swarm-"),
           );
          if (liveJobs && !userStoppedRef.current) {
            setStatus((prev) => alreadySettledOnDoneStatus({
              prev,
              liveJobs: true,
              userStopped: false,
            }));
            setWaitHint((prev) => prev || SWARM_AWAIT_HINT);
          } else {
            setWaitHint(null);
            setStatus((prev) => alreadySettledOnDoneStatus({
              prev,
              liveJobs: false,
              userStopped: userStoppedRef.current,
            }));
          }
         }
         cancelRef.current = null;
         localStreamActiveRef.current = false;
         setCompactingStatus(null);
         maybeRunApprovedCommandRetryRef.current();
         maybeRunQueuedResume();
         maybeDrainQueue();
         ensureChatEventsReattachRef.current();
       });
  };

  // AUTO-QUEUE ("playlist") from idle: the backend auto-drains the server-side
  // prompt queue only WITHIN a running turn's completion loop. When a turn ends
  // and the session goes IDLE with items still queued (the user lined up a
  // playlist while nothing ran, or added items after the turn ended), nothing
  // would kick off the next one. Fire it here -- from the stream's TERMINAL
  // callback (cancelRef already nulled), so it never collides with the still-open
  // stream. Mark a durable attempt through handoff, then send that exact input
  // identity. Each turn's terminal callback re-invokes this, so the whole ordered
  // queue drains by itself, one turn after the next. Resume takes priority: if a
  // background-job continuation is pending, let it run first (it re-enters here
  // when it finishes).
  const maybeDrainQueue = () => {
    if (pilotSetupBlocksDispatch(pilotSetupRef.current, activeSessionIdRef.current)) return;
    if (queueDrainPendingRef.current || queueReadBlockedRef.current || userStoppedRef.current || stopInputHoldRef.current) return;
    if (cancelRef.current || resumeQueuedRef.current) return;
    const next = queueItemsRef.current[0];
    const kickSid = activeSessionIdRef.current;
    if (!next || !kickSid || attemptedHandoffs.current.has(`${kickSid}:${next.id}`)) return;
    const generation = streamGenRef.current;
    const canKick = () => activeSessionIdRef.current === kickSid
      && streamGenRef.current === generation && !(userStoppedRef.current || stopInputHoldRef.current)
      && !cancelRef.current && !resumeQueuedRef.current && !queueReadBlockedRef.current;
    setSafeTimeout(() => {
      if (!canKick() || queueDrainPendingRef.current) return;
      queueDrainPendingRef.current = true;
      void (async () => {
        try {
          if (next.model) {
            const swapped = await api.swapPilot(next.model, kickSid);
            if (!canKick()) return;
            if (!swapped.ok || swapped.deferred) throw new Error("Queued model could not be selected. Input remains queued.");
            window.dispatchEvent(new Event("harness-config-changed"));
          }
          if (!canKick()) return;
          // Never retry an uncertain handoff automatically, including a lost response.
          attemptedHandoffs.current.add(`${kickSid}:${next.id}`);
          const result = await api.queueHandoff(next.id, kickSid);
          if (!canKick()) return;
          if (!result.ok) throw new Error(result.error);
          if (!result.item.input_id || !result.item.handoff_token) throw new Error("Input handoff was not confirmed. Inspect saved inputs.");
          queueItemsRef.current = queueItemsRef.current.filter(it => it.id !== next.id);
          setQueueItems(queueItemsRef.current);
          setQueueWriteError(null);
          const images = (next.images || []).map(path => ({ path, name: path, previewUrl: imagePath(path) }));
          executeSendRef.current(next.text, auto, plan, false, images, {
            input_id: result.item.input_id, handoff_token: result.item.handoff_token, documents: next.documents?.map(ref => ({ ref })),
          });
        } catch (err) {
          if (activeSessionIdRef.current !== kickSid || streamGenRef.current !== generation) return;
          setQueueWriteError(inputFailureMessage(err) || (err instanceof Error ? err.message : "Queue handoff failed. Review your draft before sending again."));
        } finally {
          queueDrainPendingRef.current = false;
          if (activeSessionIdRef.current === kickSid) refreshQueue(kickSid);
        }
      })();
    }, 60);
  };
  maybeDrainQueueRef.current = maybeDrainQueue;

  // Keep-alive driver: after a turn ends, if a background swarm finished while it
  // was running (resumeQueuedRef), fire a continuation turn so the pilot assesses
  // the result and takes the next step on its own -- no user prompt, no autopilot.
  // Chains naturally: each continuation can dispatch more work whose completion
  // queues the next resume, so the pilot "runs run runs" until the work is done.
  const maybeRunQueuedResume = () => {
    if (userStoppedRef.current || stopInputHoldRef.current) {
      resumeQueuedRef.current = false;
      return;
    }
    if (!resumeQueuedRef.current) return;
    // Still busy? Leave the flag set -- the next turn's onDone (or the poll) will
    // pick it up. Only clear it once we've actually committed to running.
    if (cancelRef.current) return;
    resumeQueuedRef.current = false;
    const kickSid = activeSessionIdRef.current;
    setSafeTimeout(() => {
      if (activeSessionIdRef.current !== kickSid) return;
      if (userStoppedRef.current || stopInputHoldRef.current || cancelRef.current) {
        if (!(userStoppedRef.current || stopInputHoldRef.current)) resumeQueuedRef.current = true;
        return;
      }
      executeSendRef.current("", false, false, true);
    }, 60);
  };
  maybeRunQueuedResumeRef.current = maybeRunQueuedResume;

  const maybeRunApprovedCommandRetry = () => {
    const command = approvedCommandRetryRef.current;
    if (!command || cancelRef.current || userStoppedRef.current || stopInputHoldRef.current) return;
    const kickSid = activeSessionIdRef.current;
    approvedCommandRetryRef.current = null;
    setSafeTimeout(() => {
      if (activeSessionIdRef.current !== kickSid) return;
      if (cancelRef.current || userStoppedRef.current || stopInputHoldRef.current) return;
      executeSendRef.current(
        "The operator approved one execution of this exact command. Retry it "
          + "without changing any character, then continue the objective:\n\n"
          + command,
        true,
        false,
      );
    }, 60);
  };
  maybeRunApprovedCommandRetryRef.current = maybeRunApprovedCommandRetry;

  // A pilot_resume can also arrive via the swarm-results poll while the session is
  // idle (the common background-job case). Trigger a continuation immediately.
  const triggerResume = () => {
    const gate = triggerResumeGate({
      userStopped: userStoppedRef.current || stopInputHoldRef.current,
      cancelArmed: !!cancelRef.current,
    });
    if (gate === "suppress_clear_hint") {
      resumeQueuedRef.current = false;
      // Stop suppressed keep-alive — drop Looking… / Still working… if painted.
      setWaitHint((prev) => clearSwarmAwaitWaitHint(prev));
      return;
    }
    if (gate === "queue_clear_hint") {
      // Stream already armed: queue keep-alive only. Clear Looking… /
      // Still working… so poll-path pilot_resume cannot leave a stuck hint
      // (match Stop-branch honesty; SSE mid-turn queue never paints Looking…).
      resumeQueuedRef.current = true;
      setWaitHint((prev) => clearSwarmAwaitWaitHint(prev));
      return;
    }
    executeSendRef.current("", false, false, true);
  };
  resumeTriggerRef.current = triggerResume;

  const send = (mode?: "interrupt") => {
    if (editBusy) return;
    const setup = pilotSetupRef.current;
    if (setup?.kind === "awaiting_session" && !activeSessionIdRef.current) {
      pendingInitialSendRef.current = { requestId: setup.requestId, draft: input };
      setEditNotice("Creating a session for the selected pilot...");
      window.dispatchEvent(new Event("harness-new-session"));
      return;
    }
    if (pilotSetupBlocksDispatch(setup, activeSessionIdRef.current)) {
      setEditNotice(pilotSetupNotice || "The selected pilot is not ready for this session.");
      return;
    }
    const raw = input;
    const sid = activeSessionIdRef.current || "_draft";
    const msg = applyTerminalSelectionsToMessage(raw, peekTerminalSelections(sid));
    // Quote items are message text too. A slash command reads only the typed
    // text, and the items stay for the next message.
    const quotes = peekComposerQuotes(sid);
    // Allow a send/steer that is only attached image(s) with no text -- the
    // backend accepts text OR images.
    // `quoted` is what the model gets: each quote as a blockquote with its
    // reply, then the typed text. `literal` is the same text with the layout
    // marks: the transcript reads from it which lines are quotes.
    const { text: quoted, original_text: literal } = composeQuotedSubmission(quotes, raw, msg);
    if (shouldBlockEmptySend({
      transcriptStale,
      text: quoted,
      imageCount: attachedImages.length + attachedDocuments.length,
    })) return;

    // Intercept slash commands locally
    const slash = classifyLocalSlashCommand({
      message: msg.trim(),
      isBuiltIn: isBuiltInSlashCommand,
      customNames: customCommands.map((c) => c.name),
    });
    if (slash.kind === "ping") {
      const sessionId = activeSessionIdRef.current;
      if (!sessionId) return;
      setInput("");
      setEditingIndex(null);
      const reply = (text: string) => {
        if (activeSessionIdRef.current === sessionId) setItems(p => [...p, { kind: "msg", msg: { role: "assistant", text } }]);
      };
      if (slash.action === "invalid") {
        reply("Use /ping start, /ping stop, or /ping status.");
        return;
      }
      const operation = slash.action === "status" ? getSessionCache(sessionId) : updateSessionCache(sessionId, { action: slash.action });
      void operation.then(cache => reply(`Cache ${cache.state}: ${cache.reason} ${cache.refreshes}/${cache.max_refreshes} refreshes; $${cache.reserved_usd.toFixed(2)} reserved of $${cache.max_spend_usd.toFixed(2)}. Idle limit: ${cache.idle_seconds / 60} minutes.`))
        .catch(() => reply("Cache controls are unavailable for this session."));
      return;
    }
    if (slash.kind === "advise" || slash.kind === "advice" || slash.kind === "routine" || slash.kind === "routines") {
      const owner = activeSessionIdRef.current;
      if (!owner) { setEditNotice("Choose a session before using advice or routines."); return; }
      if (attachedImages.length || attachedDocuments.length) { setEditNotice("Remove attachments before using advice or routine commands."); return; }
      const kind = slash.kind === "advise" || slash.kind === "advice" ? "advice" : "routines";
      setSessionTools({ kind, sessionId: owner, error: "" });
      if (slash.kind === "advice" || slash.kind === "routines") { setInput(""); return; }
      const key = JSON.stringify([owner, msg]);
      const requestId = sessionToolRequests.current.get(key) ?? crypto.randomUUID();
      sessionToolRequests.current.set(key, requestId);
      const request = slash.kind === "advise"
        ? api.advise(owner, requestId, slash.question)
        : api.createRoutine(owner, requestId, slash.prompt, slash.every);
      void request.then(() => {
        sessionToolRequests.current.delete(key);
        if (activeSessionIdRef.current !== owner) return;
        setInput(current => current === raw ? "" : current);
        setSessionTools({ kind, sessionId: owner, error: "" });
      }).catch((error: unknown) => {
        if (activeSessionIdRef.current === owner) setSessionTools({ kind, sessionId: owner, error: error instanceof Error ? error.message : "Request failed; retry uses the same request ID." });
      });
      return;
    }
    const chrome = localSlashChromeAction(slash);
    if (chrome === "clear_visible") {
      // /clear: reset the visible transcript for the current session — do not
      // abandon to createSession() (that is /new).
      setInput("");
      clearComposerQuotes(sid);
      setEditingIndex(null);
      setItems([]);
      itemsRef.current = [];
      transcriptFpRef.current = "";
      if (activeSessionId) writeTranscriptCache(activeSessionId, []);
      // /clear does not stop the backend: mid-turn, keep the live turn's
      // chrome (Stop, busy status) so the next Enter still steers it.
      if (!composerBusy) {
        setTurnOpen(false);
        setWaitHint(null);
        setStatus("idle");
        setCompactingStatus(null);
      }
      return;
    }
    if (chrome === "new_session") {
      setInput("");
      setEditingIndex(null);
      window.dispatchEvent(new Event("harness-new-session"));
      return;
    }
    // A local command's exchange belongs to the session it was typed in; if
    // the user switched away before the reply arrived, drop it rather than
    // append it to whichever session is on screen.
    const replyInOwningSession = (typed: string) => {
      const owner = activeSessionIdRef.current;
      return (text: string) => {
        if (activeSessionIdRef.current !== owner) return;
        setItems((p) => [
          ...p,
          { kind: "msg", msg: { role: "user", text: typed } },
          { kind: "msg", msg: { role: "assistant", text } },
        ]);
      };
    };
    if (slash.kind === "todo") {
      const command = msg.startsWith("/") ? msg : `/todo ${slash.text || ""}`.trim();
      const reply = replyInOwningSession(msg);
      setInput("");
      setEditingIndex(null);
      void api.sessionTodo({ command })
        .then((res) => {
          if (res?.todos) publishSessionTodos(res.todos, activeSessionId || "");
          reply(!res?.ok
            ? (res?.error || res?.usage || "Could not run /todo.")
            : (res?.notice || res?.tree || res?.markdown || "No todos."));
        })
        .catch(() => reply("Could not run /todo."));
      return;
    }
    if (slash.kind === "refine") {
      const refineText = slash.text || "";
      setInput("");
      setEditingIndex(null);
      if (!refineText) {
        setItems((p) => [
          ...p,
          { kind: "msg", msg: { role: "user", text: msg } },
          { kind: "msg", msg: { role: "assistant", text: "Usage: /refine <memory|rule|skill|role text>. Accept/dismiss/rollback stay on the existing refine cards." } },
        ]);
        return;
      }
      const command = msg.startsWith("/") ? msg : `/refine ${refineText}`;
      void api.refinePropose({ command, text: refineText })
        .then((res) => {
          const prop = res?.proposed;
          if (res?.ok && prop?.id && (prop.text || "").trim()) {
            setMemoryProposals((prev) => (
              prev.some((p) => p.id === prop.id)
                ? prev
                : [...prev, {
                  id: prop.id,
                  text: String(prop.text || "").trim(),
                  category: prop.category || "general",
                  refine: {
                    kind: String(prop.kind || "memory"),
                    scope: String(prop.scope || "global"),
                  },
                }]
            ));
          }
        })
        .catch(() => undefined);
      setItems((p) => [
        ...p,
        { kind: "msg", msg: { role: "user", text: msg } },
        { kind: "msg", msg: { role: "assistant", text: "Queued refine proposal on the existing controller." } },
      ]);
      return;
    }
    if (slash.kind === "compact") {
      // Local slash path: echo the command into the transcript so Send feels
      // like a normal prompt (compaction itself still bypasses the pilot loop).
      const compactSid = activeSessionIdRef.current;
      const thinkingId = newThinkingId();
      setInput("");
      setEditingIndex(null);
      setStatus("thinking");
      setItems((p) => [
        ...p,
        { kind: "msg", msg: { role: "user", text: msg } },
        {
          kind: "thinking",
          text: "Compacting session context on backend...",
          id: thinkingId,
        },
      ]);
      api.compactSession()
        .then((res) => {
          if (!shouldApplyCompactSettle({
            requestSessionId: compactSid,
            activeSessionId: activeSessionIdRef.current,
          })) return;
          setStatus("done");
          setItems((p) => appendCompactResult(
            p.filter((it) => !(it.kind === "thinking" && it.id === thinkingId)),
            res,
          ));
        })
        .catch((err) => {
          if (!shouldApplyCompactSettle({
            requestSessionId: compactSid,
            activeSessionId: activeSessionIdRef.current,
          })) return;
          setStatus(compactFailureIsNoop(err) ? "done" : "error");
          setItems((p) => appendCompactFailure(
            p.filter((it) => !(it.kind === "thinking" && it.id === thinkingId)),
            err,
          ));
        });
      return;
    }
    if (slash.kind === "images-strip") {
      const reply = replyInOwningSession(msg);
      setInput("");
      setEditingIndex(null);
      void api.stripSessionImages()
        .then((res) => {
          const n = Number(res?.stripped || 0);
          reply(res?.ok
            ? (n ? `Removed image attachments from ${n} history row${n === 1 ? "" : "s"}.` : "No image attachments in history.")
            : (res?.error || "Could not strip images."));
        })
        .catch(() => reply("Could not strip images."));
      return;
    }
    if (slash.kind === "privacy") {
      const rest = (slash.text || "").trim();
      const parts = rest.split(/\s+/).filter(Boolean);
      const action = (parts[0] || "list").toLowerCase();
      const request = action === "add" && parts[1]
        ? api.setPrivacy({ action: "add", pattern: parts.slice(1).join(" ") })
        : action === "remove" && parts[1]
          ? api.setPrivacy({ action: "remove", pattern: parts.slice(1).join(" ") })
          : action === "set"
            ? api.setPrivacy({ action: "set", patterns: parts.slice(1) })
            : api.getPrivacy();
      const reply = replyInOwningSession(msg);
      setInput("");
      setEditingIndex(null);
      void request
        .then((res) => {
          const patterns = res?.forbidden_patterns || [];
          reply(!res?.ok
            ? (res?.error || "Could not update privacy.")
            : (patterns.length
              ? `Forbidden patterns:\n${patterns.map((p) => `- ${p}`).join("\n")}`
              : "No forbidden patterns. Add one with /privacy add .env"));
        })
        .catch(() => reply("Could not update privacy."));
      return;
    }
    if (slash.kind === "model") {
      setInput("");
      setEditingIndex(null);
      window.dispatchEvent(new Event("harness-open-model-picker"));
      return;
    }
    if (slash.kind === "help") {
      setInput("");
      setEditingIndex(null);
      // Protocol stays in the palette. Do not dump /help as a fake assistant memo.
      window.dispatchEvent(new Event("harness-open-command-palette"));
      return;
    }
    const paletteId = localSlashPaletteAction(slash);
    if (paletteId) {
      // Same event path as Cmd-K (open-swarm / open-memory / open-mcp / …).
      setInput("");
      setEditingIndex(null);
      runCommandPaletteAction(paletteId, {
        toggleLeft: () => {},
        toggleRight: () => {},
        focusSettingsPage: (page) => focusSettingsPage(page as "advanced"),
      });
      return;
    }
    if (slash.kind === "custom") {
      const renderSession = activeSessionIdRef.current;
      const renderEpoch = sessionEpochRef.current;
      const renderGeneration = streamGenRef.current;
      const renderLive = () => activeSessionIdRef.current === renderSession
        && sessionEpochRef.current === renderEpoch && streamGenRef.current === renderGeneration;
      setStatus("thinking");
      api.renderCommand(slash.name, slash.args)
        .then((res) => {
          if (!renderLive()) return;
          setStatus("done");
          setInput(current => current === raw ? res.prompt : current);
          setEditingIndex(null);
          setTimeout(() => {
            if (renderLive() && taRef.current) {
              taRef.current.focus();
            }
          }, 10);
        })
        .catch((err) => {
          if (!renderLive()) return;
          setStatus("error");
          setItems((p) => [
            ...p,
            {
              kind: "msg",
              msg: {
                role: "assistant",
                text: formatRenderCommandErrorMessage(err),
              }
            }
          ]);
        });
      return;
    }

    // After a rewind-edit, clear ALL edit chrome and start a fresh turn.
    // Lingering Revert? after send looked like a stuck dead turn.
    const resubmitEdit = editingIndex !== null || canRevertEdit;
    preEditDraftRef.current = null;
    setEditingIndex(null);
    setCanRevertEdit(false);
    setEditNotice(null);

    if (composerBusy && !resubmitEdit) {
      // Attachments alone are also human input; retain them through admission.
      if (!shouldSteerWhileBusy({ text: quoted }) && !attachedImages.length && !attachedDocuments.length) return;
      // Snapshot the attached image paths BEFORE the async call so we never
      // read a stale/cleared closure value and images are never silently
      // dropped from the steer/interrupt request. Clear the draft only on
      // success (Cursor parity — keep operator text when 4xx/network fails).
      const steerImages = attachedImages.map((img) => img.path).filter(Boolean);
      const deliveryMode = mode === "interrupt" ? "interrupt" as const : undefined;
      const steerSid = activeSessionIdRef.current;
      const steerDraft = input;
      const steerAttachments = attachedImages;
      const steerDocuments = attachedDocuments;
      const steerGeneration = streamGenRef.current;
      const retry_key = inputRetryKeys.current.forPayload(sid, { text: quoted, original_text: literal, images: steerImages, documents: steerDocuments, model: config?.driver });
      api.steerSession(quoted, steerImages, deliveryMode, { sessionId: steerSid, original_text: literal, documents: steerDocuments, retry_key })
        .then((res) => {
          if (activeSessionIdRef.current !== steerSid || streamGenRef.current !== steerGeneration) return;
          if (!res.ok) throw new Error("Input was not accepted. Your draft is retained.");
          if (shouldClearSteerDraftOnResult(res.ok)) {
            setInput((current) => current === steerDraft ? "" : current);
            dropTerminalLabels(sid, terminalLabelsFromDraft(raw));
            dropComposerQuotes(sid, quotes);
            setAttachedImages((current) => current === steerAttachments ? [] : current);
            setAttachedDocuments(current => current === steerDocuments ? [] : current);
            inputRetryKeys.current.accepted(sid, retry_key);
          }
          // The message shows under the running work until the turn reads it.
          const { input_id: steerId } = res;
          if (steerId && res.action === "enqueue_steer") {
            setWaitingSteers(rows => rows.some(it => it.id === steerId) ? rows : [...rows, { id: steerId, text: quoted }]);
          }
          refreshQueue();
        })
        .catch((err) => {
          if (activeSessionIdRef.current !== steerSid || streamGenRef.current !== steerGeneration) return;
          console.error(
            mode === "interrupt"
              ? "Failed to interrupt session:"
              : "Failed to steer session:",
            err,
          );
          setItems((prev) => [
            ...prev,
            {
              kind: "msg",
              msg: {
                role: "assistant",
                text:
                  mode === "interrupt"
                    ? formatInterruptErrorMessage(err)
                    : formatSteerErrorMessage(err),
              }
            }
          ]);
        });
      return;
    }

    const kickSend = () => {
      const draft = input;
      const images = attachedImages;
      const documents = attachedDocuments;
      const retry_key = inputRetryKeys.current.forPayload(sid, { text: quoted, original_text: literal, images: images.map(image => image.path), documents, model: config?.driver });
      executeSend(quoted, auto, plan, false, images, { original_text: literal, documents, retry_key }, () => {
        dropComposerQuotes(sid, quotes);
        setInput(current => current === draft ? "" : current);
        setAttachedImages(current => current === images ? [] : current);
        setAttachedDocuments(current => current === documents ? [] : current);
        dropTerminalLabels(sid, terminalLabelsFromDraft(raw));
        inputRetryKeys.current.accepted(sid, retry_key);
      });
    };

    // Edit-resubmit must start a new loop, not silently steer into a dead turn.
    if (composerBusy && resubmitEdit) {
      stop();
      kickSend();
      return;
    }

    kickSend();
  };

  const stopLocal = () => {
    stopInputHoldRef.current = true;
    userStoppedRef.current = true;
    turnSettledRef.current = true;
    resumeQueuedRef.current = false;
    detachedBusyRef.current = false;
    clearChatEventsPoll();
    // Invalidate in-flight reattach pulls / late SSE frames.
    beginChatStreamGeneration({
      streamGenRef,
      lastAppliedRingCursorRef,
      ringGenerationRef,
    });
    cancelRef.current?.();
    cancelRef.current = null;
    localStreamActiveRef.current = false;
    flushTypewriter();
    const settle = settleFromUserStop();
    setTurnOpen(false);
    setWaitHint(null);
    setStatus("idle");
    setCompactingStatus(null);
    recordTurnSettle(settle);
    const liveIds = liveNonLocalSwarmJobIds();
    setPendingJobIds(liveIds);
    // Same seal → orphan settle order as assistant_done: close any open
    // pilot/reasoning surface before folding orphan swarm/investigation cards.
    setItems((p) => applyLocalTurnSettle(settle, p, liveIds));
  };

  const stop = () => {
    const sid = activeSessionId;
    const epoch = sessionEpochRef.current;
    const stoppedRingCursor = lastAppliedRingCursorRef.current;
    const stoppedRingGeneration = ringGenerationRef.current;
    let stoppedGeneration: number | undefined;
    const stopLive = () => activeSessionIdRef.current === sid && sessionEpochRef.current === epoch
      && streamGenRef.current === stoppedGeneration;
    void runStopFlow({
      stopLocal: () => { stopLocal(); stoppedGeneration = streamGenRef.current; },
      interruptSession: () => api.interruptSession(sid ?? undefined),
      refreshTranscript: sid
        ? async () => {
            if (!stopLive()) return;
            const tres = await api.sessionTranscript(sid);
            if (!stopLive()) return;
            const loadedItems = transcriptResponseToItems(tres, sid);
            const settle = lastSettleRef.current;
            const liveIds = liveNonLocalSwarmJobIds();
            setItems((prev) => {
              const merged = mergeTranscriptItems(prev, loadedItems);
              const next = settle
                ? applyLocalTurnSettle(settle, merged, liveIds)
                : merged;
              const fp = transcriptFingerprint(next);
              if (fp === transcriptFpRef.current) return prev;
              transcriptFpRef.current = fp;
              itemsRef.current = next;
              writeTranscriptCache(sid, next);
              return next;
            });
          }
        : undefined,
    }).then(async (result) => {
      if (!stopLive()) return;
      if (result.kind === "interrupt_failed") {
        setEditNotice(result.notice);
        if (!sid) return;
        try {
          const state = await api.getSessionState({ sessionId: sid });
          if (!stopLive()) return;
          const running = state.state !== "awaiting_swarm"
            && (state.state === "thinking" || state.runners?.[sid] === "running");
          if (!running) return;
          lastAppliedRingCursorRef.current = stoppedRingCursor;
          ringGenerationRef.current = stoppedRingGeneration;
          userStoppedRef.current = false;
          turnSettledRef.current = false;
          detachedBusyRef.current = true;
          lastSettleRef.current = null;
          recoveryContextRef.current = null;
          setItems(prev => prev.filter(item => item.kind !== "turn_terminal" || item.id !== `turn-term-${stoppedGeneration}`));
          setTurnLifecycle("running");
          setTerminalCause(null);
          setTurnOpen(true);
          setStatus("thinking");
          ensureChatEventsReattachRef.current();
        } catch {}
        return;
      }
      // The messages that waited are in the queue box now.
      if (sid) refreshQueue(sid);
      // Belt-and-suspenders: interrupt body notices if refresh missed them.
      for (const notice of result.notices) {
        if (!noticeIsStopHonesty(notice.reason)) continue;
        setItems((prev) => appendStopHonestyNotice(prev, notice.message));
      }
    });
  };

  // PERF: Stabilize the callbacks handed to the memoized TranscriptList. The
  // underlying functions (handleEditMessage, executeSend, ...) are recreated on
  // every render, which would defeat React.memo. We route through refs holding
  // the latest implementation and expose useCallback wrappers with EMPTY deps,
  // so the prop identities never change across renders -- keeping the memo
  // boundary intact even while `input`/streaming state churns in the parent.
  const handleEditMessageRef = useRef(handleEditMessage);
  handleEditMessageRef.current = handleEditMessage;
  const executeSendRef = useRef(executeSend);
  executeSendRef.current = executeSend;
  const sendRef = useRef(send);
  sendRef.current = send;
  useEffect(() => {
    const pending = pendingInitialSendRef.current;
    if (!pending) return;
    if (pending.sessionId && activeSessionId !== pending.sessionId) {
      pendingInitialSendRef.current = null;
      return;
    }
    if (pilotSetup && pending.requestId !== pilotSetup.requestId) {
      pendingInitialSendRef.current = null;
      return;
    }
    if (!pilotSetup || pilotSetup.kind === "awaiting_session") return;
    pending.sessionId ??= pilotSetup.sessionId;
    if (activeSessionId !== pilotSetup.sessionId) {
      pendingInitialSendRef.current = null;
      return;
    }
    setInput(current => {
      const restored = current || pending.draft;
      composerInputRef.current = restored;
      return restored;
    });
    if (pilotSetup.kind === "binding") return;
    if (pilotSetup.kind === "failed") {
      pendingInitialSendRef.current = null;
      return;
    }
    if (transcriptStale) return;
    const timer = window.setTimeout(() => {
      if (pendingInitialSendRef.current !== pending) return;
      if (composerInputRef.current !== pending.draft) {
        pendingInitialSendRef.current = null;
        return;
      }
      pendingInitialSendRef.current = null;
      setEditNotice(null);
      sendRef.current();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [activeSessionId, pilotSetup, transcriptStale]);
  useEffect(() => {
    const clearAfterCreateFailure = (event: Event) => {
      if ((event as CustomEvent<unknown>).detail === "Could not create session -- try again") {
        pendingInitialSendRef.current = null;
      }
    };
    window.addEventListener("harness-toast", clearAfterCreateFailure);
    return () => window.removeEventListener("harness-toast", clearAfterCreateFailure);
  }, []);
  const setCardRef = useRef(setCard);
  setCardRef.current = setCard;

  const stableEditMessage = useCallback(
    (idx: number, originalText: string, messageId?: string) =>
      handleEditMessageRef.current(idx, originalText, messageId),
    []
  );
  const stableExecuteSend = useCallback(
    (msg: string, useAuto: boolean, usePlan?: boolean) => executeSendRef.current(msg, useAuto, usePlan),
    []
  );
  const stableSetCard = useCallback(
    (id: string, patch: Partial<Card>) => setCardRef.current(id, patch),
    []
  );
  const handleCommandApproval = useCallback(
    (item: CommandApprovalItem, decision: boolean | "amendment") => {
      if (item.refreshRequired || !item.approvalId || !item.actionId
        || !itemsRef.current.some((current) => sameCommandApproval(current, item))) return;
      const approvalDecision = { ...item, approvalId: item.approvalId, actionId: item.actionId };
      const approveOriginal = decision === true;
      const approveAmendment = decision === "amendment";
      const approve = approveOriginal || approveAmendment;
      setItems((current) => updateCommandApproval(
        current,
        item,
        { status: "approving", error: undefined },
      ));
      const request = approveAmendment
        ? api.approveCommandAmendment(approvalDecision)
        : approveOriginal
          ? api.approveCommand(approvalDecision)
          : api.rejectCommand(approvalDecision);
      void request.then((response) => {
        if (!itemsRef.current.some((current) => sameCommandApproval(current, item))) return;
        setItems((current) => updateCommandApproval(
          current,
          item,
          { status: approve ? "approved" : "rejected", error: undefined },
        ));
        if (approve && "retry_command" in response && response.retry_command) {
          approvedCommandRetryRef.current = response.retry_command;
          maybeRunApprovedCommandRetryRef.current();
        }
      }).catch((error: unknown) => {
        const message = error instanceof Error ? error.message : String(error);
        const refreshRequired = message.includes("stale_approval")
          || message.includes("approval_refresh_required")
          || message.includes("unsupported_approval_protocol");
        setItems((current) => updateCommandApproval(
          current,
          item,
          {
            status: "error",
            refreshRequired,
            error: refreshRequired ? "This approval changed. Refresh the conversation and review the current card." : message,
          },
        ));
      });
    },
    [],
  );
  const handleSecretRequest = useCallback(
    (item: SecretRequestItem, decision: { action: "save"; value: string } | { action: "dismiss" }) => {
      setItems((current) => updateSecretRequest(
        current,
        item.connector,
        item.field,
        { status: decision.action === "save" ? "saving" : "declined", error: undefined },
      ));
      const sessionId = item.sessionId || activeSessionId || "";
      const request = decision.action === "save"
        ? api.submitSecret({
            session_id: sessionId,
            connector: item.connector,
            field: item.field,
            value: decision.value,
          })
        : api.dismissSecret({
            session_id: sessionId,
            connector: item.connector,
            field: item.field,
          });
      void request.then((response) => {
        setItems((current) => updateSecretRequest(
          current,
          item.connector,
          item.field,
          { status: decision.action === "save" ? "saved" : "declined" },
        ));
        if (decision.action === "save" && response && (response as { resume?: boolean }).resume) {
          executeSendRef.current("", false, false, true);
        }
      }).catch((error) => {
        setItems((current) => updateSecretRequest(
          current,
          item.connector,
          item.field,
          {
            status: "error",
            error: error instanceof Error ? error.message : String(error),
          },
        ));
      });
    },
    [activeSessionId],
  );
  const handleTranscriptImageClick = useCallback((url: string) => setLightboxUrl(url), []);
  const recoveryBound = recoveryContextRef.current;
  const turnRecoveryAction = recoveryActionFor(items);
  const turnRecovery: TurnRecovery | null = turnRecoveryAction && recoveryBound && recoveryDispatchAllowed({
    composerBusy,
    dispatching: recoveryDispatchingRef.current,
    lifecycle: turnLifecycle,
    boundSessionId: recoveryBound.sessionId,
    activeSessionId,
    boundGeneration: recoveryBound.generation,
    activeGeneration: streamGenRef.current,
  })
    ? { action: turnRecoveryAction, cause: terminalCause }
    : null;
  const handleRecoveryContinue = () => {
    if (!recoveryBound) return;
    if (!recoveryDispatchAllowed({
      composerBusy,
      dispatching: recoveryDispatchingRef.current,
      lifecycle: turnLifecycle,
      boundSessionId: recoveryBound.sessionId,
      activeSessionId,
      boundGeneration: recoveryBound.generation,
      activeGeneration: streamGenRef.current,
    })) return;
    recoveryDispatchingRef.current = true;
    executeSendRef.current(CONTINUE_PROMPT, auto, plan);
  };
  const handleRecoveryRetry = () => {
    if (!recoveryBound) return;
    if (!recoveryDispatchAllowed({
      composerBusy,
      dispatching: recoveryDispatchingRef.current,
      lifecycle: turnLifecycle,
      boundSessionId: recoveryBound.sessionId,
      activeSessionId,
      boundGeneration: recoveryBound.generation,
      activeGeneration: streamGenRef.current,
    })) return;
    const ask = latestUserAsk(itemsRef.current);
    if (!ask) return;
    recoveryDispatchingRef.current = true;
    executeSendRef.current(ask.text, auto, plan, false, undefined, { original_text: ask.literal });
  };

  const handleTranscriptExecutePlan = useCallback((planText: string) => {
    setAuto(true);
    setPlan(false);
    executeSendRef.current(
      "Execute the following approved plan. Implement it fully, using run_implement/run_parallel as needed:\n\n" + planText,
      true,
      false
    );
  }, []);

  const handleOperationalRecovery = useCallback(async () => {
    if (!operationalDiagnostic) return;
    await executeDiagnosticRecovery(operationalDiagnostic, async () => {
      if (operationalDiagnostic.scope === "transport" && operationalDiagnostic.operation === "context_usage") {
        await fetchContextUsage();
        return;
      }
      if (operationalDiagnostic.code === AUTH_FAILURE) {
        focusSettingsPage("providers");
        window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "settings" }));
        const ask = latestUserAsk(itemsRef.current);
        if (ask) {
          recoveryDispatchingRef.current = true;
          executeSendRef.current(ask.text, auto, plan, false, undefined, { original_text: ask.literal });
        }
        return;
      }
      try {
        const res = await api.diagnostics();
        const parsed = parseBackendDiagnostic(res.diagnostic);
        if (parsed.status === "ok") publishDiagnostic(parsed.diagnostic);
        else if (parsed.status === "absent") clearDiagnosticAfterSuccess(operationalDiagnostic);
        else publishDiagnostic(malformedBackendDiagnostic(parsed.reason));
        window.dispatchEvent(new Event("harness-config-changed"));
      } catch {
        /* keep diagnostic visible */
      }
    });
  }, [operationalDiagnostic, auto, plan, activeSessionId]);

  const handleAuthFailureRetry = useCallback(() => {
    const ask = latestUserAsk(itemsRef.current);
    if (!ask) return;
    recoveryDispatchingRef.current = true;
    executeSendRef.current(ask.text, auto, plan, false, undefined, { original_text: ask.literal });
  }, [auto, plan]);

  // With no model, Retry cannot help, and the composer model slot already
  // offers Connect a model. The header adds no second copy.
  // One failure gives one recovery action: while the composer offers Continue
  // or Retry for the failed turn, the header adds no second Retry.
  const recoveryAction = emptySessionContext(config).needsModel
    ? undefined
    : (
    operationalDiagnostic
    && operationalDiagnostic.recovery.kind !== "none"
    && !(turnRecovery && operationalDiagnostic.recovery.kind === "retry")
      ? {
          label: operationalDiagnostic.recovery.label,
          onClick: () => { void handleOperationalRecovery(); },
        }
      : undefined
    );

  // The stream shows a steer that the turn read. The queue read can still name it for a moment.
  const unreadSteers = waitingSteers.length === 0 ? waitingSteers
    : waitingSteers.filter((it) => !items.some((row) => row.kind === "steer" && row.id === it.id));

  return (
    <main className="flex flex-col h-full min-w-0 bg-transparent" data-active-editor-tab={activeTab}>
      {/* Brand + idle share equal inset so they line up with the floating dock. */}
      <ConversationHeader
        heading={sessionHeading}
        pillStatus={pillStatus}
        correlationId={
          pillStatus === "error" && operationalDiagnostic?.correlationId
            ? operationalDiagnostic.correlationId
            : undefined
        }
        detail={pillStatus === "error" ? operationalDiagnostic?.summary : undefined}
        recoveryAction={recoveryAction}
      />

      <EditorTabStrip
        openTabs={openTabs}
        activeTab={activeTab}
        tabContextMenu={tabContextMenu}
        repoRoot={repoRoot}
        onSelectTab={setActiveTab}
        onCloseTab={handleCloseTab}
        onCloseOtherTabs={handleCloseOtherTabs}
        onCloseAllTabs={handleCloseAllTabs}
        onOpenContextMenu={setTabContextMenu}
        onCloseContextMenu={() => setTabContextMenu(null)}
      />

      <div className="relative flex flex-col flex-1 min-h-0 min-w-0">
      <div
        className={chatColumnMountClass(activeTab)}
        aria-hidden={!isChatColumnActive(activeTab)}
      >
        <ConversationChatColumn
          feedRef={feedRef}
          feedContentRef={feedContentRef}
          transcriptStale={transcriptStale}
          items={items}
          status={status}
          compactingStatus={compactingStatus}
          editingIndex={editingIndex}
          auto={auto}
          plan={plan}
          busyElapsedMs={busyElapsedMs ?? lastBusyElapsedMs}
          modelLabel={config?.driver || ""}
          waitHint={waitHint}
          providerElapsedMs={phaseElapsedMs}
          turnOpen={turnOpen}
          holdSwarmAwait={holdSwarmAwait}
          feedSettled={feedSettled}
          scrollToEndRef={scrollFeedToEndRef}
          viewportRef={transcriptViewportRef}
          onEditMessage={stableEditMessage}
          onExecuteSend={stableExecuteSend}
          onImageClick={handleTranscriptImageClick}
          onSetCard={stableSetCard}
          onExecutePlan={handleTranscriptExecutePlan}
          onCommandApproval={handleCommandApproval}
          onSecretRequest={handleSecretRequest}
          onAuthFailureRetry={handleAuthFailureRetry}
          showJumpToBottom={showJumpToBottom}
          onJumpToBottom={jumpToLatest}
          sessionId={activeSessionId ?? ""}
          itemSessionId={cachedSessionIdRef.current ?? ""}
          paneIds={retainedPaneIds}
          emptySession={emptySessionContext(config)}
          planJobs={swarmLiveJobs}
          // A wake is no message of the user: the turn that started the workers goes on.
          planActive={composerBusy || holdSwarmAwait}
          waitingSteers={unreadSteers.length ? (
            <WaitingSteers
              steers={unreadSteers}
              receipts={inputReceipts}
              sending={unreadSteers.some((it) => it.id === sendingSteer)}
              onSendNow={handleSteerSendNow}
              onImageClick={handleTranscriptImageClick}
            />
          ) : null}
          composerRef={taRef}
          composerDock={(
      <ComposerDock
        config={config}
        taRef={taRef}
        input={input}
        auto={auto}
        plan={plan}
        composerBusy={composerBusy}
        sessionSwitching={sessionSwitchPending}
        transcriptStale={transcriptStale}
        wikiPrepared={wikiPrepared}
        memoryProposals={memoryProposals}
        distillNotice={distillNotice}
        queueItems={queueItems}
        heldItems={heldItems}
        swarmLiveJobs={swarmLiveJobs}
        sessionId={activeSessionId || cachedSessionIdRef.current || ""}
        pendingPilotModel={pendingPilotModel}
        pendingPilotReasoning={pendingPilotReasoning}
        pilotSetupNotice={pilotSetupNotice}
        pilotSelectionDisabled={pilotSelectionDisabled}
        onPendingPilotModelChange={onPendingPilotModelChange}
        onPendingPilotReasoningChange={onPendingPilotReasoningChange}
        onSessionPilotModelChange={onSessionPilotModelChange}
        queueLoadError={queueWriteError || queueLoadError}
        attachedDocuments={attachedDocuments}
        onRemoveDocument={index => {
          cancelPendingInitialSend();
          setAttachedDocuments(current => current.filter((_, i) => i !== index));
        }}
        onClearDocuments={() => {
          cancelPendingInitialSend();
          setAttachedDocuments([]);
        }}
        queueRecovery={queueRecovery}
        onCopyQueueRecovery={(text) => {
          setInput((draft) => draft ? `${draft}\n\n${text}` : text);
          taRef.current?.focus();
        }}
        queueDragIndex={queueDragIndex}
        queueDragOverIndex={queueDragOverIndex}
        editingIndex={editingIndex}
        canRevertEdit={canRevertEdit}
        editNotice={editNotice}
        editBusy={editBusy}
        showContextPanel={showContextPanel}
        contextUsage={contextUsage}
        mentionSearch={mentionSearch}
        filteredFiles={filteredFiles}
        filteredFolders={filteredFolders}
        symbolResults={symbolResults}
        mentionListingCap={mentionListingCap}
        selectedFileIndex={selectedFileIndex}
        codegraphStatus={codegraphStatus}
        slashSearch={slashSearch}
        selectedSlashIndex={selectedSlashIndex}
        allSlashCommands={allSlashCommands}
        attachedImages={attachedImages}
        isDragOver={isDragOver}
        uploadError={uploadError}
        onSetWikiPrepared={setWikiPrepared}
        onSetMemoryProposals={setMemoryProposals}
        onSetDistillNotice={setDistillNotice}
        onSetAuto={setAuto}
        onSetPlan={setPlan}
        onSetCanRevertEdit={setCanRevertEdit}
        onSetEditNotice={setEditNotice}
        onSetShowContextPanel={setShowContextPanel}
        onSetSelectedFileIndex={setSelectedFileIndex}
        onSetSelectedSlashIndex={setSelectedSlashIndex}
        onSetAttachedImages={update => {
          cancelPendingInitialSend();
          setAttachedImages(update);
        }}
        onSetUploadError={setUploadError}
        onSetLightboxUrl={setLightboxUrl}
        setSafeTimeout={setSafeTimeout}
        fetchContextUsage={fetchContextUsage}
        handleQueueClearAll={handleQueueClearAll}
        handleQueueDragStart={handleQueueDragStart}
        handleQueueDragOver={handleQueueDragOver}
        handleQueueDragLeave={handleQueueDragLeave}
        handleQueueDrop={handleQueueDrop}
        moveServerQueueItem={moveServerQueueItem}
        handleQueueDragEnd={handleQueueDragEnd}
        handleQueueEdit={handleQueueEdit}
        handleQueueRemove={handleQueueRemove}
        handleQueueSendNow={handleQueueSendNow}
        handleComposerDragOver={handleComposerDragOver}
        handleComposerDragLeave={handleComposerDragLeave}
        handleComposerDrop={handleComposerDrop}
        handleRevertEdit={handleRevertEdit}
        handleCancelEdit={handleCancelEdit}
        handleInputChange={handleInputChange}
        handleKeyDown={handleKeyDown}
        handleComposerBlur={closeComposerMenus}
        handlePaste={handlePaste}
        insertMention={insertMention}
        insertFolder={insertFolder}
        insertSymbol={insertSymbol}
        insertCodebase={insertCodebase}
        showCodebaseMention={showCodebaseMention}
        insertSlashCommand={insertSlashCommand}
        handleQueueAdd={handleQueueAdd}
        stop={stop}
        send={send}
        recovery={turnRecovery}
        onRecover={turnRecovery?.action === "continue" ? handleRecoveryContinue : handleRecoveryRetry}
      />
      )}
        />
      </div>
      {!isChatColumnActive(activeTab) ? (
    <div data-close-surface="editor" className="flex-1 min-h-0 min-w-0 flex flex-col">
    <FileEditorPane
      path={activeTab}
      line={openTabs.find((t) => t.path === activeTab)?.line}
      col={openTabs.find((t) => t.path === activeTab)?.col}
      onClose={() => handleCloseTab(activeTab)}
      onDirtyChange={(dirty) => handleTabDirtyChange(activeTab, dirty)}
    />
    </div>
      ) : null}
      </div>

      <ImageLightbox url={lightboxUrl} onClose={() => setLightboxUrl(null)} />
      <SessionToolsPanel view={sessionTools?.sessionId === activeSessionId ? sessionTools : null} onClose={() => setSessionTools(null)} />

      <SpillPreviewModal
        preview={spillPreview}
        onClose={() => setSpillPreview(null)}
      />

    </main>
  );
}
