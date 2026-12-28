import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { navigationFixture } from './navigationProducer.fixtures';
import JobEvidence from '../components/JobEvidence';
import { fetchJobEvidence, type JobEvidenceData, type ConsumptionMetric } from '../lib/jobEvidence';

vi.mock('../lib/jobEvidence', () => ({ fetchJobEvidence: vi.fn() }));
const unknownMetric = {
  total: null, known_subtotal: null, status: 'unknown', known_attempts: 0,
  unknown_attempts: 0, estimated_attempts: 0, conflicting_attempts: 0,
} satisfies ConsumptionMetric;
const emptyConsumption = {
  tokens_in: unknownMetric, tokens_out: unknownMetric, cache_read_tokens: unknownMetric,
  cache_write_tokens: unknownMetric, api_cost_usd: unknownMetric,
  plan_marginal_cost_usd: unknownMetric, api_equivalent_cost_usd: unknownMetric,
};
const fixture: JobEvidenceData = {
  job_ref: { job_id: 'job-a', state_id: 'state-a' }, source: 'harness', status: 'completed',
  links: { request: null, turn: null, action: null, attempts: 'unavailable' },
  attempts: [], attempt_coverage: 'unverified', totals: { tasks: 1, artifacts: 1, attempts: 0 },
  tasks: [{ id: 'task-a', status: 'completed', attempt_count: 2 }],
  artifacts: [{ id: 'art-a', task_id: 'task-a', type: 'gate', presence: 'recorded', check_result: 'failed' }],
  truncated: false, cost: { selected_usd: null, total_attempt_usd: null, recorded_attempts: emptyConsumption, source: 'unavailable' },
  missing: ['No durable request link.'], provenance: 'Public store records.',
};
beforeEach(() => vi.clearAllMocks());
let navigation: Awaited<ReturnType<typeof navigationFixture>> | undefined;
afterEach(() => { navigation?.dispose(); navigation = undefined; });

it('shows conflicting API coverage separately from measured plan zero and equivalent estimates', async () => {
  const consumption = {
    ...emptyConsumption,
    api_cost_usd: { ...unknownMetric, unknown_attempts: 1, conflicting_attempts: 1 },
    plan_marginal_cost_usd: { ...unknownMetric, total: 0, known_subtotal: 0, status: 'measured', known_attempts: 1 },
    api_equivalent_cost_usd: { ...unknownMetric, total: 9, known_subtotal: 9, status: 'estimated', known_attempts: 1, estimated_attempts: 1 },
  } satisfies JobEvidenceData['cost']['recorded_attempts'];
  vi.mocked(fetchJobEvidence).mockResolvedValue({ ...fixture,
    attempts: [{ attempt_id: 'attempt-a', run_id: 'run-a', task_id: 'task-a', adapter: 'local',
      provider: 'provider', model: 'model', outcome: 'unavailable', consumption }],
    totals: { ...fixture.totals, attempts: 1 },
    cost: { ...fixture.cost, selected_usd: 3, recorded_attempts: consumption },
  });
  render(<JobEvidence stateId="state-a" jobId="job-a" sessionId="session-a" repo="/repo" source="harness" />);
  fireEvent.click(screen.getByRole('button', { name: 'Evidence' }));
  expect(await screen.findByText('Selected delivery cost: $3.000000')).toBeInTheDocument();
  expect(screen.getByText('Recorded API subtotal: unknown.')).toBeInTheDocument();
  expect(screen.getByText('0 known attempts; 1 unknown; 0 estimated; 1 conflicting.')).toBeInTheDocument();
  expect(screen.getByText('Recorded plan marginal subtotal: $0.000000 (measured).')).toBeInTheDocument();
  expect(screen.getByText('API-equivalent estimate')).toBeInTheDocument();
  expect(screen.getByText('$9.000000; not spend')).toBeInTheDocument();
  expect(screen.getByText('Outcome unavailable.')).toBeInTheDocument();
});
