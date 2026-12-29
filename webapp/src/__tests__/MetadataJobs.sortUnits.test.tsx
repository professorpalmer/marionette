import { render } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import MetadataJobs from '../components/MetadataJobs';

const mocks = vi.hoisted(() => {
  const context = { repo: '/repo', session_id: 's1', view_generation: 'g', scope: 'all' };
  const local_ref = { job_id: 'local-new', incarnation: 'inc' };
  return {
    jobs: [
      { id: 'local-new', goal: 'new', status: 'completed', source: 'harness', session_id: 's1', metadata_key: '["local","inc","local-new"]', local_ref },
      { id: 'job_old', goal: 'old', status: 'complete', source: 'harness', session_id: 's1', metadata_key: 'pm-old' },
    ],
    state: {
      view: { kind: 'view', refresh: 'idle', context, target: context, view: { availability: 'known', missing: [], refreshing: false } },
      working: false, error: null, headerError: null, streams: [], contextEpoch: 0, localDetail: null, observedAt: { x: 1 }, stickyQuality: {},
      local: { state: 'ok', observedAt: 1, observations: [{ freshness: 'observed', observedAt: 1, row: { local_ref, created_at: 1800000000 } }] },
    },
  };
});

vi.mock('../lib/jobMetadataContext', async (original) => ({
  ...await original<typeof import('../lib/jobMetadataContext')>(),
  useSharedJobMetadata: () => ({ store: {}, state: mocks.state }),
  metadataJobs: () => mocks.jobs,
  metadataViewSessionId: () => 's1',
  currentExpert: () => undefined,
  currentHeader: (_state: unknown, key: string) => key === 'pm-old' ? { created_at: '2020-01-01T00:00:00Z', quality: 'ok' } : undefined,
}));

it('sorts a native job of today above a stored job of 2020', () => {
  const { container } = render(<MetadataJobs enabled />);
  const ids = Array.from(container.querySelectorAll('[data-job-id]')).map(row => row.getAttribute('data-job-id'));
  expect(ids).toEqual(['local-new', 'job_old']);
});
