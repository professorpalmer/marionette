import { historyCursors } from './selectedMetadataEvidence';
import type { HistoryLaneName } from './selectedMetadataEvidence';
import { localKey, nativeActiveStatuses } from './localJobMetadata';
import type { LocalRef, LocalDetail, LocalObservation, LocalLane } from './localJobMetadata';
import { useSyncExternalStore } from 'react';
import {
  JobMetadataClient, MetadataError, pmActiveStatuses, advanceMetadataStream, canonicalExpertSelection, initialMetadataStream, mergeMetadataRows,
  metadataSelectionKey, metadataStreamKey, metadataStreams, sameMetadataContext, validateMetadataTarget, parseMetadataSelection,
} from './jobMetadata';
import type {
  DetailCursors, MetadataContext, MetadataDetail, MetadataErrorCode, MetadataObservation, MetadataPinResult,
  MetadataRemoval, MetadataSelection, MetadataStream, MetadataStreamState, MetadataTarget, MetadataView, Traversal,
} from './jobMetadata';

/** Minimum gap between re-reads of one job detail (live or stale). */
/** The job details that stay in memory. */
const DETAIL_CACHE_MAX = 16;
const DETAIL_REFRESH_MS = 4000;

type ViewState =
  | { kind: 'idle' }
  | { kind: 'target'; target: MetadataTarget; reason: 'not_opened' | 'invalidated' | MetadataErrorCode }
  | { kind: 'view'; target: MetadataTarget; context: MetadataContext; view: MetadataView; refresh: 'idle' | 'pending' | 'ambiguous' };
type DetailState =
  | { kind: 'none' }
  | ({ kind: 'selected'; selection: MetadataSelection; refreshedAt?: number; cursors: DetailCursors; error: MetadataErrorCode | null; presentationRetained?: boolean } & (
    | { observation: null; freshness: 'stale' }
    | { observation: MetadataDetail; freshness: 'stale' | 'observed' }
  ));
type DetailRefreshOptions = { retryErrors?: boolean; includePM?: boolean };
type RetainedMetadataObservation = MetadataObservation & { activeRemovalRevision?: number };
export type JobMetadataState = {
  canonicalTerminal?: Record<string, { lifecycle: string; revision: number }>;
  headerError: MetadataErrorCode | null;
  headerReads: Record<string, { retryAt: number; failures: number }>;
  headers: Record<string, { observation: MetadataObservation; refreshedAt: number }>; nextHeader: number; selectedRefreshedAt: number;
  startupStopped: boolean;
  activeSnapshotKeys: Record<string, string[]>;
  localActive: { initialized: boolean; snapshotRevisions: Record<string, number>; traversal: Traversal; state: 'ready' | 'partial' | 'complete' | 'expired' | 'unavailable'; keys: string[]; missing: string[]; observedAt: number | null };
  nextPrimaryActive: number;
  local: { observations: LocalObservation[]; traversal: Traversal; state: 'ready' | 'partial' | 'complete' | 'expired' | 'unavailable'; missing: string[]; observedAt: number | null };
  localDetail: { tasks?: Extract<LocalDetail, { lane: 'tasks' }>; routing?: Extract<LocalDetail, { lane: 'routing' }>; summaryFreshness: 'observed' | 'stale'; laneFreshness: 'observed' | 'stale'; selection: LocalRef; lane: LocalDetail['lane']; observation: LocalDetail | null; error: MetadataErrorCode | null } | null;
  followedLocal: LocalRef[]; followedCursors: Record<string, string | null>; nextFollowed: number; actionPage: { selection: LocalRef; observation: LocalDetail } | null;
  advanceNumber: number; observedAt: Record<string, number>;
  contextEpoch: number; epoch: number; view: ViewState; working: boolean; error: MetadataErrorCode | null;
  errorDetail: string | null;
  stickyQuality: Record<string, 'degraded'>;
  observations: RetainedMetadataObservation[]; removals: MetadataRemoval[]; streams: (MetadataStreamState & { initialized?: boolean; retryAt?: number; expiryFailures?: number })[]; nextStream: number; nextForeground: number;
  pins: { selection: MetadataSelection; observation: MetadataObservation | null; result: MetadataPinResult['result'] | null }[];
  detail: DetailState; detailCache: Record<string, Extract<DetailState, { kind: 'selected' }>>; displayLimited: boolean;
};
export function metadataTerminalProjection(state: Pick<JobMetadataState, "canonicalTerminal" | "detailCache" | "observations" | "pins">): NonNullable<JobMetadataState['canonicalTerminal']> {
  const canonicalTerminal = { ...state.canonicalTerminal };
  for (const cached of Object.values(state.detailCache)) {
    const detail = cached.observation;
    const lifecycle = detail?.lifecycle;
    const key = metadataSelectionKey(cached.selection);
    if (detail && cached.freshness === 'observed' && !cached.error && lifecycle
      && !cached.cursors.task_cursor && !cached.cursors.artifact_cursor
      && ['complete', 'partial'].includes(detail.tasks.page.outcome)
      && ['complete', 'partial'].includes(detail.artifacts.page.outcome)
      && detail.tasks.page.revision === detail.artifacts.page.revision) {
      const revision = detail.tasks.page.revision;
      if (revision < (canonicalTerminal[key]?.revision ?? 0)) continue;
      if (['complete', 'completed', 'done', 'failed', 'cancelled', 'timeout', 'timed_out', 'truncated', 'interrupted', 'stalled'].includes(lifecycle)) {
        canonicalTerminal[key] = { lifecycle, revision };
      } else if (revision > (canonicalTerminal[key]?.revision ?? Infinity)) {
        delete canonicalTerminal[key];
      }
    }
  }
  for (const observation of [...state.observations, ...state.pins.flatMap(pin => pin.observation ? [pin.observation] : [])]) {
    const key = metadataSelectionKey(observation.row.selection);
    if (observation.row.revision > (canonicalTerminal[key]?.revision ?? Infinity)) delete canonicalTerminal[key];
  }
  return canonicalTerminal;
}
export type MetadataActionResult = 'applied' | 'skipped' | 'discarded' | 'failed';
function freeze<T>(value: T): T {
  if (value !== null && typeof value === 'object' && !Object.isFrozen(value)) {
    for (const child of Object.values(value)) freeze(child);
    Object.freeze(value);
  }
  return value;
}
function blank(epoch: number, view: ViewState): JobMetadataState {
  return { headerError: null, headerReads: {}, headers: {}, nextHeader: 0, selectedRefreshedAt: 0, startupStopped: false, activeSnapshotKeys: {}, localActive: { initialized: false, snapshotRevisions: {}, traversal: { mode: 'snapshot', after_revision: 0, cursor: null }, state: 'ready', keys: [], missing: [], observedAt: null }, nextPrimaryActive: 0, contextEpoch: 0, followedLocal: [], followedCursors: {}, nextFollowed: 0, actionPage: null, local: { observations: [], traversal: { mode: 'snapshot', after_revision: 0, cursor: null }, state: 'ready', missing: [], observedAt: null }, localDetail: null, advanceNumber: 0, observedAt: {}, epoch, view, working: false, error: null, errorDetail: null, stickyQuality: {}, observations: [], removals: [], streams: [], nextStream: 0, nextForeground: 0, pins: [], detail: { kind: 'none' }, detailCache: {}, displayLimited: false };
}
function code(error: unknown): MetadataErrorCode { return error instanceof MetadataError ? error.code : 'outcome_unknown'; }
function errorDetailOf(error: unknown): string | null {
  return error instanceof MetadataError && error.detail ? error.detail : null;
}
export function metadataBannerAfterError(
  listScope: { kind: string } | undefined,
  errorCode: MetadataErrorCode,
  priorError: MetadataErrorCode | null,
): MetadataErrorCode | null {
  if (listScope?.kind === 'detail' && errorCode !== 'view_changed' && errorCode !== 'endpoint_changed') {
    return priorError;
  }
  return errorCode;
}
/** A live job's expert projection is re-read after hydration and can miss a race the lanes
 *  survived (`selection_changed`, `deadline`, `lane_revision_skew`). Those are transient, so
 *  the last projected roster carries forward until the next read lands a fresh one. */
const transientExpert = new Set(['selection_changed', 'deadline', 'lane_revision_skew', 'read_snapshot_unavailable']);
function carryExpert(response: MetadataDetail, previous: MetadataDetail | null | undefined): MetadataDetail {
  const current = response.expert, prior = previous?.expert;
  if (!current || current.kind !== 'unavailable' || !transientExpert.has(current.reason ?? '')) return response;
  if (!prior || prior.kind === 'unavailable') return response;
  return { ...response, expert: prior };
}
const contextEvents = ['harness-project-switching', 'harness-project-selected', 'harness-session-changed', 'harness-config-changed'];

/** One owner per workspace UI. Subscribers are passive; only the owner starts work. */
export class JobMetadataStore {
  private state = freeze(blank(0, { kind: 'idle' }));
  private readonly listeners = new Set<() => void>();
  private client: JobMetadataClient;
  private inFlight = false;
  /** Jobs a view outside the Jobs pane shows, by selection key; the detail slot reads them. */
  private wanted = new Map<string, { selection: MetadataSelection; live: boolean }>();
  // Host generations survive effect replay. A new authoritative host generation
  // retires the old one; retain only the last admitted capture, never a history.
  private sourceCapture: { key: string; error: MetadataErrorCode | null } | null = null;
  /** Stores written after discovery (first job of a fresh profile), refreshed once each. */
  private lateSourcesRefreshed: string | null = null;
  private reconciliationTurn = 0;
  private captureKey(view: MetadataView): string {
    return JSON.stringify([view.context.repo, view.context.session_id, view.context.view_generation, view.local?.incarnation]);
  }
  private captureError(): MetadataErrorCode | null {
    return this.state.view.kind === 'view' && this.sourceCapture?.key === this.captureKey(this.state.view.view) ? this.sourceCapture.error : null;
  }
  private timer: ReturnType<typeof setInterval> | null = null;
  private disposed = false;
  private scheduleGeneration = 0;
  /** Last successfully adopted view; survives target/invalidate so adopt can detect an unchanged generation. */
  private lastAdmittedView: MetadataView | null = null;
  private sessionPages = new Map<string, Pick<JobMetadataState, 'observations' | 'local' | 'headers' | 'pins'>>();
  constructor(client = new JobMetadataClient()) { this.client = client; }
  /** Flip to target keeping PM membership traversal and list observations. The local
   *  lane and selected-inspection state are fenced and reset like a fresh context. */
  private retargetInPlace(target: MetadataTarget, reason: Extract<ViewState, { kind: 'target' }>['reason'], stale: boolean): void {
    const fresh = blank(this.state.epoch + 1, { kind: 'target', target, reason });
    this.publish({
      ...fresh,
      contextEpoch: this.state.contextEpoch + 1,
      working: this.inFlight,
      streams: this.state.streams,
      nextStream: this.state.nextStream,
      nextForeground: this.state.nextForeground,
      nextPrimaryActive: this.state.nextPrimaryActive,
      activeSnapshotKeys: this.state.activeSnapshotKeys,
      observations: stale ? this.state.observations.map(o => ({ ...o, freshness: 'stale' })) : this.state.observations,
      removals: this.state.removals,
      observedAt: this.state.observedAt,
      headers: this.state.headers,
      pins: this.state.pins,
    });
  }
  private sessionPageKey(target: { repo: string; session_id: string }): string {
    return `${target.repo}\n${target.session_id}`;
  }
  private rememberSessionPage(): void {
    const view = this.state.view;
    if (view.kind === 'idle' || !view.target.session_id) return;
    if (!this.state.observations.length && !this.state.local.observations.length) return;
    // An invalidated retarget already remembered the last-good page; its stale copy must not replace it.
    if (view.kind === 'target' && view.reason === 'invalidated') return;
    const key = this.sessionPageKey(view.target);
    this.sessionPages.delete(key);
    this.sessionPages.set(key, {
      observations: this.state.observations,
      local: this.state.local,
      headers: this.state.headers,
      pins: this.state.pins,
    });
    if (this.sessionPages.size > 8) {
      const oldest = this.sessionPages.keys().next().value;
      if (oldest) this.sessionPages.delete(oldest);
    }
  }
  private restoreSessionPage(target: MetadataTarget): Pick<JobMetadataState, 'observations' | 'local' | 'headers' | 'pins'> | undefined {
    return this.sessionPages.get(this.sessionPageKey(target));
  }
  getSnapshot = (): JobMetadataState => this.state;
  private publish(state: JobMetadataState): void {
    const selected = state.detail;
    if (selected.kind === 'selected' && (selected.observation || selected.error)) {
      const key = metadataSelectionKey(selected.selection);
      const retained = Object.entries(state.detailCache).filter(([cached]) => cached !== key).slice(1 - DETAIL_CACHE_MAX);
      state = { ...state, detailCache: Object.fromEntries([...retained, [key, selected]]) };
    }
    state = { ...state, canonicalTerminal: metadataTerminalProjection(state) };
    const revisions = new Map<string, number>();
    for (const observation of [...state.observations, ...state.pins.flatMap(p => p.observation ? [p.observation] : [])]) {
      const key = metadataSelectionKey(observation.row.selection);
      revisions.set(key, Math.max(revisions.get(key) ?? 0, observation.row.revision));
    }
    state = { ...state, headerReads: Object.fromEntries(Object.entries(state.headerReads).filter(([key]) => revisions.has(key)).slice(-200)), headers: Object.fromEntries(Object.entries(state.headers).filter(([key, entry]) => revisions.has(key) && entry.observation.row.revision >= (revisions.get(key) ?? Infinity)).slice(-200)) };
    this.state = freeze(state);
    for (const listener of this.listeners) listener();
  }
  subscribe = (listener: () => void): (() => void) => {
    if (this.disposed) return () => {};
    this.listeners.add(listener);
    if (this.listeners.size === 1) for (const event of contextEvents) window.addEventListener(event, this.invalidate);
    return () => {
      this.listeners.delete(listener);
      if (!this.listeners.size) {
        for (const event of contextEvents) window.removeEventListener(event, this.invalidate);
        this.stopTicks();
        this.invalidate();
      }
    };
  };
  setTarget(target: MetadataTarget): void {
    if (this.disposed) return;
    this.rememberSessionPage();
    this.stopTicks();
    const nextTarget = validateMetadataTarget(target);
    const previous = this.state.view;
    const sameIds = previous.kind !== 'idle'
      && previous.target.repo === nextTarget.repo
      && previous.target.session_id === nextTarget.session_id;
    if (sameIds) {
      this.retargetInPlace(nextTarget, 'not_opened', false);
      return;
    }
    this.lastAdmittedView = null;
    const page = this.restoreSessionPage(nextTarget);
    this.publish({
      ...blank(this.state.epoch + 1, { kind: 'target', target: nextTarget, reason: 'not_opened' }),
      contextEpoch: this.state.contextEpoch + 1,
      working: this.inFlight,
      ...(page ? {
        observations: page.observations,
        local: page.local,
        headers: page.headers,
        pins: page.pins,
        startupStopped: true,
      } : {}),
    });
  }
  invalidate = (): void => {
    if (this.disposed) return;
    this.rememberSessionPage();
    const old = this.state.view;
    if (old.kind === 'idle') {
      this.publish({ ...blank(this.state.epoch + 1, old), contextEpoch: this.state.contextEpoch + 1, working: this.inFlight });
      return;
    }
    if (old.kind === 'view') this.lastAdmittedView = old.view;
    this.retargetInPlace(old.target, 'invalidated', true);
  };
  closeConnection(): void { this.client.close(); this.client = new JobMetadataClient(); }
  dispose(): void {
    this.stopTicks();
    this.invalidate();
    this.disposed = true;
    this.client.close();
    for (const event of contextEvents) window.removeEventListener(event, this.invalidate);
    this.listeners.clear();
  }
  private current(epoch: number): boolean { return !this.disposed && this.state.epoch === epoch; }
  private async run(work: (epoch: number) => Promise<void>, onError?: (error: MetadataErrorCode) => void, listScope?: { kind: 'pm'; stream: MetadataStream } | { kind: 'local'; lane: LocalLane } | { kind: 'detail'; key: string; selection?: MetadataSelection }): Promise<MetadataActionResult> {
    if (this.disposed || this.inFlight) return 'skipped';
    const epoch = this.state.epoch;
    this.inFlight = true;
    this.publish({ ...this.state, working: true, error: this.captureError() });
    try {
      await work(epoch);
      return this.current(epoch) ? 'applied' : 'discarded';
    } catch (error) {
      if (!this.current(epoch)) return 'discarded';
      const errorCode = code(error);
      if (errorCode === 'busy') return 'skipped';
      const detail = errorDetailOf(error);
      if (detail) console.warn('job metadata', errorCode, detail, listScope);
      const global = !listScope || errorCode === 'view_changed' || errorCode === 'endpoint_changed';
      const pmAffected = (o: MetadataObservation) => global || (listScope?.kind === 'pm' && this.pmAffected(o, listScope.stream));
      const localAffected = (o: LocalObservation) => global || (listScope?.kind === 'local' && (listScope.lane === 'active'
        ? nativeActiveStatuses.includes(o.row.lifecycle) : !this.state.localActive.keys.includes(localKey(o.row.local_ref))));
      // Every retained detail goes stale; only the detail whose own read failed carries the
      // error. A list-lane failure must not blank rosters that were read successfully, and
      // the refresh loops recover stale entries on their own cadence.
      const detailError = (key: string, prior: MetadataErrorCode | null) => listScope?.kind === 'detail' && listScope.key === key ? errorCode : prior;
      const detailCache = Object.fromEntries(Object.entries(this.state.detailCache).map(([key, cached]) => [key, {
        ...cached,
        refreshedAt: listScope?.kind === 'detail' && listScope.key === key ? Date.now() : cached.refreshedAt,
        freshness: 'stale' as const,
        error: detailError(key, cached.error),
        presentationRetained: listScope?.kind === 'detail' && listScope.key === key && !!cached.observation
          ? true : cached.presentationRetained,
      }]));
      if (listScope?.kind === 'detail' && listScope.selection && !detailCache[listScope.key]) {
        detailCache[listScope.key] = {
          kind: 'selected', selection: listScope.selection, observation: null, freshness: 'stale',
          cursors: { task_cursor: null, artifact_cursor: null }, error: errorCode, refreshedAt: Date.now(), presentationRetained: false,
        };
      }
      this.publish({ ...this.state, error: metadataBannerAfterError(listScope, errorCode, this.state.error), errorDetail: detail ?? this.state.errorDetail, headers: Object.fromEntries(Object.entries(this.state.headers).map(([key, h]) => [key, pmAffected(h.observation) ? { ...h, observation: { ...h.observation, freshness: 'stale' } } : h])), local: { ...this.state.local, observations: this.state.local.observations.map(o => localAffected(o) ? { ...o, freshness: 'stale' } : o) }, observations: this.state.observations.map(o => pmAffected(o) ? { ...o, freshness: 'stale' } : o),
        detailCache,
        pins: this.state.pins.map(p => p.observation && pmAffected(p.observation) ? { ...p, observation: { ...p.observation, freshness: 'stale' } } : p),
        detail: this.state.detail.kind === 'none' ? this.state.detail : { ...this.state.detail, freshness: 'stale', error: detailError(metadataSelectionKey(this.state.detail.selection), this.state.detail.error),
          presentationRetained: listScope?.kind === 'detail' && listScope.key === metadataSelectionKey(this.state.detail.selection) && !!this.state.detail.observation
            ? true : this.state.detail.presentationRetained } });
      if (errorCode === 'view_changed' || errorCode === 'endpoint_changed') {
        const view = this.state.view;
        if (errorCode === 'endpoint_changed') this.client = new JobMetadataClient();
        this.publish({ ...this.state, epoch: this.state.epoch + 1, contextEpoch: this.state.contextEpoch + 1,
          view: view.kind === 'idle' ? view : { kind: 'target', target: view.target, reason: errorCode } });
      } else onError?.(errorCode);
      return 'failed';
    } finally {
      this.inFlight = false;
      if (!this.disposed) this.publish({ ...this.state, working: false });
    }
  }
  private pmAffected(observation: MetadataObservation, stream: MetadataStream): boolean {
    const row = observation.row;
    if (row.selection.source !== stream.store.source || row.selection.job_ref.state_id !== stream.store.state_id) return false;
    if (stream.status !== null) return row.lifecycle === stream.status;
    const key = metadataSelectionKey(row.selection);
    return !Object.values(this.state.activeSnapshotKeys).some(keys => keys.includes(key));
  }
  private adopt(view: MetadataView, target: MetadataTarget): void {
    const context: MetadataContext = { ...view.context, scope: target.scope };
    const previous = this.state.view;
    const priorView = previous.kind === 'view' ? previous.view : this.lastAdmittedView;
    const priorContext: MetadataContext | null = previous.kind === 'view'
      ? previous.context
      : previous.kind === 'target' && this.lastAdmittedView
        ? { ...this.lastAdmittedView.context, scope: previous.target.scope }
        : null;
    const same = priorContext !== null && priorView !== null
      && sameMetadataContext(priorContext, context)
      && priorView.local?.incarnation === view.local?.incarnation;
    const sameSession = previous.kind !== 'idle'
      && previous.target.repo === target.repo
      && previous.target.session_id === target.session_id;
    const sameIncarnation = priorView === null
      || priorView.local?.incarnation === view.local?.incarnation;
    const keep = !same && sameSession && sameIncarnation && (this.state.observations.length || this.state.local.observations.length)
      ? {
        observations: this.state.observations,
        local: this.state.local,
        headers: this.state.headers,
        pins: this.state.pins,
        startupStopped: this.state.startupStopped,
      }
      : {};
    const base = same ? this.state : { ...blank(this.state.epoch, { kind: 'idle' }), ...keep, contextEpoch: this.state.contextEpoch + (previous.kind === 'view' ? 1 : 0) };
    this.lastAdmittedView = view;
    this.publish({ ...base, error: this.sourceCapture?.key === this.captureKey(view) ? this.sourceCapture.error : null, working: true, view: { kind: 'view', target, context, view, refresh: 'idle' },
      streams: same ? base.streams : metadataStreams(view, target.scope).map(initialMetadataStream) });
  }
  /** GET only. Explicit reconciliation after ambiguous refresh; never discovers sources. */
  readView(visibleOnly = false): Promise<MetadataActionResult> {
    const old = this.state.view;
    if (old.kind === 'idle') return Promise.resolve('skipped');
    const target = { ...old.target };
    return this.run(async epoch => {
      await this.client.connect();
      if (!this.current(epoch) || (visibleOnly && document.hidden)) return;
      const view = await this.client.view(target);
      if (this.current(epoch)) this.adopt(view, target);
    });
  }
  refreshView(): Promise<MetadataActionResult> {
    const old = this.state.view;
    if (old.kind !== 'view' || old.refresh !== 'idle' || old.view.refreshing) return Promise.resolve('skipped');
    const captured = old.context;
    const key = this.captureKey(old.view);
    return this.run(async epoch => {
      const prior = this.sourceCapture;
      this.sourceCapture = { key, error: null };
      this.publish({ ...this.state, view: { ...old, refresh: 'pending' },
        observations: this.state.observations.map(o => ({ ...o, freshness: 'stale' })) });
      try {
        const view = await this.client.refresh(captured);
        if (this.current(epoch)) {
          this.sourceCapture = { key: this.captureKey(view), error: null };
          this.adopt(view, old.target);
        }
      } catch (error) {
        if (code(error) === 'busy') {
          this.sourceCapture = prior;
          if (this.current(epoch)) this.publish({ ...this.state, view: old });
        } else this.sourceCapture = { key, error: code(error) };
        throw error;
      }
    }, error => {
      const current = this.state.view;
      if (current.kind === 'view') this.publish({ ...this.state, view: { ...current,
        refresh: error === 'refresh_in_progress' ? 'idle' : 'ambiguous' } });
    });
  }
  /** One bounded page per turn; native active expiry restarts at its next reserved slot.
   * liveOnly is the idle owner cadence: refresh known live work, do not page more history. */
  advance(initial = false, opts?: { liveOnly?: boolean }): Promise<MetadataActionResult> {
    const view = this.state.view;
    if (view.kind !== 'view' || view.refresh !== 'idle' || view.view.refreshing) return Promise.resolve('skipped');
    if (this.inFlight) return Promise.resolve('skipped');
    const liveOnly = Boolean(opts?.liveOnly);
    const turn = this.state.advanceNumber;
    const localReconciliation = this.state.local.observations.some(o => o.activeRemovalRevision !== undefined);
    const nativeEligible = view.view.local?.available
      && (!['expired', 'unavailable'].includes(this.state.local.state) || localReconciliation);
    const activeAvailable = view.view.local?.available && view.view.local.lanes?.includes('active');
    // Eight fixed slots reserve discovery independently of history and pending work.
    const slot = turn % 8;
    if (activeAvailable && (initial ? !this.state.localActive.initialized : slot === 0 || slot === 4)) return this.advanceLocal('active');
    if (!initial && slot === 6 && this.state.detail.kind === 'selected' && this.state.detail.observation?.expert !== undefined && Date.now() - this.state.selectedRefreshedAt >= 4000) return this.readDetail('refresh', true);
    if (!initial && turn % 16 === 10 && this.headerBatch().length) return this.refreshHeaders(true);
    if (!initial && slot === 3 && this.detailHydrateBatch({ retryErrors: true, includePM: liveOnly }).length)
      return this.hydrateListedDetails({ retryErrors: true, includePM: liveOnly });
    if (!initial && turn % 16 === 6 && this.state.pins.length) return this.refreshPins(true);
    if (!initial && slot === 7 && this.state.followedLocal.length) return this.advanceFollowedLocal();
    // Departures retain their lifecycle until history supplies an authoritative successor.
    const pmReconciliation = this.state.observations.some(o => o.activeRemovalRevision !== undefined);
    if (!initial && (!liveOnly || localReconciliation) && slot === 2 && nativeEligible) return this.advanceLocal('history');
    const count = this.state.streams.length;
    const primary = new Set(view.view.sources.filter(source => !source.cross_project).map(source => source.state_id));
    const eligibleIndex = (lane: 'active' | 'history' | 'sibling'): number | null => {
      const start = lane === 'active' ? this.state.nextPrimaryActive : lane === 'history' ? this.state.nextForeground : this.state.nextStream;
      for (let offset = 0; offset < count; offset++) {
        const index = (start + offset) % count, candidate = this.state.streams[index];
        const isPrimary = primary.has(candidate.stream.store.state_id);
        if ((lane === 'sibling' ? !isPrimary : isPrimary && (lane === 'active' ? candidate.stream.status !== null : candidate.stream.status === null))
          && (candidate.state !== 'unavailable' || candidate.retryAt !== undefined)
          && (candidate.retryAt === undefined || candidate.retryAt <= Date.now())) return index;
      }
      return null;
    };
    const preferred = liveOnly || slot === 1 || slot === 5 ? 'active' : slot === 3 || slot === 7 ? 'sibling' : 'history';
    const initialActive = this.state.streams.findIndex(s => primary.has(s.stream.store.state_id) && s.stream.status !== null && !s.initialized);
    const initialHistory = this.state.streams.findIndex(s => primary.has(s.stream.store.state_id) && s.stream.status === null && !s.initialized);
    const initialIndex = initialActive >= 0 ? initialActive : initialHistory;
    const index = initial ? (initialIndex < 0 ? null : initialIndex)
      : liveOnly
        ? (pmReconciliation && slot === 5 ? eligibleIndex('history') : null) ?? eligibleIndex('active')
        : eligibleIndex(preferred) ?? eligibleIndex('active') ?? eligibleIndex('history') ?? eligibleIndex('sibling');
    if (index === null && initial) return this.localHistoryUnread() ? this.advanceLocal('history') : this.refreshHeaders(false, this.unreadHeaders());
    if (index === null) {
      if (activeAvailable) return this.advanceLocal('active');
      if (!liveOnly && nativeEligible) return this.advanceLocal('history');
      if (liveOnly) this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1 });
      return Promise.resolve('skipped');
    }
    const selectedStream = this.state.streams[index];
    const stream = selectedStream.state === 'cursor_expired' ? initialMetadataStream(selectedStream.stream) : selectedStream;
    const foreground = primary.has(stream.stream.store.state_id);
    const nextSchedule = {
      nextPrimaryActive: foreground && stream.stream.status !== null ? (index + 1) % count : this.state.nextPrimaryActive,
      nextForeground: foreground && stream.stream.status === null ? (index + 1) % count : this.state.nextForeground,
      nextStream: foreground ? this.state.nextStream : (index + 1) % count,
    };
    return this.run(async epoch => {
      this.publish({ ...this.state, streams: this.state.streams.map((s, i) => i === index ? { ...s, initialized: true } : s) });
      const response = await this.client.list(view.context, stream.stream, stream.traversal);
      if (!this.current(epoch)) return;
      const advanced = advanceMetadataStream(stream, response);
      const retryableOutcome = response.page.outcome === 'cursor_expired' || response.page.outcome === 'unavailable';
      const expiryFailures = retryableOutcome ? Math.min((selectedStream.expiryFailures ?? 0) + 1, 6) : 0;
      const next = retryableOutcome
        ? { ...advanced, expiryFailures, retryAt: Date.now() + Math.min(120000, 5000 * 2 ** (expiryFailures - 1)) }
        : { ...advanced, expiryFailures: 0, retryAt: undefined };
      const key = metadataStreamKey(stream.stream);
      const activeKeys = new Set(stream.traversal.mode === 'snapshot' && !stream.traversal.cursor ? [] : this.state.activeSnapshotKeys[key]);
      const previous = new Map(this.state.observations.map(o => [metadataSelectionKey(o.row.selection), o]));
      const acceptedRows = response.rows.filter(row => {
        const old = previous.get(metadataSelectionKey(row.selection));
        return row.deleted || !old || old.activeRemovalRevision === undefined
          || row.revision > old.activeRemovalRevision
          || row.revision === old.activeRemovalRevision && row.lifecycle !== old.row.lifecycle;
      });
      if (stream.stream.status !== null) for (const row of acceptedRows) {
        const rowKey = metadataSelectionKey(row.selection);
        if (row.deleted) activeKeys.delete(rowKey); else activeKeys.add(rowKey);
      }
      const merged = mergeMetadataRows(this.state.observations, acceptedRows, { status: stream.stream.status, removals: this.state.removals });
      const reconciled = merged.observations.map((o): RetainedMetadataObservation => {
        const rowKey = metadataSelectionKey(o.row.selection), old = previous.get(rowKey);
        const departed = acceptedRows.find(row => row.deleted && metadataSelectionKey(row.selection) === rowKey);
        const absent = stream.stream.status === o.row.lifecycle
          && o.row.selection.source === stream.stream.store.source && o.row.selection.job_ref.state_id === stream.stream.store.state_id
          && stream.traversal.mode === 'snapshot' && response.page.outcome === 'complete'
          && o.row.revision <= response.page.revision && !activeKeys.has(rowKey);
        const fence = departed && stream.stream.status === o.row.lifecycle ? departed.revision : absent ? response.page.revision : old?.activeRemovalRevision;
        return fence !== undefined && o.row.revision <= fence && (!old || old.row.lifecycle === o.row.lifecycle)
          ? { ...o, activeRemovalRevision: fence, freshness: 'stale' } : o;
      });
      const unavailable = response.page.outcome === 'unavailable' || response.page.outcome === 'cursor_expired';
      const observations = unavailable ? reconciled.map(o => this.pmAffected(o, stream.stream) ? { ...o, freshness: 'stale' } satisfies MetadataObservation : o) : reconciled;
      const touched = (selection: MetadataSelection) => (unavailable && selection.source === stream.stream.store.source
        && selection.job_ref.state_id === stream.stream.store.state_id)
        || response.rows.some(r => metadataSelectionKey(r.selection) === metadataSelectionKey(selection));
      const pins = this.state.pins.map(p => touched(p.selection) && p.observation
        ? { ...p, observation: { ...p.observation, freshness: 'stale' } satisfies MetadataObservation } : p);
      let detail = this.state.detail;
      if (detail.kind === 'selected') {
        // Summary changes cannot silently upgrade or overwrite an older detail observation.
        if (touched(detail.selection)) detail = { ...detail, freshness: 'stale' };
      }
      const room = 200 - this.state.local.observations.length;
      const boundedObservations = observations.slice(Math.max(0, observations.length - room));
      const boundedRemovals = merged.removals.slice(Math.max(0, merged.removals.length - (room - boundedObservations.length)));
      this.publish({ ...this.state, streams: this.state.streams.map((s, i) => i === index ? { ...next, initialized: true } : s), ...nextSchedule,
        advanceNumber: this.state.advanceNumber + 1, observedAt: { ...this.state.observedAt, [metadataStreamKey(stream.stream)]: Date.now() },
        activeSnapshotKeys: Object.fromEntries(Object.entries({ ...this.state.activeSnapshotKeys, ...(stream.stream.status !== null ? { [key]: [...activeKeys] } : {}) }).map(([k, keys]) => [k, keys.filter(rowKey => boundedObservations.some(o => metadataSelectionKey(o.row.selection) === rowKey))])),
        observations: boundedObservations, removals: boundedRemovals, pins, detail,
        detailCache: Object.fromEntries(Object.entries(this.state.detailCache).map(([key, cached]) => [key, touched(cached.selection) ? { ...cached, freshness: 'stale' } : cached])),
        displayLimited: this.state.displayLimited || merged.truncated || observations.length + merged.removals.length > room });
    }, error => {
      this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1, streams: this.state.streams.map((s, i) => {
        if (i !== index) return s;
        const failures = Math.min((s.expiryFailures ?? 0) + 1, 6);
        return { ...s, state: 'unavailable', missing: [error], expiryFailures: failures,
          retryAt: Date.now() + Math.min(120000, 5000 * 2 ** (failures - 1)) };
      }), ...nextSchedule });
    }, { kind: 'pm', stream: stream.stream });
  }
  restartTraversal(streamKey?: string): void {
    if (this.disposed || this.inFlight || this.state.view.kind !== 'view' || this.state.view.refresh !== 'idle') return;
    const affected = this.state.streams.filter(s => !streamKey || metadataStreamKey(s.stream) === streamKey);
    this.publish({ ...this.state,
      ...(streamKey ? {} : {
        localActive: { ...this.state.localActive, state: 'ready', keys: [], traversal: { mode: 'snapshot', after_revision: 0, cursor: null } },
        local: { ...this.state.local, observations: this.state.local.observations.map(o => ({ ...o, freshness: 'stale' })), state: 'ready', traversal: { mode: 'snapshot', after_revision: 0, cursor: null } },
      }),
      streams: this.state.streams.map(s => affected.includes(s) ? { ...initialMetadataStream(s.stream), initialized: s.initialized } : s),
      observations: this.state.observations.map(o => affected.some(s => this.pmAffected(o, s.stream)) ? { ...o, freshness: 'stale' } : o) });
  }
  /** Scheduling is opt-in at the shared owner, never inside useJobMetadata. Overlap skips. */
  startTicks(intervalMs = 5000): void {
    if (this.disposed || !Number.isSafeInteger(intervalMs) || intervalMs < 1000 || intervalMs > 2147483647) throw new MetadataError('invalid_request');
    this.stopTicks();
    this.timer = setInterval(() => { if (!document.hidden) void this.ownerTick(); }, intervalMs);
  }
  private hasInitialWork(): boolean {
    if (this.state.startupStopped) return false;
    const view = this.state.view;
    if (view.kind === 'target') return true;
    if (view.kind !== 'view') return false;
    if (view.view.local?.available && view.view.local.lanes?.includes('active') && !this.state.localActive.initialized) return true;
    if (view.view.refreshing || view.refresh !== 'idle') return false;
    if (view.view.missing.includes('sources_not_refreshed') && this.sourceCapture?.key !== this.captureKey(view.view)) return true;
    const primary = new Set(view.view.sources.filter(s => !s.cross_project).map(s => s.state_id));
    return this.state.streams.some(s => primary.has(s.stream.store.state_id) && !s.initialized) || this.localHistoryUnread()
      || this.unreadHeaders().length > 0;
  }
  /** Jobs whose numbers were never asked for: the tracker opens with them, it does not wait for a header turn. */
  private unreadHeaders(): MetadataSelection[] {
    return this.state.observations.filter(o => {
      const key = metadataSelectionKey(o.row.selection);
      return o.freshness === 'observed' && !this.state.headers[key] && !this.state.headerReads[key];
    }).slice(0, 8).map(o => o.row.selection);
  }
  /** Native jobs reach history once they finish and the idle cadence never pages it,
   * so startup reads its first page or a rebuilt tracker drops finished local work. */
  private localHistoryUnread(): boolean {
    const view = this.state.view;
    return view.kind === 'view' && Boolean(view.view.local?.available) && this.state.local.observedAt === null
      && !['expired', 'unavailable'].includes(this.state.local.state);
  }
  /** Owner-only startup: one page per known primary stream, never continuation pages.
   * Two primary sources x six statuses + two histories + native active and history + view/capture <= 19 turns.
   * Admissions are serial; skipped/failed work never queues a continuation.
   */
  async ownerTick(): Promise<void> {
    const generation = this.scheduleGeneration, epoch = this.state.epoch;
    for (let remaining = 19; remaining > 0; remaining--) {
      if (this.disposed || document.hidden || generation !== this.scheduleGeneration || epoch !== this.state.epoch) return;
      const startup = this.hasInitialWork();
      const result = await this.tick(startup, { liveOnly: !startup });
      if (generation !== this.scheduleGeneration || epoch !== this.state.epoch || this.disposed) return;
      if (result === 'failed') return;
      if (result !== 'applied' || !this.hasInitialWork()) break;
    }
    // The details that the tracker shows are here before it opens. An open tracker does not start them.
    for (let remaining = 8; remaining > 0; remaining--) {
      if (this.disposed || document.hidden || generation !== this.scheduleGeneration || epoch !== this.state.epoch) return;
      if (await this.hydrateListedDetails() !== 'applied') return;
    }
  }
  tick(initial = false, opts?: { liveOnly?: boolean }): Promise<MetadataActionResult> {
    if (document.hidden) return Promise.resolve('skipped');
    const view = this.state.view;
    if (view.kind === 'target') return this.readView(true);
    if (view.kind !== 'view' || this.inFlight) return Promise.resolve('skipped');
    if (view.view.refreshing || view.refresh === 'ambiguous') {
      if (initial && view.view.local?.available && view.view.local.lanes?.includes('active') && !this.state.localActive.initialized) return this.advanceLocal('active');
      // Reconcile on the existing cadence while reserving native observation turns.
      const turn = this.reconciliationTurn++;
      if (view.view.local?.available && turn % 2 === 1)
        return this.advanceLocal(turn % 4 === 1 && view.view.local.lanes?.includes('active') ? 'active' : (opts?.liveOnly ? 'active' : 'history'));
      return this.readView(true);
    }
    if (view.view.missing.includes('sources_not_refreshed') && this.sourceCapture?.key !== this.captureKey(view.view))
      return this.refreshView();
    const late = this.state.streams.filter(st => st.state === 'unavailable' && st.missing.includes('sources_not_refreshed'))
      .map(st => st.stream.store.state_id);
    if (late.length) {
      const key = JSON.stringify([view.context.repo, view.context.session_id, [...new Set(late)].sort()]);
      if (this.lateSourcesRefreshed !== key) {
        this.lateSourcesRefreshed = key;
        return this.refreshView();
      }
    }
    return this.advance(initial, opts);
  }
  private advanceLocal(lane: LocalLane = 'history'): Promise<MetadataActionResult> {
    const v = this.state.view;
    if (v.kind !== 'view' || !v.view.local?.available) return Promise.resolve('skipped');
    const incarnation = v.view.local.incarnation;
    const before = lane === 'active' ? this.state.localActive : this.state.local;
    const traversalBefore: Traversal = before.state === 'expired'
      ? { mode: 'snapshot', after_revision: 0, cursor: null } : before.traversal;
    return this.run(async epoch => {
      if (lane === 'active') this.publish({ ...this.state, localActive: { ...this.state.localActive, initialized: true } });
      const response = await this.client.localList(v.context, incarnation, traversalBefore, lane);
      if (!this.current(epoch)) return;
      const now = Date.now(), rows = new Map(this.state.local.observations.map(o => [localKey(o.row.local_ref), o]));
      const snapshotRevisions = lane === 'active' && traversalBefore.mode === 'snapshot' && !traversalBefore.cursor
        ? Object.fromEntries(this.state.local.observations.map(o => [localKey(o.row.local_ref), o.row.revision])) : this.state.localActive.snapshotRevisions;
      const activeKeys = new Set(lane === 'active' && traversalBefore.mode === 'snapshot' && !traversalBefore.cursor ? [] : this.state.localActive.keys);
      for (const row of response.rows) {
        const key = localKey(row.local_ref), old = rows.get(key);
        if (old && old.row.revision > row.revision) continue;
        if (lane === 'active') { if (row.deleted) activeKeys.delete(key); else activeKeys.add(key); }
        if (lane === 'active' && row.deleted) {
          if (old && nativeActiveStatuses.includes(old.row.lifecycle)) rows.set(key, { ...old, activeRemovalRevision: row.revision, freshness: 'stale' });
          continue;
        }
        // Active removal and its terminal history row share the native revision.
        if (old?.activeRemovalRevision !== undefined && !row.deleted
          && (row.revision < old.activeRemovalRevision
            || row.revision === old.activeRemovalRevision && nativeActiveStatuses.includes(row.lifecycle))) continue;
        rows.delete(key);
        if (!row.deleted) rows.set(key, { row, freshness: 'observed', observedAt: now });
      }
      const unavailable = response.page.outcome === 'expired' || response.page.outcome === 'unavailable';
      if (lane === 'active' && traversalBefore.mode === 'snapshot' && response.page.outcome === 'complete') {
        for (const [key, observation] of rows) {
          if (!activeKeys.has(key) && snapshotRevisions[key] !== undefined && observation.row.revision <= snapshotRevisions[key] && nativeActiveStatuses.includes(observation.row.lifecycle))
            rows.set(key, { ...observation, activeRemovalRevision: observation.row.revision, freshness: 'stale' });
        }
      }
      const all = [...rows.values()].sort((a, b) => Number(activeKeys.has(localKey(a.row.local_ref))) - Number(activeKeys.has(localKey(b.row.local_ref))));
      const observations = all.slice(-100).map(o => unavailable && (lane === 'active' ? nativeActiveStatuses.includes(o.row.lifecycle) : !activeKeys.has(localKey(o.row.local_ref))) ? { ...o, freshness: 'stale' } satisfies LocalObservation : o);
      const traversal: Traversal = response.page.outcome === 'complete'
        ? { mode: 'changes', after_revision: response.page.checkpoint, cursor: null }
        : response.page.outcome === 'partial' ? { ...traversalBefore, cursor: response.page.next_cursor } : traversalBefore;
      const room = 200 - observations.length;
      const pmObservations = this.state.observations.slice(Math.max(0, this.state.observations.length - room));
      const pmRemovals = this.state.removals.slice(Math.max(0, this.state.removals.length - (room - pmObservations.length)));
      this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1, removals: pmRemovals,
        observations: pmObservations,
        displayLimited: this.state.displayLimited || all.length > 100 || this.state.observations.length + observations.length > 200,
        localActive: lane === 'active' ? { initialized: true, snapshotRevisions: Object.fromEntries(Object.entries(snapshotRevisions).filter(([key]) => observations.some(o => localKey(o.row.local_ref) === key))), keys: [...activeKeys].filter(key => observations.some(o => localKey(o.row.local_ref) === key)), state: response.page.outcome, missing: response.missing, traversal, observedAt: now } : this.state.localActive,
        local: lane === 'history' ? { observations, state: response.page.outcome, missing: response.missing, traversal, observedAt: now } : { ...this.state.local, observations } });
    }, error => this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1,
      ...(lane === 'active' ? { localActive: { ...this.state.localActive, state: 'unavailable', missing: [error] } } : { local: { ...this.state.local, state: 'unavailable', missing: [error] } }) }), { kind: 'local', lane });
  }
  setPendingSelections(pm: MetadataSelection[], native: LocalRef[]): void {
    const view = this.state.view;
    if (view.kind !== 'view' || pm.length + native.length > 8) return;
    const selections = pm.map(s => this.captureSelection(s));
    const followed = native.filter(s => s.incarnation === view.view.local?.incarnation).map(s => ({ ...s }));
    if (JSON.stringify(selections) === JSON.stringify(this.state.pins.map(p => p.selection))
      && JSON.stringify(followed) === JSON.stringify(this.state.followedLocal)) return;
    const old = new Map(this.state.pins.map(p => [metadataSelectionKey(p.selection), p]));
    this.publish({ ...this.state, epoch: this.state.epoch + 1,
      pins: selections.map(selection => old.get(metadataSelectionKey(selection)) ?? { selection, observation: null, result: null }),
      followedLocal: followed, followedCursors: Object.fromEntries(followed.map(r => [localKey(r), this.state.followedCursors[localKey(r)] ?? null])), nextFollowed: 0, actionPage: null });
  }
  followLocal(selections: LocalRef[]): void {
    const view = this.state.view;
    const captured = selections.slice(0, 8 - this.state.pins.length).filter(s => view.kind === 'view' && s.incarnation === view.view.local?.incarnation).map(s => ({ ...s }));
    if (JSON.stringify(captured) === JSON.stringify(this.state.followedLocal)) return;
    this.publish({ ...this.state, epoch: this.state.epoch + 1, followedLocal: captured, followedCursors: Object.fromEntries(captured.map(r => [localKey(r), this.state.followedCursors[localKey(r)] ?? null])), nextFollowed: 0, actionPage: null });
  }
  private advanceFollowedLocal(): Promise<MetadataActionResult> {
    const view = this.state.view, selected = this.state.followedLocal[this.state.nextFollowed % this.state.followedLocal.length];
    if (view.kind !== 'view' || !selected) return Promise.resolve('skipped');
    return this.run(async epoch => {
      const observation = await this.client.localDetail(view.context, selected, 'actions', this.state.followedCursors[localKey(selected)] ?? null);
      if (this.current(epoch)) this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1,
        followedCursors: { ...this.state.followedCursors, [localKey(selected)]: observation.page.outcome === 'partial' ? observation.page.next_cursor : null },
        nextFollowed: (this.state.nextFollowed + 1) % this.state.followedLocal.length, actionPage: { selection: selected, observation } });
    }, () => this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1,
      nextFollowed: (this.state.nextFollowed + 1) % this.state.followedLocal.length }));
  }
  selectLocalIfCurrent(selection: LocalRef, lane: LocalDetail['lane'] = 'actions'): boolean {
    const view = this.state.view;
    if (view.kind !== 'view' || selection.incarnation !== view.view.local?.incarnation) return false;
    this.selectLocal(selection, lane);
    return true;
  }
  selectLocal(selection: LocalRef | null, lane: LocalDetail['lane'] = 'actions'): void {
    const view = this.state.view;
    if (selection && (view.kind !== 'view' || selection.incarnation !== view.view.local?.incarnation)) throw new MetadataError('invalid_request');
    const previous = this.state.localDetail;
    const retained = selection && previous && localKey(selection) === localKey(previous.selection) ? previous : null;
    this.publish({ ...this.state, epoch: this.state.epoch + 1, detail: { kind: 'none' }, localDetail: selection ? {
      tasks: retained?.tasks, routing: retained?.routing, selection: { ...selection }, lane, observation: retained?.observation ?? null, error: null,
      summaryFreshness: retained?.summaryFreshness ?? 'stale', laneFreshness: 'stale',
    } : null });
  }
  readLocalDetail(next = false): Promise<MetadataActionResult> {
    const view = this.state.view, detail = this.state.localDetail;
    if (view.kind !== 'view' || view.refresh !== 'idle' || !detail) return Promise.resolve('skipped');
    const cursor = next ? detail.observation?.page.next_cursor : null;
    if (next && (!cursor || detail.laneFreshness !== 'observed')) return Promise.resolve('skipped');
    return this.run(async epoch => {
      const observation = await this.client.localDetail(view.context, detail.selection, detail.lane, cursor ?? null, true);
      if (!this.current(epoch)) return;
      const listed = this.state.local.observations.find(o => localKey(o.row.local_ref) === localKey(detail.selection));
      const revision = Math.max(detail.observation?.summary?.revision ?? 0, listed?.row.revision ?? 0);
      const summaryFresh = observation.page.outcome !== 'expired' && observation.summary !== undefined
        && observation.summary.revision >= revision;
      const laneFresh = summaryFresh && (observation.page.outcome === 'complete' || observation.page.outcome === 'partial');
      const retained = detail.observation;
      let routing = detail.routing;
      if (laneFresh && observation.lane === 'routing') {
        const previous = next && routing?.page.revision === observation.page.revision ? routing : null;
        const rows = [...(previous?.rows ?? []), ...observation.rows];
        const limited = rows.length > 200 || previous?.missing.includes('frontend_routing_limit');
        routing = { ...observation, rows: rows.slice(-200), missing: [...observation.missing, ...(limited ? ['frontend_routing_limit'] : [])] };
      }
      this.publish({ ...this.state, localDetail: { ...detail, routing, tasks: laneFresh && observation.lane === 'tasks' ? observation : detail.tasks,
        observation: !summaryFresh ? retained : !laneFresh && retained && (retained.page.outcome === 'complete' || retained.page.outcome === 'partial')
          ? { ...retained, summary: observation.summary, selected_context: observation.selected_context }
          : observation,
        summaryFreshness: summaryFresh ? 'observed' : 'stale',
        laneFreshness: laneFresh ? 'observed' : 'stale',
        error: laneFresh ? null : 'unavailable' } });
    }, error => this.publish({ ...this.state, localDetail: { ...detail, error, summaryFreshness: 'stale', laneFreshness: 'stale' } }));
  }

  stopTicks(): void { this.scheduleGeneration++; if (this.timer !== null) clearInterval(this.timer); this.timer = null; }
  private captureSelection(s: MetadataSelection): MetadataSelection {
    const v = this.state.view;
    if (v.kind !== 'view') throw new MetadataError('invalid_request');
    const selected = parseMetadataSelection(s, v.context);
    if (!v.view.sources.some(source => source.source === selected.source && source.state_id === selected.job_ref.state_id
      && (!source.cross_project || v.context.scope !== 'repo'))) throw new MetadataError('invalid_request');
    return selected;
  }
  /** Prefetch must not throw: a local alias can point at a canonical the current view cannot select. */
  private tryCaptureSelection(s: MetadataSelection): MetadataSelection | null {
    try { return this.captureSelection(s); }
    catch (error) {
      if (error instanceof MetadataError) return null;
      throw error;
    }
  }
  setPins(selections: MetadataSelection[]): void {
    if (this.disposed) return;
    if (selections.length + this.state.followedLocal.length > 8) throw new MetadataError('invalid_request');
    const captured = selections.map(s => this.captureSelection(s));
    if (new Set(captured.map(metadataSelectionKey)).size !== captured.length) throw new MetadataError('invalid_request');
    const old = new Map(this.state.pins.map(p => [metadataSelectionKey(p.selection), p]));
    this.publish({ ...this.state, pins: captured.map(s => old.get(metadataSelectionKey(s)) ?? { selection: s, observation: null, result: null }) });
    // Captured pin set is compared at response time, including set ABA via epoch.
    this.publish({ ...this.state, epoch: this.state.epoch + 1 });
  }
  refreshPins(scheduled = false): Promise<MetadataActionResult> {
    const view = this.state.view;
    if (view.kind !== 'view' || view.refresh !== 'idle' || !this.state.pins.length) return Promise.resolve('skipped');
    const selected = this.state.pins.map(p => p.selection);
    return this.run(async epoch => {
      const response = await this.client.pins(view.context, selected);
      if (!this.current(epoch)) return;
      const results = new Map(response.results.map(r => [metadataSelectionKey(r.selection), r.result]));
      this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + (scheduled ? 1 : 0), pins: this.state.pins.map(p => {
        const result = results.get(metadataSelectionKey(p.selection));
        if (!result) return { ...p, observation: p.observation && { ...p.observation, freshness: 'stale' } };
        if (result.kind === 'present' && (!p.observation || result.row.revision >= p.observation.row.revision))
          return { ...p, result, observation: { row: result.row, freshness: 'observed' } };
        return { ...p, result, observation: p.observation && { ...p.observation, freshness: 'stale' } };
      }) });
    }, () => { if (scheduled) this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1 }); });
  }
  private headerBatch(force = false): MetadataSelection[] {
    const rows = this.state.observations.filter(o => o.freshness === 'observed');
    if (!rows.length) return [];
    const ordered = [...rows.slice(this.state.nextHeader % rows.length), ...rows.slice(0, this.state.nextHeader % rows.length)];
    return ordered.filter(o => {
      const cached = this.state.headers[metadataSelectionKey(o.row.selection)];
      return (force || (this.state.headerReads[metadataSelectionKey(o.row.selection)]?.retryAt ?? 0) <= Date.now())
        && (!cached || cached.observation.freshness === 'stale' || Date.now() - cached.refreshedAt >= 15000
          || (force && !cached.observation.row.header?.workers_complete));
    }).slice(0, 8).map(o => o.row.selection);
  }
  /** Bounded header lane; discovery and native history keep independent reserved slots. */
  refreshHeaders(scheduled = false, unread: MetadataSelection[] = []): Promise<MetadataActionResult> {
    const view = this.state.view;
    let selected = unread.length ? unread : this.headerBatch();
    if (!scheduled && !selected.length) selected = this.headerBatch(true);
    if (view.kind !== 'view' || view.refresh !== 'idle' || !selected.length) return Promise.resolve('skipped');
    return this.run(async epoch => {
      let response;
      try { response = await this.client.pins(view.context, selected); }
      catch (error) {
        if (code(error) === 'endpoint_changed' || code(error) === 'view_changed') throw error;
        if (!this.current(epoch)) return;
        const keys = new Set(selected.map(metadataSelectionKey));
        this.publish({ ...this.state, headerError: code(error), headerReads: this.headerReadResults(selected, true), nextHeader: this.state.nextHeader + selected.length,
          advanceNumber: this.state.advanceNumber + Number(scheduled), headers: Object.fromEntries(Object.entries(this.state.headers).map(([key, value]) => [key, keys.has(key) ? { ...value, refreshedAt: Date.now(), observation: { ...value.observation, freshness: 'stale' } } : value])) });
        return;
      }
      if (!this.current(epoch)) return;
      const headers = { ...this.state.headers };
      for (const { selection, result } of response.results) {
        const key = metadataSelectionKey(selection);
        // A row can come back without its header when that read was skipped (deadline,
        // a locked store read); keep the last header rather than blanking the counts.
        const previous = headers[key]?.observation.row.header;
        if (result.kind === 'present' && result.row.revision >= (headers[key]?.observation.row.revision ?? 0))
          headers[key] = { observation: { row: result.row.header || !previous ? result.row : { ...result.row, header: previous }, freshness: 'observed' }, refreshedAt: Date.now() };
        else if (headers[key]) headers[key] = { ...headers[key], observation: { ...headers[key].observation, freshness: 'stale' } };
      }
      this.publish({ ...this.state, headers, headerReads: { ...this.headerReadResults(selected, true), ...Object.fromEntries(response.results.map(({ selection, result }) => {
        const key = metadataSelectionKey(selection);
        return [key, this.headerReadResults([selection], result.kind !== 'present' || !result.row.header?.workers_complete)[key]];
      })) }, headerError: response.results.some(r => r.result.kind !== 'present') ? 'unavailable' : null, nextHeader: this.state.nextHeader + selected.length, advanceNumber: this.state.advanceNumber + Number(scheduled) });
    }, () => this.publish({ ...this.state, nextHeader: this.state.nextHeader + selected.length, advanceNumber: this.state.advanceNumber + Number(scheduled) }));
  }
  private headerReadResults(selections: MetadataSelection[], failed: boolean): JobMetadataState['headerReads'] {
    const reads = { ...this.state.headerReads };
    for (const selection of selections) {
      const key = metadataSelectionKey(selection), failures = failed ? Math.min(6, (reads[key]?.failures ?? 0) + 1) : 0;
      reads[key] = { failures, retryAt: Date.now() + (failed ? Math.min(120000, 5000 * 2 ** (failures - 1)) : 15000) };
    }
    return reads;
  }
  private detailHydrateBatch({ retryErrors = false, includePM = false }: DetailRefreshOptions = {}): MetadataSelection[] {
    const view = this.state.view;
    if (view.kind !== 'view' || view.refresh !== 'idle') return [];
    const repo = view.context.repo;
    const seen = new Set<string>();
    const out: MetadataSelection[] = [];
    const consider = (selection: MetadataSelection, listedRevision = 0, live = false) => {
      const captured = this.tryCaptureSelection(selection);
      if (!captured) return;
      const key = metadataSelectionKey(captured);
      if (seen.has(key)) return;
      seen.add(key);
      selection = captured;
      const cached = this.state.detailCache[key];
      if (cached?.error) {
        if (retryErrors) out.push(selection);
        return;
      }
      if (!cached || !cached.observation) {
        out.push(selection);
        return;
      }
      // A stale roster that is still shown re-reads on the live cadence. Its
      // hydrate effect re-runs on every publish, so without this gate an
      // incomplete read looped back-to-back.
      if (cached.freshness === 'stale') {
        if (Date.now() - (cached.refreshedAt ?? 0) >= DETAIL_REFRESH_MS) out.push(selection);
        return;
      }
      const hydrated = Math.max(cached.observation.tasks.page.revision, cached.observation.artifacts.page.revision);
      if (listedRevision > hydrated || (live && cached.observation.lifecycle !== null
        && pmActiveStatuses.some(status => status === cached.observation?.lifecycle)
        && Date.now() - (cached.refreshedAt ?? 0) >= DETAIL_REFRESH_MS)) out.push(selection);
    };
    for (const { selection, live } of this.wanted.values()) consider(selection, 0, live);
    // The newest swarms only: more than the cache holds would push each other out and read again without end.
    const live = (row: { lifecycle: string }) => Number(nativeActiveStatuses.includes(row.lifecycle));
    const aliases = this.state.local.observations.filter(o => o.row.canonical)
      .sort((a, b) => live(b.row) - live(a.row) || (b.row.created_at ?? 0) - (a.row.created_at ?? 0)).slice(0, DETAIL_CACHE_MAX / 2);
    for (const observation of aliases) {
      const canonical = observation.row.canonical;
      if (!canonical) continue;
      const selection = canonicalExpertSelection(canonical, repo);
      const listed = this.state.observations.find(row => metadataSelectionKey(row.row.selection) === metadataSelectionKey(selection));
      consider(selection, listed?.row.revision ?? 0, nativeActiveStatuses.includes(observation.row.lifecycle));
    }
    for (const observation of includePM ? [...this.state.observations, ...this.state.pins.flatMap(pin => pin.observation ? [pin.observation] : [])] : []) {
      if (observation.freshness !== 'observed' || observation.row.ownership.session_id !== view.context.session_id
        || view.view.sources.some(source => source.state_id === observation.row.selection.job_ref.state_id && source.cross_project)
        || !pmActiveStatuses.some(status => status === observation.row.lifecycle)) continue;
      consider(observation.row.selection, observation.row.revision, true);
    }
    return out.sort((a, b) => (this.state.detailCache[metadataSelectionKey(a)]?.refreshedAt ?? -Infinity)
      - (this.state.detailCache[metadataSelectionKey(b)]?.refreshedAt ?? -Infinity)).slice(0, 8);
  }
  /**
   * Keep a job's detail in detailCache for a view outside the Jobs pane. The
   * scheduler's detail slot reads it (never beside another read); a live job
   * reads again on the detail cadence. Returns the release.
   */
  wantDetail(selection: MetadataSelection, live: boolean): () => void {
    const key = metadataSelectionKey(selection);
    const entry = { selection, live };
    this.wanted.set(key, entry);
    return () => { if (this.wanted.get(key) === entry) this.wanted.delete(key); };
  }
  /** Prefetch PM detail for local aliases so titles/quality do not wait on a click. */
  async hydrateListedDetails(options: DetailRefreshOptions = {}): Promise<MetadataActionResult> {
    const batch = this.detailHydrateBatch(options);
    if (!batch.length) return Promise.resolve('skipped');
    const epoch = this.state.epoch;
    const result = await this.hydrateDetail(batch[0], { prefetch: true });
    if (options.retryErrors && this.current(epoch) && result !== 'skipped')
      this.publish({ ...this.state, advanceNumber: this.state.advanceNumber + 1 });
    return result;
  }
  select(selection: MetadataSelection | null): void {
    if (this.disposed) return;
    const captured = selection === null ? null : this.captureSelection(selection);
    // A-B-A selection changes invalidate all in-flight work, not just string-key comparisons.
    this.publish({ ...this.state, epoch: this.state.epoch + 1, localDetail: null, detail: captured === null ? { kind: 'none' }
      : this.state.detailCache[metadataSelectionKey(captured)] ?? { kind: 'selected', selection: captured, observation: null, freshness: 'stale',
        cursors: { task_cursor: null, artifact_cursor: null }, error: null } });
  }
  /** Read a PM job's detail into detailCache without taking over the current selection.
   *  Fenced by context, not by selection epoch, so a local inspection opened mid-read keeps
   *  its lane while the canonical roster still lands. */
  hydrateDetail(selection: MetadataSelection, opts?: { prefetch?: boolean }): Promise<MetadataActionResult> {
    const view = this.state.view;
    if (view.kind !== 'view' || view.refresh !== 'idle') return Promise.resolve('skipped');
    const prefetch = Boolean(opts?.prefetch);
    const captured = prefetch ? this.tryCaptureSelection(selection) : this.captureSelection(selection);
    if (!captured) return Promise.resolve('skipped');
    const key = metadataSelectionKey(captured);
    const contextEpoch = this.state.contextEpoch;
    const cursors: DetailCursors = { task_cursor: null, artifact_cursor: null };
    return this.run(async () => {
      const response = await this.client.detail(view.context, captured, cursors);
      if (this.disposed || this.state.contextEpoch !== contextEpoch || this.state.view.kind !== 'view') return;
      const floor = Math.max(0, ...this.state.observations.filter(o => metadataSelectionKey(o.row.selection) === key).map(o => o.row.revision));
      const incomplete = response.lifecycle === null || response.tasks.page.revision < floor || response.artifacts.page.revision < floor
        || [response.tasks.page.outcome, response.artifacts.page.outcome].some(o => o === 'unavailable' || o === 'cursor_expired');
      // A transient unavailable read (store lock, lane skew) keeps the last hydrated roster
      // visibly stale rather than blanking the card; the next tick re-hydrates.
      const previous = this.state.detailCache[key]?.observation;
      const entry: DetailState = incomplete && previous
        ? { kind: 'selected', selection: captured, refreshedAt: Date.now(), observation: previous, cursors, freshness: 'stale', error: null }
        : { kind: 'selected', selection: captured, refreshedAt: Date.now(), observation: carryExpert(response, previous), cursors,
          freshness: incomplete ? 'stale' : 'observed', error: incomplete ? 'unavailable' : null };
      const current = this.state.detail;
      const retained = Object.entries(this.state.detailCache).filter(([cached]) => cached !== key).slice(1 - DETAIL_CACHE_MAX);
      this.publish({ ...this.state,
        selectedRefreshedAt: prefetch ? this.state.selectedRefreshedAt : Date.now(),
        detail: current.kind === 'selected' && metadataSelectionKey(current.selection) === key ? entry : current,
        detailCache: Object.fromEntries([...retained, [key, entry]]) });
    }, undefined, { kind: 'detail', key, selection: captured });
  }
  /** Refresh starts both lanes; advance carries the other lane's independent cursor unchanged. */
  readDetail(advance: 'refresh' | 'tasks' | 'artifacts' | HistoryLaneName = 'refresh', scheduled = false): Promise<MetadataActionResult> {
    const view = this.state.view, detail = this.state.detail;
    if (view.kind !== 'view' || view.refresh !== 'idle' || detail.kind !== 'selected') return Promise.resolve('skipped');
    let cursors = detail.cursors;
    if (advance === 'refresh') cursors = { task_cursor: null, artifact_cursor: null };
    else {
      const lane = advance === 'tasks' || advance === 'artifacts' ? detail.observation?.[advance]
        : detail.observation && detail.observation.history.kind !== 'unavailable' ? detail.observation.history[advance] : null;
      if (!lane || lane.page.outcome !== 'partial' || detail.error !== null || detail.freshness !== 'observed') return Promise.resolve('skipped');
      cursors = advance === 'tasks' ? { ...cursors, task_cursor: lane.page.next_cursor }
        : advance === 'artifacts' ? { ...cursors, artifact_cursor: lane.page.next_cursor }
          : { ...cursors, [historyCursors[advance]]: lane.page.next_cursor };
    }
    const captured = cursors;
    return this.run(async epoch => {
      const response = await this.client.detail(view.context, detail.selection, captured);
      if (!this.current(epoch)) return;
      const selectedHistoryUnavailable = advance !== 'refresh' && advance !== 'tasks' && advance !== 'artifacts'
        && (response.history.kind === 'unavailable' || !['complete', 'partial'].includes(response.history[advance].page.outcome));
      const revisionFloor = Math.max(detail.observation?.tasks.page.revision ?? 0, ...this.state.observations.filter(o => metadataSelectionKey(o.row.selection) === metadataSelectionKey(detail.selection)).map(o => o.row.revision));
      const incomplete = response.lifecycle === null || response.tasks.page.revision < revisionFloor || response.artifacts.page.revision < revisionFloor || selectedHistoryUnavailable || [response.tasks.page.outcome, response.artifacts.page.outcome].some(o => o === 'unavailable' || o === 'cursor_expired');
      // An unavailable selected lookup retains the last observation visibly stale.
      const observation = incomplete && detail.observation ? detail.observation : carryExpert(response, detail.observation);
      this.publish({ ...this.state, selectedRefreshedAt: Date.now(), advanceNumber: this.state.advanceNumber + Number(scheduled), detail: { ...detail, observation, cursors: incomplete ? detail.cursors : captured,
        freshness: incomplete ? 'stale' : 'observed', error: incomplete ? 'unavailable' : null, presentationRetained: false } });
    }, () => { if (scheduled) this.publish({ ...this.state, selectedRefreshedAt: Date.now(), advanceNumber: this.state.advanceNumber + 1 }); },
    { kind: 'detail', key: metadataSelectionKey(detail.selection) });
  }
}

/** Pass the same store to every consumer. Subscription performs no network work. */
export function useJobMetadata(store: JobMetadataStore): JobMetadataState {
  return useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
}
