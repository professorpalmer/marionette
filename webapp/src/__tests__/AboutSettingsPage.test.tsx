import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import AboutSettingsPage from "../components/AboutSettingsPage";
import { api, type Config } from "../lib/api";

vi.mock("../lib/api", () => ({ api: { config: vi.fn() } }));

const config: Config = {
  driver: "anthropic:claude-opus-5-5",
  reach: "anthropic",
  budget: 3,
  package_version: "0.9.671",
  checkout_sha: "54c73a9d0123456789abcdef0123456789abcdef",
  puppetmaster_version: "1.50.0",
};

type Win = { harnessIPC?: unknown };

function setBridge(check: () => Promise<unknown>, openReleases = vi.fn().mockResolvedValue(true)) {
  (window as Win).harnessIPC = { updates: { check, openReleases } };
  return openReleases;
}

function row(testId: string) {
  return within(screen.getByTestId(testId));
}

beforeEach(() => {
  vi.mocked(api.config).mockResolvedValue(config);
});
afterEach(() => {
  delete (window as Win).harnessIPC;
  vi.clearAllMocks();
});

it("says the backend could not be read", async () => {
  vi.mocked(api.config).mockRejectedValue(new Error("offline"));
  render(<AboutSettingsPage />);
  expect(await row("about-version").findByText("Could not read the backend.")).toBeInTheDocument();
});

it("names a ready release and checks again on Check", async () => {
  const check = vi.fn()
    .mockResolvedValueOnce({ available: false, behind: 0 })
    .mockResolvedValueOnce({ available: true, behind: 3, latest: "0.9.672", current: "0.9.671", branch: "main" });
  setBridge(check);
  render(<AboutSettingsPage />);
  await row("about-update").findByText("Up to date");
  await act(async () => { fireEvent.click(row("about-update").getByRole("button", { name: "Check" })); });
  expect(row("about-update").getByText("v0.9.672 ready")).toBeInTheDocument();
  expect(check).toHaveBeenCalledTimes(2);
});
