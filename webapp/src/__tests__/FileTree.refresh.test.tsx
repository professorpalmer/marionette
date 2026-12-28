import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import FileTree from "../components/FileTree";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    config: vi.fn(),
    getWorkspaceFiles: vi.fn(),
    mkdir: vi.fn(),
    writeFile: vi.fn(),
    renameFile: vi.fn(),
    deleteFile: vi.fn(),
  },
}));

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.mocked(api.config).mockResolvedValue({ repo: "/a" } as never);
  vi.mocked(api.getWorkspaceFiles).mockResolvedValue({ files: ["alpha.ts"] } as never);
  vi.mocked(api.mkdir).mockResolvedValue({ ok: true } as never);
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.clearAllMocks(); });

it("switching repos never paints the old repo's files when the new listing fails", async () => {
  render(<FileTree />);
  await screen.findByText("alpha.ts");
  vi.mocked(api.config).mockResolvedValue({ repo: "/b" } as never);
  vi.mocked(api.getWorkspaceFiles).mockRejectedValue(new Error("listing failed"));
  await act(async () => {
    window.dispatchEvent(new Event("harness-config-changed"));
    await vi.advanceTimersByTimeAsync(400);
  });
  await waitFor(() => expect(screen.queryByText("alpha.ts")).toBeNull());
  expect(screen.getByText("listing failed")).toBeTruthy();
});
