import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import MetadataActivity from '../components/conversation/MetadataActivity';
import { JobMetadataContext, metadataJobs, useSharedJobMetadata } from '../lib/jobMetadataContext';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { JobMetadataClient } from '../lib/jobMetadata';
import { CombinedMetadataFixture } from './metadataMigration.fixtures';
import { context, list, summary } from './jobMetadata.fixtures';

const stores: JobMetadataStore[] = [];
afterEach(() => { cleanup(); stores.splice(0).forEach(store => store.dispose()); Reflect.deleteProperty(window, 'harnessIPC'); vi.restoreAllMocks(); });

function Rail({ sessionId, empty }: { sessionId: string; empty: boolean }) {
  const { state } = useSharedJobMetadata();
  return <div data-testid="composer-context" className="max-h-[25dvh] overflow-y-auto">
    <MetadataActivity key={sessionId} jobs={empty ? [] : metadataJobs(state)} />
  </div>;
}
async function fixture() {
  const wire = new CombinedMetadataFixture(); wire.total = 1;
  let removed = false;
  Object.defineProperty(window, 'harnessIPC', { configurable: true, value: { endpointHeaders: true,
    requestJSON: async (method: string, path: string, body: unknown) => {
      const url = new URL(path, 'http://fixture');
      if (removed && url.pathname === '/api/jobs/metadata') return wire.response({
        ...list([]), rows: [{ selection: { ...summary().selection, job_ref: { ...summary().selection.job_ref, version: 2, incarnation: '12345678-1234-4234-8234-123456789abc' } }, revision: 20000, deleted: true }], mode: url.searchParams.get('mode'),
        page: { outcome: 'complete', revision: 20000, checkpoint: 20000, scanned: 1, next_cursor: null },
      });
      return wire.request(method, path, body);
    },
  } });
  const store = new JobMetadataStore(new JobMetadataClient(1000)); stores.push(store);
  store.setTarget(context); await store.readView(); await store.advance();
  const tree = (empty = false, sessionId = context.session_id) => <JobMetadataContext.Provider value={store}><Rail empty={empty} sessionId={sessionId} /></JobMetadataContext.Provider>;
  const result = render(tree());
  return { store, wire, remove: () => { removed = true; wire.total = 0; }, rerender: (empty = false, sessionId = context.session_id) => result.rerender(tree(empty, sessionId)) };
}

it('preserves inspection when real store tombstones remove the last observed job', async () => {
  const f = await fixture();
  fireEvent.click(screen.getByRole('button', { name: 'PM harness job · running' }));
  const epoch = f.store.getSnapshot().contextEpoch;
  f.remove();
  for (let i = 0; i < 8; i++) await act(async () => { await f.store.advance(); });
  expect(metadataJobs(f.store.getSnapshot())).toEqual([]);
  expect(f.store.getSnapshot().contextEpoch).toBe(epoch);
  await waitFor(() => expect(screen.getByRole('dialog', { name: 'Selected job inspection' })).toBeVisible());
  expect(screen.getByText(/Lifecycle: running/)).toBeVisible();
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  await waitFor(() => expect(screen.getByRole('region', { name: 'Observed job activity' })).toHaveFocus());
});
