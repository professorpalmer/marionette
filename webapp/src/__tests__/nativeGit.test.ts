import { withEndpointDiscovery, withDesktopEndpointDiscovery } from "./endpointFixture";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const fetchMock = vi.fn();

beforeEach(() => {
  vi.resetModules();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", vi.fn(withEndpointDiscovery(fetchMock)));
});

afterEach(() => {
  vi.unstubAllGlobals();
  const w = window as any;
  delete w.harnessIPC;
  delete w.__HARNESS_TOKEN__;
});

describe("nativeGit HTTP fallback", () => {

  it("uses fetch when no harnessIPC bridge exists (web build)", async () => {
    (window as any).__HARNESS_TOKEN__ = "tok";
    fetchMock.mockResolvedValue(Response.json({ ok: true, branch: "main", files: [{ status: " M", path: "a.ts" }] }));

    const { nativeGit } = await import("../lib/transport");
    const res = await nativeGit.status(".");
    expect(res.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/git/status?"),
      expect.objectContaining({ headers: expect.objectContaining({ "X-Harness-Token": "tok" }) }),
    );
  });

  it("falls back to HTTP when IPC git returns ok:false", async () => {
    const status = vi.fn().mockResolvedValue({ ok: false, error: "ipc fail" });
    const requestJSON = vi.fn().mockResolvedValue({
      kind: "response", status: 200, correlationId: "git-trace",
      text: JSON.stringify({ ok: true, branch: "main", files: [] }),
    });
    (window as any).harnessIPC = { git: { status }, endpointHeaders: true, requestJSON: withDesktopEndpointDiscovery(requestJSON) };

    const { nativeGit } = await import("../lib/transport");
    const res = await nativeGit.status(".");
    expect(res.ok).toBe(true);
    expect(status).toHaveBeenCalledWith(".");
    expect(requestJSON).toHaveBeenCalledWith("GET", expect.stringContaining("/api/git/status?"), undefined,
      expect.any(String), expect.objectContaining({ "X-Harness-Boot": "fixture-boot" }));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });
});
