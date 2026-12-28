import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import MetadataJobs from '../components/MetadataJobs';
import { JobMetadataContext } from '../lib/jobMetadataContext';
import { JobMetadataClient } from '../lib/jobMetadata';
import type { MetadataSummary } from '../lib/jobMetadata';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { localKey, nativeActiveStatuses, parseLocalList } from '../lib/localJobMetadata';
import type { LocalSummary } from '../lib/localJobMetadata';
import { clearPendingSwarmOpenJob } from '../lib/pendingSwarmOpenJob';
import { resetSlashMenuPrefsForTests } from '../components/conversation/slashMenuPrefs';
import wire from './metadataActive.backend.json';
import nativeWire from './nativeExpert.backend.json';
import { context, handshake, initial, list, summary, token, view } from './jobMetadata.fixtures';

let store: JobMetadataStore;
let native: LocalSummary[];
let pm: MetadataSummary[];
let partial: boolean;
let unavailable: boolean;
let nativeUnavailable: boolean;
let revision: number;
let target = { ...context, scope: 'all' as const };
let paths: string[];
const parsed = parseLocalList(wire.active, context, wire.descriptor.incarnation, initial, 'active');
function sample(id: string, lifecycle: string, created_at: number | null): LocalSummary {
  const row = parsed.rows[0];
  if (row.deleted) throw Error('Expected live backend fixture');
  return { ...row, local_ref: { ...row.local_ref, job_id: id }, lifecycle, created_at, kind: 'provider',
    display: { label: 'Provider worker', model: id, adapter: 'native', truncated: false } };
}
function row(id: string, source = 'local') {
  const element = document.querySelector(`[data-job-id="${id}"][data-job-source="${source}"]`);
  if (!(element instanceof HTMLElement)) throw Error(`Missing ${source}/${id}`);
  return element;
}
function toggle(id: string, source = 'local') {
  return within(row(id, source)).getAllByRole('button')[0];
}
function filter(value: string) { fireEvent.change(screen.getByLabelText('Filter jobs'), { target: { value } }); }
function mount(enabled = true) { return render(<JobMetadataContext.Provider value={store}><MetadataJobs enabled={enabled} /></JobMetadataContext.Provider>); }
async function observe() {
  await waitFor(() => expect(store.getSnapshot().working).toBe(false));
  revision++;
  act(() => store.restartTraversal());
  for (let i = 0; i < 24; i++) await act(async () => { expect(await store.advance()).toBe('applied'); });
}
async function start() {
  await act(async () => { store.setTarget(target); expect(await store.readView()).toBe('applied'); });
  await observe();
}
beforeEach(() => {
  localStorage.clear(); clearPendingSwarmOpenJob();
  target = { ...context, scope: 'all' }; partial = false; unavailable = false; nativeUnavailable = false; revision = 10000; paths = [];
  native = [sample('older-active', 'running', 10), sample('newest-active', 'running', 30),
    sample('older-complete', 'completed', 20), sample('newest-failed', 'failed', 40), sample('undated-active', 'running', null)];
  pm = [{ ...summary(), lifecycle: 'complete' }];
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
  Object.defineProperty(window, 'harnessIPC', { configurable: true, value: { endpointHeaders: true,
    requestJSON: async (_method: string, path: string) => {
      paths.push(path); const url = new URL(path, 'http://fixture'); let body: unknown;
      if (url.pathname === '/api/endpoint') body = handshake;
      else if (url.pathname.endsWith('/view')) {
        if (unavailable) throw Error('offline');
        body = { ...view(), context: { repo: target.repo, session_id: target.session_id, view_generation: target.view_generation }, local: wire.descriptor, sources: [...view().sources, { source: 'cli', state_id: 'store-B', cross_project: false, available: true }] };
      } else if (url.pathname.endsWith('/local/detail')) {
        const selected = native.find(row => row.local_ref.job_id === url.searchParams.get('job_id'));
        if (!selected) throw Error('Missing selected native job');
        const lane = url.searchParams.get('lane');
        body = { ...nativeWire.tasks, context: target, local_ref: selected.local_ref,
          summary: { ...selected, session_id: target.session_id, revision }, lane, rows: [], total: 0,
          page: { outcome: 'complete', scanned: 0, revision, checkpoint: revision, next_cursor: null } };
      } else if (url.pathname.endsWith('/local')) {
        const active = url.searchParams.get('lane') === 'active';
        const rows = native.filter(r => !active || nativeActiveStatuses.includes(r.lifecycle)).map(r => ({ ...r, session_id: target.session_id, revision }));
        body = { ...(active ? wire.active : wire.history), context: target, rows: nativeUnavailable ? [] : rows, missing: [], page: nativeUnavailable ? { outcome: 'unavailable', scanned: 0, revision, checkpoint: Number(url.searchParams.get('after_revision') || 0), next_cursor: null } : { outcome: 'complete', scanned: rows.length, revision, checkpoint: revision, next_cursor: null } };
      } else if (url.pathname === '/api/jobs/metadata') {
        const source = url.searchParams.get('source'), state_id = url.searchParams.get('state_id'), status = url.searchParams.get('status');
        const rows = pm.filter(r => r.selection.source === source && r.selection.job_ref.state_id === state_id && (!status || status === r.lifecycle)).map(r => ({ ...r, revision, selection: { ...r.selection, repo: target.repo, session_id: target.session_id } }));
        body = { ...list(rows), context: target, store: { source, state_id }, mode: url.searchParams.get('mode'), page: partial && !status
          ? { outcome: 'partial', scanned: rows.length, revision, checkpoint: 0, next_cursor: token(paths.length) }
          : { outcome: 'complete', scanned: rows.length, revision, checkpoint: revision, next_cursor: null } };
      } else throw Error(`Unexpected automatic read: ${path}`);
      return { kind: 'response', status: 200, correlationId: '', text: JSON.stringify(body) };
    },
  } });
  store = new JobMetadataStore(new JobMetadataClient(1000));
});
afterEach(() => { cleanup(); resetSlashMenuPrefsForTests(); store.dispose(); vi.restoreAllMocks(); clearPendingSwarmOpenJob(); Reflect.deleteProperty(window, 'harnessIPC'); });
it('opens a finished hire from a pending Jobs deep-link even when the group is collapsed', async () => {
  await start(); mount();
  fireEvent.click(screen.getByRole('button', { name: /^Finished/ }));
  expect(row('older-complete')).not.toBeVisible();
  act(() => window.dispatchEvent(new CustomEvent('harness-open-swarm-job', { detail: { jobId: 'older-complete', metadataKey: localKey(native[2].local_ref) } })));
  await waitFor(() => expect(toggle('older-complete')).toHaveAttribute('aria-expanded', 'true'));
  expect(row('older-complete')).toBeVisible();
  expect(screen.queryByTestId('job-dashboard-host')).not.toBeInTheDocument();
});
it('distinguishes cold loading, failed discovery, and a known empty observed window', async () => {
  store.setTarget(target); mount(); expect(screen.getByText('Loading jobs...')).toBeVisible();
  unavailable = true; await act(async () => { await store.readView(); });
  expect(screen.getByRole('alert')).toBeVisible();
  expect(screen.queryByText(/No jobs match this filter/)).toBeNull();
  unavailable = false; native = []; pm = []; await start();
  expect(screen.getByText('Jobs that the pilot starts show here.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Start a swarm' })).toBeVisible();
});
