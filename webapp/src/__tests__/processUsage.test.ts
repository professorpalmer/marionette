import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import { _resetProcessUsageForTests, activeSessionUsage, getProcessUsage, refreshProcessUsage, subscribeProcessUsage } from "../lib/processUsage";

vi.mock("../lib/api", () => ({
  api: {
    getUsage: vi.fn(),
  },
}));

const mockGetUsage = vi.mocked(api.getUsage);

function session(estCostUsd: number, tokensUsed = 100) {
  return {
    session: {
      tokens_used: tokensUsed,
      est_cost_usd: estCostUsd,
      driver: "test",
      price_in: 1,
      price_out: 1,
    },
    jobs: [],
    session_total: { session_id: "s", est_cost_usd: estCostUsd, input_tokens: 1, output_tokens: 1 },
  };
}

describe("processUsage store", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    _resetProcessUsageForTests();
    mockGetUsage.mockResolvedValue(session(0.55));
  });

  afterEach(() => {
    _resetProcessUsageForTests();
  });

  it("keeps the previous spend snapshot when a zero poll arrives", async () => {
    subscribeProcessUsage(() => {});
    await refreshProcessUsage();
    expect(getProcessUsage().session?.est_cost_usd).toBe(0.55);
    mockGetUsage.mockResolvedValue(session(0, 0));
    await refreshProcessUsage();
    expect(getProcessUsage().session?.est_cost_usd).toBe(0.55);
  });
});

describe("session usage startup retries", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    _resetProcessUsageForTests();
  });

  afterEach(() => {
    _resetProcessUsageForTests();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  function unavailable() {
    const data = session(2);
    return { ...data, session_total: { ...data.session_total, read_status: "unavailable" as const } };
  }

  it("recovers after one second instead of waiting for the idle poll", async () => {
    mockGetUsage.mockResolvedValueOnce(unavailable()).mockResolvedValue(session(2));
    const off = subscribeProcessUsage(() => {});
    await refreshProcessUsage();
    expect(getProcessUsage().status).toBe("loading");
    await vi.advanceTimersByTimeAsync(1000);
    expect(mockGetUsage).toHaveBeenCalledTimes(2);
    expect(getProcessUsage().status).toBe("ready");
    off();
  });

  it("does not expose partial totals as authoritative session usage", async () => {
    mockGetUsage.mockResolvedValue(unavailable());
    await refreshProcessUsage();
    expect(activeSessionUsage(getProcessUsage())).toBeNull();
  });
});

describe("processUsage across a session switch", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    _resetProcessUsageForTests();
  });

  afterEach(() => {
    _resetProcessUsageForTests();
    vi.useRealTimers();
  });

  function owned(sessionId: string, estCostUsd: number) {
    const data = session(estCostUsd);
    return { ...data, session_total: { ...data.session_total, session_id: sessionId } };
  }

  function switchTo(sessionId: string) {
    window.dispatchEvent(new CustomEvent("harness-session-changed", { detail: { sessionId } }));
  }

  // Rig 2026-11-14: a read sent before the backend switch ended named the
  // outgoing session, and the footer showed its spend under the target.
  it("never shows or keeps another session's usage under the target", async () => {
    const off = subscribeProcessUsage(() => {});
    mockGetUsage.mockResolvedValue(owned("a", 1));
    switchTo("a");
    await vi.runOnlyPendingTimersAsync();
    expect(getProcessUsage().session?.est_cost_usd).toBe(1);

    mockGetUsage.mockResolvedValueOnce(owned("a", 1));
    mockGetUsage.mockResolvedValue(owned("b", 2));
    switchTo("b");
    await Promise.resolve();
    await Promise.resolve();
    expect(getProcessUsage().session).toBeNull();
    await vi.advanceTimersByTimeAsync(200);
    expect(getProcessUsage().session?.est_cost_usd).toBe(2);
    off();
  });
});
