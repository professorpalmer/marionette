import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { MetadataInspection } from '../components/MetadataJobs';
import { metadataJobs } from '../lib/jobMetadataContext';
import { expertMetadataFixture, expertSummary } from './metadataExpert.fixtures';
import { nativeExpertFixture, capturedModelDetail } from './nativeExpert.fixtures';
import { token } from './jobMetadata.fixtures';
let fixture: Awaited<ReturnType<typeof expertMetadataFixture>> | Awaited<ReturnType<typeof nativeExpertFixture>> | undefined;
afterEach(() => { cleanup(); fixture?.dispose(); fixture = undefined; localStorage.clear(); });
async function setup() { fixture = await nativeExpertFixture(); return fixture; }
it('keeps forecast unavailable after an expired selected read', async () => {
  const f = await setup();
  await act(async () => { f.store.selectLocal(f.local_ref, 'tasks'); await f.store.readLocalDetail(); });
  await act(async () => { f.store.selectLocal(f.local_ref, 'routing'); await f.store.readLocalDetail(); });
  const original = f.request.getMockImplementation();
  if (!original) throw Error('Missing responder');
  f.request.mockImplementation(async (method, path) => path.includes('/local/detail') ? { ...f.response('routing'), summary: undefined,
    rows: [], page: { ...f.response('routing').page, outcome: 'expired', scanned: 0 } } : original(method, path));
  await act(async () => { await f.store.readLocalDetail(); });
  expect(f.store.getSnapshot().localDetail?.summaryFreshness).toBe('stale');
  expect(f.store.getSnapshot().localDetail?.laneFreshness).toBe('stale');
});
it('keeps separate captured attempt models historical even with partial coverage and a matching task', async () => {
  // Pure PM fixture (no nativeExpert local rows) — same path as selectedMetadataExpert.
  const selected = { repo: '/repo', session_id: 'sess-test', source: 'harness' as const,
    job_ref: { job_id: 'job_1', state_id: 'store-A', version: 2 as const, incarnation: '12345678-1234-4234-8234-123456789abc' } };
  fixture = await expertMetadataFixture([expertSummary(selected, 'Historical model inspection')]);
  const f = fixture;
  f.selected.mockImplementation(async value => {
    const detail = capturedModelDetail(value, f.context());
    const attempt = detail.history.attempts.rows[0];
    return { ...detail, history: { ...detail.history, attempts: { ...detail.history.attempts,
      page: { ...detail.history.attempts.page, outcome: 'partial', next_cursor: token(), scanned: 2, captured_count: 3 },
      rows: [attempt, { ...attempt, sequence: attempt.sequence + 1, facts: { ...attempt.facts, model: 'other-recorded-model', attempt_id: 'second-attempt' } }] } } };
  });
  const job = metadataJobs(f.store.getSnapshot()).find(row => row.id === 'job_1');
  if (!job) throw Error('Missing harness job');
  render(<f.Provider><MetadataInspection job={job} /></f.Provider>);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Inspect tasks and artifacts' })).not.toBeDisabled());
  const inspector = await screen.findByRole('region', { name: 'Selected job inspector' });
  expect(screen.queryByTitle('Model: grok-4-5')).toBeNull();
  fireEvent.click(within(inspector).getByRole('button', { name: 'Routing', exact: true }));
  expect(await screen.findByTitle('Model: grok-4-5')).toHaveTextContent('Historical model; current job and worker model unconfirmed');
  expect(screen.getByTitle('Model: other-recorded-model').parentElement).toHaveTextContent('second-attempt');
  expect(screen.getByRole('region', { name: 'Routing', exact: true })).toHaveTextContent('2 attempts shown; 3 captured.');
  expect(screen.getByRole('region', { name: 'Routing', exact: true })).toHaveTextContent('Page: partial');
  expect(screen.getByTitle('Model: grok-4-5').parentElement).toHaveTextContent(/Task: .+Run:/);
  fireEvent.click(within(inspector).getByRole('button', { name: 'Tasks', exact: true }));
  expect(screen.queryByTitle('Model: grok-4-5')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /task_.*queued/ }));
  expect(screen.getByText('Model, adapter and live progress unavailable.')).toBeVisible();
});
