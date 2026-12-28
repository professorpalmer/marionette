import sqlite from './expertSqlite.backend.json';
import backend from './expertCurrent.backend.json';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import MetadataJobs from '../components/MetadataJobs';
import { JobsInspectHarness } from './jobsInspectHarness';
import { currentExpert } from '../lib/jobMetadataContext';
import { metadataSelectionKey, parseMetadataDetail, parseMetadataList } from '../lib/jobMetadata';
import type { MetadataSelection } from '../lib/jobMetadata';
import type { ExpertArtifact } from '../lib/expertMetadata';
import { parseExpertHeader, parseExpertMetadata } from '../lib/expertMetadata';
import { currentFacts as facts, currentDetail as selected } from './expertCurrent.fixtures';
import { context, selection as legacySelection } from './jobMetadata.fixtures';
import { expertMetadataFixture, expertSummary } from './metadataExpert.fixtures';

function selection(n = 1): MetadataSelection { const s = legacySelection(n); return { ...s, job_ref: { ...s.job_ref, version: 2, incarnation: '12345678-1234-4234-8234-123456789abc' } }; }
async function expandAndInspect(name?: string | RegExp) {
  const jobs = name
    ? screen.queryAllByRole('button', { name }).filter((btn) => btn.getAttribute('aria-expanded') != null)
    : screen.queryAllByRole('button').filter((btn) => (
      btn.getAttribute('aria-expanded') === 'false' && (btn.getAttribute('aria-label') || '').includes(' · ')
    ));
  const job = jobs[0];
  if (job?.getAttribute('aria-expanded') === 'false') fireEvent.click(job);
  fireEvent.click((await screen.findAllByRole('button', { name: /Inspect (tasks and artifacts|actions)/ }))[0]);
  await screen.findByRole('region', { name: 'Selected job inspector' });
}
function inspected() {
  return within(screen.getByRole('region', { name: 'Selected job inspector' }));
}
let fixture: Awaited<ReturnType<typeof expertMetadataFixture>> | undefined;
afterEach(() => { cleanup(); fixture?.dispose(); fixture = undefined; localStorage.clear(); vi.restoreAllMocks(); });
async function setup(rows = [expertSummary(selection(), 'Audit auth flow')]) {
  const f = fixture = await expertMetadataFixture(rows);
  f.selected.mockImplementation(async s => ({ ...selected(facts(), s), context: f.context() }));
  return f;
}
const cursors = { task_cursor: null, artifact_cursor: null };
describe('current expert contract boundary', () => {
  it('parses the actual backend economics envelope and preserves provider-attested zero', () => {
    const expert = parseExpertMetadata(backend);
    const payload = selected(expert);
    const parsed = parseMetadataDetail(payload, context, selection(), cursors);
    expect(parsed.expert?.live_economics?.cost.selected_usd).toBe(0);
    expect(parsed.expert?.tasks[0].usage).toMatchObject({ tokens: 120, est_cost_usd: 0, cost_provenance: 'provider', source_artifact_id: 'artifact-1' });
    expect(parsed.expert?.header?.cost.source).toBe('unavailable');
    const foreign = structuredClone(backend); foreign.economics.tasks['task-1'].source_artifact_id = 'foreign';
    expect(parseExpertMetadata(foreign).tasks[0].usage.source_artifact_id).toBeNull();
  });
  it('binds current bodies to exact selected task and artifact refs and page revisions', () => {
    expect(parseMetadataDetail(selected(), context, selection(), cursors).expert?.tasks[0].model).toBe('gpt-6-astra');
    const bad = selected(); bad.expert!.tasks[0].id = 'foreign';
    expect(parseMetadataDetail(bad, context, selection(), cursors).expert?.kind).toBe('unavailable');
    const badLink = selected(); badLink.expert!.artifacts[0].task_id = 'foreign';
    expect(parseMetadataDetail(badLink, context, selection(), cursors).expert?.kind).toBe('unavailable');
    const badRevision = selected();
    badRevision.artifacts.page = { ...badRevision.artifacts.page, revision: badRevision.artifacts.page.revision + 1, checkpoint: badRevision.artifacts.page.revision + 1 };
    const skewed = parseMetadataDetail(badRevision, context, selection(), cursors);
    expect(skewed.expert?.kind).toBe('unavailable');
    expect(skewed.expert?.reason).toBe('lane_revision_skew');
    expect(() => parseMetadataDetail(selected(), context, { ...selection(), source: 'cli' }, cursors)).toThrow();
  });
  it('rejects unknown keys, unsafe timestamps, duplicate refs and invalid numeric facts', () => {
    expect(() => parseExpertMetadata({ ...facts(), secret: 'unexpected' })).toThrow();
    expect(parseExpertHeader({ ...facts().header, created_at: 'not-a-clock' })?.created_at).toBeNull();
    const duplicate = facts(); duplicate.tasks.push(duplicate.tasks[0]);
    expect(() => parseExpertMetadata(duplicate)).toThrow();
    const invalid = facts(); invalid.tasks[0].usage.tokens_in = Infinity;
    expect(() => parseExpertMetadata(invalid)).toThrow();
    invalid.tasks[0].usage.tokens_in = 1.5; expect(() => parseExpertMetadata(invalid)).toThrow();
  });
});
describe('original positive inspector requirements through parser/store/render', () => {
  it('drives the real SQLite list, pin and selected payload through parser/client/store/render', async () => {
    const ctx = { ...sqlite.context, scope: 'session' as const };
    const parsed = parseMetadataList(sqlite.list, ctx, { store: { source: 'harness', state_id: sqlite.selection.job_ref.state_id }, status: null }, { mode: 'snapshot', after_revision: 0, cursor: null });
    const rows = parsed.rows.filter(row => !row.deleted);
    const f = await setup(rows); const original = f.request.getMockImplementation()!;
    f.request.mockImplementation(async (method, path, body) => {
      const url = new URL(path, 'http://fixture');
      if (url.pathname.endsWith('/pins')) return { ...sqlite.pins, context: f.context() };
      if (url.pathname === '/api/jobs/metadata') return { ...sqlite.list, context: f.context(), mode: url.searchParams.get('mode'),
        rows: !url.searchParams.get('status') || url.searchParams.get('status') === sqlite.detail.lifecycle ? sqlite.list.rows : [],
      };
      return original(method, path, body);
    });
    f.selected.mockResolvedValue({ ...sqlite.detail, context: f.context() });
    await act(async () => { await f.store.advance(); await f.store.refreshHeaders(); });
    render(<f.Provider><JobsInspectHarness><MetadataJobs /></JobsInspectHarness></f.Provider>);
    await expandAndInspect(/Inspect consumer integration/);
    expect(await inspected().findByTitle('Model: gpt-6-astra')).toBeVisible();
    expect(inspected().getByText('100 compact')).toBeVisible();
    expect(inspected().getByText(/Compaction coverage: complete/)).toBeVisible();
    expect(document.querySelector('[data-job-id]')).toHaveAttribute('data-quality', 'degraded');
    fireEvent.click(inspected().getByRole('button', { name: /Reviewer/ }));
    const worker = within(inspected().getByRole('button', { name: /Reviewer/ }).closest('[data-task-id]')!);
    expect(worker.getByText('Inspect the real diff; token=REDACTED')).toBeVisible();
    expect(worker.getByText('smaller-model: insufficient context')).toBeVisible();
    expect(worker.getByText('Expected two rows; got one')).toBeVisible();
    fireEvent.click(worker.getByRole('button', { name: 'Show tokens and cost' }));
    expect(worker.getByText('Provider-reported cost $0')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Evidence', exact: true }));
    expect(within(screen.getByRole('region', { name: 'Job evidence' })).getByText('Recorded checks failed: 1')).toBeVisible();
  });
  it('rejects a regressing selected revision and keeps the last observation visibly stale', async () => {
    const f = await setup();
    await act(async () => { f.store.select(selection()); await f.store.readDetail(); });
    f.selected.mockImplementation(async s => ({ ...selected(facts('old'), s, 99), context: f.context() }));
    await act(async () => { await f.store.readDetail(); });
    expect(f.store.getSnapshot().detail).toMatchObject({ freshness: 'stale', observation: { expert: { tasks: [{ model: 'gpt-6-astra' }] } } });
    expect(currentExpert(f.store.getSnapshot(), metadataSelectionKey(selection()))).toBeUndefined();
  });
});

function route(model: string | null, patch: Partial<ExpertArtifact> = {}): ExpertArtifact {
  return { ...facts().artifacts[0], id: 'route', type: 'routing', created_by: 'router', headline: '', detail: null,
    result: null, failure: null, check_result: 'unavailable', model, ...patch };
}
describe('original worker routing requirements through the selected store', () => {
  const scenarios = [
    { name: "prefers final associated ROUTING over a stale task.model preview", routes: [route('final-model')], model: 'final-model' },
    { name: "shows one final model per worker when router and router-fallback both exist", routes: [route('first'), route('fallback', { id: 'fallback', created_by: 'router-fallback' })], model: 'fallback' },
    { name: "prefers router-escalation over fallback for the worker model", routes: [route('escalated', { created_by: 'router-escalation' }), route('fallback', { id: 'fallback', created_by: 'router-fallback' })], model: 'escalated' },
    { name: "shows a routed model as soon as ROUTING resolves by role", routes: [route('role-model', { task_id: null, role: 'Auditor' })], model: 'role-model' },
    { name: "prefers task.model over an engine-only ROUTING stamp while live", routes: [route('codex')], model: 'gpt-6-astra' },
  ];
  it('chooses escalation over fallback for a zero-task job header model', async () => {
    const f = await setup(); const expert = facts(); expert.tasks = []; expert.quality = 'unverified';
    expert.artifacts = [route('fallback', { task_id: null, created_by: 'router-fallback' }), route('escalated', { id: 'escalation', task_id: null, created_by: 'router-escalation' })];
    f.selected.mockImplementation(async s => ({ ...selected(expert, s), context: f.context() }));
    render(<f.Provider><JobsInspectHarness><MetadataJobs /></JobsInspectHarness></f.Provider>);
    await expandAndInspect(/Audit auth flow/);
    expect(await screen.findByTitle('Model: escalated')).toBeVisible();
    expect(screen.queryByTitle('Model: fallback')).toBeNull();
    expect(document.querySelectorAll('[data-worker-model-slot]')).toHaveLength(0);
  });
});
