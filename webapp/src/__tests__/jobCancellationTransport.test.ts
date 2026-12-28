import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../lib/api';
import { getJSON, postJSON } from '../lib/transport';
import { parseCancellationResult, type CancellationRequest } from '../lib/jobControl';
vi.mock('../lib/transport', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/transport')>(), getJSON: vi.fn(), postJSON: vi.fn(),
}));
const request: CancellationRequest = { request_id: 'one-request', selection: {
  version: 2, source: 'cli', repo: '/repo', session_id: 'session', job_ref: { job_id: 'job', state_id: 'store' },
  bindings: [{ task_id: 'task', generation: 3, lease_id: 'lease', owner: 'owner' }],
} };
function result() {
  return { ok: true, ...structuredClone(request), receipt: {
    request_id: request.request_id, job_ref: request.selection.job_ref,
    bindings: request.selection.bindings, revision: 1, outcome: 'requested', cleanup: 'unknown',
  } };
}
beforeEach(() => vi.resetAllMocks());
it('writes once and receipt reconciliation uses GET with captured context', async () => {
  vi.mocked(postJSON).mockResolvedValue(result()); vi.mocked(getJSON).mockResolvedValue(result());
  await api.requestCancellation(request); await api.cancellationReceipt(request);
  expect(postJSON).toHaveBeenCalledTimes(1);
  expect(postJSON).toHaveBeenCalledWith(expect.stringContaining('/api/swarm/cancel'), request,
    { sessionId: 'session', repo: '/repo' });
  expect(getJSON).toHaveBeenCalledWith(expect.stringContaining('/api/swarm/cancellation-receipt?'),
    { sessionId: 'session', repo: '/repo' });
});

it.each([
  ['a running worker that ended', { generation: 3, lease_id: 'lease', owner: 'owner' }, { generation: 3, lease_id: null, owner: null }, true],
  ['a queued worker that started', { generation: 3, lease_id: null, owner: null }, { generation: 4, lease_id: 'new', owner: 'w' }, true],
  ['a later attempt', { generation: 3, lease_id: null, owner: null }, { generation: 5, lease_id: 'new', owner: 'w' }, false],
  ['another lease', { generation: 3, lease_id: 'lease', owner: 'owner' }, { generation: 3, lease_id: 'other', owner: 'owner' }, false],
])('the receipt of a busy swarm follows its workers: %s', (_name, seen, used, accepted) => {
  const asked = structuredClone(request), value = result();
  asked.selection.bindings = value.selection.bindings = [{ task_id: 'task', ...seen }];
  value.receipt.bindings = [{ task_id: 'task', ...used }];
  if (accepted) expect(parseCancellationResult(value, asked).receipt.bindings[0]).toMatchObject(used);
  else expect(() => parseCancellationResult(value, asked)).toThrow();
});
