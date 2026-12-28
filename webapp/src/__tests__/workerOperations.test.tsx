import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import WorkerOperations from '../components/WorkerOperations';
import { parseWorkerOperations } from '../lib/workerOperations';
import type { WorkerOperationsSnapshot } from '../lib/workerOperations';
import type { MetadataSelection } from '../lib/jobMetadata';
import { getJSON } from '../lib/transport';
import { context } from './jobMetadata.fixtures';

vi.mock('../lib/transport', () => ({ getJSON: vi.fn() }));
const selected: MetadataSelection = { repo: context.repo, session_id: context.session_id, source: 'harness',
  job_ref: { job_id: 'job_operations', state_id: 'store-A', version: 2, incarnation: '12345678-1234-4234-8234-123456789abc' } };
const other: MetadataSelection = { ...selected, job_ref: { ...selected.job_ref, version: 2, incarnation: '22345678-1234-4234-8234-123456789abc' } };
function snapshot(selection = selected): WorkerOperationsSnapshot {
  const unsupported = { state: 'unsupported', reason: 'public_operations_contract_required' } satisfies WorkerOperationsSnapshot['capabilities']['quality_loop'];
  return { version: 1, context, selection, kernel_version: '1.27.22', lifecycle: 'complete',
    capabilities: { verdicts: { state: 'available', reason: null }, quality_loop: unsupported, cleanup: unsupported,
      failure_routes: unsupported, steering: unsupported, claims: unsupported },
    ledger: { outcome: 'complete', rows: [], next_cursor: null, scanned: 0, coverage: 'page', reason: null },
    verdict: { state: 'missing', authority: 'worker_advisory' }, accounting: 'references_only' };
}
function withVerdict(value = 'PASS'): WorkerOperationsSnapshot {
  const snap = snapshot();
  if (value !== 'PASS' && value !== 'FAIL' && value !== 'PARTIAL' && value !== 'unknown') throw Error('test verdict');
  return { ...snap, verdict: { state: 'recorded', authority: 'worker_advisory' },
    ledger: { ...snap.ledger, scanned: 1, rows: [{ id: 'artifact-1', kind: 'verdict', task_id: 'task-1',
      created_at: '2026-09-16T00:00:00Z', verdict: value, reason: 'Seeded review', reason_truncated: false, advisory: true }] } };
}
function openOperations() {
  const summary = screen.getByText('Worker operations', { selector: 'summary' });
  const details = summary.closest('details');
  if (!details) throw Error('missing details');
  details.open = true;
  fireEvent(details, new Event('toggle'));
}
beforeEach(() => { vi.mocked(getJSON).mockReset(); });
afterEach(cleanup);

it('rejects other stores, reused job ids, sessions and ABA generations at the response boundary', () => {
  const original = snapshot();
  for (const value of [snapshot(other), { ...original, selection: { ...selected, source: 'cli' } },
    { ...original, context: { ...context, session_id: 'session-B' } },
    { ...original, context: { ...context, repo: '/different' } },
    { ...original, context: { ...context, view_generation: 'generation-2' } }]) {
    expect(() => parseWorkerOperations(value, context, selected)).toThrow();
  }
});

it('pages by replacing the bounded ledger and displays FAIL and PARTIAL as supplied', async () => {
  const first = withVerdict('FAIL');
  first.ledger.outcome = 'partial'; first.ledger.next_cursor = 'cursor-1';
  vi.mocked(getJSON).mockResolvedValueOnce(first).mockResolvedValueOnce(withVerdict('PARTIAL'));
  render(<WorkerOperations context={context} selection={selected} />);
  openOperations();
  expect(await screen.findByText('task-1: FAIL')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Next operations page' }));
  expect(await screen.findByText('task-1: PARTIAL')).toBeVisible();
  expect(screen.queryByText('task-1: FAIL')).toBeNull();
  expect(within(screen.getByLabelText('Operations ledger')).getAllByText('Seeded review')).toHaveLength(1);
  expect(vi.mocked(getJSON).mock.calls[1][0]).toContain('cursor=cursor-1');
});
