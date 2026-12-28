import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import MetadataJobs from '../components/MetadataJobs';
import { JobMetadataContext } from '../lib/jobMetadataContext';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { JobMetadataClient, metadataSelectionKey } from '../lib/jobMetadata';
import type { MetadataSummary } from '../lib/jobMetadata';
import type { LocalSummary } from '../lib/localJobMetadata';
import { clearPendingSwarmOpenJob } from '../lib/pendingSwarmOpenJob';
import { context, detail, handshake, list, selection, summary, view } from './jobMetadata.fixtures';
import { nativeSummary } from './metadataMigration.fixtures';

vi.mock('../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      dashboard: vi.fn().mockResolvedValue({
        ok: true, reused: true, host: '127.0.0.1', port: 8787,
        url: 'http://127.0.0.1:8787/?job=job_1&embed=1',
        embed_url: 'http://127.0.0.1:8787/?job=job_1&embed=1',
      }),
    },
  };
});

let store: JobMetadataStore;
let pm: MetadataSummary[];
let pinned: MetadataSummary[];
let native: LocalSummary[];
let target = { ...context };
let incarnation = 'native_process_1';
let revision = 1;
let selectedDetail = detail();
let scroll: ReturnType<typeof vi.fn>;
const preferenceKey = () => `pmharness.metadata.jobs:${JSON.stringify([target.repo, target.session_id])}`;
const preference = () => JSON.parse(localStorage.getItem(preferenceKey()) || '{}');
function mount(enabled = true) { return render(<JobMetadataContext.Provider value={store}><MetadataJobs enabled={enabled} /></JobMetadataContext.Provider>); }
function row(id: string, source = 'harness') {
  const element = document.querySelector(`[data-job-id="${id}"][data-job-source="${source}"]`);
  if (!(element instanceof HTMLElement)) throw Error(`Missing ${source} ${id}`);
  return within(element);
}
function openTarget(jobId: string, metadataKey?: string, artifactId?: string) {
  act(() => { window.dispatchEvent(new CustomEvent('harness-open-swarm-job', { detail: { jobId, metadataKey, artifactId } })); });
}
async function observe() {
  revision++;
  act(() => { store.restartTraversal(); });
  for (let i = 0; i < 48; i++) await act(async () => { await store.advance(); });
}
async function applyView() {
  await act(async () => {
    let result: Awaited<ReturnType<typeof store.readView>> = 'skipped';
    for (let i = 0; i < 8 && (result === 'skipped' || result === 'discarded'); i++) {
      result = await store.readView();
    }
    expect(result).toBe('applied');
  });
}
async function start() {
  await act(async () => { store.setTarget(target); });
  expect(store.getSnapshot().view.kind).not.toBe('idle');
  await applyView();
  await observe();
}
beforeEach(() => {
  localStorage.clear(); clearPendingSwarmOpenJob();
  target = { ...context, scope: 'all' }; incarnation = 'native_process_1'; revision = 1;
  pm = [{ ...summary(), lifecycle: 'complete' }]; native = []; pinned = []; selectedDetail = detail();
  scroll = vi.fn(); Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll });
  Object.defineProperty(window, 'harnessIPC', { configurable: true, value: { endpointHeaders: true,
    requestJSON: async (_method: string, path: string) => {
      const url = new URL(path, 'http://fixture');
      let body: unknown;
      if (url.pathname === '/api/endpoint') body = handshake;
      else if (url.pathname.endsWith('/view')) body = { ...view(), context: { repo: target.repo, session_id: target.session_id, view_generation: target.view_generation }, local: { available: true, incarnation, version: 1 }, sources: [
        ...view().sources, { source: 'cli', state_id: 'store-B', cross_project: true, available: true },
      ] };
      else if (url.pathname.endsWith('/local')) {
        const active = url.searchParams.get('lane') === 'active';
        const rows = active ? [] : native.map(r => ({ ...r, session_id: target.session_id, revision, local_ref: { ...r.local_ref, incarnation } }));
        body = { version: 1, context: target, incarnation, rows, missing: [], coverage: { membership: active ? 'retained_local_active' : 'retained_local_history', ...(active ? { metadata: 'live_during_traversal' } : {}), ordering: 'id', historical: 'unavailable' }, page: { outcome: 'complete', scanned: rows.length, revision, checkpoint: revision, next_cursor: null } };
      } else if (url.pathname.endsWith('/pins')) body = { version: 1, context: target, results: pinned.map(row => ({ selection: row.selection, result: { kind: 'present', row: { ...row, revision } } })) };
      else if (url.pathname.endsWith('/detail')) body = { ...selectedDetail, context: target, selection: pm.find(row => row.selection.job_ref.job_id === url.searchParams.get('job_id') && row.selection.job_ref.state_id === url.searchParams.get('state_id'))?.selection ?? detail().selection };
      else if (url.pathname === '/api/jobs/metadata') {
        const source = url.searchParams.get('source'), stateId = url.searchParams.get('state_id'), status = url.searchParams.get('status');
        const rows = pm.filter(r => r.selection.source === source && r.selection.job_ref.state_id === stateId && (!status || status === r.lifecycle)).map(r => ({ ...r, revision, selection: { ...r.selection, repo: target.repo, session_id: target.session_id } }));
        body = { ...list(rows), context: target, store: { source, state_id: stateId }, mode: url.searchParams.get('mode'), page: { outcome: 'complete', scanned: rows.length, revision, checkpoint: revision, next_cursor: null } };
      } else throw Error(`Unexpected request ${path}`);
      return { kind: 'response', status: 200, correlationId: '', text: JSON.stringify(body) };
    },
  } });
  store = new JobMetadataStore(new JobMetadataClient(1000));
});
afterEach(() => { cleanup(); store.dispose(); clearPendingSwarmOpenJob(); vi.restoreAllMocks(); Reflect.deleteProperty(window, 'harnessIPC'); });

it('drops dismissal on observed live reappearance so later completion stays visible', async () => {
  await start(); mount();
  fireEvent.click(row('job_1').getByRole('button', { name: /Dismiss from Jobs/ }));
  expect(preference().dismissed).toHaveLength(1);
  pm[0] = { ...pm[0], lifecycle: 'running' }; await observe();
  expect(row('job_1').getByRole('button', { name: /running/ })).toBeVisible();
  expect(preference().dismissed).toEqual([]);
  pm[0] = { ...pm[0], lifecycle: 'complete' }; await observe();
  expect(row('job_1').getByRole('button', { name: /complete/ })).toBeVisible();
});
it('keeps interrupted and PM stalled finished, with recoverable and native stalled distinctions', async () => {
  pm = [{ ...summary(), lifecycle: 'interrupted' }, { ...summary(2), lifecycle: 'stalled' }];
  native = [{ ...nativeSummary(3), kind: 'provider', lifecycle: 'stalled' }];
  await start(); mount();
  fireEvent.change(screen.getByLabelText('Filter jobs'), { target: { value: 'attention' } });
  expect(row('job_1').getByRole('button', { name: /interrupted/ })).toBeVisible();
  expect(row('job_2').getByText(/recoverable/i)).toBeVisible();
  expect(row('job_3', 'local').getByText(/may still be active/i)).toBeVisible();
  expect(row('job_3', 'local').queryByRole('button', { name: /Dismiss/ })).toBeNull();
  fireEvent.change(screen.getByLabelText('Filter jobs'), { target: { value: 'finished' } });
  expect(row('job_1').getByRole('button', { name: /interrupted/ })).toBeVisible();
  expect(row('job_2').getByRole('button', { name: /stalled/ })).toBeVisible();
  expect(document.querySelector('[data-job-source="local"]')).toBeNull();
});
it('requires both job ID and exact selection key to match and never falls back from a missing exact key', async () => {
  await start(); mount(); openTarget('job_2', metadataSelectionKey(selection()));
  expect(scroll).not.toHaveBeenCalled();
  openTarget('job_1', metadataSelectionKey({ ...selection(), job_ref: { job_id: 'job_1', state_id: 'missing-store' } }));
  expect(scroll).not.toHaveBeenCalled();
  expect(row('job_1').getByRole('button', { name: /^PM harness job/ })).toHaveAttribute('aria-expanded', 'false');
  expect(screen.queryByTestId('job-dashboard-host')).not.toBeInTheDocument();
});
it('says when every job belongs to another session and offers to show them', async () => {
  pm = [{ ...summary(), lifecycle: 'running', ownership: { ...summary().ownership, session_id: 'other' } }];
  await start(); mount();
  fireEvent.click(screen.getByRole('button', { name: 'This session' }));
  expect(await screen.findByText('No jobs in this session.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Show 1 job from other sessions' }));
  expect(row('job_1').getByRole('button', { name: /running/ })).toBeVisible();
});
