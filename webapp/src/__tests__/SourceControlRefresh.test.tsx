import { act, render, screen, cleanup, fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import SourceControl from "../components/SourceControl";
import { api } from "../lib/api";
import { nativeGit } from "../lib/transport";
import { notifyWorkspaceMutated } from "../lib/workspaceMutationEvents";

vi.mock("../lib/api", () => ({ api: { config: vi.fn() } }));
vi.mock("../lib/transport", () => ({
  nativeGit: { status: vi.fn(), branches: vi.fn(), stageAll: vi.fn(), unstageAll: vi.fn(), stageFile: vi.fn(), unstageFile: vi.fn(), commit: vi.fn(), diff: vi.fn(), diffStaged: vi.fn(), applyHunk: vi.fn() },
  gitWritesAvailable: () => true,
}));
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(r => { resolve = r; });
  return { promise, resolve };
}
const status = { ok: true, branch: "main", files: [] };
const branches = { ok: true, branches: [{ name: "main", active: true }] };
beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(api.config).mockResolvedValue({ repo: "/a" });
  vi.mocked(nativeGit.stageAll).mockResolvedValue({ ok: true });
  vi.mocked(nativeGit.unstageAll).mockResolvedValue({ ok: true });
  vi.mocked(nativeGit.stageFile).mockResolvedValue({ ok: true });
  vi.mocked(nativeGit.unstageFile).mockResolvedValue({ ok: true });
  vi.mocked(nativeGit.commit).mockResolvedValue({ ok: true });
  vi.mocked(nativeGit.diff).mockResolvedValue({ ok: true, out: "diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-old\n+new" });
  vi.mocked(nativeGit.diffStaged).mockResolvedValue({ ok: true, out: "staged diff" });
  vi.mocked(nativeGit.applyHunk).mockResolvedValue({ ok: true });
  vi.mocked(nativeGit.status).mockResolvedValue(status);
  vi.mocked(nativeGit.branches).mockResolvedValue(branches);
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); });
async function mount() { await act(async () => { render(<SourceControl />); }); }
async function select(path: string) {
  await act(async () => { window.dispatchEvent(new CustomEvent("harness-project-selected", { detail: path })); });
}
it("A-B-A suppresses old paints, retains last good lists, and never overlaps status", async () => {
  vi.mocked(nativeGit.status).mockResolvedValue({ ...status, files: [{ status: " M", path: "good.ts" }] });
  await mount();
  const old = deferred<{ ok: boolean; branch: string; files: { status: string; path: string }[] }>();
  vi.mocked(nativeGit.status).mockReturnValueOnce(old.promise);
  await act(async () => { notifyWorkspaceMutated(); });
  await select("/b");
  await select("/a");
  expect(nativeGit.status).toHaveBeenCalledTimes(2);
  expect(screen.getByText("good.ts")).toBeInTheDocument();
  vi.mocked(nativeGit.status).mockResolvedValue({ ok: false, error: "new failure" });
  await act(async () => { old.resolve({ ...status, files: [{ status: " M", path: "stale.ts" }] }); });
  expect(nativeGit.status).toHaveBeenCalledTimes(3);
  expect(nativeGit.status).toHaveBeenLastCalledWith("/a");
  expect(screen.queryByText("stale.ts")).not.toBeInTheDocument();
  expect(screen.getByText("good.ts")).toBeInTheDocument();
  expect(screen.getByText("new failure")).toBeInTheDocument();
});
it("late mount config cannot replace a selected project", async () => {
  const config = deferred<{ repo: string }>();
  vi.mocked(api.config).mockReturnValue(config.promise);
  await mount();
  await select("/b");
  await act(async () => { config.resolve({ repo: "/a" }); });
  expect(nativeGit.status).toHaveBeenCalledTimes(1);
  expect(nativeGit.status).toHaveBeenLastCalledWith("/b");
});
it("stage, unstage, and hunk actions request status only; commit requests both", async () => {
  vi.mocked(nativeGit.status).mockResolvedValue({ ...status, files: [{ status: "MM", path: "a.ts" }] });
  await mount();
  vi.mocked(nativeGit.status).mockClear();
  vi.mocked(nativeGit.branches).mockClear();
  for (const title of ["Stage file", "Unstage file"]) {
    await act(async () => { fireEvent.click(screen.getByTitle(title)); });
  }
  for (const name of ["Stage all", "Unstage all"]) {
    await act(async () => { fireEvent.click(screen.getByRole("button", { name, exact: true })); });
  }
  await act(async () => { fireEvent.click(screen.getAllByText("a.ts")[1]); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Stage hunk", exact: true })); });
  expect(nativeGit.status).toHaveBeenCalledTimes(5);
  expect(nativeGit.branches).not.toHaveBeenCalled();
  await act(async () => { fireEvent.change(screen.getByPlaceholderText("Commit message... (no emojis)"), { target: { value: "test" } }); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Commit", exact: true })); });
  expect(nativeGit.status).toHaveBeenCalledTimes(6);
  expect(nativeGit.branches).toHaveBeenCalledTimes(1);
});
it("a turn-end config event on the same repo keeps the draft commit message", async () => {
  await mount();
  const box = screen.getByRole("textbox");
  fireEvent.change(box, { target: { value: "wip: halfway" } });
  vi.mocked(nativeGit.status).mockClear();
  await act(async () => {
    window.dispatchEvent(new Event("harness-config-changed"));
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(screen.getByRole("textbox")).toHaveValue("wip: halfway");
  // Still refreshed: the turn may have changed files.
  expect(nativeGit.status).toHaveBeenCalledWith("/a");
});
it("a huge diff paints a capped number of lines until Show more", async () => {
  const body = Array.from({ length: 5000 }, (_, i) => `+generated ${i}`).join("\n");
  vi.mocked(nativeGit.diff).mockResolvedValue({ ok: true, out: `diff --git a/big.ts b/big.ts\n--- a/big.ts\n+++ b/big.ts\n@@ -0,0 +1,5000 @@\n${body}` });
  vi.mocked(nativeGit.status).mockResolvedValue({ ...status, files: [{ status: " M", path: "big.ts" }] });
  await mount();
  await act(async () => { fireEvent.click(screen.getByText("big.ts").closest("button")!); });
  expect(screen.getByText("+generated 2999")).toBeInTheDocument();
  expect(screen.queryByText("+generated 3000")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Show 2,000 more lines/ })); });
  expect(screen.getByText("+generated 4999")).toBeInTheDocument();
});
