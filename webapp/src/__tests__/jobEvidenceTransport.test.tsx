import { withEndpointDiscovery } from "./endpointFixture";
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import JobEvidence from '../components/JobEvidence';
import { type JobEvidenceData, type ConsumptionMetric } from '../lib/jobEvidence';
import { resetDiagnosticBus } from '../lib/operationalDiagnosticBus';

const unknownMetric = {
  total: null, known_subtotal: null, status: 'unknown', known_attempts: 0,
  unknown_attempts: 0, estimated_attempts: 0, conflicting_attempts: 0,
} satisfies ConsumptionMetric;
const emptyConsumption = {
  tokens_in: unknownMetric, tokens_out: unknownMetric, cache_read_tokens: unknownMetric,
  cache_write_tokens: unknownMetric, api_cost_usd: unknownMetric,
  plan_marginal_cost_usd: unknownMetric, api_equivalent_cost_usd: unknownMetric,
};
const selection = { stateId: 'state_a', jobId: 'job_a', sessionId: 'A', repo: '/A', source: 'harness' };
const unavailable = { code: 'job_evidence_unavailable', message: 'Unavailable' };
const data: JobEvidenceData = {
  job_ref: { job_id: 'job_a', state_id: 'state_a' }, source: 'harness', status: 'completed',
  links: { request: null, turn: null, action: null, attempts: 'unavailable' },
  attempts: [], attempt_coverage: 'unverified', totals: { tasks: 1, artifacts: 1, attempts: 0 },
  tasks: [{ id: 'task_a', status: 'completed', attempt_count: 1 }],
  artifacts: [{ id: 'gate_a', task_id: null, type: 'gate', presence: 'recorded', check_result: 'failed' }],
  cost: { selected_usd: 0, total_attempt_usd: null, recorded_attempts: emptyConsumption, source: 'terminal_cost_receipt' },
  missing: [], truncated: false, provenance: 'Public records',
};
function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'X-Correlation-Id': 'evidence-A' } });
}
afterEach(() => { cleanup(); resetDiagnosticBus(); vi.unstubAllGlobals(); Reflect.deleteProperty(window, 'harnessIPC'); });

it('retries in place and shows failed gates separately from lifecycle and zero cost', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(unavailable)).mockResolvedValueOnce(response(data));
  vi.stubGlobal('fetch', withEndpointDiscovery(fetch));
  render(<JobEvidence {...selection} />);
  const toggle = screen.getByRole('button', { name: 'Evidence' });
  fireEvent.click(toggle);
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Recorded checks failed: 1');
  expect(screen.getByText('Job: completed')).toBeInTheDocument();
  expect(screen.getByText('Selected delivery cost: $0.000000')).toBeInTheDocument();
  expect(screen.getByText(/No attempts recorded/)).toBeVisible();
  expect(screen.getByText(/task link missing/)).toBeVisible();
  const summary = screen.getByText('Record details');
  expect(summary.tagName).toBe('SUMMARY');
  expect(summary.parentElement?.tagName).toBe('DETAILS');
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  expect(document.getElementById(toggle.getAttribute('aria-controls') || '')).toContainElement(summary);
  expect(fetch).toHaveBeenCalledTimes(2);
});
