import { expect, it } from 'vitest';
import wire from './metadataActive.backend.json';
import expertWire from './nativeExpert.backend.json';
import { context, initial, view, list } from './jobMetadata.fixtures';
import { parseMetadataList } from '../lib/jobMetadata';
import { act, fireEvent, render, screen, cleanup, waitFor } from '@testing-library/react';
import { afterEach, vi } from 'vitest';
import { JobMetadataClient } from '../lib/jobMetadata';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { handshake, response, summary, token } from './jobMetadata.fixtures';
import { JobMetadataContext, metadataJobs } from '../lib/jobMetadataContext';
import { MetadataInspection } from '../components/MetadataJobs';
import { api } from '../lib/api';
import { selection } from './jobMetadata.fixtures';

afterEach(() => { Reflect.deleteProperty(window, 'harnessIPC'); cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function install() {
  Reflect.deleteProperty(window, 'harnessIPC');
  let active: unknown = wire.active;
  let historyOverride: unknown;
  let incarnation = wire.descriptor.incarnation;
  let held: (() => void) | null = null;
  let hold = false;
  const paths: URL[] = [];
  let concurrent = 0, maxConcurrent = 0;
  const fetch = vi.fn(async (path: string) => {
    const url = new URL(path, 'http://test'); paths.push(url);
    concurrent++; maxConcurrent = Math.max(maxConcurrent, concurrent);
    try {
      if (hold) { hold = false; await new Promise<void>(r => { held = r; }); }
      if (url.pathname === '/api/endpoint') return response(handshake);
      if (url.pathname.endsWith('/view')) return response({ ...view(), local: { ...wire.descriptor, incarnation }, sources: [...view().sources,
        ...Array.from({ length: 32 }, (_, i) => ({ source: 'cli', state_id: `sibling-${i}`, cross_project: true, available: true }))] });
      if (url.pathname.endsWith('/local')) {
        if (url.searchParams.get('lane') === 'active') return response(active);
        // Replay real bounded history pages without hydrating execution bodies.
        if (historyOverride !== undefined) return response(historyOverride);
        const cursor = url.searchParams.get('cursor');
        const index = cursor ? wire.history_pages.findIndex(p => p.page.next_cursor === cursor) + 1 : 0;
        return response({ ...wire.history_pages[index % wire.history_pages.length], context: { ...context, scope: url.searchParams.get('scope') } });
      }
      if (url.pathname.endsWith('/detail') && url.pathname.includes('/local/')) {
        const lane = url.searchParams.get('lane');
        const detail = lane === 'tasks' ? expertWire.tasks : lane === 'routing' ? expertWire.routing : lane === 'actions' ? wire.detail : null;
        if (!detail || url.searchParams.get('job_id') !== wire.detail.local_ref.job_id || url.searchParams.get('incarnation') !== incarnation) throw Error('unexpected selected request ' + path);
        const local_ref = { ...wire.detail.local_ref, incarnation };
        return response({ ...detail, context: { ...context, scope: url.searchParams.get('scope') }, local_ref,
          rows: detail.rows.map(row => 'task_id' in row && row.task_id !== null ? { ...row, task_id: `${local_ref.job_id}-w0` } : row),
          summary: { ...wire.detail.summary, local_ref, task_count: detail.summary.task_count },
          page: { ...detail.page, revision: wire.detail.summary.revision, checkpoint: wire.detail.summary.revision } });
      }
      if (url.pathname.endsWith('/metadata')) {
        const status = url.searchParams.get('status');
        const row = summary();
        const rows = status === null ? Array.from({ length: 50 }, (_, i) => ({ ...summary(i + 1), lifecycle: 'complete' })) : [{ ...row, lifecycle: status }];
        return response({ ...list(), context: { ...context, scope: 'all' }, mode: url.searchParams.get('mode'),
          store: { source: url.searchParams.get('source'), state_id: url.searchParams.get('state_id') },
          rows: rows.map(r => ({ ...r, selection: { ...r.selection, source: url.searchParams.get('source'), job_ref: { ...r.selection.job_ref, state_id: url.searchParams.get('state_id') } } })),
          page: status === null ? { outcome: 'partial', scanned: 50, revision: 10000, checkpoint: 0, next_cursor: token(paths.length) } : { outcome: 'complete', scanned: 1, revision: 10000, checkpoint: 10000, next_cursor: null } });
      }
      throw Error('unexpected request ' + path);
    } finally { concurrent--; }
  });
  vi.stubGlobal('fetch', fetch);
  Object.defineProperty(window, 'harnessIPC', { configurable: true, value: { endpointHeaders: true, requestJSON: async (_method: string, path: string) => { const r = await fetch(path); return { kind: 'response', status: r.status, text: await r.text(), correlationId: '' }; } } });
  const store = new JobMetadataStore(new JobMetadataClient(1000));
  return { store, paths, get maxConcurrent() { return maxConcurrent; }, hold: () => { hold = true; }, release: () => held?.(),
    history: (value: unknown) => { historyOverride = value; },
    active: (value: unknown) => { active = value; }, incarnation: (value: string) => { incarnation = value; } };
}

it('actual Stop click captures incarnation and replacement with the same ID gets a new immutable request', async () => {
  const f = install(); f.store.setTarget(context); await f.store.readView(); await f.store.advance();
  const job = metadataJobs(f.store.getSnapshot()).find(j => j.id === 'local-z-zero');
  if (!job) throw Error('missing job');
  const requests: unknown[] = [];
  let resolve: (value: { ok: boolean }) => void = () => {};
  const cancel = vi.spyOn(api, 'swarmCancel').mockImplementation(selection => { requests.push(structuredClone(selection)); return new Promise(r => { resolve = r; }); });
  const wrap = (selected = job) => <JobMetadataContext.Provider value={f.store}><MetadataInspection job={selected} /></JobMetadataContext.Provider>;
  const waitForSelectedReads = async (incarnation: string) => {
    await waitFor(() => {
      expect(f.store.getSnapshot()).toMatchObject({ working: false, localDetail: {
        selection: { job_id: job.id, incarnation }, summaryFreshness: 'observed', error: null,
        tasks: { page: { outcome: 'complete' } }, routing: { page: { outcome: 'complete' } },
      } });
      expect(screen.getByRole('button', { name: 'Request native stop' })).toBeEnabled();
      expect(f.store.getSnapshot().localDetail?.tasks?.rows.map(row => row.task_id)).toEqual([`${job.id}-w0`]);
      expect(f.store.getSnapshot().localDetail?.routing?.rows.map(row => row.task_id)).toEqual([`${job.id}-w0`]);
    });
  };
  const ui = render(wrap());
  await waitForSelectedReads(wire.descriptor.incarnation);
  fireEvent.click(screen.getByRole('button', { name: 'Request native stop' }));
  expect(requests[0]).toMatchObject({ local_incarnation: wire.descriptor.incarnation, job_ref: { job_id: 'local-z-zero', state_id: null } });
  const firstResolve = resolve;
  f.incarnation('replacement');
  f.active({ ...wire.active, incarnation: 'replacement', rows: wire.active.rows.map(r => ({ ...r, local_ref: { ...r.local_ref, incarnation: 'replacement' } })) });
  await act(async () => { await f.store.readView(); await f.store.advance(); });
  const replacement = metadataJobs(f.store.getSnapshot()).find(j => j.id === job.id);
  if (!replacement) throw Error('missing replacement');
  expect(f.store.getSnapshot().local.observations.every(o => o.row.local_ref.incarnation === 'replacement')).toBe(true);
  ui.rerender(wrap(replacement));
  await waitForSelectedReads('replacement');
  fireEvent.click(screen.getByRole('button', { name: 'Request native stop' }));
  expect(cancel).toHaveBeenCalledTimes(2);
  expect(requests[1]).toMatchObject({ local_incarnation: 'replacement' });
  await act(async () => firstResolve({ ok: true }));
  expect(screen.getByText('Awaiting stop acknowledgement.')).toBeVisible();
  await act(async () => resolve({ ok: false }));
  expect(screen.getByText('Stop was refused.')).toBeVisible();
  ui.unmount(); f.store.dispose();
});

it('parses actual public PM queued, running, stitching and attention envelopes', () => {
  for (const status of ['queued', 'running', 'stitching', 'stalled'] as const) {
    const c = { ...wire.pm.context, scope: 'session' } as const;
    const s = { store: { ...wire.pm.store, source: 'harness' }, status } as const;
    const page = parseMetadataList(wire.pm.pages[status], c, s, initial);
    expect(page.rows).toHaveLength(1);
    expect(page.rows[0].deleted).toBe(false);
    expect(page.page.scanned).toBe(1);
  }
});
it('active discovery, both histories and sibling work progress with all eight follow slots occupied', async () => {
  const f = install(); f.store.setTarget({ ...context, scope: 'all' });
  f.active({ ...wire.active, context: { ...context, scope: 'all' } });
  await f.store.readView();
  f.store.setPendingSelections(Array.from({ length: 7 }, (_, i) => selection(i + 1)), [wire.detail.local_ref]);
  // These selections are unresolved; errors remain bounded and cannot take discovery slots.
  for (let i = 0; i < 8; i++) await f.store.advance();
  f.active({ ...wire.new_active, context: { ...context, scope: 'all' } });
  for (let i = 0; i < 24; i++) await f.store.advance();
  const state = f.store.getSnapshot();
  expect(state.pins.length + state.followedLocal.length).toBe(8);
  expect(state.local.observations.some(o => o.row.local_ref.job_id === 'local-z-new')).toBe(true);
  expect(f.paths.some(p => p.pathname === '/api/jobs/metadata' && p.searchParams.get('state_id') === 'store-A' && !p.searchParams.has('status'))).toBe(true);
  expect(f.paths.some(p => p.searchParams.get('state_id')?.startsWith('sibling'))).toBe(true);
  expect(f.paths.filter(p => p.pathname.endsWith('/local') && p.searchParams.get('lane') === 'history').length).toBeGreaterThanOrEqual(2);
  expect(f.maxConcurrent).toBe(1);
  f.store.dispose();
});
