import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SafetySettingsPage from "../components/SafetySettingsPage";
import { clearSettingsSnapshot, writeSettingsSnapshot } from "../components/settingsSnapshot";
import { api, type Settings } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    settings: vi.fn(),
    updateSettings: vi.fn(),
  },
}));
vi.mock("../components/EncryptedSessions", () => ({ default: () => <p>encrypted sessions group</p> }));
vi.mock("../components/DeviceAccess", () => ({ default: () => <p>device access group</p> }));

const mockSettings = vi.mocked(api.settings);
const mockUpdate = vi.mocked(api.updateSettings);

const sample: Settings = {
  driver: "cursor",
  reach: "repo",
  budget: 10,
  models: ["anthropic/claude-sonnet"],
  auto_distill: false,
  state_dir: "/tmp/state",
  repo: "/tmp/repo",
  autoCommandGuard: true,
  browserRealProfile: false,
  commandTimeout: "120",
  maxPilotSteps: "40",
  pilotToolBudget: "25",
  maxOutputTokens: "unlimited",
  autoMaxTokens: "500000",
  workerTokenBudget: "250000",
  swarm_reasoning_effort: "auto",
};

async function mount() {
  await act(async () => { render(<SafetySettingsPage />); });
  await screen.findByTestId("safety-settings");
}

function row(testId: string) {
  return within(screen.getByTestId(testId));
}

beforeEach(() => {
  vi.clearAllMocks();
  clearSettingsSnapshot();
  writeSettingsSnapshot(sample);
  mockSettings.mockResolvedValue(sample);
  mockUpdate.mockImplementation(async (partial) => ({ ...sample, ...partial }));
});

describe("Safety settings page", () => {

  it.each([
    ["Command timeout (seconds)", "commandTimeout", "0"],
    ["Model steps per message", "maxPilotSteps", "unlimited"],
    ["Tool calls per turn", "pilotToolBudget", "50"],
    ["Reply length limit", "maxOutputTokens", "32000"],
    ["Full-auto token limit", "autoMaxTokens", "0"],
    ["Worker token limit", "workerTokenBudget", "400000"],
  ])("writes %s as %s on blur", async (label, key, value) => {
    await mount();
    const field = screen.getByRole("textbox", { name: label });
    fireEvent.change(field, { target: { value: ` ${value} ` } });
    fireEvent.blur(field);
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ [key]: value }));
  });

  it("writes worker reasoning from the select", async () => {
    await mount();
    const select = screen.getByRole("combobox", { name: "Worker reasoning" });
    expect(select).toHaveDisplayValue("Auto");
    fireEvent.change(select, { target: { value: "high" } });
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ swarm_reasoning_effort: "high" }));
  });

  it("shows the backend error under the row that failed", async () => {
    mockUpdate.mockRejectedValueOnce({ error: "Invalid pilotToolBudget" });
    await mount();
    const field = screen.getByRole("textbox", { name: "Tool calls per turn" });
    fireEvent.change(field, { target: { value: "-3" } });
    fireEvent.blur(field);
    expect(await row("safety-pilotToolBudget").findByRole("alert")).toHaveTextContent("Enter a whole number, for example 0.");
  });
});
