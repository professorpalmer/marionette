import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import FileTree from "../components/FileTree";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    config: vi.fn().mockResolvedValue({ repo: "/repo" }),
    getWorkspaceFiles: vi.fn().mockResolvedValue({ files: ["alpha.ts"] }),
    mkdir: vi.fn().mockResolvedValue({ ok: true }),
    writeFile: vi.fn().mockResolvedValue({ ok: true }),
    renameFile: vi.fn(),
    deleteFile: vi.fn(),
    readFile: vi.fn().mockResolvedValue({ ok: true, content: "a\n" }),
    fileRawUrl: vi.fn((p: string) => `raw:${p}`),
    getReviews: vi.fn().mockResolvedValue([]),
    previewSessionFork: vi.fn().mockResolvedValue({ revision: "r", boundaries: [{ event_id: 1, role: "user", label: "Hi" }] }),
    forkSession: vi.fn(),
  },
}));

vi.mock("@uiw/react-codemirror", () => ({
  default: function MockCodeMirror({ value }: { value?: string }) {
    return <pre data-testid="cm-value">{value || ""}</pre>;
  },
}));

afterEach(() => { cleanup(); });

/** Focus the guard after the popup. Base UI sends a Tab past the last control back inside. */
function tabPastEnd(popup: HTMLElement) {
  const guards = [...document.querySelectorAll<HTMLElement>("[data-base-ui-focus-guard]")]
    .filter((guard) => popup.compareDocumentPosition(guard) & Node.DOCUMENT_POSITION_FOLLOWING);
  const guard = guards[0];
  expect(guard).toBeTruthy();
  guard.focus();
}

describe("fork, inspect and files overlays", () => {

  it("FileTree name prompt focuses the input, keeps Tab inside, submits on Enter and closes on Escape", async () => {
    render(<FileTree />);
    const row = await screen.findByText("alpha.ts");
    fireEvent.contextMenu(row, { clientX: 40, clientY: 60 });
    fireEvent.click(await screen.findByRole("menuitem", { name: "New Folder…" }));
    const dialog = await screen.findByRole("dialog", { name: "New folder" });
    const input = within(dialog).getByPlaceholderText("folder-name");
    await waitFor(() => expect(input).toHaveFocus());
    tabPastEnd(dialog);
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    fireEvent.keyDown(document.activeElement ?? dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.mkdir).not.toHaveBeenCalled();

    fireEvent.contextMenu(row, { clientX: 40, clientY: 60 });
    fireEvent.click(await screen.findByRole("menuitem", { name: "New Folder…" }));
    const again = await screen.findByPlaceholderText("folder-name");
    await waitFor(() => expect(again).toHaveFocus());
    fireEvent.change(again, { target: { value: "docs" } });
    fireEvent.keyDown(again, { key: "Enter" });
    await waitFor(() => expect(api.mkdir).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});
