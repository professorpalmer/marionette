import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SettingsShell, { focusSettingsPage } from "../components/SettingsShell";

vi.mock("../components/ModelsSettingsPage", () => ({
  default: () => <div data-testid="models-page" />,
}));

vi.mock("../components/LocalModelsSettingsPage", () => ({
  default: () => <div data-testid="local-models-page" />,
}));

vi.mock("../components/AccountsSettingsPage", () => ({
  default: () => <div data-testid="accounts-page" />,
}));

describe("SettingsShell Accounts focus", () => {
  beforeEach(() => {
    // Clear any latched pending page between tests.
    window.dispatchEvent(new CustomEvent("harness-settings-page", { detail: "models" }));
  });

  it("switches to Accounts on harness-settings-page / focusSettingsPage", () => {
    render(<SettingsShell onClose={vi.fn()} onOpenWizard={vi.fn()} />);
    expect(screen.getByTestId("models-page")).toBeTruthy();
    act(() => {
      focusSettingsPage("providers");
    });
    expect(screen.getByTestId("accounts-page")).toBeTruthy();
  });

  it("latches pending page before mount so Add key works with a closed pane", () => {
    focusSettingsPage("providers");
    render(<SettingsShell onClose={vi.fn()} onOpenWizard={vi.fn()} />);
    expect(screen.getByTestId("accounts-page")).toBeTruthy();
  });
});
