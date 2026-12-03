import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import StatusBar, {
  deriveFooterRuntimeStatus,
  footerRuntimeStatusLabel,
  footerStatusWithModel,
  footerStatusWithTurn,
  sessionGoalForChip,
} from "../components/StatusBar";
import EconomicsPane from "../components/EconomicsPane";
import UpdateBanner, { type UpdateAvailability } from "../components/UpdateBanner";
import { api, type LedgerBucket, type LedgerView } from "../lib/api";
import { _resetProcessUsageForTests, refreshProcessUsage } from "../lib/processUsage";
import { publishTaskProfile } from "../lib/taskProfileChrome";
import { _resetActivityForTests, setActivity } from "../lib/appActivity";
import { resetSlashMenuPrefsForTests, setSlashExpertMode } from "../components/conversation/slashMenuPrefs";

vi.mock("../lib/api", () => ({
  api: {
    getUsage: vi.fn(),
    getEconomics: vi.fn(),
    workspaces: vi.fn(),
    getWorkspace: vi.fn().mockResolvedValue({ repo: "/repo", branch: "main", is_git: true, codegraph_status: "ready" }),
    getSessionState: vi.fn(),
    sessions: vi.fn(),
    pauseSessionGoal: vi.fn(),
    resumeSessionGoal: vi.fn(),
    completeSessionGoal: vi.fn(),
    clearSessionGoal: vi.fn(),
    setSessionGoal: vi.fn(),
  },
}));

vi.mock("../lib/transport", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/transport")>(),
  isDesktop: () => false,
}));

const mockGetUsage = vi.mocked(api.getUsage);
const emptyBucket: LedgerBucket = {
  calls: 0, tokens: 0, input_uncached: 0, cache_read: 0, cache_write: 0, output: 0, cache_hit: null,
  cash_usd: 0, list_usd: 0, list_unpriced_calls: 0, unpriced_calls: 0, reported_calls: 0,
};
function ledgerView(over: Partial<LedgerView>): LedgerView {
  return {
    session_id: "sess-1", calls: 1, spent_usd: 0, spent_exact: false, spent_confidence: "none",
    unpriced_calls: 0, tokens: 0, cache_hit: null, plan: emptyBucket, local: emptyBucket,
    by_route: [], by_purpose: {}, by_job: {}, since: 1, ...over,
  };
}
const mockGetEconomics = vi.mocked(api.getEconomics);

const processUsage = {
  session: {
    tokens_used: 2700000,
    est_cost_usd: 0.55,
    cost_source: "provider" as const,
    price_source: "live" as const,
    estimated: false,
    driver: "openrouter:z-ai/glm-5.3",
    price_in: 1.4,
    price_out: 4.4,
    tokens_cached: 2500000,
    cache_savings_gross_usd: 3.26,
    tool_output_savings_usd: 3.41,
  },
  jobs: [],
  session_total: { session_id: "sess-1", est_cost_usd: 33.6, input_tokens: 1, output_tokens: 1 },
  ledger: ledgerView({ spent_usd: 33.6, spent_confidence: "computed", tokens: 2, calls: 3 }),
};
const mockWorkspaces = vi.mocked(api.workspaces);
const mockGetSessionState = vi.mocked(api.getSessionState);
const mockSessions = vi.mocked(api.sessions);
const mockPauseSessionGoal = vi.mocked(api.pauseSessionGoal);
const mockResumeSessionGoal = vi.mocked(api.resumeSessionGoal);
const mockCompleteSessionGoal = vi.mocked(api.completeSessionGoal);
const mockClearSessionGoal = vi.mocked(api.clearSessionGoal);

beforeEach(() => {
  _resetProcessUsageForTests();
  mockGetUsage.mockResolvedValue(processUsage);
  mockGetEconomics.mockResolvedValue({
    available: true,
    scope: "conversation",
    counterfactual: null,
  });
});

afterEach(() => {
  _resetProcessUsageForTests();
});

const statusBarProps = {
  update: null,
  leftOpen: true,
  rightOpen: false,
  onToggleLeft: vi.fn(),
  onToggleRight: vi.fn(),
  onOpenEconomics: vi.fn(),
};

function AppUpdateChromeHarness() {
  const [update, setUpdate] = useState<UpdateAvailability | null>(null);
  return (
    <>
      <UpdateBanner onAvailabilityChange={setUpdate} />
      <StatusBar {...statusBarProps} update={update} />
    </>
  );
}

describe("sessionGoalForChip", () => {
  it("returns null when goal is absent, cleared, or empty", () => {
    expect(sessionGoalForChip(undefined)).toBeNull();
    expect(sessionGoalForChip(null)).toBeNull();
    expect(sessionGoalForChip({ text: "", status: "active" })).toBeNull();
    expect(sessionGoalForChip({ text: "Ship it", status: "cleared" })).toBeNull();
  });

  it("returns a normalized goal when text is present and not cleared", () => {
    expect(sessionGoalForChip({ text: "  Ship it  ", status: "Active" })).toEqual({
      text: "Ship it",
      status: "active",
    });
  });
});

describe("deriveFooterRuntimeStatus", () => {
  it("returns ready when idle with no running runner", () => {
    expect(deriveFooterRuntimeStatus({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle" },
    })).toBe("ready");
  });

  it("returns thinking when the active session runner is running", () => {
    expect(deriveFooterRuntimeStatus({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "running" },
    })).toBe("thinking");
  });

  it("returns ready when only a background session runner is running", () => {
    expect(deriveFooterRuntimeStatus({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle", "sess-2": "running" },
    })).toBe("ready");
  });

  it("returns thinking when pilot state is thinking", () => {
    expect(deriveFooterRuntimeStatus({
      state: "thinking",
      pending_swarms: false,
    })).toBe("thinking");
  });

  it("returns busy when swarms are pending", () => {
    expect(deriveFooterRuntimeStatus({
      state: "idle",
      pending_swarms: true,
    })).toBe("busy");
  });

  it("humanizes footer labels without flashing raw enums", () => {
    expect(footerRuntimeStatusLabel("ready")).toBe("Idle");
    expect(footerStatusWithTurn("ready", true)).toBe("thinking");
    expect(footerStatusWithTurn("busy", true)).toBe("busy");
    expect(footerStatusWithTurn("ready", false)).toBe("ready");
    expect(footerRuntimeStatusLabel("thinking")).toBe("Thinking…");
    expect(footerRuntimeStatusLabel("busy")).toBe("Busy");
    expect(footerRuntimeStatusLabel("no_model")).toBe("No model connected");
  });

  it("marks an idle footer with no model as no_model, and keeps work states", () => {
    expect(footerStatusWithModel("ready", true)).toBe("no_model");
    expect(footerStatusWithModel("ready", false)).toBe("ready");
    expect(footerStatusWithModel("thinking", true)).toBe("thinking");
    expect(footerStatusWithModel("busy", true)).toBe("busy");
  });
});

describe("StatusBar usage pills", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
    });
    mockSessions.mockResolvedValue([]);
  });

  it("shows persisted session tokens and spend from the shared usage source", async () => {
    const onOpenEconomics = vi.fn();
    const selections: unknown[] = [];
    const onSelection = (event: Event) => selections.push((event as CustomEvent).detail);
    window.addEventListener("harness-economics-selection", onSelection);
    mockGetEconomics.mockResolvedValue({
      available: true,
      scope: "conversation",
      counterfactual_source: "job_financial_reports",
      counterfactual_status: "ok",
      counterfactual: {
        actual_cost_usd: 2.312042,
        measured_cost_usd: 2.312042,
        estimated_cost_usd: 0,
        spend_basis: "measured_usage_x_registry_price",
        avoided_usd: 11.34,
      },
    });

    try {
      render(<StatusBar {...statusBarProps} onOpenEconomics={onOpenEconomics} />);

      expect(await screen.findByText("2 tok")).toBeTruthy();
      const pill = await screen.findByRole("button", { name: "~$33.60" });
      expect(screen.queryByRole("button", { name: "$2.31" })).toBeNull();
      fireEvent.click(pill);
      await waitFor(() => expect(selections).toEqual([{ scope: "conversation", period: "all" }]));
      expect(onOpenEconomics).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener("harness-economics-selection", onSelection);
    }
  });

  it("opens a late-mounted Economics pane at This session and All time", async () => {
    function Harness() {
      const [economicsOpen, setEconomicsOpen] = useState(false);
      return (
        <>
          <StatusBar
            {...statusBarProps}
            onOpenEconomics={() => window.setTimeout(() => setEconomicsOpen(true), 20)}
          />
          {economicsOpen ? <EconomicsPane /> : null}
        </>
      );
    }
    mockGetEconomics.mockImplementation(async (scope = "repo") => ({
      available: true,
      scope,
      counterfactual_source: "job_financial_reports",
      counterfactual_status: "ok",
      counterfactual: {
        actual_cost_usd: scope === "conversation" ? 2.312042 : 115.57,
        measured_cost_usd: scope === "conversation" ? 2.312042 : 115.57,
        estimated_cost_usd: 0,
        spend_basis: "measured_usage_x_registry_price",
        avoided_usd: 11.34,
      },
    }));

    render(<Harness />);
    fireEvent.click(await screen.findByRole("button", { name: "~$33.60" }));

    expect(await screen.findByLabelText("Economics ownership")).toHaveValue("conversation");
    expect(screen.getByLabelText("Economics period")).toHaveValue("all");
  });

  it("footer and pane spend the same session-usage snapshot", async () => {
    (window as unknown as { __pmPendingEconomicsSelection?: { scope: string; period: string } })
      .__pmPendingEconomicsSelection = { scope: "conversation", period: "all" };

    render(
      <>
        <StatusBar {...statusBarProps} />
        <EconomicsPane />
      </>,
    );

    expect(await screen.findByRole("button", { name: "~$33.60" })).toBeTruthy();
    expect(await screen.findByText("Spent")).toBeTruthy();
    expect(screen.getAllByText("~$33.60").length).toBeGreaterThan(1);
    expect(screen.getByText("spent this session")).toBeTruthy();
    expect(screen.queryByText("~$6.67 list-price")).toBeNull();

    mockGetUsage.mockResolvedValue({
      ...processUsage,
      session_total: { ...processUsage.session_total, est_cost_usd: 0.99 },
      ledger: ledgerView({ spent_usd: 0.99, spent_confidence: "computed", tokens: 2, calls: 4 }),
    });
    await act(async () => {
      window.dispatchEvent(new Event("harness-usage-refresh"));
    });

    expect(await screen.findByRole("button", { name: "~$0.99" })).toBeTruthy();
    expect(screen.getAllByText("~$0.99").length).toBeGreaterThan(1);
    expect(screen.queryByRole("button", { name: "~$33.60" })).toBeNull();
  });
});

describe("StatusBar runtime status", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockSessions.mockResolvedValue([{ id: "sess-1", title: "Test", created: 0, active: true }]);
  });

  it("shows Idle when the active session runner is idle", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle" },
    });

    render(<StatusBar {...statusBarProps} />);

    await waitFor(() => {
      expect(screen.getByText("Idle")).toBeInTheDocument();
      expect(screen.getByText("Idle").closest("[data-runtime-status]"))
        .toHaveAttribute("data-runtime-status", "ready");
    });
  });

  it("does not show the ready dot when no model is connected", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle" },
    });

    render(<StatusBar {...statusBarProps} needsModel />);

    await waitFor(() => expect(screen.getByText("No model connected")).toBeInTheDocument());
    const dot = document.querySelector("[data-runtime-status]")!;
    expect(dot).toHaveAttribute("data-runtime-status", "no_model");
    expect(dot).toHaveAttribute("title", "No model connected");
    expect(dot.querySelector("svg")!.getAttribute("class")).not.toMatch(/fill-good|text-good/);
    expect(screen.queryByText("Idle")).toBeNull();
  });

  it("shows a working dot while the chat turn is open, even when the runner reply says idle", async () => {
    _resetActivityForTests();
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle" },
    });
    render(<StatusBar {...statusBarProps} />);
    await waitFor(() => expect(screen.getByText("Idle")).toBeInTheDocument());
    act(() => setActivity("turn", true));
    expect(document.querySelector("[data-runtime-status]")).toHaveAttribute("data-runtime-status", "thinking");
    act(() => setActivity("turn", false));
    expect(document.querySelector("[data-runtime-status]")).toHaveAttribute("data-runtime-status", "ready");
  });

  it("keeps the footer label out of sight (dot only)", async () => {
    _resetActivityForTests();
    mockGetSessionState.mockResolvedValue({ state: "idle", pending_swarms: false, active_view_id: "sess-1", runners: {} });
    render(<StatusBar {...statusBarProps} />);
    await waitFor(() => expect(screen.getByText("Idle")).toHaveClass("sr-only"));
  });

  it("shows Thinking… when the active session runner is running", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "running" },
    });

    render(<StatusBar {...statusBarProps} />);

    await waitFor(() => {
      expect(screen.getByText("Thinking…")).toBeInTheDocument();
      expect(screen.getByText("Thinking…").closest("[data-runtime-status]"))
        .toHaveAttribute("data-runtime-status", "thinking");
    });
  });

  it("a switch shows the target's live runner at once, not its stale last reply", async () => {
    const reply = (id: string, runners: Record<string, "running" | "idle">) =>
      ({ state: "idle" as const, pending_swarms: false, active_view_id: id, runners });
    // B was last viewed while idle; A is viewed now and the feed reports B running.
    mockGetSessionState.mockResolvedValue(reply("B", { A: "idle", B: "idle" }));
    render(<StatusBar {...statusBarProps} />);
    const switchTo = (id: string) => act(() => {
      window.dispatchEvent(new CustomEvent("harness-session-changed", { detail: { sessionId: id } }));
    });
    switchTo("B");
    await waitFor(() => expect(screen.getByText("Idle")).toBeInTheDocument());
    mockGetSessionState.mockResolvedValue(reply("A", { A: "idle", B: "running" }));
    switchTo("A");
    await waitFor(() => expect(mockGetSessionState).toHaveBeenLastCalledWith({ sessionId: "A" }));
    await waitFor(() => expect(screen.getByText("Idle")).toBeInTheDocument());

    mockGetSessionState.mockImplementation(() => new Promise(() => {}));
    switchTo("B");
    // B's own request is still in flight: no Idle from its old reply, no "…".
    expect(document.querySelector("[data-runtime-status]"))
      .toHaveAttribute("data-runtime-status", "thinking");
  });

  it("shows Idle when only a background session runner is running", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle", "sess-2": "running" },
    });

    render(<StatusBar {...statusBarProps} />);

    await waitFor(() => {
      expect(screen.getByText("Idle")).toBeInTheDocument();
      expect(screen.getByText("Idle").closest("[data-runtime-status]"))
        .toHaveAttribute("data-runtime-status", "ready");
    });
  });

  it("shows Busy when swarms are pending", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "awaiting_swarm",
      pending_swarms: true,
      active_view_id: "sess-1",
      runners: { "sess-1": "idle" },
    });

    render(<StatusBar {...statusBarProps} />);

    await waitFor(() => {
      expect(screen.getByText("Busy")).toBeInTheDocument();
      expect(screen.getByText("Busy").closest("[data-runtime-status]"))
        .toHaveAttribute("data-runtime-status", "busy");
    });
  });
});


describe("StatusBar panel toggle shortcuts", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
    });
    mockSessions.mockResolvedValue([]);
  });

  it("uses Ctrl/Cmd titles for panel toggle buttons", () => {
    render(<StatusBar {...statusBarProps} />);

    expect(screen.getByTitle("Toggle sessions panel (Ctrl/Cmd+B)")).toBeInTheDocument();
    expect(screen.getByTitle("Toggle floating panels (Ctrl/Cmd+J)")).toBeInTheDocument();
  });
});

describe("StatusBar session GOAL chip", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockSessions.mockResolvedValue([]);
    mockPauseSessionGoal.mockResolvedValue({
      ok: true,
      goal: { text: "Ship StatusBar GOAL chip", status: "paused" },
    });
    mockResumeSessionGoal.mockResolvedValue({
      ok: true,
      goal: { text: "Ship StatusBar GOAL chip", status: "active" },
    });
    mockCompleteSessionGoal.mockResolvedValue({
      ok: true,
      goal: { text: "Ship StatusBar GOAL chip", status: "complete" },
    });
    mockClearSessionGoal.mockResolvedValue({
      ok: true,
      goal: { text: "", status: "cleared" },
    });
  });

  it("hides the GOAL chip when session state has no goal", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
    });

    render(<StatusBar {...statusBarProps} />);

    await waitFor(() => {
      expect(mockGetSessionState).toHaveBeenCalled();
    });
    expect(screen.queryByTestId("session-goal-chip")).not.toBeInTheDocument();
    expect(screen.queryByText("GOAL")).not.toBeInTheDocument();
  });

  it("hides the GOAL chip when goal status is cleared", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
      goal: { text: "Old objective", status: "cleared" },
    });

    render(<StatusBar {...statusBarProps} />);

    await waitFor(() => {
      expect(mockGetSessionState).toHaveBeenCalled();
    });
    expect(screen.queryByTestId("session-goal-chip")).not.toBeInTheDocument();
  });

  it("shows the GOAL chip when an active goal is present", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
      goal: { text: "Ship StatusBar GOAL chip", status: "active" },
    });

    render(<StatusBar {...statusBarProps} />);

    const chip = await screen.findByTestId("session-goal-chip");
    expect(chip).toHaveTextContent("GOAL");
    expect(chip).toHaveTextContent("Ship StatusBar GOAL chip");
    expect(screen.getByLabelText("Pause session GOAL")).toBeInTheDocument();
    expect(screen.getByLabelText("Complete session GOAL")).toBeInTheDocument();
    expect(screen.getByLabelText("Clear session GOAL")).toBeInTheDocument();
  });

  it("calls pause / complete / clear via api.*SessionGoal", async () => {
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      active_view_id: "sess-1",
      pending_swarms: false,
      runners: {},
      goal: { text: "Ship StatusBar GOAL chip", status: "active" },
    });

    render(<StatusBar {...statusBarProps} />);
    await screen.findByTestId("session-goal-chip");

    fireEvent.click(screen.getByLabelText("Pause session GOAL"));
    await waitFor(() => {
      expect(mockPauseSessionGoal).toHaveBeenCalledWith("sess-1");
    });
    expect(await screen.findByText("paused")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Resume session GOAL"));
    await waitFor(() => {
      expect(mockResumeSessionGoal).toHaveBeenCalledWith("sess-1");
    });

    fireEvent.click(screen.getByLabelText("Complete session GOAL"));
    await waitFor(() => {
      expect(mockCompleteSessionGoal).toHaveBeenCalledWith("sess-1");
    });
    expect(await screen.findByText("done")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Clear session GOAL"));
    await waitFor(() => {
      expect(mockClearSessionGoal).toHaveBeenCalledWith("sess-1");
    });
    await waitFor(() => {
      expect(screen.queryByTestId("session-goal-chip")).not.toBeInTheDocument();
    });
  });
});

describe("StatusBar update progress mirror", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
    });
    mockSessions.mockResolvedValue([]);
  });

  afterEach(() => {
    delete (window as any).harnessIPC;
  });

  it("renders the projected compact update and delegates its click", async () => {
    const applyRequest = vi.fn();
    window.addEventListener("harness-update-apply", applyRequest);
    (window as any).harnessIPC = {
      updates: {
        onProgress: vi.fn(() => () => {}),
      },
    };

    const { rerender } = render(
      <StatusBar
        {...statusBarProps}
        update={{ kind: "commits", behind: 2, branch: "main", version: "0.9.245" }}
      />,
    );

    fireEvent.click(await screen.findByRole("button", { name: "2 new commits" }));
    expect(applyRequest).toHaveBeenCalledTimes(1);

    rerender(<StatusBar {...statusBarProps} update={null} />);
    expect(screen.queryByRole("button", { name: "2 new commits" })).not.toBeInTheDocument();
    window.removeEventListener("harness-update-apply", applyRequest);
  });

  it("shares App-projected availability and banner-owned apply progress", async () => {
    let availableListener: ((payload: any) => void) | null = null;
    const progressListeners: Array<(payload: any) => void> = [];
    const apply = vi.fn(() => new Promise(() => {}));
    (window as any).harnessIPC = {
      updates: {
        check: vi.fn(() => new Promise(() => {})),
        apply,
        onAvailable: vi.fn((listener) => {
          availableListener = listener;
          return () => {};
        }),
        onProgress: vi.fn((listener) => {
          progressListeners.push(listener);
          return () => {};
        }),
      },
    };

    render(<AppUpdateChromeHarness />);
    act(() => availableListener?.({
      available: true,
      downloaded: false,
      behind: 2,
      branch: "main",
      current: "0.9.245",
      latest: "0.9.246",
    }));

    expect(await screen.findByTestId("update-banner")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "v0.9.246 ready" }));
    await waitFor(() => expect(apply).toHaveBeenCalledTimes(1));

    act(() => progressListeners.forEach((listener) => listener({
      stage: "install",
      message: "Installing update",
      percent: 50,
    })));
    await waitFor(() => expect(screen.getAllByText("Installing update 50%")).toHaveLength(2));
  });

  it("clears apply chrome when a terminal idle progress event arrives", async () => {
    let progressListener: ((payload: { stage: string; message?: string; percent?: number | null }) => void) | null = null;
    (window as any).harnessIPC = {
      updates: {
        check: vi.fn().mockResolvedValue({ available: false }),
        onAvailable: null,
        onProgress: vi.fn((listener) => {
          progressListener = listener;
          return () => {};
        }),
      },
    };

    render(<StatusBar {...statusBarProps} />);

    act(() => {
      window.dispatchEvent(new Event("harness-update-committing"));
    });
    expect(screen.getByText("Preparing update")).toBeInTheDocument();

    await waitFor(() => expect(progressListener).not.toBeNull());
    act(() => {
      progressListener?.({ stage: "idle" });
    });

    await waitFor(() => {
      expect(screen.queryByText("Preparing update")).not.toBeInTheDocument();
    });
  });
});

describe("StatusBar task profile chip", () => {
  afterEach(() => resetSlashMenuPrefsForTests());
  beforeEach(() => {
    vi.clearAllMocks();
    setSlashExpertMode(true);
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
    });
    mockSessions.mockResolvedValue([]);
  });

  it("stays hidden until a task_profile event arrives", async () => {
    render(<StatusBar {...statusBarProps} />);
    await waitFor(() => {
      expect(mockGetSessionState).toHaveBeenCalled();
    });
    expect(screen.queryByTestId("task-profile-chip")).not.toBeInTheDocument();

    act(() => {
      publishTaskProfile({ profile: "micro", source: "heuristic" });
    });

    const chip = await screen.findByTestId("task-profile-chip");
    expect(chip).toHaveTextContent("Depth");
    expect(chip).toHaveTextContent(/micro/i);
    expect(chip).toHaveAttribute(
      "title",
      expect.stringContaining("skipped wiki and CodeGraph auto-inject"),
    );
  });

  it("is an expert fact: hidden while expert mode is off", async () => {
    setSlashExpertMode(false);
    render(<StatusBar {...statusBarProps} />);
    act(() => {
      publishTaskProfile({ profile: "standard" });
    });
    await waitFor(() => expect(mockGetSessionState).toHaveBeenCalled());
    expect(screen.queryByTestId("task-profile-chip")).not.toBeInTheDocument();
  });

  it("clears the chip on session change", async () => {
    render(<StatusBar {...statusBarProps} />);
    act(() => {
      publishTaskProfile({ profile: "standard" });
    });
    expect(await screen.findByTestId("task-profile-chip")).toBeInTheDocument();

    act(() => {
      window.dispatchEvent(new Event("harness-session-changed"));
    });
    await waitFor(() => {
      expect(screen.queryByTestId("task-profile-chip")).not.toBeInTheDocument();
    });
  });
});

describe("StatusBar compact chrome", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({
      state: "idle",
      pending_swarms: false,
      runners: {},
    });
    mockSessions.mockResolvedValue([]);
  });

  it("shows no model, provider, branch or platform: other surfaces own those facts", async () => {
    vi.mocked(api.getWorkspace).mockResolvedValue({ repo: "/a", branch: "dev", is_git: true, codegraph_status: "ready" });
    const { container } = render(<StatusBar {...statusBarProps} />);
    await waitFor(() => expect(mockGetSessionState).toHaveBeenCalled());
    for (const text of ["dev", "openrouter", "standalone", "desktop", "web"]) {
      expect(screen.queryByText(text)).toBeNull();
    }
    expect(container.querySelector(".status-bar-model")).toBeNull();
    expect(api.getWorkspace).not.toHaveBeenCalled();
  });
});


it("fences late goal mutations and state reads across session switches", async () => {
  mockWorkspaces.mockResolvedValue([]);
  mockGetSessionState.mockResolvedValue({ active_view_id: "A", goal: { text: "Goal A", status: "active" } });
  let resolvePause!: (value: Awaited<ReturnType<typeof api.pauseSessionGoal>>) => void;
  mockPauseSessionGoal.mockReturnValue(new Promise((resolve) => { resolvePause = resolve; }));
  render(<StatusBar {...statusBarProps} />);
  await screen.findByText("Goal A");
  fireEvent.click(screen.getByLabelText("Pause session GOAL"));
  expect(mockPauseSessionGoal).toHaveBeenLastCalledWith("A");
  let resolveB!: (value: Awaited<ReturnType<typeof api.getSessionState>>) => void;
  mockGetSessionState.mockReturnValueOnce(new Promise((resolve) => { resolveB = resolve; }));
  act(() => window.dispatchEvent(new CustomEvent("harness-session-changed", { detail: { sessionId: "B" } })));
  expect(screen.queryByText("Goal A")).not.toBeInTheDocument();
  mockGetSessionState.mockResolvedValue({ active_view_id: "C", goal: { text: "Goal C", status: "active" } });
  act(() => window.dispatchEvent(new CustomEvent("harness-session-changed", { detail: { sessionId: "C" } })));
  await screen.findByText("Goal C");
  await act(async () => {
    resolvePause({ ok: true, goal: { text: "Late A", status: "paused" } });
    resolveB({ active_view_id: "B", goal: { text: "Late B", status: "active" } });
  });
  expect(screen.getByText("Goal C")).toBeInTheDocument();
  expect(screen.queryByText("Late A")).not.toBeInTheDocument();
  expect(screen.queryByText("Late B")).not.toBeInTheDocument();
  expect(mockGetSessionState).toHaveBeenLastCalledWith({ sessionId: "C" });
});

it("keeps incomplete usage quiet while the current session initializes", async () => {
  mockWorkspaces.mockResolvedValue([]);
  mockGetSessionState.mockResolvedValue({ state: "idle", active_view_id: "sess-1", runners: {} });
  mockGetUsage.mockResolvedValue({ ...processUsage, session_total: {
    ...processUsage.session_total, input_tokens: 0, output_tokens: 0, est_cost_usd: 0, read_status: "unavailable",
  } });
  render(<StatusBar {...statusBarProps} />);
  await act(async () => { await refreshProcessUsage(); });
  expect(screen.queryByText("Session usage partial / unavailable. Retry")).not.toBeInTheDocument();
  expect(screen.queryByText("Loading usage…")).not.toBeInTheDocument();
  expect(screen.queryByText("$0.00")).not.toBeInTheDocument();
});

it("shows incomplete usage instead of known zero and recovers on retry", async () => {
  mockWorkspaces.mockResolvedValue([]);
  mockGetSessionState.mockResolvedValue({ state: "idle", active_view_id: "sess-1", runners: {} });
  Reflect.set(window, '__pmPendingEconomicsSelection', { scope: 'conversation', period: 'all' });
  mockGetUsage.mockResolvedValue({ ...processUsage, session_total: {
    ...processUsage.session_total, input_tokens: 0, output_tokens: 0, est_cost_usd: 0, read_status: "unavailable",
  } });
  render(<><StatusBar {...statusBarProps} /><EconomicsPane /></>);
  expect((await screen.findAllByText("Loading usage…")).length).toBe(1);
  expect(screen.queryByText("Session total partial / unavailable. Retry")).not.toBeInTheDocument();
  expect(screen.queryByText("$0.00")).not.toBeInTheDocument();
  mockGetUsage.mockResolvedValue(processUsage);
  await waitFor(() => expect(screen.getAllByText("~$33.60").length).toBeGreaterThan(0), { timeout: 3000 });
});


it('uses identical session accounting in the footer and session-all-time panel', async () => {
  mockWorkspaces.mockResolvedValue([]);
  mockGetSessionState.mockResolvedValue({ state: 'idle', pending_swarms: false });
  mockSessions.mockResolvedValue([]);
  mockGetUsage.mockResolvedValue({ ...processUsage, ledger: ledgerView({
    calls: 6, tokens: 1000, cache_hit: 0.5, spent_usd: 1.75, spent_confidence: 'computed',
  }) });
  mockGetEconomics.mockResolvedValue({ available: true, scope: 'conversation',
    counterfactual: { actual_cost_usd: 99, naive_cost_usd: 100, avoided_usd: 1 } });
  Reflect.set(window, '__pmPendingEconomicsSelection', { scope: 'conversation', period: 'all' });
  render(<><div data-testid="footer"><StatusBar {...statusBarProps} /></div>
    <div data-testid="economics"><EconomicsPane /></div></>);
  const footer = within(screen.getByTestId('footer'));
  const panel = within(screen.getByTestId('economics'));
  // Both surfaces read the same ledger view, so they cannot disagree.
  expect(await footer.findByRole('button', { name: '~$1.75' })).toBeVisible();
  expect(await panel.findByText('~$1.75')).toBeVisible();
  expect(footer.getByText('1k tok')).toBeVisible();
  expect(panel.getByText('1k')).toBeVisible();
  expect(footer.getByText('50% cache')).toBeVisible();
  expect(panel.getByText('50%')).toBeVisible();
  expect(panel.queryByText('$99.00')).not.toBeInTheDocument();
});

it('shows subscription usage as $0 spend with its list-price value, never as spend', async () => {
  mockGetUsage.mockResolvedValue({ ...processUsage, ledger: ledgerView({
    calls: 5, tokens: 100, spent_usd: 0, spent_confidence: 'none',
    plan: { ...emptyBucket, calls: 5, tokens: 100, list_usd: 5 },
  }) });
  Reflect.set(window, '__pmPendingEconomicsSelection', { scope: 'conversation', period: 'all' });
  render(<><div data-testid="plan-footer"><StatusBar {...statusBarProps} /></div>
    <div data-testid="plan-economics"><EconomicsPane /></div></>);
  const footer = within(screen.getByTestId('plan-footer'));
  const panel = within(screen.getByTestId('plan-economics'));
  expect(await footer.findByRole('button', { name: '$0.00' })).toBeVisible();
  expect(await footer.findByRole('button', { name: '100 tok on plan · $5.00 at list' })).toBeVisible();
  expect(await panel.findByText('On plans (list price)')).toBeVisible();
  expect(panel.getByText('$5.00')).toBeVisible();
});

it('labels a session from before the ledger as an estimate', async () => {
  mockGetUsage.mockResolvedValue({ ...processUsage, ledger: undefined });
  render(<StatusBar {...statusBarProps} />);
  expect(await screen.findByText('~$33.60 estimate, before ledger')).toBeVisible();
});

it("does not show a session Retry banner for an unrelated boot-store failure", async () => {
  mockWorkspaces.mockResolvedValue([]);
  mockGetSessionState.mockResolvedValue({});
  mockSessions.mockResolvedValue({ sessions: [], active: "" });
  mockGetUsage.mockResolvedValue({ ...processUsage,
    session: { ...processUsage.session, read_status: "unavailable" },
  });
  render(<><StatusBar {...statusBarProps} /><EconomicsPane /></>);
  fireEvent.change(await screen.findByLabelText("Economics ownership"), { target: { value: "conversation" } });
  await waitFor(() => expect(screen.getAllByText(/33\.60/).length).toBeGreaterThan(0));
  expect(screen.queryAllByText(/Session usage partial \/ unavailable/)).toHaveLength(0);
});

describe("StatusBar session switch", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockSessions.mockResolvedValue([]);
  });

  it("never paints a guessed Idle or the prior session's GOAL while switching", async () => {
    mockGetSessionState.mockResolvedValue({ active_view_id: "A", state: "idle", runners: {}, goal: { text: "Goal A", status: "active" } });
    render(<StatusBar {...statusBarProps} />);
    await screen.findByText("Goal A");
    const runtime = () => document.querySelector("[data-runtime-status]");

    let resolveB!: (value: Awaited<ReturnType<typeof api.getSessionState>>) => void;
    mockGetSessionState.mockReturnValueOnce(new Promise((resolve) => { resolveB = resolve; }));
    act(() => window.dispatchEvent(new CustomEvent("harness-session-changed", { detail: { sessionId: "B" } })));
    expect(screen.queryByText("Goal A")).not.toBeInTheDocument();
    expect(runtime()).toHaveAttribute("data-runtime-status", "pending");

    await act(async () => {
      resolveB({ active_view_id: "B", state: "thinking", runners: {}, goal: { text: "Goal B", status: "active" } });
    });
    expect(await screen.findByText("Goal B")).toBeInTheDocument();
    expect(runtime()).toHaveAttribute("data-runtime-status", "thinking");

    let resolveA!: (value: Awaited<ReturnType<typeof api.getSessionState>>) => void;
    mockGetSessionState.mockReturnValueOnce(new Promise((resolve) => { resolveA = resolve; }));
    act(() => window.dispatchEvent(new CustomEvent("harness-session-changed", { detail: { sessionId: "A" } })));
    // Seeded from A's own last reply before the feed answers.
    expect(screen.getByText("Goal A")).toBeInTheDocument();
    expect(screen.queryByText("Goal B")).not.toBeInTheDocument();
    expect(runtime()).toHaveAttribute("data-runtime-status", "ready");
    await act(async () => {
      resolveA({ active_view_id: "A", state: "idle", runners: {}, goal: { text: "Goal A", status: "active" } });
    });
  });
});

describe("StatusBar toast", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({ state: "idle", pending_swarms: false, runners: {} });
    mockSessions.mockResolvedValue([]);
  });
  afterEach(() => { vi.useRealTimers(); });

  it("truncates a long toast from the end and keeps the full text in its title", () => {
    render(<StatusBar {...statusBarProps} />);
    const message = "Model switch refused because the session is mid-turn; try again after it settles";
    act(() => { window.dispatchEvent(new CustomEvent("harness-toast", { detail: message })); });
    const text = screen.getByText(message);
    expect(text).toHaveClass("truncate");
    expect(text).toHaveAttribute("title", message);
    expect(text.parentElement).toHaveClass("min-w-0");
  });

  it("shows a completed action in the good tone and a problem in the warning tone", () => {
    render(<StatusBar {...statusBarProps} />);
    act(() => { window.dispatchEvent(new CustomEvent("harness-toast", { detail: { message: "Exported MD", tone: "ok" } })); });
    expect(screen.getByText("Exported MD").parentElement).toHaveAttribute("data-tone", "ok");
    expect(screen.getByText("Exported MD").parentElement).toHaveClass("text-good/90");
    act(() => { window.dispatchEvent(new CustomEvent("harness-toast", { detail: "Could not export" })); });
    expect(screen.getByText("Could not export").parentElement).toHaveAttribute("data-tone", "warn");
    expect(screen.getByText("Could not export").parentElement).toHaveClass("text-warn/90");
  });

  it("does not let the first toast's timer close a repeat of the same message", () => {
    vi.useFakeTimers();
    render(<StatusBar {...statusBarProps} />);
    const fire = () => act(() => { window.dispatchEvent(new CustomEvent("harness-toast", { detail: "Saved" })); });
    fire();
    act(() => { vi.advanceTimersByTime(3000); });
    fire();
    act(() => { vi.advanceTimersByTime(1500); });
    expect(screen.getByText("Saved")).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(3000); });
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });
});

describe("StatusBar ledger words", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockWorkspaces.mockResolvedValue([]);
    mockGetSessionState.mockResolvedValue({ state: "idle", pending_swarms: false, runners: {} });
    mockSessions.mockResolvedValue([]);
  });

  it("shows an all-local session's tokens once, without a cache rate, in tabular digits", async () => {
    mockGetUsage.mockResolvedValue({ ...processUsage, ledger: ledgerView({
      calls: 2, tokens: 960, cache_hit: 0, local: { ...emptyBucket, calls: 2, tokens: 960, cache_hit: 0 },
    }) });
    render(<StatusBar {...statusBarProps} />);
    const local = await screen.findByText("960 tok local");
    expect(screen.queryByText("960 tok")).not.toBeInTheDocument();
    expect(screen.queryByText(/% cache/)).not.toBeInTheDocument();
    expect(local.parentElement).toHaveClass("tabular-nums");
  });
});
