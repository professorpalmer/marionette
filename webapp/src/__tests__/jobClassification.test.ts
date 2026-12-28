import { describe, expect, it } from "vitest";
import { countRunningTrackerJobs, isRunningJobStatus } from "../lib/jobClassification";

describe("countRunningTrackerJobs", () => {
  it("pulses only real swarm hires, not run_command terminals", () => {
    expect(isRunningJobStatus("running")).toBe(true);
    expect(isRunningJobStatus("in_progress")).toBe(true);
    expect(isRunningJobStatus("complete")).toBe(false);
    expect(countRunningTrackerJobs([
      { id: "local-cmd-1", job_kind: "run_command", status: "running" },
      { id: "job_abc", job_kind: "run_swarm", status: "running" },
      { id: "job_done", job_kind: "run_swarm", status: "complete" },
      { id: "local-wave-1", job_kind: "parallel_wave", status: "running" },
    ])).toBe(1);
  });
});
