import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { ExpertWorkers } from '../components/ExpertWorkerDetails';
import type { ExpertArtifact, ExpertMetadata, ExpertTask } from '../lib/expertMetadata';
import { parseExpertMetadata } from '../lib/expertMetadata';
import type { MetadataTask } from '../lib/jobMetadata';
import { resolveExpertRouting } from '../lib/expertRoutingFacts';

afterEach(cleanup);
function task(id = 'task-a', overrides: Partial<ExpertTask> = {}): ExpertTask {
  return { id, role: id, instruction: 'Exact worker instructions', instruction_truncated: false, adapter: 'agentic', model: null,
    created_at: null, updated_at: null, usage: { tokens_in: null, tokens_out: null, est_cost_usd: null, estimated: null, cost_provenance: null }, ...overrides };
}
function route(id: string, overrides: Partial<ExpertArtifact> = {}): ExpertArtifact {
  return { id, task_id: 'task-a', type: 'routing', created_by: 'router', created_at: null, headline: '', detail: null,
    result: null, failure: null, confidence: null, model: 'model-a', adapter: null, policy: null, provider: null, role: null,
    est_cost_usd: null, rejected: [], check_result: 'unavailable', ...overrides };
}
function expert(tasks: ExpertTask[], artifacts: ExpertArtifact[] = [], overrides: Partial<ExpertMetadata> = {}): ExpertMetadata {
  return parseExpertMetadata({ kind: 'available', reason: null, header: null, tasks, artifacts,
    coverage: { tasks: 'complete', artifacts: 'complete' }, quality: 'unverified', ...overrides });
}
function refs(tasks: ExpertTask[], status = 'running'): MetadataTask[] {
  return tasks.map(t => ({ id: t.id, status, stamp: 'known', revision: 1, binding: null }));
}

describe('restored current expert worker routing', () => {
  it('associates only a unique normalized role and never steals an explicit task id', () => {
    const tasks = [task('a', { role: 'Reviewer' }), task('b', { role: 'builder' })];
    const result = resolveExpertRouting(expert(tasks, [route('role', { task_id: null, role: ' reviewer ' }),
      route('foreign', { task_id: 'other', role: 'builder', model: 'foreign' })]));
    expect(result.routingForTask.get('a')?.id).toBe('role');
    expect(result.routingForTask.has('b')).toBe(false);
    expect(result.unmatched.map(r => r.id)).toEqual(['foreign']);
    const ambiguous = resolveExpertRouting(expert([task('a', { role: 'same' }), task('b', { role: 'same' })], [route('r', { task_id: null, role: 'same' })]));
    expect(ambiguous.routingForTask.size).toBe(0);
    const partial = resolveExpertRouting(expert([task()], [route('r', { task_id: null, role: 'task-a' })], { coverage: { tasks: 'partial', artifacts: 'complete' } }));
    expect(partial.routingForTask.size).toBe(0);
  });
  it('dedupes residual decisions in one note after workers and suppresses a supplied header duplicate', () => {
    const tasks = [task('task-a', { model: 'worker-model' })];
    const artifacts = [route('old', { task_id: 'orphan', model: 'old' }), route('final', { task_id: 'orphan', model: 'orphan-model', provider: 'openrouter' })];
    const { rerender } = render(<ExpertWorkers expert={expert(tasks, artifacts)} tasks={refs(tasks)} />);
    expect(screen.getByText('Unmatched routing · orphan-model · no matching worker')).toBeInTheDocument();
    expect(screen.queryByText('old')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Model: orphan-model')).not.toBeInTheDocument();
    const headerRoute = route('r', { task_id: null, model: 'glm-5.2', provider: 'openrouter', policy: 'balanced' });
    rerender(<ExpertWorkers expert={expert([], [headerRoute])} tasks={[]} headerModel="glm-5.2" />);
    expect(screen.queryByText(/Unmatched routing/)).not.toBeInTheDocument();
    rerender(<ExpertWorkers expert={expert([], [{ ...headerRoute, policy: 'explicit_pin' }])} tasks={[]} headerModel="glm-5.2" />);
    expect(screen.getByText(/Unmatched routing/)).toBeInTheDocument();
  });
  it('keeps failure information exact-task and updates expanded detail on poll', () => {
    const tasks = [task('a'), task('b')];
    const failure = route('f', { task_id: 'a', type: 'verification', check_result: 'failed', failure: 'auth_failure', detail: 'Expired credential' });
    const { rerender } = render(<ExpertWorkers expert={expert(tasks, [failure])} tasks={refs(tasks, 'complete')} />);
    fireEvent.click(screen.getByRole('button', { name: /^a / }));
    fireEvent.click(screen.getByRole('button', { name: /^b / }));
    expect(screen.getByText('Expired credential')).toBeInTheDocument();
    const second = screen.getByRole('button', { name: /^b / }).parentElement;
    if (!second) throw new Error('missing worker container');
    expect(within(second).queryByText('auth_failure')).not.toBeInTheDocument();
    rerender(<ExpertWorkers expert={expert(tasks, [{ ...failure, detail: 'Credential rejected' }])} tasks={refs(tasks, 'complete')} />);
    expect(screen.getByText('Credential rejected')).toBeInTheDocument();
    expect(screen.queryByText('Expired credential')).not.toBeInTheDocument();
  });
  it('does not call an unattested plan zero measured and allows an economics slot replacement', () => {
    const tasks = [task('task-a', { usage: { tokens_in: null, tokens_out: null, est_cost_usd: 0, estimated: true, cost_provenance: 'catalog' } })];
    const e = expert(tasks, [route('r', { detail: 'plan-billed in-subscription' })]);
    const { rerender } = render(<ExpertWorkers expert={e} tasks={refs(tasks)} />);
    fireEvent.click(screen.getByRole('button', { name: /task-a/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Worker usage' }));
    expect(screen.getByText('Plan-billed; provider cost unknown')).toBeInTheDocument();
    expect(screen.queryByText('Measured cost: $0')).not.toBeInTheDocument();
    rerender(<ExpertWorkers expert={e} tasks={refs(tasks)} renderUsage={({ task: worker, route: selectedRoute }) => <p>{worker.id} usage for {selectedRoute?.model}</p>} />);
    expect(screen.getByText('task-a usage for model-a')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Worker usage' })).not.toBeInTheDocument();
  });

});
