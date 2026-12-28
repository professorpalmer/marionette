/**
 * Pending swarm deep-link queue: survives late SwarmPane mount.
 */
import { afterEach, describe, expect, it } from "vitest";
import { clearPendingSwarmOpenJob, peekPendingSwarmOpenJob, pinnedJobIds, swarmNavigationTarget, takePendingSwarmOpenJob } from "../lib/pendingSwarmOpenJob";
import { openAgentSwarmJob } from "../lib/agentLinks";
import { filterJobsByScope } from "../lib/jobScope";

afterEach(() => {
  clearPendingSwarmOpenJob();
});

describe("pendingSwarmOpenJob queue", () => {
  it("survives until a late consumer takes it (SwarmPane mount race)", () => {
    // Simulate openAgentSwarmJob while SwarmPane is unmounted: queue + fire
    // events that nobody hears yet.
    openAgentSwarmJob("job_abcdef012345");
    expect(peekPendingSwarmOpenJob()).toBe("job_abcdef012345");

    // Late mount drains the queue — expand/scroll target is preserved.
    expect(takePendingSwarmOpenJob()).toBe("job_abcdef012345");
    expect(peekPendingSwarmOpenJob()).toBeNull();
    expect(takePendingSwarmOpenJob()).toBeNull();
  });
});

describe("pinnedJobIds", () => {
  const job = { id: "job_a", session_id: "s1" };
  const pin = (session_id: string | null) => swarmNavigationTarget("job_a",
    session_id === null ? null : { repo: "/r", session_id, contextEpoch: 1 });

  it("does not carry a pin from the previous session into a new one", () => {
    // The review saw this: an unresolved pin from session s1 listed s1's job in a new session.
    expect(filterJobsByScope([job], "session", "s2", { includeJobIds: ["job_a"] })).toEqual([job]);
    expect(pinnedJobIds(pin("s1"), "s2")).toBeUndefined();
    expect(filterJobsByScope([job], "session", "s2", { includeJobIds: pinnedJobIds(pin("s1"), "s2") })).toEqual([]);
  });
});
