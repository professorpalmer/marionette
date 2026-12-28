import backend from './jobMetadata.backend.json';
import { describe, expect, it } from 'vitest';
import { advanceMetadataStream, initialMetadataStream, mergeMetadataRows, validateMetadataTarget, parseMetadataDetail, parseMetadataList, parseMetadataPins } from '../lib/jobMetadata';
import type { MetadataObservation, MetadataStreamState } from '../lib/jobMetadata';
import { context, detail, initial, list, selection, stream, summary, token } from './jobMetadata.fixtures';

describe('version 1 boundary', () => {
  it('the detail of a large swarm holds each worker', () => {
    const d = detail(), row = d.tasks.rows[0];
    d.tasks.rows = Array.from({ length: 250 }, (_, i) => ({ ...row, id: `task-${i}`, binding: { task_id: `task-${i}`, generation: 1, lease_id: null, owner: null } }));
    d.tasks.page = { ...d.tasks.page, outcome: 'complete', scanned: 255, next_cursor: null, checkpoint: d.tasks.page.revision };
    expect(parseMetadataDetail(d, context, selection(), { task_cursor: null, artifact_cursor: null }).tasks.rows).toHaveLength(250);
  });
});

describe('bounded reducer', () => {
  it.each([131, 1000])('advances %i rows one fixed page at a time with at most 200 retained', total => {
    let state: MetadataStreamState = initialMetadataStream(stream);
    let observations: MetadataObservation[] = [];
    let calls = 0;
    for (let offset = 0; offset < total; offset += 50) {
      const rows = Array.from({ length: Math.min(50, total - offset) }, (_, i) => summary(offset + i + 1));
      const raw = list(rows);
      raw.page = offset + rows.length < total
        ? { outcome: 'partial', revision: 10000, scanned: 51, checkpoint: 0, next_cursor: token(offset + 1) }
        : { outcome: 'complete', revision: 10000, scanned: rows.length, checkpoint: 10000, next_cursor: null };
      const parsed = parseMetadataList(raw, context, stream, state.traversal);
      const previous = state;
      state = advanceMetadataStream(state, parsed);
      observations = mergeMetadataRows(observations, parsed.rows).observations;
      expect(observations.length).toBeLessThanOrEqual(200);
      if (state.state === 'partial') { expect(state.checkpoint).toBe(0); expect(state.traversal.after_revision).toBe(previous.traversal.after_revision); }
      calls++;
    }
    expect(calls).toBe(Math.ceil(total / 50));
    expect(state.checkpoint).toBe(10000);
    expect(state.traversal).toEqual({ mode: 'changes', after_revision: 10000, cursor: null });
  });
});

it('parses real PM1.24 backend pages, signed cursor, details, pins and exact scope removal', () => {
  const c = { ...validateMetadataTarget({ session_id: backend.context.session_id, repo: backend.context.repo, scope: 'session' }), view_generation: backend.context.view_generation };
  const s = { store: { source: 'harness', state_id: backend.source.state_id }, status: null } satisfies Parameters<typeof initialMetadataStream>[0];
  const first = parseMetadataList(backend.first, c, s, initial);
  expect(first.rows).toHaveLength(50); expect(first.page.outcome).toBe('partial');
  const next = advanceMetadataStream(initialMetadataStream(s), first);
  const second = parseMetadataList(backend.second, c, s, next.traversal);
  expect(second.rows).toHaveLength(1); expect(second.page.outcome).toBe('complete');
  const selected = { ...backend.selection, source: 'harness' } satisfies Parameters<typeof parseMetadataDetail>[2];
  expect(parseMetadataDetail(backend.detail, c, selected, { task_cursor: null, artifact_cursor: null }).tasks.rows).toHaveLength(1);
  expect(parseMetadataPins(backend.pins, c, [selected]).results[0].result.kind).toBe('present');
  const changed = parseMetadataList(backend.changes, c, s, { mode: 'changes', cursor: null, after_revision: second.page.checkpoint });
  expect(changed.rows).toHaveLength(1); expect(changed.rows[0].deleted).toBe(true);
  expect(JSON.stringify(changed)).not.toContain('foreign-private');
});
