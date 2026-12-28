import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import PilotPicker from "../components/PilotPicker";
import { api } from "../lib/api";
import { getSessionCache, updateSessionCache, type SessionCache } from "../lib/sessionCache";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      swapPilot: vi.fn().mockResolvedValue({}),
      setPilotPreferences: vi.fn().mockResolvedValue({}),
    },
  };
});

vi.mock("../lib/sessionCache", () => ({
  getSessionCache: vi.fn(),
  updateSessionCache: vi.fn(),
}));

const getCache = vi.mocked(getSessionCache);
const updateCache = vi.mocked(updateSessionCache);

function cacheOf(sessionId: string, retain = false): SessionCache {
  return {
    session_id: sessionId,
    state: "unsupported",
    enabled: false,
    retain_reasoning: retain,
    reason: "This provider has no bounded cache refresh capability.",
    refreshes: 0,
    max_refreshes: 3,
    idle_seconds: 3600,
    max_spend_usd: 5,
    reserved_usd: 0,
  };
}

const sonnetConfig = {
  driver: "anthropic:claude-sonnet-4-6",
  reach: "cloud",
  budget: 1,
  models: ["anthropic:claude-sonnet-4-6"],
  reasoning_effort: "low" as const,
};

describe("PilotPicker thinking retention", () => {
  beforeEach(() => {
    getCache.mockReset();
    updateCache.mockReset();
  });

  it("toggles thinking retention from the reasoning menu", async () => {
    getCache.mockResolvedValueOnce(cacheOf("s1", false));
    updateCache.mockResolvedValueOnce(cacheOf("s1", true));
    render(<PilotPicker sessionId="s1" config={sonnetConfig} />);
    fireEvent.click(screen.getByRole("button", { name: "Pilot reasoning: Low" }));
    const box = await screen.findByRole("menuitemcheckbox", { name: "Keep thinking blocks" });
    expect(box).toHaveAttribute("aria-checked", "false");
    fireEvent.click(box);
    await waitFor(() => {
      expect(updateCache).toHaveBeenCalledWith("s1", { action: "preferences", retain_reasoning: true });
    });
  });
});

describe("PilotPicker initial session model", () => {
  beforeEach(() => {
    vi.mocked(api.swapPilot).mockClear();
  });

  it("stages a reasoning level chosen before a session exists", async () => {
    const onPendingReasoningChange = vi.fn();
    const { rerender } = render(<PilotPicker config={sonnetConfig} onPendingReasoningChange={onPendingReasoningChange} />);

    fireEvent.click(screen.getByRole("button", { name: "Pilot reasoning: Low" }));
    const high = screen.getByRole("menuitemradio", { name: "High" });
    expect(screen.getByRole("menuitemradio", { name: "Low" })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(high);

    expect(onPendingReasoningChange).toHaveBeenCalledExactlyOnceWith("high", "anthropic:claude-sonnet-4-6");
    expect(screen.getByRole("button", { name: "Pilot reasoning: High" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("menu", { name: "Reasoning effort picker" })).toBeNull());
    expect(api.setPilotPreferences).not.toHaveBeenCalled();

    rerender(<PilotPicker config={{ ...sonnetConfig }} pendingReasoning="high" onPendingReasoningChange={onPendingReasoningChange} />);
    expect(screen.getByRole("button", { name: "Pilot reasoning: High" })).toBeInTheDocument();
  });

  it("keeps existing-session selection session scoped", async () => {
    const onSessionModelChange = vi.fn().mockResolvedValue({ ok: true });
    render(<PilotPicker
      sessionId="session-a"
      config={{
        ...sonnetConfig,
        models: ["anthropic:claude-sonnet-4-6", "local:mlx-community/Bonsai2-27B"],
      }}
      onSessionModelChange={onSessionModelChange}
    />);

    fireEvent.click(screen.getByRole("button", { name: "claude-sonnet-4-6" }));
    fireEvent.click(screen.getByText(/Bonsai2-27B/i));

    await waitFor(() => expect(onSessionModelChange).toHaveBeenCalledExactlyOnceWith(
      "session-a",
      "local:mlx-community/Bonsai2-27B",
    ));
    expect(api.swapPilot).not.toHaveBeenCalled();
  });
});

describe("Model picker from the keyboard", () => {

  it("filters then Enter picks the first match", () => {
    const onPendingModelChange = vi.fn();
    render(<PilotPicker
      config={{ ...sonnetConfig, models: ["anthropic:claude-sonnet-4-6", "local:mlx-community/Bonsai2-27B"] }}
      onPendingModelChange={onPendingModelChange}
    />);
    fireEvent.click(screen.getByRole("button", { name: "claude-sonnet-4-6" }));
    const filter = screen.getByRole("combobox", { name: "Search models or providers" });
    fireEvent.change(filter, { target: { value: "bonsai" } });
    fireEvent.keyDown(filter, { key: "Enter" });
    expect(onPendingModelChange).toHaveBeenCalledExactlyOnceWith("local:mlx-community/Bonsai2-27B");
  });
});
