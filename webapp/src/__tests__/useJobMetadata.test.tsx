import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { JobMetadataClient } from '../lib/jobMetadata';
import { metadataActivity, metadataJobs, metadataViewSessionId } from '../lib/jobMetadataContext';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { context, detail, handshake, list, response, selection, summary, view } from './jobMetadata.fixtures';

let store: JobMetadataStore;
let request: ReturnType<typeof vi.fn<(path: string, init?: RequestInit) => Promise<Response>>>;
function pending<T>() { let resolve: (value: T) => void = () => { throw new Error('not initialized'); }; const promise = new Promise<T>(r => { resolve = r; }); return { promise, resolve }; }
async function open() { store.setTarget(context); expect(await store.readView()).toBe('applied'); }
beforeEach(() => {
  Reflect.deleteProperty(window, 'harnessIPC');
  request = vi.fn(async (path: string) => path === '/api/endpoint' ? response(handshake) : path.endsWith('/view') ? response(view()) : response(list()));
  vi.stubGlobal('fetch', request);
  store = new JobMetadataStore(new JobMetadataClient(1000));
});
afterEach(() => { store.dispose(); vi.useRealTimers(); vi.unstubAllGlobals(); });

it('restores the last observation page when hopping back to a visited session', async () => {
  await open();
  await store.advance();
  const first = store.getSnapshot().observations;
  expect(first.length).toBeGreaterThan(0);
  store.setTarget({ ...context, session_id: 'other-session' });
  expect(store.getSnapshot().observations).toEqual([]);
  expect(store.getSnapshot().view.kind).toBe('target');
  store.setTarget(context);
  expect(store.getSnapshot().observations).toEqual(first);
  expect(store.getSnapshot().view.kind).toBe('target');
  expect(store.getSnapshot().startupStopped).toBe(true);
  expect(metadataJobs(store.getSnapshot()).map(job => job.id)).toEqual(first.map(o => o.row.selection.job_ref.job_id));
  expect(metadataViewSessionId(store.getSnapshot())).toBe(context.session_id);
});
it.each(['same', 'repo', 'session', 'event'])('discards pending A-B-A result for %s context changes', async change => {
  await open();
  const wait = pending<Response>(); request.mockReturnValue(wait.promise);
  const first = store.advance();
  if (change === 'event') {
    const unsubscribe = store.subscribe(() => {});
    window.dispatchEvent(new Event('harness-session-changed'));
    window.dispatchEvent(new Event('harness-session-changed'));
    unsubscribe();
  } else {
    store.setTarget(change === 'repo' ? { ...context, repo: '/B' } : change === 'session' ? { ...context, session_id: 'B' } : context);
    store.setTarget(context);
  }
  wait.resolve(response(list()));
  expect(await first).toBe('discarded'); expect(store.getSnapshot().observations).toEqual([]);
});
it('ownerTick keeps discovering after one invalid metadata page', async () => {
  await open();
  let lists = 0;
  request.mockImplementation(async (path: string) => {
    if (path === '/api/endpoint') return response(handshake);
    if (String(path).endsWith('/view')) return response(view());
    lists += 1;
    if (lists === 1) return response({ ...list(), context: { ...context, view_generation: 'foreign' } });
    return response(list());
  });
  await store.ownerTick();
  expect(store.getSnapshot().startupStopped).toBe(false);
  await store.ownerTick();
  expect(store.getSnapshot().startupStopped).toBe(false);
  expect(store.getSnapshot().observations.length).toBeGreaterThan(0);
});
it('scheduler skips overlap, and expired streams never hot-spin', async () => {
  await open(); vi.useFakeTimers();
  const wait = pending<Response>(); request.mockReturnValue(wait.promise);
  store.startTicks(1000);
  await vi.advanceTimersByTimeAsync(1000);
  const before = request.mock.calls.length;
  wait.resolve(response({ ...list([]), page: { outcome: 'cursor_expired', revision: 99, checkpoint: 0, scanned: 0, next_cursor: null } }));
  request.mockImplementation(async () => response({ ...list([]), page: { outcome: 'cursor_expired', revision: 99, checkpoint: 0, scanned: 0, next_cursor: null } }));
  await vi.advanceTimersByTimeAsync(100000);
  expect(request.mock.calls.length - before).toBeGreaterThanOrEqual(6);
  expect(request.mock.calls.length - before).toBeLessThanOrEqual(35);
  const idleStates = store.getSnapshot().streams.map(s => s.state);
  expect(idleStates.filter(state => state === 'cursor_expired').length).toBeGreaterThanOrEqual(6);
  expect(idleStates.filter(state => state === 'cursor_expired').length).toBeLessThanOrEqual(7);
  const afterBackoff = request.mock.calls.length;
  for (let i = 0; i < 20; i++) await store.advance();
  expect(request.mock.calls.length).toBeGreaterThan(afterBackoff);
  const afterHistory = request.mock.calls.length;
  for (let i = 0; i < 20; i++) await store.advance();
  expect(request).toHaveBeenCalledTimes(afterHistory);
  store.restartTraversal();
  request.mockResolvedValue(response(list()));
  await vi.advanceTimersByTimeAsync(1000);
  expect(request.mock.calls.length).toBeGreaterThan(afterHistory);
  expect(request.mock.calls.length).toBeLessThanOrEqual(afterHistory + 2);
});
it('ambiguous refresh blocks replay until explicit GET reconciliation, without rediscovery', async () => {
  await open(); request.mockRejectedValue(new Error('connection lost after POST'));
  expect(await store.refreshView()).toBe('failed');
  const before = request.mock.calls.length;
  expect(store.getSnapshot().view).toMatchObject({ refresh: 'ambiguous' });
  expect(await store.refreshView()).toBe('skipped'); expect(await store.advance()).toBe('skipped');
  expect(request).toHaveBeenCalledTimes(before);
  request.mockResolvedValue(response(view('generation-3')));
  expect(await store.readView()).toBe('applied');
  expect(request).toHaveBeenCalledTimes(before + 1); expect(request.mock.calls.at(-1)?.[0]).toBe('/api/jobs/metadata/view');
});
it('unavailable pages keep bounded last-known observations visibly stale', async () => {
  await open(); await store.advance();
  request.mockResolvedValue(response({ ...list([]), mode: 'changes', page: { outcome: 'unavailable', revision: 0, scanned: 0, checkpoint: 10000, next_cursor: null } }));
  await store.advance(); await store.advance();
  expect(store.getSnapshot().observations).toHaveLength(1); expect(store.getSnapshot().observations[0].freshness).toBe('stale');
  expect(store.getSnapshot().streams[0].checkpoint).toBe(10000);
  expect(store.getSnapshot().streams[0].state).toBe('unavailable');
});

it('a newer active summary supersedes an older terminal detail', async () => {
  await open(); await store.advance();
  request.mockResolvedValue(response({ ...detail(), lifecycle: 'complete' }));
  store.select(selection()); await store.readDetail();
  expect(metadataJobs(store.getSnapshot())[0].status).toBe('complete');
  store.setPins([selection()]);
  request.mockResolvedValue(response({ version: 1, context, results: [{ selection: selection(),
    result: { kind: 'present', row: { ...summary(), revision: 101 } } }] }));
  expect(await store.refreshPins()).toBe('applied');
  expect(metadataJobs(store.getSnapshot())[0].status).toBe('running');
  expect(metadataActivity(store.getSnapshot()).count).toBe(1);
});

it.each(['unavailable', 'skewed', 'stale'] as const)('does not settle from %s terminal evidence', async mode => {
  await open(); await store.advance();
  const value = detail();
  const tasks = mode === 'unavailable'
    ? { ...value.tasks, rows: [], page: { ...value.tasks.page, outcome: 'unavailable', next_cursor: null } }
    : value.tasks;
  request.mockResolvedValue(response({ ...value, lifecycle: 'complete', tasks,
    artifacts: mode === 'skewed' ? { ...value.artifacts, page: { ...value.artifacts.page, revision: 101, checkpoint: 101 } } : value.artifacts }));
  store.select(selection());
  if (mode === 'stale') {
    request.mockResolvedValue(response({ error: 'unavailable' }, 503));
  }
  await store.readDetail();
  expect(metadataJobs(store.getSnapshot())[0].status).toBe('running');
});
