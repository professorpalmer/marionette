import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SettingsShell from "../components/SettingsShell";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    sessionsBank: vi.fn(),
    getWorkspaceFiles: vi.fn(),
    searchSessions: vi.fn(),
    providers: vi.fn(),
    getClaudeCliStatus: vi.fn(),
    getLocalModels: vi.fn(),
  },
}));
vi.mock("../components/ModelsSettingsPage", () => ({ default: () => null }));
vi.mock("../components/LocalModelsSettingsPage", () => ({ default: () => null }));
vi.mock("../components/PluginsPane", () => ({ default: () => null }));

/** Focus each focus guard in turn. Base UI sends focus back into the popup. */
async function expectTabStaysInside(dialog: HTMLElement) {
  const guards = Array.from(document.querySelectorAll<HTMLElement>("[data-base-ui-focus-guard]"));
  expect(guards.length).toBeGreaterThan(0);
  for (const guard of guards) {
    act(() => guard.focus());
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
  }
}

function SettingsHarness() {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" onClick={() => setOpen(true)}>Open settings</button>
    {open ? <SettingsShell onClose={() => setOpen(false)} onOpenWizard={() => {}} initialPage="models" /> : null}
  </>;
}

describe("shell dialogs focus", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(api.sessionsBank).mockResolvedValue([]);
    vi.mocked(api.getWorkspaceFiles).mockResolvedValue({ files: [] });
    vi.mocked(api.searchSessions).mockResolvedValue([]);
    vi.mocked(api.providers).mockResolvedValue([]);
    vi.mocked(api.getClaudeCliStatus).mockResolvedValue({ ok: false, installed: false, authenticated: false });
    vi.mocked(api.getLocalModels).mockResolvedValue({ externals: [] });
  });

  it("SettingsShell: focus moves to Close, Tab stays inside, Escape closes, focus returns", async () => {
    render(<SettingsHarness />);
    const opener = screen.getByRole("button", { name: "Open settings" });
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole("dialog", { name: "Settings" });
    await waitFor(() => expect(within(dialog).getByTitle("Close settings")).toHaveFocus());
    await expectTabStaysInside(dialog);
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
  });
});
