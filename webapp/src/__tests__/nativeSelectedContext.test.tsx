import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import wire from './nativeSelectedContext.backend.json';
import MetadataActivity from '../components/conversation/MetadataActivity';
import { JobMetadataContext, metadataJobs, useSharedJobMetadata } from '../lib/jobMetadataContext';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { JobMetadataClient } from '../lib/jobMetadata';
import type { LocalSummary } from '../lib/localJobMetadata';
import { context, handshake, list, view } from './jobMetadata.fixtures';

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>(r => { resolve = r; });
  return { promise, resolve };
}
function Activity() {
  const { state } = useSharedJobMetadata();
  return <MetadataActivity jobs={metadataJobs(state)} />;
}
const stores: JobMetadataStore[] = [];
afterEach(() => { cleanup(); for (const store of stores.splice(0)) store.dispose(); Reflect.deleteProperty(window, 'harnessIPC'); vi.restoreAllMocks(); });

async function fixture() {
  let incarnation = wire.descriptor.incarnation;
  let revision = 10000;
  const selected: LocalSummary = { ...wire.detail.summary, lifecycle: 'running', kind: 'run_command', display: { label: 'Command', model: '', adapter: 'command', truncated: false } };
  let rows: LocalSummary[] = [selected];
  let removeSelected = false;
  let detailSummary = selected;
  let detailOutcome: 'complete' | 'unavailable' = 'complete';
  let detailStatus = 200;
  let omitSummary = false;
  let stopError = false;
  let stop = Promise.resolve({ ok: true });
  let holdList: Promise<void> | null = null;
  let holdDetail: Promise<void> | null = null;
  let metadataActive = 0, maxMetadataActive = 0;
  const requests: { method: string; url: URL; body: unknown }[] = [];
  Object.defineProperty(window, 'harnessIPC', { configurable: true, value: { endpointHeaders: true,
    requestJSON: async (method: string, path: string, body: unknown) => {
      const url = new URL(path, 'http://fixture'); requests.push({ method, url, body });
      const metadata = url.pathname.startsWith('/api/jobs/metadata');
      if (metadata) { metadataActive++; maxMetadataActive = Math.max(maxMetadataActive, metadataActive); }
      try {
        let value: unknown;
        let status = 200;
        if (url.pathname === '/api/endpoint') value = handshake;
        else if (url.pathname === '/api/swarm/cancel') { if (stopError) throw Error('Acknowledgement lost'); value = await stop; }
        else if (url.pathname.endsWith('/view')) value = { ...view(), local: { ...wire.descriptor, incarnation } };
        else if (url.pathname.endsWith('/local/detail')) {
          const captured = detailSummary;
          if (holdDetail) { const held = holdDetail; holdDetail = null; await held; }
          status = detailStatus;
          value = { ...wire.detail, local_ref: captured.local_ref, summary: omitSummary ? undefined : captured, selected_context: url.searchParams.get('include_context') === 'true' ? wire.detail.selected_context : undefined, rows: detailOutcome === 'unavailable' ? [] : url.searchParams.get('lane') === 'children' ? wire.children.rows : [], total: url.searchParams.get('lane') === 'children' ? 1 : 0,
            lane: url.searchParams.get('lane'), page: { outcome: detailOutcome, revision: captured.revision, checkpoint: captured.revision, scanned: detailOutcome === 'complete' && url.searchParams.get('lane') === 'children' ? 1 : 0, next_cursor: null } };
          if (status === 409) value = { code: 'endpoint_mismatch' };
        } else if (url.pathname.endsWith('/local')) {
          if (holdList) { const held = holdList; holdList = null; await held; }
          const active = url.searchParams.get('lane') === 'active';
          const pageRows = active && removeSelected ? [...rows, { local_ref: selected.local_ref, revision, session_id: context.session_id, deleted: true }] : rows;
          if (active) removeSelected = false;
          value = { ...(active ? wire.active : wire.history), incarnation, rows: pageRows,
            page: { outcome: 'complete', revision, checkpoint: revision, scanned: pageRows.length, next_cursor: null } };
        } else if (url.pathname === '/api/jobs/metadata') value = { ...list([]), mode: url.searchParams.get('mode') };
        else throw Error(`Unexpected request ${method} ${path}`);
        return { kind: 'response', status, correlationId: '', text: JSON.stringify(value) };
      } finally { if (metadata) metadataActive--; }
    },
  } });
  const store = new JobMetadataStore(new JobMetadataClient(1000)); stores.push(store);
  store.setTarget(context); expect(await store.readView()).toBe('applied'); expect(await store.advance()).toBe('applied');
  render(<JobMetadataContext.Provider value={store}><Activity /></JobMetadataContext.Provider>);
  const open = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Command · running' }));
    fireEvent.click(screen.getByRole('button', { name: 'Inspect actions' }));
    await screen.findByText(/actions: complete/);
  };
  const advance = async (count = 8) => { for (let i = 0; i < count; i++) await act(async () => { expect(await store.advance()).toBe('applied'); }); };
  const finish = () => { detailSummary = { ...wire.cancelled.summary, kind: 'run_command', receipts: { ...wire.cancelled.summary.receipts, terminal: true } }; };
  return { store, selected, open, advance, finish, requests,
    get maxMetadataActive() { return maxMetadataActive; },
    get detailReads() { return requests.filter(r => r.url.pathname.endsWith('/local/detail')); },
    get stops() { return requests.filter(r => r.url.pathname === '/api/swarm/cancel'); },
    stop: (value: Promise<{ ok: boolean }>) => { stop = value; },
    holdList: (value: Promise<void>) => { holdList = value; },
    holdDetail: (value: Promise<void>) => { holdDetail = value; },
    failDetail: (outcome: 'complete' | 'unavailable', status = 200) => { detailOutcome = outcome; detailStatus = status; },
    omitSummary: () => { omitSummary = true; },
    regressSummary: () => { detailSummary = { ...selected, revision: selected.revision - 1 }; },
    loseAcknowledgement: () => { stopError = true; },
    removeSelected: () => { removeSelected = true; },
    replaceRows: (count: number, offset = 0) => {
      revision++;
      rows = Array.from({ length: count }, (_, i) => ({ ...selected, revision, local_ref: { job_id: `local-other-${offset + i}`, incarnation }, display: { label: 'Command', model: `other-${offset + i}`, adapter: 'command', truncated: false } }));
    },
    replaceContext: async (nextIncarnation = incarnation) => {
      incarnation = nextIncarnation;
      rows = [{ ...selected, local_ref: { ...selected.local_ref, incarnation } }];
      await act(async () => { store.setTarget(context); expect(await store.readView()).toBe('applied'); expect(await store.advance()).toBe('applied'); });
    },
  };
}

it.each(['unavailable', 'error', 'running', 'missing summary'] as const)('does not infer terminal state from an accepted Stop with %s detail', async mode => {
  const f = await fixture(); await f.open();
  if (mode === 'unavailable') f.failDetail('unavailable');
  if (mode === 'error') f.failDetail('complete', 500);
  if (mode === 'missing summary') f.omitSummary();
  fireEvent.click(screen.getByRole('button', { name: 'Request native stop' }));
  await waitFor(() => expect(f.detailReads).toHaveLength(2));
  await screen.findByText(/Stop request accepted;.*(?:Retry inspection|awaiting lifecycle observation)/);
  expect(screen.getByText(/Lifecycle: running/)).toBeVisible();
  expect(screen.queryByText(/Lifecycle: cancelled/)).not.toBeInTheDocument();
  expect(f.stops).toHaveLength(1);
});

it('keeps a lost acknowledgement unconfirmed and never automatically replays Stop', async () => {
  const f = await fixture(); await f.open(); f.loseAcknowledgement();
  fireEvent.click(screen.getByRole('button', { name: 'Request native stop' }));
  await screen.findByText('Stop outcome is unconfirmed. Inspect the job before retrying.');
  expect(screen.getByText(/Lifecycle: running/)).toBeVisible();
  expect(f.detailReads).toHaveLength(1);
  await f.advance();
  expect(f.detailReads).toHaveLength(1);
  expect(f.stops).toHaveLength(1);
  expect(f.stops[0].method).toBe('POST');
  expect(f.stops[0].body).toEqual({ selection: {
    version: 1, source: 'local', repo: context.repo, session_id: context.session_id,
    local_incarnation: f.selected.local_ref.incarnation,
    job_ref: { job_id: f.selected.local_ref.job_id, state_id: null },
  } });
  expect(f.stops[0].url.pathname).toBe('/api/swarm/cancel');
  f.finish();
  fireEvent.click(screen.getByRole('button', { name: 'Inspect actions' }));
  await screen.findByText(/Lifecycle: cancelled/);
  expect(f.detailReads).toHaveLength(2);
  expect(f.detailReads[1].method).toBe('GET');
  expect(f.detailReads[1].body).toBeUndefined();
  expect(f.detailReads[1].url.href).toBe(f.detailReads[0].url.href);
  expect(f.detailReads[1].url.pathname).toBe('/api/jobs/metadata/local/detail');
  expect(f.detailReads[1].url.searchParams.get('job_id')).toBe(f.selected.local_ref.job_id);
  expect(f.detailReads[1].url.searchParams.get('incarnation')).toBe(f.selected.local_ref.incarnation);
  expect(f.detailReads[1].url.searchParams.get('session_id')).toBe(context.session_id);
  expect(f.detailReads[1].url.searchParams.get('repo')).toBe(context.repo);
  expect(f.detailReads[1].url.searchParams.get('view_generation')).toBe(context.view_generation);
  expect(f.detailReads[1].url.searchParams.get('lane')).toBe('actions');
  expect(f.detailReads[1].url.searchParams.has('cursor')).toBe(false);
  expect(screen.getByText('Stop outcome is unconfirmed. Inspect the job before retrying.')).toBeVisible();
  expect(screen.queryByText(/Stop request accepted/)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Request native stop' })).toBeDisabled();
  expect(f.stops).toHaveLength(1);
});

it.each(['same', 'replacement'] as const)('fences old Stop acknowledgements across %s context transitions', async kind => {
  const f = await fixture(); await f.open();
  const ack = deferred<{ ok: boolean }>(); f.stop(ack.promise);
  fireEvent.click(screen.getByRole('button', { name: 'Request native stop' }));
  await waitFor(() => expect(f.stops).toHaveLength(1));
  await f.replaceContext(kind === 'same' ? undefined : 'replacement');
  expect(screen.queryByRole('button', { name: 'Request native stop' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Command · running' }));
  await act(async () => { ack.resolve({ ok: true }); });
  expect(f.detailReads).toHaveLength(1);
  expect(screen.queryByText(/Stop request accepted/)).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByText(/Lifecycle: running/)).toBeVisible());
});

it('shows owned context only on explicit reads while followed action reads stay private', async () => {
  const f = await fixture();
  act(() => { f.store.setPendingSelections([], [f.selected.local_ref]); });
  await f.advance(12);
  expect(f.detailReads.length).toBeGreaterThan(0);
  expect(f.detailReads.every(r => !r.url.searchParams.has('include_context'))).toBe(true);
  expect(f.store.getSnapshot().actionPage?.observation).not.toHaveProperty('selected_context');
  act(() => { f.store.setPendingSelections([], []); });
  await f.open();
  expect(f.detailReads.at(-1)?.url.searchParams.get('include_context')).toBe('true');
  // The inspection is a Base UI Modal: it turns visible one tick after mount.
  await waitFor(() => expect(screen.getByText('printf selected-context')).toBeVisible());
  expect(screen.getByText(/No model \(native execution\)/)).toBeVisible();
  expect(screen.queryByText(/Model: command/)).toBeNull();
});
