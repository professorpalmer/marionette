import { currentFacts, currentDetail } from './expertCurrent.fixtures';
import { economicsNativeFixture, nativeEconomicsRow } from './frontend52-economics.fixtures';
import { identityTask, workerDetails } from './frontend52-identity.fixtures';
import { capturedRoutingFixture, referenceHash, routingReference } from './frontend52-routing.fixtures';
import { evidenceFixture, evidenceHash, evidenceSelection, qualityFixture, rejectQualityVerdicts } from './frontend52-evidence.fixtures';
import { JobsInspectHarness, openDumpInspector } from './jobsInspectHarness';
import { nativeExpertFixture } from './nativeExpert.fixtures';
import { act, fireEvent, render, screen, waitFor, cleanup, within } from "@testing-library/react";

import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

import SwarmPane, { jobDegradedWorkerCount, jobIdentifier, jobSavings, namedSavings, workerSpend, workerOutcome } from "../components/SwarmPane";

import { api, type Job } from "../lib/api";

import { dispatchProjectSelected } from "../lib/panelTransition";

import { clearSWRCache } from "../lib/useStaleWhileRevalidate";

import { fetchJobArtifacts } from "../lib/jobArtifacts";

import { expertMetadataFixture, expertSummary, expertDetail } from "./metadataExpert.fixtures";

import type { MetadataSummary, MetadataContext, MetadataSelection } from "../lib/jobMetadata";

import { swarmCacheFixture } from "./swarmCache.fixtures";
import { resetSlashMenuPrefsForTests } from "../components/conversation/slashMenuPrefs";

import { view as metadataView, view, selection } from "./jobMetadata.fixtures";

import { metadataSelectionKey } from "../lib/jobMetadata";

import { peekPendingSwarmNavigation, clearPendingSwarmOpenJob } from "../lib/pendingSwarmOpenJob";
import { openAgentSwarmJob } from "../lib/agentLinks";

import { nativeControlFixture, outcomeSummary } from "./outcomeControls.fixtures";

import { renderWorkerMetadata } from "./workerOutcomes.fixtures";

import type { SelectedMetric } from "../lib/selectedMetadataEvidence";

import { commandSplitFixture } from "./commandSplit.fixtures";

function expansionSummary(id: string, goal: string, repo = '/repo', lifecycle = 'running'): MetadataSummary {
  return { ...expertSummary({ ...selection(), repo, job_ref: { ...selection().job_ref, job_id: id,
    version: 2, incarnation: '12345678-1234-4234-8234-123456789abc' } }, goal), lifecycle };
}

function expansionStorageKey(repo = '/repo') {
  return `pmharness.metadata.jobs:${JSON.stringify([repo, selection().session_id])}`;
}

vi.mock("../lib/jobArtifacts", async importOriginal => ({
  ...await importOriginal<typeof import("../lib/jobArtifacts")>(), fetchJobArtifacts: vi.fn(),
}));

vi.mock("../lib/agentLinks", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/agentLinks")>();
  return { ...actual, openAgentUrlExternal: vi.fn() };
});

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      swarmLive: vi.fn(),
      swarmCancel: vi.fn(),
      artifacts: vi.fn(),
      dashboard: vi.fn().mockResolvedValue({
        ok: true, reused: true, host: "127.0.0.1", port: 8787,
        url: "http://127.0.0.1:8787/?job=job_live&embed=1",
        embed_url: "http://127.0.0.1:8787/?job=job_live&embed=1",
      }),
      sessions: vi.fn().mockResolvedValue([]),
    },
  };
});

const mockSwarmLive = vi.mocked(api.swarmLive);

const mockSwarmCancel = vi.mocked(api.swarmCancel);

const mockArtifacts = vi.mocked(api.artifacts);

function expectBefore(first: HTMLElement, second: HTMLElement) {
  expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
}

async function expandJob(name: string | RegExp) {
  const jobs = (await screen.findAllByRole("button", { name })).filter((btn) => btn.getAttribute("aria-expanded") != null);
  const job = jobs[0];
  if (!job) throw Error(`Missing job row ${String(name)}`);
  if (job.getAttribute("aria-expanded") === "false") {
    fireEvent.click(job);
  }
  return job;
}

function SwarmWithInspect({ enabled }: { enabled?: boolean }) {
  return <SwarmPane enabled={enabled} />;
}

function SwarmWithDump({ enabled }: { enabled?: boolean }) {
  return <JobsInspectHarness><SwarmPane enabled={enabled} /></JobsInspectHarness>;
}

describe("SwarmPane sort and filter controls", () => {
  let metadata: Awaited<ReturnType<typeof expertMetadataFixture>>;
  beforeEach(async () => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    sessionStorage.clear();
    clearSWRCache();
    const rows: MetadataSummary[] = [
      ["job-z", "Older active audit", "running"],
      ["job-a", "Newest active build", "running"],
      ["job-no-time", "Active job without timestamp", "running"],
      ["job-y", "Older completed review", "complete"],
      ["job-b", "Newest failed review", "failed"],
      ["job-c", "Degraded architecture review", "complete"],
    ].map(([id, goal, lifecycle]) => ({
      ...expertSummary({ repo: "/repo", session_id: "sess-test", source: "harness",
        job_ref: { job_id: id.replace("job-", "job_"), state_id: "store-A", version: 2,
          incarnation: "12345678-1234-4234-8234-123456789abc" } }, goal),
      lifecycle,
    }));
    metadata = await expertMetadataFixture(rows, { browser: true });
  });
  afterEach(() => {
    cleanup();
    resetSlashMenuPrefsForTests();
    metadata?.dispose();
    vi.unstubAllGlobals();
    expect(mockSwarmLive).not.toHaveBeenCalled();
    expect(mockArtifacts).not.toHaveBeenCalled();
    expect(fetchJobArtifacts).not.toHaveBeenCalled();
  });

  async function hydrateDates() {
    const rows = metadata.store.getSnapshot().observations.map(o => o.row);
    const original = metadata.request.getMockImplementation()!;
    metadata.request.mockImplementation(async (method, path, body) => {
      if (!path.endsWith('/pins')) return original(method, path, body);
      if (!body || typeof body !== 'object' || !('selections' in body) || !Array.isArray(body.selections)) throw Error('Missing selections');
      const requested = body.selections.map(s => rows.find(r => metadataSelectionKey(r.selection) === metadataSelectionKey(s))!);
      return { version: 1, context: metadata.context(), results: requested.map(row => ({ selection: row.selection, result: { kind: 'present', row: { ...row, header: { ...currentFacts().header,
        created_at: row.selection.job_ref.job_id === 'job_no-time' ? null : ['job_a', 'job_b'].includes(row.selection.job_ref.job_id) ? '2026-09-07T12:00:00Z' : '2026-09-01T12:00:00Z' } } } })) };
    });
    await act(async () => { await metadata.store.refreshHeaders(); });
  }
  it("sorts active and finished jobs newest-first by creation time", async () => {
    await hydrateDates();
    render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>);
    expectBefore(screen.getByRole('button', { name: /^Newest active build/ }), screen.getByRole('button', { name: /^Older active audit/ }));
    expectBefore(screen.getByRole('button', { name: /^Older active audit/ }), screen.getByRole('button', { name: /^Active job without timestamp/ }));
    expectBefore(screen.getByRole('button', { name: /^Newest failed review/ }), screen.getByRole('button', { name: /^Older completed review/ }));
  });

  it("filters by lifecycle without conflating failed and untrustworthy jobs", async () => {
    const row = metadata.store.getSnapshot().observations.find(o => o.row.selection.job_ref.job_id === 'job_c')!.row;
    const expert = currentFacts(); expert.quality = 'degraded'; expert.artifacts[0].check_result = 'failed';
    metadata.selected.mockResolvedValue({ ...currentDetail(expert, row.selection), context: metadata.context() });
    await act(async () => { metadata.store.select(row.selection); await metadata.store.readDetail(); });
    render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>);
    fireEvent.change(screen.getByLabelText('Filter jobs'), { target: { value: 'failed' } });
    expect(screen.getByRole('button', { name: /^Newest failed review ·/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: /^Degraded architecture review ·/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Newest active build ·/ })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Filter jobs'), { target: { value: 'complete' } });
    expect(screen.getByRole('button', { name: /^Degraded architecture review ·/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /^Older completed review ·/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: /^Newest failed review ·/ })).not.toBeInTheDocument();
    expect(screen.queryByText('Completed lifecycle does not establish successful verification.')).toBeNull();
    fireEvent.change(screen.getByLabelText('Filter jobs'), { target: { value: 'untrustworthy' } });
    expect(screen.getByRole('button', { name: /^Degraded architecture review ·/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: /^Newest failed review ·/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }));
    expect(screen.getByRole('button', { name: /^Newest failed review ·/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /^Degraded architecture review ·/ })).toBeVisible();
  });
});

describe("SwarmPane SWR cache first-open", () => {
  const REPO = "C:\\Users\\pwall\\Projects\\warm-swarm";
  let metadata: ReturnType<typeof swarmCacheFixture>;
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    clearSWRCache();
    metadata = swarmCacheFixture(REPO);
  });
  afterEach(async () => { cleanup(); vi.useRealTimers(); await metadata.settle(); metadata.dispose(); });

  it("does no hidden-pane polling and refreshes when enabled", async () => {
    vi.useFakeTimers();
    const rendered = render(<metadata.Provider><SwarmWithInspect enabled={false} /></metadata.Provider>);
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(metadata.fetch).not.toHaveBeenCalled();
    rendered.rerender(<metadata.Provider><SwarmPane enabled /></metadata.Provider>);
    await act(async () => { await metadata.store.ownerTick(); });
    expect(metadata.readView).toHaveBeenCalledTimes(1);
    expect(metadata.store.getSnapshot().error).toBeNull();
    expect(screen.getByRole('button', { name: /Initial A/ })).toBeInTheDocument();
    expect(mockSwarmLive).not.toHaveBeenCalled();
  });

  it("owns initial session cache and rejects a late previous-project reply", async () => {
    render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>);
    await act(async () => { await metadata.store.ownerTick(); });
    expect(screen.getByRole('button', { name: /Initial A/ })).toBeInTheDocument();
    expect(metadata.store.getSnapshot().observations[0].row.selection.session_id).toBe('A');
    let finish: (value: unknown) => void = () => {};
    let oldContext: MetadataContext | undefined;
    metadata.readView.mockImplementationOnce(captured => {
      oldContext = captured;
      return new Promise(resolve => { finish = resolve; });
    });
    let pending: Promise<void>;
    await act(async () => {
      metadata.target(REPO, 'old-pending', 'Late old project');
      pending = metadata.store.ownerTick();
    });
    await act(async () => {
      dispatchProjectSelected('/new-project');
      metadata.target('/new-project', 'B', 'Project B');
      finish({ ...metadataView(), context: oldContext });
      await pending;
      await metadata.store.ownerTick();
    });
    expect(screen.queryByText(/Late old project/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Project B/ })).toBeInTheDocument();
    expect(metadata.store.getSnapshot().observations.map(o => o.row.selection)).toEqual([
      expect.objectContaining({ repo: '/new-project', session_id: 'B' }),
    ]);
  });
});

describe("SwarmPane pin attribution", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("keeps captured identity scannable without inferring pin policy", async () => {
    const fixture = await capturedRoutingFixture({ artifacts: [routingReference()] });
    const worker = workerDetails("task-a", "running");
    expect(worker.details).not.toBeVisible();
    fireEvent.click(worker.button);
    expect(worker.details).toBeVisible();
    expect(within(worker.details).getByText("captured-model", { exact: true })).toBeVisible();
    expect(within(worker.details).getByText('openrouter', { exact: true })).toBeVisible();
    expect(within(worker.details).getByText('captured-provider', { exact: true })).toBeVisible();
    expect(within(worker.details).getByText(/Historical identity; current worker model unconfirmed/)).toBeVisible();
    expect(within(worker.details).getByText('Model, adapter and live progress unavailable.')).toBeVisible();
    expect(within(worker.details).getByText('run-task-a', { exact: true })).toBeVisible();
    expect(within(worker.details).getByText('Pin attribution unknown')).toBeVisible();
    expect(worker.details).not.toHaveTextContent('user_pin');
    fireEvent.click(within(fixture.inspector).getByRole('button', { name: 'Artifacts', exact: true }));
    const ref = screen.getByText("ROUTING / route-ref: unknown");
    fireEvent.click(ref);
    const record = ref.closest('details');
    if (!record) throw Error('Missing artifact disclosure');
    expect(record).toHaveAttribute('open');
    expect(within(record).getByText(referenceHash, { exact: true })).toBeVisible();
    expect(within(record).getByText('task-a', { exact: true })).toBeVisible();
    expect(within(record).getByText('Recorded; contents not independently verified. Artifact body unavailable.')).toBeVisible();
    fireEvent.click(within(fixture.inspector).getByRole('button', { name: 'Routing', exact: true }));
    const routing = screen.getByRole('region', { name: 'Routing' });
    expect(within(routing).getByText('Routing decisions and forecasts are unavailable. Captured attempt facts do not prove why a route was selected.')).toBeVisible();
    expect(fixture.selected).toHaveBeenCalledWith(fixture.selection, expect.objectContaining({ task_cursor: null, artifact_cursor: null }));
    expect(mockSwarmLive).not.toHaveBeenCalled();
    expect(mockArtifacts).not.toHaveBeenCalled();
    expect(fetchJobArtifacts).not.toHaveBeenCalled();
  });
});

describe("SwarmPane mid-run job-row meters", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("keeps native receipt dump off compact tracker cards", async () => {
    const row = nativeEconomicsRow('local-cost');
    row.economics = { kind: 'estimated', spend_usd: 0.05, estimated: true, cost_provenance: 'static',
      source: 'financial_receipt', estimated_savings_usd: 0.0553, route_forecast_usd: 0.1 };
    const fixture = await economicsNativeFixture([row]);
    const mounted = render(<fixture.Provider><SwarmPane /></fixture.Provider>);
    try {
      await expandJob(/^Provider worker · local-cost ·/);
      expect(screen.getByRole('button', { name: 'See in Puppetmaster dashboard' })).toBeVisible();
      expect(screen.queryByText('12,000 combined tokens · reported by native job')).not.toBeInTheDocument();
      expect(screen.queryByText(/This view does not calculate totals/)).not.toBeInTheDocument();
      expect(mockSwarmLive).not.toHaveBeenCalled();
    } finally { mounted.unmount(); fixture.dispose(); }
  });

  it("refuses visibility-only jobs in jobSavings totals", () => {
    const parts = jobSavings({
      id: "j-ext",
      goal: "x",
      status: "running",
      source: "cli",
      accounting_owned: false,
      routing_saved_usd: 1.25,
      routing_savings_basis: "estimated",
      cache_saved_usd: 0.05,
      tool_output_savings_usd: 0.01,
    } as Job);
    expect(parts.total).toBe(0);
  });

  it("refuses unknown routing basis in jobSavings totals", () => {
    const parts = jobSavings({
      id: "j1",
      goal: "x",
      status: "complete",
      routing_saved_usd: 1.25,
      routing_savings_basis: "unknown",
      cache_saved_usd: 0.05,
    } as Job);
    expect(parts.routing).toBe(0);
    expect(parts.modelSelection).toBe(0);
    expect(parts.total).toBeCloseTo(0.05, 8);
  });

  it("does not replace measured zero delegation with routing estimate", () => {
    const parts = jobSavings({
      id: "j1",
      goal: "x",
      status: "complete",
      delegation_saved_usd: 0,
      delegation_savings_basis: "actual_usage",
      routing_saved_usd: 1.25,
      routing_savings_basis: "estimated",
    } as Job);
    expect(parts.delegation).toBe(0);
    expect(parts.modelSelection).toBe(0);
    expect(parts.routing).toBeCloseTo(1.25, 8);
    expect(parts.total).toBe(0);
  });
});

let outcomeFixture: Awaited<ReturnType<typeof expertMetadataFixture>> | undefined;

afterEach(() => { cleanup(); outcomeFixture?.dispose(); outcomeFixture = undefined; });

describe("SwarmPane truthful failed vs cancelled chrome", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("paints true user cancel as cancelled and does not tally it as failed", async () => {
    outcomeFixture = await expertMetadataFixture([outcomeSummary('job-cancel', 'User aborted swarm', 'cancelled')]);
    render(<outcomeFixture.Provider><SwarmWithInspect /></outcomeFixture.Provider>);
    expect(screen.getByRole('button', { name: /Finished/ })).toBeVisible();
    expect(screen.getByText('1 cancelled')).toBeVisible();
    expect(screen.getByRole('button', { name: 'User aborted swarm · cancelled' })).toBeVisible();
    expect(screen.queryByText(/failed/)).not.toBeInTheDocument();
  });
});

describe("SwarmPane cancel Kill contract", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockSwarmCancel.mockReset();
  });

  it("rejected Kill clears cancelling and leaves Kill retryable", async () => {
    mockSwarmCancel.mockResolvedValue({ ok: false, error: 'not running' });
    const f = await nativeControlFixture();
    outcomeFixture = f;
    render(<f.Provider><SwarmWithInspect /></f.Provider>);
    await expandJob(/Provider worker/);
    const worker = await screen.findByRole('button', { name: /implement/ });
    fireEvent.click(worker);
    const kill = screen.getByRole('button', { name: 'Stop selected workers' });
    expect(kill).toBeEnabled();
    fireEvent.click(kill);
    expect(await screen.findByText('not running')).toBeVisible();
    expect(mockSwarmCancel).toHaveBeenCalledWith({ version: 1, source: 'local', repo: f.context().repo,
      session_id: f.context().session_id, local_incarnation: 'native-1', job_ref: { job_id: 'local-kill', state_id: null } });
    expect(kill).toBeEnabled();
    expect(screen.queryByText('Awaiting stop acknowledgement.')).not.toBeInTheDocument();
    fireEvent.click(kill);
    await waitFor(() => expect(mockSwarmCancel).toHaveBeenCalledTimes(2));
  });
});

describe("SwarmPane findings section collapse", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("loads selected artifact metadata only after explicit inspection of a finished job", async () => {
    const fixture = await evidenceFixture('Slim finished swarm');
    try {
      render(<fixture.Provider><SwarmWithDump /></fixture.Provider>);
      expect(screen.queryByText('Findings (1)')).not.toBeInTheDocument();
      await expandJob('Slim finished swarm · complete');
      expect(screen.queryByRole('region', { name: 'Selected job inspector' })).not.toBeInTheDocument();
      expect(screen.queryByText(evidenceHash)).not.toBeInTheDocument();
      openDumpInspector();
      await screen.findByText('Findings (1)');
      expect(fixture.selected).toHaveBeenCalledWith(evidenceSelection, expect.objectContaining({ task_cursor: null, artifact_cursor: null }));
      fireEvent.click(screen.getByRole('button', { name: 'Artifacts', exact: true }));
      fireEvent.click(screen.getByText('finding / harness-finding: unknown'));
      expect(screen.getByText(evidenceHash)).toBeVisible();
      expect(mockArtifacts).not.toHaveBeenCalled();
      expect(fetchJobArtifacts).not.toHaveBeenCalled();
      expect(mockSwarmLive).not.toHaveBeenCalled();
    } finally { cleanup(); fixture.dispose(); }
  });
});

describe("SwarmPane worker-owned routing surface", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("keeps selected receipt measured API zero with unknown plan marginal cost", async () => {
    const selected: MetadataSelection = { ...selection(), job_ref: { ...selection().job_ref,
      version: 2, incarnation: '12345678-1234-4234-8234-123456789abc' } };
    const metadata = await expertMetadataFixture([{
      ...expertSummary(selected, 'Selected worker cost'), lifecycle: 'complete',
    }]);
    const unknown: SelectedMetric = { total: null, state: 'unknown', known_selected: 0,
      unknown_selected: 1, estimated_selected: 0, conflicting_selected: 0 };
    const measuredZero: SelectedMetric = { total: 0, state: 'measured', known_selected: 1,
      unknown_selected: 0, estimated_selected: 0, conflicting_selected: 0 };
    metadata.selected.mockResolvedValue({
      ...expertDetail(selected, metadata.context()), lifecycle: 'complete',
      cost: { kind: 'available', outcome: 'available', job_ref: selected.job_ref,
        source: 'terminal_receipt', coverage: 'selected_receipt', summary_revision: 8,
        receipt_digest: 'a'.repeat(64), selected_count: 1, reason: null, retry_after_ms: null,
        totals: { tokens_in: unknown, tokens_out: unknown, cache_read_tokens: unknown,
          cache_write_tokens: unknown, api_cost_usd: measuredZero,
          plan_marginal_cost_usd: unknown, api_equivalent_cost_usd: unknown } },
    });
    const rendered = render(<metadata.Provider><SwarmWithDump /></metadata.Provider>);
    try {
      fireEvent.click(await screen.findByRole('button', { name: /^Selected worker cost/ }));
      const inspector = await screen.findByRole('region', { name: 'Selected job inspector' });
      fireEvent.click(within(inspector).getByRole('button', { name: 'Economics', exact: true }));
      expect(within(inspector).getByText('Selected API cost: $0 (measured).')).toBeVisible();
      expect(within(inspector).getByText('Selected plan marginal cost: unknown.')).toBeVisible();
      expect(within(inspector).getByText('Source: frozen terminal receipt. Selected records: 1.')).toBeVisible();
      expect(within(inspector).getByText('All-attempt spend: unknown; invocation coverage is unverified.')).toBeVisible();
      expect(metadata.selected).toHaveBeenCalledWith(selected, expect.objectContaining({ task_cursor: null, artifact_cursor: null }));
      expect(mockSwarmLive).not.toHaveBeenCalled();
      expect(mockArtifacts).not.toHaveBeenCalled();
    } finally {
      rendered.unmount();
      metadata.dispose();
    }
  });
});

describe("SwarmPane worker progress", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("labels failed workers separately from completed ones", async () => {
    await renderWorkerMetadata('Mixed worker outcomes', 'running', ['completed', 'failed', 'running']);
    expect(screen.getByText("Workers (3)")).toBeInTheDocument();
    expect(screen.getByLabelText("Workers")).toHaveTextContent("2/3");
    expect(screen.getByText("t2: failed")).toBeInTheDocument();
    expect(screen.getByLabelText("Workers")).toHaveTextContent("1 completed · 1 failed");
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });
});

describe("SwarmPane worker outcome hierarchy", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("maps lifecycle and exact-task artifacts in workerOutcome", () => {
    const complete = { id: "t", status: "complete", role: "w", instruction: "", adapter: "agentic" };
    const idle = { id: "t", status: "queued", role: "w", instruction: "", adapter: "agentic" };
    const failedArt = { type: "verification", headline: "", result: "failed" as const };
    expect(workerOutcome(complete, failedArt)).toBe("degraded");
    expect(workerOutcome(complete, { type: "verification", headline: "", result: "degraded" })).toBe("degraded");
    expect(workerOutcome(complete, { type: "verification", headline: "", result: "blocked" })).toBe("degraded");
    expect(workerOutcome(complete, { type: "finding", headline: "ok" })).toBe("ok");
    expect(workerOutcome(complete)).toBe("ok");
    expect(workerOutcome({ ...complete, status: "failed" })).toBe("failed");
    expect(workerOutcome({ ...complete, status: "running" }, failedArt)).toBe("running");
    expect(workerOutcome(idle, failedArt)).toBe("degraded");
    expect(workerOutcome(idle)).toBe("idle");
  });

  it("discloses exact-task verification and nonzero process evidence without certifying completion", async () => {
    const fixture = await qualityFixture({ lifecycle: 'complete',
      tasks: [identityTask('task-a', 'complete'), identityTask('task-b', 'complete')],
      models: ['verify-model', 'review-model'], outcomes: [{ task: 'task-a', code: 7, timedOut: false }] }, 'task-a');
    try {
      const a = workerDetails('task-a', 'complete');
      const b = workerDetails('task-b', 'complete');
      fireEvent.click(a.button); fireEvent.click(b.button);
      expect(within(a.details).getByText(/Captured process outcome outcome-0/)).toBeVisible();
      expect(within(a.details).getByText('7')).toBeVisible();
      expect(within(a.details).getByText('false')).toBeVisible();
      expect(within(a.details).getByText('verify-model')).toBeVisible();
      expect(within(b.details).getByText('review-model')).toBeVisible();
      expect(within(b.details).queryByText(/Captured process outcome/)).not.toBeInTheDocument();
      expect(within(b.details).queryByText('7')).not.toBeInTheDocument();
      for (const worker of [a, b]) {
        expect(within(worker.button).getByText(/complete/)).toHaveClass('text-muted');
        expect(worker.button.querySelector('.text-good, .text-risk')).toBeNull();
      }
      expect(screen.getByLabelText('Workers')).toHaveTextContent('2/2 observed workers finished · 2 completed · 0 failed');
      expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Checks', exact: true }));
      expect(screen.getByRole('region', { name: 'Checks' })).toHaveTextContent('verification / verification-record: recorded');
      expect(screen.getByRole('region', { name: 'Checks' })).toHaveTextContent('do not establish that checks passed');
      fireEvent.click(screen.getByRole('button', { name: 'Artifacts', exact: true }));
      fireEvent.click(screen.getByText('verification / verification-record: complete'));
      const artifact = screen.getByText(evidenceHash).closest('details');
      if (!artifact) throw Error('Missing verification disclosure');
      expect(within(artifact).getByText('task-a')).toBeVisible();
      expect(within(artifact).queryByText('task-b')).not.toBeInTheDocument();
      expect(within(artifact).getByText(evidenceHash)).toBeVisible();
      expect(artifact.querySelector('.text-good')).toBeNull();
      rejectQualityVerdicts(fixture.detail);
    } finally { fixture.close(); }
  });
});

function scopePrivacyRow(goal: string, source: 'cli' | 'harness' = 'harness', owner: string | null = 'sess-test'): MetadataSummary {
  return { ...expertSummary({ repo: '/repo', session_id: 'sess-test', source,
    job_ref: { job_id: source === 'cli' ? 'job_cli' : 'job_one', state_id: 'scope-store' } }, goal),
    ownership: { origin: owner ? 'marionette' : null, session_id: owner, project_id: null },
    stamp: owner ? 'known' : 'legacy_unknown' };
}

let scopePrivacyMetadata: Awaited<ReturnType<typeof expertMetadataFixture>> | undefined;

async function renderScopePrivacy(row: MetadataSummary) {
  const metadata = await expertMetadataFixture([row]);
  scopePrivacyMetadata = metadata;
  render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>);
  expect(metadata.store.getSnapshot().observations).toHaveLength(1);
  expect(mockSwarmLive).not.toHaveBeenCalled();
  expect(mockArtifacts).not.toHaveBeenCalled();
  expect(fetchJobArtifacts).not.toHaveBeenCalled();
  return metadata;
}

describe("SwarmPane does not paint unowned CLI captions", () => {
  beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); sessionStorage.clear(); clearSWRCache(); });
  afterEach(() => { scopePrivacyMetadata?.dispose(); scopePrivacyMetadata = undefined; });
  it("hides an unstamped CLI leak", async () => {
    await renderScopePrivacy(scopePrivacyRow('Cursor MCP implement', 'cli', null));
    expect(screen.getByRole('region', { name: 'Jobs' })).toBeVisible();
    expect(screen.queryByText(/Cursor MCP implement/)).toBeNull();
  });
});

describe("SwarmPane repo-scoped dismiss", () => {
  const REPO_A = "C:\\Users\\pwall\\Projects\\repo-a";
  const REPO_B = "C:\\Users\\pwall\\Projects\\repo-b";
  const SESSION = "sess-test";
  const hiddenMessage = "Finished jobs are hidden.";
  let metadata: Awaited<ReturnType<typeof expertMetadataFixture>>;

  function row(id: string, goal: string, lifecycle = "complete", repo = REPO_A): MetadataSummary {
    return { ...expertSummary({ repo, session_id: SESSION, source: "harness",
      job_ref: { job_id: `job_${id}`, state_id: "state_fixture", version: 2, incarnation: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa" } }, goal), lifecycle };
  }
  function preferenceKey(repo = REPO_A) {
    return `pmharness.metadata.jobs:${JSON.stringify([repo, SESSION])}`;
  }
  function dismissRows(rows: MetadataSummary[]) {
    localStorage.setItem(preferenceKey(), JSON.stringify({ expanded: [], dismissed: rows.map(r => metadataSelectionKey(r.selection)) }));
  }
  function mount() {
    return render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>);
  }
  async function load(rows: MetadataSummary[]) {
    metadata?.dispose();
    metadata = await expertMetadataFixture(rows);
  }
  function hideFinished() {
    fireEvent.click(screen.getByRole("button", { name: "Hide finished", exact: true }));
  }
  beforeEach(async () => {
    cleanup();
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    clearSWRCache();
    clearPendingSwarmOpenJob();
    metadata = await expertMetadataFixture([row("shared-job", "Repo A finished swarm")]);
  });
  afterEach(() => {
    cleanup();
    expect(mockSwarmLive).not.toHaveBeenCalled();
    expect(mockArtifacts).not.toHaveBeenCalled();
    expect(fetchJobArtifacts).not.toHaveBeenCalled();
    metadata.dispose();
  });

  it("persists dismissed ids per repo across remounts", async () => {
    const { unmount } = mount();
    expect(await screen.findByRole("button", { name: /^Repo A finished swarm/ })).toBeInTheDocument();
    hideFinished();
    expect(await screen.findByText(hiddenMessage)).toBeInTheDocument();
    unmount();
    await metadata.observe();
    const remounted = mount();
    try {
    expect(await screen.findByText(hiddenMessage)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Repo A finished swarm/ })).not.toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem(preferenceKey()) || "{}").dismissed)
      .toEqual([metadataSelectionKey(row("shared-job", "Repo A finished swarm").selection)]);
    expect(localStorage.getItem(preferenceKey(REPO_B))).toBeNull();
    } finally { remounted.unmount(); }
  });

  it("keeps live jobs visible even when their id is in the dismiss store", async () => {
    const live = row("live-owned-job", "Owned swarm still running", "running");
    const finished = row("old-finished", "Previously cleared finished job");
    dismissRows([live, finished]);
    await load([live, finished]);
    mount();
    expect(await screen.findByRole("button", { name: /^Owned swarm still running/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Previously cleared finished job/ })).not.toBeInTheDocument();
    expect(screen.queryByText(hiddenMessage)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show 1 hidden" })).toBeInTheDocument();
  });
});

describe("SwarmPane harness-open-swarm-job deep-link", () => {
  const REPO = "C:\\Users\\pwall\\Projects\\deep-link";
  const selection: MetadataSelection = { repo: REPO, session_id: 'sess-test', source: 'harness',
    job_ref: { job_id: 'job_abcdef012345', state_id: 'state_fixture', version: 2,
      incarnation: '12345678-1234-4234-8234-123456789abc' } };
  const preferenceKey = `pmharness.metadata.jobs:${JSON.stringify([REPO, selection.session_id])}`;
  let metadata: Awaited<ReturnType<typeof expertMetadataFixture>>;

  beforeEach(async () => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    clearSWRCache();
    const { clearPendingSwarmOpenJob } = await import("../lib/pendingSwarmOpenJob");
    clearPendingSwarmOpenJob();
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(() => {
    cleanup();
    metadata?.dispose();
    expect(mockSwarmLive).not.toHaveBeenCalled();
    expect(fetchJobArtifacts).not.toHaveBeenCalled();
    expect(mockArtifacts).not.toHaveBeenCalled();
  });
  async function fixture(goal: string, dismissed = false) {
    metadata = await expertMetadataFixture([{ ...expertSummary(selection, goal), lifecycle: 'complete' }]);
    metadata.selected.mockImplementation(async () => {
      const detail = expertDetail(selection, metadata.context());
      return { ...detail, lifecycle: 'complete', artifacts: { ...detail.artifacts,
        rows: [{ ...detail.artifacts.rows[0], id: 'artifact-target' }] } };
    });
    localStorage.setItem(preferenceKey, JSON.stringify({ expanded: [],
      dismissed: dismissed ? [metadataSelectionKey(selection)] : [] }));
  }
  function mount() { render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>); }
  function open(artifactId?: string) {
    act(() => { window.dispatchEvent(new CustomEvent('harness-open-swarm-job', {
      detail: { jobId: selection.job_ref.job_id, artifactId },
    })); });
  }
  async function expectOpened(goal: string) {
    const job = (await screen.findAllByRole('button', { name: new RegExp(`^${goal}`) }))
      .find((btn) => btn.getAttribute('aria-expanded') != null);
    if (!job) throw Error(`Missing expanded job row for ${goal}`);
    expect(job).toHaveAttribute('aria-expanded', 'true');
    expect(screen.queryByTestId('job-dashboard-host')).not.toBeInTheDocument();
    expect(screen.getByText(goal)).toBeInTheDocument();
    return job;
  }
  it("undismisses and embeds the target PM job", async () => {
    await fixture('Deep-link target swarm', true);
    mount();
    expect(screen.getByRole('button', { name: 'Show 1 hidden' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Deep-link target swarm/ })).not.toBeInTheDocument();
    open();
    await expectOpened('Deep-link target swarm');
    expect(JSON.parse(localStorage.getItem(preferenceKey) || '{}').dismissed).not.toContain(metadataSelectionKey(selection));
  });
  it("a manual pick ends a navigation without context and clears its notice", async () => {
    await fixture('Picked by hand');
    mount();
    act(() => openAgentSwarmJob(selection.job_ref.job_id));
    expect(await screen.findByText(/Target context is unknown/)).toBeInTheDocument();
    const row = (await screen.findAllByRole('button', { name: /^Picked by hand/ }))
      .find((btn) => btn.getAttribute('aria-expanded') != null);
    if (!row) throw Error('Missing job row');
    fireEvent.click(row);
    expect(screen.queryByText(/Target context is unknown/)).not.toBeInTheDocument();
    expect(peekPendingSwarmNavigation()).toBeNull();
  });
});

describe("SwarmPane job-card expansion persistence", () => { // dashboard host: render SwarmPane without inspect harness
  const REPO_A = "C:\\Users\\pwall\\Projects\\repo-a";
  const REPO_B = "C:\\Users\\pwall\\Projects\\repo-b";

  let fixture: Awaited<ReturnType<typeof expertMetadataFixture>>;
  afterEach(() => fixture?.dispose());

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("falls back to defaults when expansion storage is malformed", async () => {
    localStorage.setItem(expansionStorageKey(), "not-json{{{");
    fixture = await expertMetadataFixture([expansionSummary('job_running', 'Running swarm')]);

    render(<fixture.Provider><SwarmPane /></fixture.Provider>);
    const job = await screen.findByRole("button", { name: /Running swarm/ });
    expect(job).toHaveAttribute("aria-expanded", "false");
  });
});

describe("receipt-first spend (#102)", () => {
  it("names job identifiers and never uses routing forecast as worker spend", () => {
    expect(jobIdentifier("local-e0d790a9")).toBe("Job local-e0d790a9");
    expect(jobIdentifier("job_41123fa7ff1b")).toBe("Job job_41123fa7ff1b");
    expect(namedSavings(0.0278)).toBe("Estimated savings ~$0.0278");

    const job = {
      id: "local-e0d790a9",
      goal: "x",
      status: "complete",
      est_cost_usd: 0.1095,
      estimated: true,
      tokens: 10948,
      tasks: [{ id: "local-e0d790a9-w0", role: "implement", instruction: "", status: "done", adapter: "agentic" }],
    } as Job;
    const spend = workerSpend(job.tasks![0], job);
    expect(spend?.cost).toBeCloseTo(0.1095, 6);
    expect(spend?.basis).toBe("estimated");
  });

  it("does not invent a split for multi-worker jobs without task receipts", () => {
    const job = {
      id: "local-multi",
      goal: "x",
      status: "complete",
      est_cost_usd: 0.40,
      estimated: true,
      tasks: [
        { id: "w0", role: "a", instruction: "", status: "done", adapter: "agentic" },
        { id: "w1", role: "b", instruction: "", status: "done", adapter: "agentic" },
      ],
    } as Job;
    expect(workerSpend(job.tasks![0], job)).toBeNull();
    expect(workerSpend(job.tasks![1], job)).toBeNull();
  });
});

describe("SwarmPane command vs swarm split", () => {
  let metadata: Awaited<ReturnType<typeof commandSplitFixture>> | undefined;
  afterEach(() => { metadata?.dispose(); metadata = undefined; });
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
    mockSwarmCancel.mockResolvedValue({ ok: true } as any);
  });

  it("excludes run_command jobs from tracker count and cards", async () => {
    metadata = await commandSplitFixture(["Audit auth flow"], "run_command");
    render(<metadata.Provider><SwarmWithInspect /></metadata.Provider>);
    expect(await screen.findByRole("button", { name: "Audit auth flow · running" })).toBeInTheDocument();
    expect(screen.getByText("Swarm Tracker").parentElement).toHaveTextContent("(1)");
    expect(screen.queryByText("sleep 999")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Command · running" })).not.toBeInTheDocument();
    expect(screen.queryByText("Inspect actions")).not.toBeInTheDocument();
    expect(mockSwarmLive).not.toHaveBeenCalled();
    expect(mockArtifacts).not.toHaveBeenCalled();
  });

});

describe("SwarmPane v0.9.350 collapsed chrome", () => {
  let fixture: Awaited<ReturnType<typeof expertMetadataFixture>>;
  beforeEach(async () => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-08-25T12:00:00Z"));
    fixture = await expertMetadataFixture([{ ...expansionSummary('job_live', 'Live audit'), task_count: 2 }]);
  });

  afterEach(() => {
    cleanup();
    fixture?.dispose();
    vi.useRealTimers();
  });

  it("embeds agentic local aliases through the same Puppetmaster dashboard", async () => {
    const native = await nativeExpertFixture({ jobId: "local-cedfbf8c" });
    try {
      render(<native.Provider><SwarmPane /></native.Provider>);
      const job = await screen.findByRole("button", { name: /Provider worker/ });
      fireEvent.click(job);
      expect(job).toHaveAttribute("aria-expanded", "true");
      expect(screen.queryByTestId("job-dashboard-host")).not.toBeInTheDocument();
      expect(vi.mocked(api.dashboard)).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Open Puppetmaster board" }));
      await waitFor(() => expect(vi.mocked(api.dashboard)).toHaveBeenCalled());
      expect(vi.mocked(api.dashboard).mock.calls[0]?.[0]).toBeUndefined();
    } finally {
      native.dispose();
    }
  });
});

describe("SwarmPane 353 mixed chrome and routing", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.sessions).mockResolvedValue([]);
    localStorage.clear();
    localStorage.setItem("marionette.jobScope.v1", "repo");
    sessionStorage.clear();
    clearSWRCache();
    mockArtifacts.mockResolvedValue([]);
  });

  it("counts degraded workers so parent chrome is not clean-green", () => {
    const job = {
      id: "job-mix",
      goal: "audit",
      status: "complete",
      tasks: [
        { id: "t1", status: "complete", adapter: "agentic", role: "impl", instruction: "" },
        { id: "t2", status: "complete", adapter: "agentic", role: "review", instruction: "" },
        { id: "t3", status: "complete", adapter: "agentic", role: "map", instruction: "" },
        { id: "t4", status: "complete", adapter: "agentic", role: "conflict", instruction: "" },
        { id: "t5", status: "complete", adapter: "agentic", role: "ok", instruction: "" },
      ],
      artifacts: [
        { type: "verification", headline: "d", task_id: "t1", result: "degraded" },
        { type: "verification", headline: "d", task_id: "t2", result: "degraded" },
        { type: "verification", headline: "d", task_id: "t3", result: "degraded" },
        { type: "verification", headline: "d", task_id: "t4", result: "degraded" },
      ],
    } as Job;
    expect(jobDegradedWorkerCount(job)).toBe(4);
  });
});
