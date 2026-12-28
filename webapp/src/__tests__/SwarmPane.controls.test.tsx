import { fireEvent, render, screen, waitFor, within, cleanup } from "@testing-library/react";

import { beforeEach, expect, it, vi, afterEach } from "vitest";

import SwarmPane from "../components/SwarmPane";

import { api, type Job } from "../lib/api";

import { fetchJobArtifacts } from "../lib/jobArtifacts";

import { dispatchProjectSelected } from "../lib/panelTransition";

import { clearSWRCache } from "../lib/useStaleWhileRevalidate";

import { expertDetail, expertMetadataFixture, expertSummary } from "./metadataExpert.fixtures";

import type { MetadataSummary, MetadataSelection } from "../lib/jobMetadata";
import { JobsInspectHarness } from "./jobsInspectHarness";

vi.mock('../lib/jobArtifacts', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/jobArtifacts')>(), fetchJobArtifacts: vi.fn(),
}));

vi.mock('../lib/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../lib/api')>();
  return { ...actual, api: { ...actual.api, requestCancellation: vi.fn(), cancellationReceipt: vi.fn(), swarmCancel: vi.fn(), swarmLive: vi.fn(), sessions: vi.fn(), artifacts: vi.fn(), dashboard: vi.fn().mockResolvedValue({ ok: true, reused: true, host: "127.0.0.1", port: 8787, url: "http://127.0.0.1:8787/?embed=1", embed_url: "http://127.0.0.1:8787/?embed=1" }) } };
});

const base: Job = { id: 'job_same', job_ref: { job_id: 'job_same', state_id: 'state_a' },
  source: 'harness', session_id: 'A', status: 'running', goal: 'Inspect A', artifacts_complete: false,
  cancellation_view: { status: 'complete', limit: 200, bindings: [{ task_id: 'task', generation: 1, lease_id: 'lease', owner: 'owner' }] } };

let serial = 0;

function rows(jobs: Job[]) {
  vi.mocked(api.swarmLive).mockResolvedValue({ session: { tokens_used: 0, est_cost_usd: 0 }, jobs });
}

async function expand(name: string) {
  const row = await screen.findByRole('button', { name: new RegExp(name) });
  if (row.getAttribute('aria-expanded') === 'false') fireEvent.click(row);
}

beforeEach(() => {
  base.id = `job_same_${++serial}`;
  base.job_ref = { job_id: base.id, state_id: `state_${serial}` };
  vi.resetAllMocks(); localStorage.clear(); sessionStorage.clear(); clearSWRCache();
  dispatchProjectSelected('/A');
  vi.mocked(api.sessions).mockResolvedValue([{ id: 'A', active: true, title: 'A' }]);
  vi.mocked(api.dashboard).mockResolvedValue({
    ok: true, reused: true, host: "127.0.0.1", port: 8787,
    url: "http://127.0.0.1:8787/?embed=1", embed_url: "http://127.0.0.1:8787/?embed=1",
  });
  rows([base]);
  vi.mocked(fetchJobArtifacts).mockResolvedValue([]);
});

let metadata: Awaited<ReturnType<typeof expertMetadataFixture>> | undefined;

afterEach(() => { cleanup(); metadata?.dispose(); metadata = undefined; vi.unstubAllGlobals(); });

function selectedIdentity(source: 'harness' | 'cli' = 'harness'): MetadataSelection {
  return { repo: '/A', session_id: 'A', source,
    job_ref: { version: 2, job_id: base.id, state_id: source === 'cli' ? 'state_cli' : `state_${serial}`, incarnation: '11111111-1111-4111-8111-111111111111' } };
}

async function controlsFixture() {
  const fixture = await expertMetadataFixture([
    expertSummary(selectedIdentity(), 'Inspect A'), expertSummary(selectedIdentity('cli'), 'Inspect CLI'),
  ]);
  metadata = fixture;
  return fixture;
}

function controlRow(goal = 'Inspect A', source: 'harness' | 'cli' = 'harness'): MetadataSummary {
  return expertSummary({ repo: '/A', session_id: 'A', source, job_ref: {
    version: 2, job_id: base.id, state_id: source === 'cli' ? 'state_cli' : `state_${serial}`,
    incarnation: '12345678-1234-1234-1234-123456789abc',
  } }, goal);
}

async function mountControls(rows: MetadataSummary[]) {
  const fixture = await expertMetadataFixture(rows);
  metadata = fixture;
  render(<fixture.Provider><SwarmPane /></fixture.Provider>);
  return fixture;
}

function card(name: string) {
  const element = screen.getByRole('button', { name: new RegExp(`^${name} ·`) }).closest('[data-job-id]');
  if (!(element instanceof HTMLElement)) throw Error('Missing job card');
  return within(element);
}

async function inspectControl(name: string) {
  await expand(name);
  const cardEl = card(name).getByRole('button', { name: new RegExp(`^${name} ·`) }).closest('[data-job-id]');
  const jobId = cardEl?.getAttribute('data-job-id');
  const source = cardEl?.getAttribute('data-job-source');
  const inspectRoot = jobId ? screen.getByTestId(`inspect-${source}-${jobId}`) : document.body;
  await waitFor(() => expect(metadata?.store.getSnapshot().working).toBe(false));
  return within(inspectRoot).getByRole('button', { name: 'Stop selected workers' });
}

it('cancels only one of two rows sharing a job id', async () => {
  const cliRow = controlRow('Inspect CLI', 'cli');
  const f = await mountControls([controlRow(), cliRow]);
  vi.mocked(api.requestCancellation).mockReturnValue(new Promise(() => {}));
  const otherCancel = await inspectControl('Inspect A');
  const cancel = await inspectControl('Inspect CLI');
  expect(cancel).toHaveAttribute('aria-disabled', 'false');
  fireEvent.click(cancel);
  expect(api.requestCancellation).toHaveBeenCalledWith({ request_id: expect.any(String), selection: {
    version: 2, ...cliRow.selection, bindings: expertDetail(cliRow.selection, f.context()).tasks.rows.map(t => t.binding),
  } });
  expect(screen.getAllByText(/Awaiting cancellation acknowledgement/)).toHaveLength(1);
  expect(otherCancel).toHaveAttribute('aria-disabled', 'false');
  expect(api.swarmLive).not.toHaveBeenCalled();
  expect(fetchJobArtifacts).not.toHaveBeenCalled();
});

it.each(['legacy reference', 'cross project', 'foreign session', 'mismatched selected reference'])(
  'disables cancellation when the row cannot prove its identity: %s', async mode => {
    const row = controlRow('Inspect A', mode === 'cross project' ? 'cli' : 'harness');
    if (mode === 'legacy reference') row.selection = { ...row.selection, job_ref: { job_id: base.id, state_id: `state_${serial}` } };
    if (mode === 'foreign session') row.ownership = { ...row.ownership, session_id: 'foreign' };
    const f = await expertMetadataFixture([row]); metadata = f;
    if (mode === 'cross project') {
      const request = f.request.getMockImplementation();
      f.request.mockImplementation(async (method, path) => {
        const result = await request?.(method, path);
        if (!result || typeof result !== 'object') throw Error('Missing metadata response');
        if (path.includes('/view')) return { ...result, sources: [{ source: row.selection.source, state_id: row.selection.job_ref.state_id, cross_project: true, available: true }] };
        return result;
      });
      await f.observe();
    }
    if (mode === 'mismatched selected reference') f.selected.mockImplementation(async () => ({
      ...expertDetail(row.selection, f.context()), selection: { ...row.selection, job_ref: { ...row.selection.job_ref, job_id: 'different' } },
    }));
    render(<f.Provider><JobsInspectHarness><SwarmPane /></JobsInspectHarness></f.Provider>);
    if (mode === 'foreign session') fireEvent.click(screen.getByRole('button', { name: 'All projects' }));
    const cancel = await inspectControl('Inspect A');
    expect(cancel).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(cancel);
    expect(api.requestCancellation).not.toHaveBeenCalled();
    if (mode === 'cross project' || mode === 'foreign session') {
      expect(f.selected).not.toHaveBeenCalled();
      expect(f.request.mock.calls.filter(([, path]) => new URL(path, 'http://fixture').pathname.endsWith('/detail'))).toHaveLength(0);
    } else {
      expect(f.selected).toHaveBeenCalled();
    }
    expect(api.swarmLive).not.toHaveBeenCalled();
  });

it('retains the original request after ambiguous transport failure on the selected row', async () => {
  const fixture = await controlsFixture();
  vi.mocked(api.requestCancellation).mockRejectedValue(new Error('Connection lost'));
  render(<fixture.Provider><JobsInspectHarness><SwarmPane /></JobsInspectHarness></fixture.Provider>);
  await expand('Inspect CLI');
  const cliCard = screen.getByRole('button', { name: /Inspect CLI/ }).closest('[data-job-id]');
  const cli = screen.getByTestId(`inspect-${cliCard?.getAttribute('data-job-source')}-${cliCard?.getAttribute('data-job-id')}`);
  await waitFor(() => expect(within(cli).getByRole('button', { name: 'Stop selected workers' })).toBeVisible());
  const cancel = within(cli).getByRole('button', { name: 'Stop selected workers' });
  await waitFor(() => expect(cancel).toHaveAttribute('aria-disabled', 'false'));
  fireEvent.click(cancel);
  const message = await screen.findByText(/Stop unconfirmed/);
  expect(cli).toContainElement(message);
  const original = vi.mocked(api.requestCancellation).mock.calls[0][0];
  expect(original.selection).toEqual({ ...selectedIdentity('cli'), version: 2,
    bindings: expertDetail(selectedIdentity('cli'), fixture.context()).tasks.rows.map(task => task.binding) });
  fireEvent.click(cancel);
  await waitFor(() => expect(api.requestCancellation).toHaveBeenCalledTimes(2));
  expect(vi.mocked(api.requestCancellation).mock.calls[1][0]).toEqual(original);
  expect(api.swarmLive).not.toHaveBeenCalled();
});

it('opens Puppetmaster dashboard from the compact pill and never a job inspection overlay', async () => {
  const open = vi.spyOn(window, 'open').mockReturnValue(null);
  await mountControls([controlRow()]);
  await expand('Inspect A');
  expect(screen.queryByRole('dialog', { name: 'Selected job inspection' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Inspect tasks and artifacts' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'See in Puppetmaster dashboard' }));
  await waitFor(() => expect(api.dashboard).toHaveBeenCalled());
  open.mockRestore();
});
