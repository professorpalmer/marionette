import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import EconomicsPane from "../components/EconomicsPane";
import { api } from "../lib/api";
import { _resetProcessUsageForTests } from "../lib/processUsage";
import { openAgentSwarmJob } from "../lib/agentLinks";
import { clearSWRCache } from "../lib/useStaleWhileRevalidate";
import { dispatchProjectSelected } from "../lib/panelTransition";

vi.mock("../lib/api", () => ({
  api: {
    getUsage: vi.fn(),
    getEconomics: vi.fn(),
  },
}));

vi.mock("../lib/agentLinks", () => ({ openAgentSwarmJob: vi.fn() }));

const mockGetUsage = vi.mocked(api.getUsage);
const mockGetEconomics = vi.mocked(api.getEconomics);
const mockOpenAgentSwarmJob = vi.mocked(openAgentSwarmJob);

const emptyUsage = {
  session: {
    tokens_used: 0,
    est_cost_usd: 0,
    driver: "",
    price_in: 0,
    price_out: 0,
  },
  jobs: [],
  session_total: { session_id: "", est_cost_usd: 0, input_tokens: 0, output_tokens: 0 },
};

const durablePayload = {
  available: true,
  repo: "/repo-a",
  scope: "repo",
  window_days: null,
  all_projects: false,
  savings: {
    jobs_considered: 381,
    routing: { saved_usd: 0.62, plan_routed_tasks: 61 },
    codegraph: { dollars_saved_est: 4.54 },
    counterfactual: { reference_model_id: "codex/gpt-5-5" },
  },
  counterfactual: {
    reference_model_id: "codex/gpt-5-5",
    reference_priced: true,
    actual_cost_usd: 0.316217,
    naive_cost_usd: 4.237335,
    avoided_usd: 3.921118,
    tasks: 78,
    jobs: 7,
    measured_cost_usd: 0.316217,
    estimated_cost_usd: 0,
    spend_basis: "measured_usage_x_registry_price",
  },
  counterfactual_source: "job_financial_reports",
  counterfactual_status: "ok",
  recent_jobs_total: 381,
  recent_jobs: [],
};

async function chooseScope(value: "conversation" | "repo" | "all_projects") {
  fireEvent.change(await screen.findByLabelText("Economics ownership"), { target: { value } });
}

describe("EconomicsPane", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    _resetProcessUsageForTests();
    clearSWRCache();
    dispatchProjectSelected("/repo-a");
    mockGetUsage.mockResolvedValue(emptyUsage);
    mockGetEconomics.mockImplementation(async (scope = "repo") => ({
      ...durablePayload,
      scope,
      all_projects: scope === "all_projects",
    }));
  });

  afterEach(() => {
    _resetProcessUsageForTests();
  });

  it("removes the previous repo receipt immediately while the selected repo loads", async () => {
    let selectedRepo = "/repo-a";
    let resolveRepoB: ((value: typeof durablePayload) => void) | undefined;
    mockGetEconomics.mockImplementation(async () => {
      if (selectedRepo === "/repo-b") {
        return new Promise<typeof durablePayload>((resolve) => { resolveRepoB = resolve; });
      }
      return durablePayload;
    });

    render(<EconomicsPane />);
    expect(await screen.findByText("$0.32")).toBeTruthy();

    selectedRepo = "/repo-b";
    act(() => dispatchProjectSelected("/repo-b"));

    expect(await screen.findByText("Updating repo-b…")).toBeTruthy();
    expect(screen.queryByText("$0.32")).toBeNull();

    await act(async () => {
      resolveRepoB?.({
        ...durablePayload,
        repo: "/repo-b",
        counterfactual: {
          ...durablePayload.counterfactual,
          actual_cost_usd: 0.5,
        },
      });
    });
    expect(await screen.findByText("$0.50")).toBeTruthy();
  });

  it("ignores a previous report response that arrives after the selected scope", async () => {
    let resolveConversation: ((value: typeof durablePayload) => void) | undefined;
    mockGetEconomics.mockImplementation(async (scope = "repo") => {
      if (scope === "conversation") {
        return new Promise<typeof durablePayload>((resolve) => { resolveConversation = resolve; });
      }
      const actualCost = scope === "all_projects" ? 0.75 : 0.316217;
      return {
        ...durablePayload,
        scope,
        all_projects: scope === "all_projects",
        counterfactual: { ...durablePayload.counterfactual, actual_cost_usd: actualCost },
      };
    });

    render(<EconomicsPane />);
    expect(await screen.findByText("$0.32")).toBeTruthy();

    await chooseScope("conversation");
    await waitFor(() => expect(resolveConversation).toBeTypeOf("function"));

    await chooseScope("all_projects");
    expect(await screen.findByText("$0.75")).toBeTruthy();

    await act(async () => {
      resolveConversation?.({ ...durablePayload, scope: "conversation" });
    });
    expect(screen.getByText("$0.75")).toBeTruthy();
    expect(screen.queryByText("Updating repo-a…")).toBeNull();
  });

  it("keeps a routing-only forecast outside the terminal spend hero", async () => {
    mockGetEconomics.mockResolvedValue({
      ...durablePayload,
      counterfactual_source: "routing_report",
      counterfactual_status: "routing_report",
      counterfactual: {
        ...durablePayload.counterfactual,
        spend_basis: "preflight_routing_estimate",
      },
    });

    render(<EconomicsPane />);

    expect(await screen.findByText("Cost unavailable")).toBeTruthy();
    expect(screen.getByText("No terminal job receipts for this scope.")).toBeTruthy();
    expect(screen.getByText("Route forecast")).toBeTruthy();
    expect(screen.getByText("Estimated frontier forecast")).toBeTruthy();
    expect(screen.getByText("Estimated difference")).toBeTruthy();
    expect(screen.getByText(/Forecasts are predictions, not spend/)).toBeTruthy();
    expect(screen.queryByText("Measured usage cost")).toBeNull();
    expect(screen.queryByText("Estimated savings")).toBeNull();
    expect(screen.queryByText("Less than frontier")).toBeNull();
  });

  it("shows PM measured and estimated buckets separately for mixed usage", async () => {
    mockGetEconomics.mockResolvedValue({
      ...durablePayload,
      counterfactual: {
        ...durablePayload.counterfactual,
        actual_cost_usd: 0.3,
        naive_cost_usd: 0.5,
        avoided_usd: 0.2,
        measured_cost_usd: 0.2,
        estimated_cost_usd: 0.1,
        spend_basis: "mixed",
      },
      recent_jobs_total: 1,
      recent_jobs: [{
        job_id: "job_mixed",
        status: "complete",
        accounting_owned: true,
        models: [{ model_id: "codex/gpt-5-5" }],
        actual_marginal_usd: 0.3,
        measured_cost_usd: 0.2,
        estimated_cost_usd: 0.1,
        cost_basis: "mixed",
        counterfactual: {
          reference_model_id: "codex/gpt-5-5",
          reference_priced: true,
          avoided_usd: 0.2,
        },
      }],
    });

    render(<EconomicsPane />);

    const hero = (await screen.findByText("Usage cost")).closest("section") as HTMLElement;
    const heroMeasured = within(hero).getByText("Measured usage");
    const heroEstimated = within(hero).getByText("Estimated usage");
    expect(within(heroMeasured.parentElement as HTMLElement).getByText("$0.20")).toBeTruthy();
    expect(within(heroEstimated.parentElement as HTMLElement).getByText("~$0.10")).toBeTruthy();
    expect(within(hero).getByText("~$0.30")).toBeTruthy();

    const row = within((screen.getByText("job_mixed")).closest(".border-t") as HTMLElement);
    const rowMeasured = row.getByText("Measured usage");
    const rowEstimated = row.getByText("Estimated usage");
    expect(within(rowMeasured.parentElement as HTMLElement).getByText("$0.20")).toBeTruthy();
    expect(within(rowEstimated.parentElement as HTMLElement).getByText("~$0.10")).toBeTruthy();
  });

  it("opens the status-bar destination at This session and All time", async () => {
    render(<EconomicsPane />);
    await chooseScope("all_projects");
    fireEvent.change(screen.getByLabelText("Economics period"), { target: { value: "30" } });

    act(() => {
      window.dispatchEvent(new CustomEvent("harness-economics-selection", {
        detail: { scope: "conversation", period: "all" },
      }));
    });

    await waitFor(() => {
      expect((screen.getByLabelText("Economics ownership") as HTMLSelectElement).value).toBe("conversation");
      expect((screen.getByLabelText("Economics period") as HTMLSelectElement).value).toBe("all");
      expect(mockGetEconomics).toHaveBeenCalledWith("conversation", "all");
    });
  });

  it("renders job evidence without meaningless zero rows", async () => {
    mockGetEconomics.mockResolvedValue({
      ...durablePayload,
      recent_jobs: [
        {
          job_id: "job_measured",
          status: "complete",
          accounting_owned: true,
          models: [{ model_id: "codex/gpt-5-4-mini" }],
          measured_cost_usd: 0.018,
          estimated_cost_usd: 0,
          counterfactual: {
            reference_model_id: "codex/gpt-5-5",
            reference_priced: true,
            avoided_usd: 4.78,
          },
        },
        {
          job_id: "job_failed",
          status: "failed",
          accounting_owned: true,
          models: [],
          measured_cost_usd: 0,
          estimated_cost_usd: 0,
          actual_marginal_usd: 0,
          counterfactual: { avoided_usd: 0 },
        },
        {
          job_id: "job_visible",
          status: "complete",
          accounting_owned: false,
          models: [{ model_id: "openai/gpt-5-4-mini" }],
        },
      ],
    });

    render(<EconomicsPane />);

    const measured = within((await screen.findByText("job_measured")).closest(".border-t") as HTMLElement);
    expect(measured.getByText("Measured usage")).toBeTruthy();
    expect(measured.getByText("$0.02").className).toContain("text-txt");
    expect(measured.getByText(/Estimated savings ~\$4.78/).className).toContain("text-good/65");
    expect(measured.queryByText("$0.00")).toBeNull();
    expect(measured.getByRole("button", { name: "job_measured" }).className).toContain("text-accent");
    expect(screen.getByText("No billable worker ran")).toBeTruthy();
    expect(screen.getByText("Visible only")).toBeTruthy();
    expect(screen.getByText("Showing 3 of 381 jobs in this scope")).toBeTruthy();
  });

  it("shows session spend without importing app-run cache and compaction value", async () => {
    mockGetUsage.mockResolvedValue({
      session: {
        tokens_used: 229_800,
        est_cost_usd: 0.21,
        cost_source: "estimated",
        estimated: true,
        driver: "openai-codex:gpt-5.6-sol",
        price_in: 1,
        price_out: 1,
        tokens_cached: 170_000,
        prompt_cache_read_tokens: 170_000,
        prompt_cache_hit_ratio: 0.74,
        cache_savings_gross_usd: 5.22,
        cache_savings_basis: "catalog",
        tool_output_tokens_saved: 40_000,
        tool_output_savings_usd: 0.40,
      },
      jobs: [],
      session_total: { session_id: "s1", est_cost_usd: 0.21, input_tokens: 1, output_tokens: 1 },
    });
    mockGetEconomics.mockResolvedValue({
      available: true,
      repo: "/repo-a",
      scope: "conversation",
      counterfactual: null,
      recent_jobs: [],
    });
    (window as any).__pmPendingEconomicsSelection = { scope: "conversation", period: "all" };

    render(<EconomicsPane />);

    expect((await screen.findAllByText("~$0.21")).length).toBeGreaterThan(0);
    expect(screen.queryByText("Prompt-cache value")).toBeNull();
    expect(screen.queryByText("Compact tool outputs")).toBeNull();
    expect(screen.getByText("Spend")).toBeTruthy();
    expect(screen.getByText("At list price (partial)")).toBeTruthy();
    expect(await screen.findByText("No owned jobs for this session.")).toBeTruthy();
  });

});

it("never substitutes app-run spend for an unavailable session total", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  onTestFinished(() => { vi.useRealTimers(); });
  _resetProcessUsageForTests();
  clearSWRCache();
  mockGetEconomics.mockResolvedValue({ available: false, repo: "/repo-a", scope: "conversation", counterfactual: null });
  mockGetUsage.mockResolvedValue({ ...emptyUsage, session: { ...emptyUsage.session, est_cost_usd: 4, tokens_used: 100 },
    session_total: { ...emptyUsage.session_total, read_status: "unavailable" } });
  dispatchProjectSelected("/repo-a");
  render(<EconomicsPane />);
  await chooseScope("conversation");
  expect(await screen.findByText("Loading usage…")).toBeInTheDocument();
  for (let attempt = 0; attempt < 3; attempt += 1) {
    await act(() => vi.advanceTimersByTimeAsync(1000));
  }
  const retry = await screen.findByRole("button", { name: "Session usage is incomplete or unavailable. Retry" });
  expect(retry).not.toHaveClass("text-risk");
  expect(screen.queryByText("~$4.00")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "App-run usage partial / unavailable. Retry" })).not.toBeInTheDocument();
  mockGetUsage.mockResolvedValue(emptyUsage);
  fireEvent.click(retry);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Session usage is incomplete or unavailable. Retry" })).not.toBeInTheDocument());
});
