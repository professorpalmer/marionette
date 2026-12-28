import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ExpertFindings } from '../components/ExpertEvidenceDetails';
import type { ExpertArtifact, ExpertMetadata, ExpertTask } from '../lib/expertMetadata';
import { expertJobQuality, expertTaskFailures, expertTaskOutcome } from '../lib/expertOutcomeFacts';

const task = (id: string): ExpertTask => ({ id, role: 'auditor', instruction: 'Inspect', instruction_truncated: false,
  adapter: '', model: null, created_at: null, updated_at: null,
  usage: { tokens_in: null, tokens_out: null, est_cost_usd: null, estimated: null, cost_provenance: null } });
const artifact = (patch: Partial<ExpertArtifact> = {}): ExpertArtifact => ({ id: 'check', task_id: 'one', type: 'verification',
  created_by: 'worker', created_at: null, headline: 'Regression checks', detail: '12 tests passed', result: 'passed',
  failure: null, confidence: 1, model: null, adapter: null, policy: null, provider: null, role: null,
  est_cost_usd: null, rejected: [], check_result: 'passed', ...patch });
const expert = (artifacts: ExpertArtifact[] = [artifact()]): ExpertMetadata => ({ kind: 'available', reason: null,
  header: null, tasks: [task('one')], artifacts, coverage: { tasks: 'complete', artifacts: 'complete' }, quality: 'ok' });

describe('restored selected evidence', () => {
  it('requires relevant complete passing evidence and treats unknown checks honestly', () => {
    expect(expertJobQuality(expert())).toBe('ok');
    expect(expertJobQuality(expert([]))).toBe('unverified');
    expect(expertTaskOutcome(expert([]), 'one')).toBe('unverified');
    expect(expertJobQuality({ ...expert(), tasks: [task('one'), task('two')] })).toBe('unverified');
    const partial = { ...expert(), kind: 'partial', coverage: { tasks: 'complete', artifacts: 'partial' } } satisfies ExpertMetadata;
    expect(expertJobQuality(partial)).toBe('unverified');
    expect(expertTaskOutcome(partial, 'one')).toBe('unverified');
    expect(expertTaskOutcome(expert([artifact(), artifact({ id: 'unknown', check_result: 'unavailable', result: null })]), 'one')).toBe('unverified');
    render(<ExpertFindings expert={partial} />);
    expect(screen.getByRole('status')).toHaveTextContent('Incomplete evidence coverage');
  });
  it('prioritizes exact failure details and recognizes errors without a boolean check', () => {
    const facts = expert([artifact({ id: 'short', failure: 'turn_failed', detail: null }),
      artifact({ id: 'detail', type: 'error', check_result: 'unavailable', failure: 'auth_failure', detail: 'Exact task reason' })]);
    expect(expertTaskFailures(facts, 'one')[0]?.detail).toBe('Exact task reason');
    expect(expertTaskOutcome(facts, 'one')).toBe('degraded');
  });
});
