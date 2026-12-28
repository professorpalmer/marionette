import { describe, expect, it } from "vitest";
import { buildDashboardEmbedUrl, dashboardLocateError, dashboardUnavailableMessage, trackerReadState, jobsRailIsPuppetmasterViewport, jobsRailViewportUrl, JOBS_RAIL_VIEWPORT } from "../lib/jobsDashboard";

describe("jobsDashboard URLs", () => {
  it("always asks for embed=1 and keeps the job query", () => {
    expect(buildDashboardEmbedUrl("127.0.0.1", 8787, "job_abcdef012345")).toBe(
      "http://127.0.0.1:8787/?job=job_abcdef012345&embed=1",
    );
    expect(buildDashboardEmbedUrl("127.0.0.1", 8790)).toBe("http://127.0.0.1:8790/?embed=1");
    expect(jobsRailViewportUrl("127.0.0.1", 8787, "job_abcdef012345")).toBe(
      buildDashboardEmbedUrl("127.0.0.1", 8787, "job_abcdef012345"),
    );
    expect(jobsRailIsPuppetmasterViewport()).toBe(false);
    expect(JOBS_RAIL_VIEWPORT).toBe("native-strip");
  });
});

describe("Jobs rail honesty", () => {
  it("names locate/embed failures instead of Job data unavailable", () => {
    expect(dashboardLocateError({
      ok: false,
      error: "state_dir_unavailable",
      detail: "No Puppetmaster project store for this workspace.",
    })).toBe("No Puppetmaster project store for this workspace.");
    expect(dashboardUnavailableMessage()).toBe("Could not locate the Puppetmaster dashboard.");
  });
});

describe("trackerReadState", () => {
  const known = { availability: "known" as const, missing: [], refreshing: false, refresh: "idle" };
  const base = { storeError: false, view: known, streamFailed: false, sourcesPending: false, localFailed: false, working: false, settled: true, hasJobs: false };

  it("treats initial source discovery as loading, not a failed read", () => {
    const initial = { availability: "unavailable" as const, missing: ["sources_not_refreshed"], refreshing: false, refresh: "idle" };
    expect(trackerReadState({ ...base, view: initial, settled: false })).toEqual({ failedRead: false, loading: true });
    expect(trackerReadState({ ...base, view: { ...initial, refresh: "pending" }, settled: false })).toEqual({ failedRead: false, loading: true });
    expect(trackerReadState({ ...base, view: { ...known, availability: "unavailable", missing: ["source_discovery_unavailable"], refreshing: true } }))
      .toEqual({ failedRead: false, loading: true });
  });
});
