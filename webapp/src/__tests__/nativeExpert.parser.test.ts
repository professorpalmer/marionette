import { expect, it } from 'vitest';
import wire from './nativeExpert.backend.json';
import { parseLocalDetail } from '../lib/localJobMetadata';
import type { LocalDetail } from '../lib/localJobMetadata';
import type { MetadataContext } from '../lib/jobMetadata';
const context: MetadataContext = { ...wire.tasks.context, scope: 'session' };
const selected = wire.tasks.local_ref;
const parse = (value: unknown, lane: LocalDetail['lane'] = 'tasks') => parseLocalDetail(value, context, selected, lane);
it.each([
  { policy: 'x'.repeat(41) }, { detail: 'x'.repeat(513) }, { ordinal: -1 }, { ordinal: 0.5 },
  { task_id: null }, { association: 'guessed' }, { association: 'unavailable' },
  { model_kind: 'current' }, { est_cost_usd: -1 }, { created_by: {} },
])('rejects malformed routing facts %#', change => {
  expect(() => parse({ ...wire.routing, rows: [{ ...wire.routing.rows[0], ...change }] }, 'routing')).toThrow();
});
it('rejects unordered routing and mismatched revision, owner, lane and context', () => {
  expect(() => parse({ ...wire.routing, rows: [wire.routing.rows[0], wire.routing.rows[0]], page: { ...wire.routing.page, scanned: 2 } }, 'routing')).toThrow();
  expect(() => parse({ ...wire.tasks, summary: { ...wire.tasks.summary, revision: 3 } })).toThrow();
  expect(() => parse({ ...wire.tasks, local_ref: { ...selected, incarnation: 'other' } })).toThrow();
  expect(() => parse({ ...wire.tasks, context: { ...context, view_generation: 'other' } })).toThrow();
  expect(() => parse(wire.tasks, 'routing')).toThrow();
});

it.each([
  ['tasks', wire.tasks, 'tasks'],
  ['configured task', wire.configured_tasks, 'tasks'],
  ['forecast', wire.routing, 'routing'],
  ['reconciled route', wire.reconciled_routing, 'routing'],
] as const)('preserves every emitted %s row exactly through the parser', (_name, response, lane) => {
  const parsed = parseLocalDetail(response, { ...response.context, scope: 'session' }, response.local_ref, lane);
  expect(parsed.rows).toEqual(response.rows);
});
