import { api } from '../lib/api';
import backend from './localMetadata.backend.json';
import { parseLocalDetail } from '../lib/localJobMetadata';
import { act, fireEvent, render, screen, cleanup, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { JobMetadataClient } from '../lib/jobMetadata';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { JobMetadataContext, metadataJobs } from '../lib/jobMetadataContext';
import MetadataJobs, { MetadataInspection } from '../components/MetadataJobs';
import { CombinedMetadataFixture } from './metadataMigration.fixtures';
import { inspectHarnessJob, JobsInspectHarness } from './jobsInspectHarness';
import { context, selection } from './jobMetadata.fixtures';
import { parseLocalList } from '../lib/localJobMetadata';

let fixture: CombinedMetadataFixture;
let store: JobMetadataStore;
beforeEach(() => {
  localStorage.clear();
  fixture = new CombinedMetadataFixture(); fixture.installIPC();
  Object.defineProperty(document, 'hidden', { configurable: true, value: false });
  store = new JobMetadataStore(new JobMetadataClient(1000));
});
afterEach(() => { cleanup(); store.dispose(); vi.useRealTimers(); vi.restoreAllMocks(); Reflect.deleteProperty(window, 'harnessIPC'); });
async function open() { store.setTarget(context); expect(await store.readView()).toBe('applied'); }
it('selected native action pages and output are bounded and explicit, PM controls use complete task bindings', async () => {
  await open(); for (let i = 0; i < 8; i++) await store.advance();
  const job = metadataJobs(store.getSnapshot()).find(j => j.source === 'local')!;
  render(<JobMetadataContext.Provider value={store}><MetadataInspection job={job} /></JobMetadataContext.Provider>);
  const before = fixture.calls.length;
  expect(fixture.calls).toHaveLength(before);
  await act(async () => { fireEvent.click(screen.getByText('Inspect actions')); });
  expect(screen.getByText(/actions: partial/)).toBeInTheDocument();
  expect(fixture.calls).toHaveLength(before + 1);
  await act(async () => { fireEvent.click(screen.getByText('Next selected page')); });
  expect(screen.getByText(/actions: complete/)).toBeInTheDocument();
  expect(store.getSnapshot().localDetail?.observation?.rows).toHaveLength(10);
  await act(async () => { fireEvent.click(screen.getByText('Inspect output')); });
  expect(screen.getByText('Native output fixture')).toBeInTheDocument();
  cleanup();
  // Same-target reopen keeps membership traversal; the PM half needs a fresh store so the
  // fixture's per-page revision counter does not outrun its fixed detail revision.
  store.dispose(); store = new JobMetadataStore(new JobMetadataClient(1000));
  await open(); for (let i = 0; i < 8; i++) await store.advance();
  const pm = metadataJobs(store.getSnapshot()).find(j => j.source === 'harness')!;
  render(<JobMetadataContext.Provider value={store}><MetadataInspection job={pm} /></JobMetadataContext.Provider>);
  expect(screen.getByRole('button', { name: 'Stop selected workers' })).toHaveAttribute('aria-disabled', 'true');
  await act(async () => { fireEvent.click(screen.getByText('Inspect tasks and artifacts')); });
  expect(screen.getByRole('button', { name: 'Stop selected workers' })).toHaveAttribute('aria-disabled', 'false');
  expect(screen.getByText(/Historical receipts/)).toBeInTheDocument();
});

it('accepts actual Python index envelopes for all native lanes', () => {
  const parsed = parseLocalList(backend.page, context, backend.incarnation, { mode: 'snapshot', after_revision: 0, cursor: null });
  expect(parsed.rows.length).toBeGreaterThan(0);
  expect(parsed.page.scanned).toBeLessThanOrEqual(51);
  for (const lane of ['actions', 'output', 'children'] as const) {
    const selected = backend[lane];
    expect(parseLocalDetail(selected, context, selected.local_ref, lane).lane).toBe(lane);
  }
});

it('cancels only the selected PM store when raw IDs collide and retains ambiguous receipts', async () => {
  fixture.total = 1;
  fixture.sources.push({ source: 'cli', state_id: 'collision_control_cli', cross_project: false, available: true });
  await open(); for (let i = 0; i < 6; i++) await store.advance();
  vi.spyOn(api, 'dashboard').mockResolvedValue({
    ok: true, reused: true, host: '127.0.0.1', port: 8787,
    url: 'http://127.0.0.1:8787/?job=job_1&embed=1',
    embed_url: 'http://127.0.0.1:8787/?job=job_1&embed=1',
  });
  const request = vi.spyOn(api, 'requestCancellation').mockRejectedValue(new Error('Fixture lost acknowledgement'));
  render(<JobMetadataContext.Provider value={store}><JobsInspectHarness><MetadataJobs /></JobsInspectHarness></JobMetadataContext.Provider>);
  inspectHarnessJob('cli', 'job_1');
  await waitFor(() => expect(store.getSnapshot().working).toBe(false));
  const cancel = await waitFor(() => {
    const button = within(screen.getByTestId('inspect-cli-job_1')).getByRole('button', { name: 'Stop selected workers' });
    expect(button).toHaveAttribute('aria-disabled', 'false');
    return button;
  });
  await act(async () => { fireEvent.click(cancel); });
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0][0].selection).toMatchObject({ source: 'cli', repo: context.repo, session_id: context.session_id, job_ref: { job_id: 'job_1', state_id: 'collision_control_cli' } });
  expect(screen.getByText(/Stop unconfirmed/)).toBeInTheDocument();
  await act(async () => { fireEvent.click(within(screen.getByTestId('inspect-cli-job_1')).getByRole('button', { name: 'Stop selected workers' })); });
  expect(request.mock.calls[1][0]).toEqual(request.mock.calls[0][0]);
});
