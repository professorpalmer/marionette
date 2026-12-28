import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import WorkspaceChip from "../components/conversation/WorkspaceChip";
import EditorTabStrip, { type TabContextMenuState } from "../components/conversation/EditorTabStrip";

vi.mock("../lib/api", () => ({
  api: {
    getReviews: vi.fn().mockResolvedValue([]),
    getWorkspace: vi.fn().mockResolvedValue({
      repo: "/work/alpha",
      branch: "main",
      recents: ["/work/beta"],
      home: "/home/me/.pmharness/home",
    }),
    openWorkspace: vi.fn().mockResolvedValue({ ok: true }),
  },
}));
vi.mock("../lib/useOperationalDiagnostic", () => ({ useOperationalDiagnostic: () => null }));

afterEach(() => {
  cleanup();
  delete (window as { harnessIPC?: unknown }).harnessIPC;
});

function expectFocusInside(menu: HTMLElement) {
  expect(menu.contains(document.activeElement)).toBe(true);
}

describe("menu focus: WorkspaceChip", () => {
  it("moves focus into the folder menu, closes on Escape, and returns focus to the chip", async () => {
    render(<WorkspaceChip />);
    const trigger = await screen.findByRole("button", { name: /alpha/ });
    trigger.focus();
    fireEvent.click(trigger);
    const menu = await screen.findByRole("menu", { name: "Workspace folders" });
    expect(screen.getByRole("menuitem", { name: /Open Folder/ })).toBeInTheDocument();
    await waitFor(() => expectFocusInside(menu));
    fireEvent.keyDown(document.activeElement ?? menu, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu", { name: "Workspace folders" })).toBeNull());
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});

describe("menu focus: EditorTabStrip context menu", () => {
  it("takes focus on right click, closes on Escape, and returns focus to the tab", async () => {
    function Harness() {
      const [menu, setMenu] = useState<TabContextMenuState | null>(null);
      return (
        <EditorTabStrip
          openTabs={[{ path: "src/a.ts", isDirty: false }]}
          activeTab="src/a.ts"
          tabContextMenu={menu}
          repoRoot="/repo"
          onSelectTab={vi.fn()}
          onCloseTab={vi.fn()}
          onCloseOtherTabs={vi.fn()}
          onCloseAllTabs={vi.fn()}
          onOpenContextMenu={setMenu}
          onCloseContextMenu={() => setMenu(null)}
        />
      );
    }
    render(<Harness />);
    const tab = screen.getByTitle("src/a.ts");
    tab.focus();
    fireEvent.contextMenu(tab, { clientX: 30, clientY: 12 });
    const menu = await screen.findByRole("menu", { name: "Editor tab menu" });
    await waitFor(() => expectFocusInside(menu));
    fireEvent.keyDown(document.activeElement ?? menu, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu", { name: "Editor tab menu" })).toBeNull());
    await waitFor(() => expect(tab).toHaveFocus());
  });
});
