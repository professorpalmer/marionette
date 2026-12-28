import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import CompactSwarmDashboard from '../components/CompactSwarmDashboard';
import type { ExpertMetadata, ExpertTask } from '../lib/expertMetadata';
import { producerTask } from './nativeExpert.fixtures';

afterEach(cleanup);

const task = (index: number): ExpertTask => ({
  id: `task-${index}`,
  role: `Worker ${index}`,
  instruction: `Instruction for worker ${index}`,
  instruction_truncated: false,
  adapter: 'codex',
  model: `model-${index}`,
  created_at: null,
  updated_at: null,
  usage: { tokens_in: 10, tokens_out: 5, est_cost_usd: null, estimated: null, cost_provenance: null },
});

const expert = {
  kind: 'available',
  reason: null,
  header: null,
  tasks: [1, 2, 3, 4, 5].map(task),
  artifacts: [1, 2, 3, 4, 5].map(index => ({
    id: `artifact-${index}`, task_id: `task-${index}`, type: 'FINDING', created_by: 'worker', created_at: `2026-09-10T0${index}:00:00Z`,
    headline: `Evidence ${index}`, detail: null, result: 'recorded', failure: null, confidence: null,
    model: null, adapter: null, policy: null, provider: null, role: null, est_cost_usd: null, rejected: [], check_result: 'unavailable' as const,
  })),
  coverage: { tasks: 'complete', artifacts: 'complete' },
  quality: 'unverified',
} satisfies ExpertMetadata;

it('keeps five assigned workers visible, then selects one without exposing instructions by default', () => {
  render(<CompactSwarmDashboard title="Five-worker routing" lifecycle="running" expert={expert}
    workerStatuses={new Map([['task-1', 'running'], ['task-2', 'queued'], ['task-3', 'complete'], ['task-4', 'failed'], ['task-5', 'unknown']])}
    headerModel="header-model" artifactCount={5} usage={75} />);
  const roster = screen.getByRole('group', { name: 'Workers' });
  for (const index of [1, 2, 3, 4, 5]) {
    expect(within(roster).getByText(`Worker ${index}`)).toBeVisible();
    expect(within(roster).getByTitle(`Model: model-${index}`)).toBeVisible();
  }
  expect(within(roster).getByText('running')).toBeVisible();
  expect(within(roster).getByText('queued')).toBeVisible();
  expect(within(roster).getByText('complete')).toBeVisible();
  expect(within(roster).getByText('failed')).toBeVisible();
  expect(within(roster).getByText('unknown')).toBeVisible();
  expect(screen.getByText(/0\/5 routes recorded/)).toBeVisible();
  expect(within(roster).getAllByText('assigned')).toHaveLength(5);
  expect(screen.queryByText('Instruction for worker 1')).toBeNull();

  const selected = within(roster).getByRole('button', { name: /Worker 4/ });
  selected.focus();
  expect(selected).toHaveFocus();
  fireEvent.click(selected);
  const inspector = screen.getByRole('region', { name: 'Selected worker' });
  expect(within(inspector).getByText('Worker 4')).toBeVisible();
  expect(within(inspector).getByText('Evidence 4 · unavailable')).toBeVisible();
  expect(within(inspector).queryByText('Instruction for worker 4')).toBeNull();
  fireEvent.click(within(inspector).getByText('Instruction'));
  expect(within(inspector).getByText('Instruction for worker 4')).toBeVisible();
});

it('uses routing… for an active expert worker without a recorded model', () => {
  const pending: ExpertMetadata = { ...expert, tasks: [{ ...task(1), model: '', adapter: 'codex' }], artifacts: [] };
  render(<CompactSwarmDashboard title="Pending route" lifecycle="running" expert={pending}
    workerStatuses={new Map([['task-1', 'running']])} />);
  expect(screen.getByText('routing…')).toBeVisible();
  expect(screen.queryByText(/unavailable/i)).toBeNull();
});

it('names a worker that the user stopped, and does not count it as a fault', () => {
  render(<CompactSwarmDashboard title="Stopped" lifecycle="failed" workerStatuses={new Map()}
    nativeTasks={[{ ...producerTask(), status: 'cancelled' }]} />);
  expect(within(screen.getByRole('group', { name: 'Workers' })).getByText('stopped')).toBeVisible();
  expect(screen.getByText(/1 stopped/)).toBeVisible();
  expect(screen.queryByText(/with issues/)).toBeNull();
});
