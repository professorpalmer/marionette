import { act, fireEvent, render, screen, waitFor, cleanup } from "@testing-library/react";

import { beforeEach, expect, it, vi, afterEach } from "vitest";

import SwarmPane from "../components/SwarmPane";

import { api, type Job } from "../lib/api";

import { fetchJobArtifacts } from "../lib/jobArtifacts";

import { dispatchProjectSelected } from "../lib/panelTransition";

import { clearSWRCache } from "../lib/useStaleWhileRevalidate";
import { JobsInspectHarness } from "./jobsInspectHarness";

import { expertDetail, expertMetadataFixture, expertSummary } from "./metadataExpert.fixtures";

import type { MetadataDetail, MetadataSelection } from "../lib/jobMetadata";

import { metadataSelectionKey } from "../lib/jobMetadata";

vi.mock('../lib/jobArtifacts', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/jobArtifacts')>(), fetchJobArtifacts: vi.fn(),
}));

vi.mock('../lib/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../lib/api')>();
  return { ...actual, api: { ...actual.api, swarmLive: vi.fn(), sessions: vi.fn(), artifacts: vi.fn() } };
});

const base: Job = { id: 'job_same', job_ref: { job_id: 'job_same', state_id: 'state_a' },
  source: 'harness', session_id: 'A', status: 'running', goal: 'Inspect A', artifacts_complete: false };

function rows(jobs: Job[]) {
  vi.mocked(api.swarmLive).mockResolvedValue({ session: { tokens_used: 0, est_cost_usd: 0 }, jobs });
}

async function expand(name: string) {
  const row = await screen.findByRole('button', { name: new RegExp(name) });
  if (row.getAttribute('aria-expanded') === 'false') fireEvent.click(row);
}

function JobsPane() {
  return <JobsInspectHarness><SwarmPane /></JobsInspectHarness>;
}

beforeEach(() => {
  vi.resetAllMocks(); localStorage.clear(); sessionStorage.clear(); clearSWRCache();
  dispatchProjectSelected('/A');
  vi.mocked(api.sessions).mockResolvedValue([{ id: 'A', active: true, title: 'A' }]);
  rows([base]);
});

const selection: MetadataSelection = { job_ref: { job_id: base.id, state_id: 'state_a' },
  source: 'harness', repo: '/A', session_id: 'A' };

let metadata: Awaited<ReturnType<typeof expertMetadataFixture>> | undefined;

afterEach(() => { cleanup(); metadata?.dispose(); metadata = undefined; vi.restoreAllMocks(); });

it('fences an old response when a colliding job is selected in another session', async () => {
  metadata = await expertMetadataFixture([expertSummary(selection, 'Inspect A')]);
  const fixture = metadata;
  const old = expertDetail(selection, fixture.context());
  old.artifacts.rows[0].id = 'Private A result';
  let release: (value: MetadataDetail) => void = () => {};
  fixture.selected.mockReturnValueOnce(new Promise(resolve => { release = resolve; }));
  render(<fixture.Provider><JobsPane /></fixture.Provider>); await expand('Inspect A');
  fireEvent.click(screen.getAllByRole('button', { name: 'Inspect tasks and artifacts' })[0]);
  await waitFor(() => expect(fixture.selected).toHaveBeenCalledTimes(1));
  const next: MetadataSelection = { ...selection, session_id: 'B', job_ref: { job_id: base.id, state_id: 'state_b' } };
  // The shared owner serializes reads; change context before releasing the old wire response.
  act(() => fixture.store.setTarget({ repo: next.repo, session_id: next.session_id, scope: 'all' }));
  await act(async () => { release(old); });
  await waitFor(() => expect(fixture.store.getSnapshot().working).toBe(false));
  expect(fixture.store.getSnapshot().detailCache).toEqual({});
  await fixture.replace([expertSummary(next, 'Inspect B')]);
  await expand('Inspect B');
  fireEvent.click(screen.getAllByRole('button', { name: 'Inspect tasks and artifacts' })[0]);
  await waitFor(() => expect(fixture.selected).toHaveBeenCalledTimes(2));
  await screen.findByRole('region', { name: 'Selected job inspector' });
  expect(screen.queryByText(/Private A result/)).not.toBeInTheDocument();
  expect(fixture.store.getSnapshot().detailCache[metadataSelectionKey(selection)]).toBeUndefined();
  expect(fixture.selected).toHaveBeenLastCalledWith(next, expect.objectContaining({ task_cursor: null, artifact_cursor: null }));
  expect(fetchJobArtifacts).not.toHaveBeenCalled();
  expect(api.swarmLive).not.toHaveBeenCalled();
  expect(api.artifacts).not.toHaveBeenCalled();
});
