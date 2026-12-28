import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import CheckpointsPane from "../components/CheckpointsPane";
import { advanceUntil, useFakePollTimers } from "./fakeTime";

vi.mock("../lib/panelTransition", () => ({
  lastSelectedProjectRoot: "/repo",
}));

vi.mock("../lib/useOperationalDiagnostic", () => ({
  usePanelNotice: (value: string | null) => value,
}));

const apiMocks = vi.hoisted(() => ({
  getCheckpoints: vi.fn(),
  getCheckpointDiff: vi.fn(),
  getWorkspace: vi.fn(),
  sessions: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      getCheckpoints: apiMocks.getCheckpoints,
      getCheckpointDiff: apiMocks.getCheckpointDiff,
      getWorkspace: apiMocks.getWorkspace,
      sessions: apiMocks.sessions,
    },
  };
});

describe("CheckpointsPane diff freshness", () => {
  beforeEach(() => {
    apiMocks.getCheckpoints.mockReset();
    apiMocks.getCheckpointDiff.mockReset();
    apiMocks.getWorkspace.mockReset();
    apiMocks.sessions.mockReset();
    apiMocks.getWorkspace.mockResolvedValue({ repo: "/repo" });
    apiMocks.sessions.mockResolvedValue([{ id: "s1", active: true }]);
    apiMocks.getCheckpoints.mockResolvedValue([{ id: "cp-1", label: "before edits", timestamp: 1, files: [] }]);
  });

  it("refreshes an open diff after the repo changes", async () => {
    apiMocks.getCheckpointDiff
      .mockResolvedValueOnce({ ok: true, diff: "", truncated: false, files: [] })
      .mockResolvedValue({ ok: true, diff: "", truncated: false, files: [{ path: "a.py", status: "modified" }] });
    render(<CheckpointsPane />);
    await waitFor(() => expect(apiMocks.getCheckpoints.mock.calls.length).toBeGreaterThanOrEqual(2));
    await screen.findByText("before edits");
    fireEvent.click(screen.getByTitle("View diff"));
    await waitFor(() => expect(apiMocks.getCheckpointDiff).toHaveBeenCalledTimes(1));
    window.dispatchEvent(new Event("harness-repo-mutated"));
    expect(await screen.findByText("a.py")).toBeTruthy();
    expect(apiMocks.getCheckpointDiff).toHaveBeenCalledTimes(2);
  });
});

describe("CheckpointsPane startup race", () => {
  beforeEach(() => {
    apiMocks.getCheckpoints.mockReset();
    apiMocks.getWorkspace.mockReset();
    apiMocks.sessions.mockReset();
    apiMocks.getWorkspace.mockResolvedValue({ repo: "/repo" });
    apiMocks.sessions.mockResolvedValue([{ id: "s1", active: true }]);
  });
  afterEach(() => { vi.useRealTimers(); });

  const refused = () => Object.assign(new Error("connect ECONNREFUSED 127.0.0.1:8799"), { code: "ECONNREFUSED" });

  it("retries a refused connection quietly instead of showing a red banner", async () => {
    apiMocks.getCheckpoints
      .mockRejectedValueOnce(refused())
      .mockRejectedValueOnce(refused())
      .mockResolvedValue([{ id: "cp-1", label: "before edits", timestamp: 1, files: [] }]);
    useFakePollTimers();
    render(<CheckpointsPane />);
    await advanceUntil(() => screen.queryByText("before edits") !== null, 50, 2000);
    expect(screen.queryByText(/retrying|unavailable|ECONNREFUSED/i)).toBeNull();
  });
});
