import { afterEach, expect, it, vi } from 'vitest';
import type { Job } from '../lib/api';
import { fetchJobArtifacts } from '../lib/jobArtifacts';
import { gatherSessionArtifacts } from '../components/conversation/sessionArtifacts';
vi.mock('../lib/jobArtifacts', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/jobArtifacts')>(), fetchJobArtifacts: vi.fn(),
}));
afterEach(() => vi.resetAllMocks());
const job: Job = { id: 'job_one', goal: 'Review', status: 'completed', source: 'harness',
  session_id: 'A', job_ref: { job_id: 'job_one', state_id: 'state_a' } };
const opts = { display: [{ type: 'card', result: { artifacts: [{ type: 'note', headline: 'display' }] } }],
  jobIds: [job.id], jobs: [job], repo: '/A', sessionId: 'A', stillCurrent: () => true };
it('does not cache failed reads as loaded empty and permits another gather', async () => {
  vi.mocked(fetchJobArtifacts).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([{ type: 'note', headline: 'recovered' }]);
  expect((await gatherSessionArtifacts(opts)).at(-1)?.headline).toContain('unavailable');
  expect((await gatherSessionArtifacts(opts)).at(-1)?.headline).toBe('recovered');
});
