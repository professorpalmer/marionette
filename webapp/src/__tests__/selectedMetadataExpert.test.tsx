import backendWire from './fixtures/pm125-selected-metadata.json';
import { fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import SwarmPane from '../components/SwarmPane';
import { parseMetadataDetail, parseMetadataSelection } from '../lib/jobMetadata';
import type { MetadataDetail, MetadataSelection } from '../lib/jobMetadata';
import { parseCancellationResult, selectJobControl } from '../lib/jobControl';
import { expertDetail, expertMetadataFixture, expertSummary } from './metadataExpert.fixtures';
import { inspectHarnessJob, JobsInspectHarness } from './jobsInspectHarness';
import { context, token } from './jobMetadata.fixtures';
import type { HistoryLane, SelectedEconomics, SelectedHistory, SelectedMetric } from '../lib/selectedMetadataEvidence';

const selected: MetadataSelection = { repo: context.repo, session_id: context.session_id, source: 'harness',
  job_ref: { job_id: 'job_expert', state_id: 'store-A', version: 2, incarnation: '12345678-1234-4234-8234-123456789abc' } };
const other: MetadataSelection = { ...selected, job_ref: { ...selected.job_ref, version: 2, incarnation: '22345678-1234-4234-8234-123456789abc' } };
const unknown: SelectedMetric = { total: null, state: 'unknown', known_selected: null, unknown_selected: null, estimated_selected: null, conflicting_selected: null };
const measuredZero: SelectedMetric = { total: 0, state: 'measured', known_selected: 1, unknown_selected: 0, estimated_selected: 0, conflicting_selected: 0 };
function cost(selection = selected): SelectedEconomics {
  return { kind: 'available', job_ref: selection.job_ref, outcome: 'available', source: 'terminal_receipt', coverage: 'selected_receipt',
    summary_revision: 8, receipt_digest: 'a'.repeat(64), selected_count: 1, reason: null, retry_after_ms: null,
    totals: { tokens_in: unknown, tokens_out: unknown, cache_read_tokens: unknown, cache_write_tokens: unknown,
      api_cost_usd: unknown, plan_marginal_cost_usd: measuredZero, api_equivalent_cost_usd: { ...measuredZero, total: 7, state: 'estimated', estimated_selected: 1 } } };
}
function history(selection = selected): SelectedHistory {
  const lane: HistoryLane = { page: { outcome: 'complete', next_cursor: null, scanned: 0, captured_count: 0, coverage: 'captured', complete_invocation_history: false }, rows: [] };
  return { kind: 'available', counts: { captured_attempts: 2, captured_runs: 0, captured_process_outcomes: 0, captured_observations: 0,
    outcome: 'available', coverage: 'captured', complete_invocation_history: false },
    attempts: { page: { ...lane.page, outcome: 'partial', next_cursor: token(), scanned: 1, captured_count: 2 }, rows: [
      { job_ref: selection.job_ref, kind: 'attempt', sequence: 1, facts: { attempt_id: 'attempt-1', adapter: 'codex', model: 'recorded-model' } },
    ] }, runs: lane, observations: lane, process_outcomes: lane };
}
function selectedDetail(selection = selected): MetadataDetail {
  return { ...expertDetail(selection, context), display: expertSummary(selection, 'Selected expert job').display,
    task_count: 1, artifact_count: 1, history: history(selection), cost: cost(selection) };
}
let fixture: Awaited<ReturnType<typeof expertMetadataFixture>> | undefined;
afterEach(() => { fixture?.dispose(); fixture = undefined; localStorage.clear(); });

it('rejects a history or economics receipt from a different incarnation and refuses invented unknown zero', () => {
  expect(parseMetadataDetail(selectedDetail(), context, selected, { task_cursor: null, artifact_cursor: null }).history.kind).toBe('available');
  expect(() => parseMetadataDetail({ ...selectedDetail(), cost: cost(other) }, context, selected, { task_cursor: null, artifact_cursor: null })).toThrow();
  expect(() => parseMetadataDetail({ ...selectedDetail(), history: history(other) }, context, selected, { task_cursor: null, artifact_cursor: null })).toThrow();
  const economics = cost();
  expect(() => parseMetadataDetail({ ...selectedDetail(), cost: { ...economics, totals: { ...economics.totals, api_cost_usd: { ...unknown, total: 0 } } } }, context, selected, { task_cursor: null, artifact_cursor: null })).toThrow();
});

it('preserves incarnation on scoped control requests and validates both acknowledgement identities', () => {
  const bindings = [{ task_id: 'task', generation: 1, lease_id: 'lease', owner: 'owner' }];
  const control = selectJobControl({ id: selected.job_ref.job_id, job_ref: selected.job_ref, source: 'harness', session_id: context.session_id,
    goal: 'expert', status: 'running', cancellation_view: { status: 'complete', limit: 200, bindings } }, context.repo, context.session_id);
  expect(control?.job_ref).toEqual(selected.job_ref);
  expect(selectJobControl({ id: selected.job_ref.job_id, job_ref: { job_id: selected.job_ref.job_id, state_id: selected.job_ref.state_id }, source: 'harness', session_id: context.session_id,
    goal: 'legacy', status: 'running', cancellation_view: { status: 'complete', limit: 200, bindings } }, context.repo, context.session_id)).toBeNull();
  if (!control || control.source === 'local') throw Error('Expected scoped PM control');
  const request = { selection: control, request_id: 'request-1' };
  const receipt = { job_ref: selected.job_ref, request_id: request.request_id, bindings, outcome: 'requested', revision: 1, cleanup: 'unknown' };
  expect(parseCancellationResult({ ok: true, selection: control, request_id: request.request_id, receipt }, request).receipt.job_ref).toEqual(selected.job_ref);
  expect(() => parseCancellationResult({ ok: true, selection: { ...control, job_ref: other.job_ref }, request_id: request.request_id, receipt }, request)).toThrow();
  expect(() => parseCancellationResult({ ok: true, selection: control, request_id: request.request_id, receipt: { ...receipt, job_ref: other.job_ref } }, request)).toThrow();
});

it('keeps two colliding selected inspections cached and does not consume a different selected cursor', async () => {
  const cli: MetadataSelection = { ...selected, source: 'cli', job_ref: { ...selected.job_ref, state_id: 'store-B' } };
  fixture = await expertMetadataFixture([expertSummary(selected, 'Harness selection'), expertSummary(cli, 'CLI selection')]);
  const f = fixture;
  f.selected.mockImplementation(async selection => ({ ...selectedDetail(selection), context: f.context() }));
  render(<f.Provider><JobsInspectHarness><SwarmPane /></JobsInspectHarness></f.Provider>);
  await screen.findByRole('button', { name: /Harness selection/ });
  inspectHarnessJob('harness', selected.job_ref.job_id);
  await screen.findByRole('region', { name: 'Selected job inspector' });
  inspectHarnessJob('cli', cli.job_ref.job_id);
  await waitFor(() => expect(screen.getAllByRole('region', { name: 'Selected job inspector' })).toHaveLength(2));
  expect(Object.keys(f.store.getSnapshot().detailCache)).toHaveLength(2);
  const first = within(screen.getByTestId(`dump-harness-${selected.job_ref.job_id}`)).getByRole('region', { name: 'Selected job inspector' });
  fireEvent.click(within(first).getByRole('button', { name: 'History', exact: true }));
  fireEvent.click(within(first).getByRole('button', { name: 'Next attempts' }));
  await waitFor(() => expect(f.selected).toHaveBeenCalledTimes(3));
  expect(f.selected.mock.calls[2][0]).toEqual(selected);
});

it('parses the actual PM a213 selected response produced by the Python bridge', () => {
  const context = { ...backendWire.context, scope: 'session' } satisfies Parameters<typeof parseMetadataDetail>[1];
  const selection = parseMetadataSelection(backendWire.selection, context);
  const parsed = parseMetadataDetail(backendWire.detail, context, selection, { task_cursor: null, artifact_cursor: null });
  expect(parsed.selection.job_ref.version).toBe(2);
  expect(parsed.display).toMatchObject({ kind: 'available', delivery: 'unverified', quality: 'unverified' });
  expect(parsed.artifacts.rows[0].check_result).toBe('unavailable');
  expect(parsed.history.kind).toBe('available');
  if (parsed.history.kind === 'unavailable') throw Error('Real captured history was rejected');
  expect(parsed.history.counts.captured_attempts).toBe(3);
  expect(parsed.history.observations.rows[0].facts.tokens_out).toBe(0);
  expect(parsed.history.runs.rows[0].completion?.outcome).toBe('legacy_unknown');
  expect(parsed.cost.kind).toBe('available');
  if (!('source' in parsed.cost)) throw Error('Real economics was rejected');
  expect(parsed.cost.source).toBe('terminal_receipt');
  expect(parsed.cost.totals?.tokens_out).toMatchObject({ total: 0, state: 'measured' });
  expect(parsed.cost.totals?.cache_read_tokens.total).toBeNull();
});
