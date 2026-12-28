import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import GeneralSettingsPage from "../components/GeneralSettingsPage";
import { clearSettingsSnapshot } from "../components/settingsSnapshot";
import { api, type Settings } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    settings: vi.fn(),
    updateSettings: vi.fn(),
  },
}));

const mockSettings = vi.mocked(api.settings);
const mockUpdate = vi.mocked(api.updateSettings);

const sample: Settings = {
  driver: "cursor",
  reach: "openrouter",
  budget: 3,
  models: [],
  auto_distill: false,
  reviewEditsBeforeApply: false,
  hash_edit_enabled: false,
  jev_enabled: false,
  jev_ready: false,
  autoVerify: true,
  compactionResidual: "catalog",
  outputStyle: "off",
  state_dir: "/tmp/state",
  repo: "/tmp/repo",
};

const switchOf = (key: string) => screen.getByTestId(`general-switch-${key}`);

describe("GeneralSettingsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearSettingsSnapshot();
    mockSettings.mockResolvedValue(sample);
    mockUpdate.mockImplementation(async (partial) => ({ ...sample, ...partial }));
  });

  it.each([
    ["outputStyle", { outputStyle: "ste" }],
    ["reviewEditsBeforeApply", { reviewEditsBeforeApply: true }],
    ["autoVerify", { autoVerify: false }],
    ["hash_edit_enabled", { hash_edit_enabled: true }],
    ["auto_distill", { auto_distill: true }],
    ["jev_enabled", { jev_enabled: true }],
  ])("the %s switch saves %o through api.updateSettings", async (key, patch) => {
    render(<GeneralSettingsPage />);
    await screen.findByTestId(`general-row-${key}`);
    fireEvent.click(switchOf(key));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith(patch));
    await waitFor(() => expect(switchOf(key)).toHaveAttribute("aria-checked", key === "autoVerify" ? "false" : "true"));
  });

  it("shows the save error and keeps the old state", async () => {
    mockUpdate.mockRejectedValue({ error: "Invalid compactionResidual" });
    render(<GeneralSettingsPage />);
    await screen.findByTestId("general-row-auto_distill");
    fireEvent.click(switchOf("auto_distill"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid compactionResidual");
    expect(switchOf("auto_distill")).toHaveAttribute("aria-checked", "false");
  });
});
