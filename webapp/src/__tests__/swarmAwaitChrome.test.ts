import { describe, expect, it } from "vitest";
import { clearSwarmAwaitWaitHint, confirmedTerminalJobIds, hasLiveBackgroundJobIds, noteEmptyRecoveryDrain, PILOT_LOOKING_HINT, pilotResumePollAction, pruneTerminalJobIds, RESULT_RECOVERY_DRAIN_LIMIT, hydratePendingJobIdsAfterReload, pendingJobIdsFromSwarmLive, shouldHoldSwarmAwaitChrome, SWARM_AWAIT_HINT, swarmResultsAwaitChromeClear, terminalJobIdsFromSwarmLive, terminalJobIdsNeedingResultRecovery } from "../components/conversation/swarmPoll";
import type { Item } from "../components/TranscriptList";

function msg(role: "user" | "assistant", text: string): Item {
  return { kind: "msg", msg: { role, text } };
}

describe("swarm await chrome", () => {

  it("holds chrome while jobs fly and clears on Stop", () => {
    expect(
      shouldHoldSwarmAwaitChrome({
        pendingJobIds: ["local-bf1b30f4"],
        backendPendingSwarms: false,
        userStopped: false,
      }),
    ).toBe(true);
    expect(
      shouldHoldSwarmAwaitChrome({
        pendingJobIds: ["local-bf1b30f4"],
        backendPendingSwarms: false,
        userStopped: true,
      }),
    ).toBe(false);
    expect(
      shouldHoldSwarmAwaitChrome({
        pendingJobIds: [],
        backendPendingSwarms: true,
        userStopped: false,
      }),
    ).toBe(true);
  });

  it("does not re-arm Still working from historical session job_ids after reload", () => {
    const items: Item[] = [
      msg("user", "compare the three"),
      msg("assistant", "Practical comparison"),
      {
        kind: "swarm_pending",
        job_ids: ["job_old"],
        objective: "search",
        status: "running",
        resolved: false,
        terminal_job_ids: [],
      },
    ];
    const liveDone = [
      { job_id: "job_old", status: "cancelled", session_id: "sess-1" },
      { id: "job_from_transcript", status: "completed", session_id: "sess-1" },
      { job_id: "job_interrupted", status: "interrupted", session_id: "sess-1" },
    ];
    expect(
      hydratePendingJobIdsAfterReload({ liveJobs: liveDone, items, activeSessionId: "sess-1" }),
    ).toEqual([]);
    expect(
      hydratePendingJobIdsAfterReload({ liveJobs: [], items, activeSessionId: "sess-1" }),
    ).toEqual([]);
    expect(
      shouldHoldSwarmAwaitChrome({
        pendingJobIds: hydratePendingJobIdsAfterReload({ liveJobs: [], items, activeSessionId: "sess-1" }),
        backendPendingSwarms: false,
        userStopped: false,
      }),
    ).toBe(false);
    expect(
      hydratePendingJobIdsAfterReload({ liveJobs: null, items, activeSessionId: "sess-1" }),
    ).toEqual(["job_old"]);
  });

  it("does not hold Still working for another session or unstamped live job", () => {
    const live = [
      { job_id: "job_other", status: "running", session_id: "sess-b" },
      { job_id: "job_orphan", status: "running" },
      { job_id: "job_here", status: "running", session_id: "sess-a" },
    ];
    expect(pendingJobIdsFromSwarmLive(live, "sess-a")).toEqual(["job_here"]);
    expect(pendingJobIdsFromSwarmLive(live, "")).toEqual([]);
    expect(pendingJobIdsFromSwarmLive(live.filter((j) => j.session_id !== "sess-a"), "sess-a")).toEqual([]);
    expect(
      shouldHoldSwarmAwaitChrome({
        pendingJobIds: pendingJobIdsFromSwarmLive(live.filter((j) => j.session_id !== "sess-a"), "sess-a"),
        backendPendingSwarms: false,
        userStopped: false,
      }),
    ).toBe(false);
  });

  it("clears Looking… / Still working… when Stop suppresses pilot_resume", () => {
    expect(pilotResumePollAction({ userStopped: true, alreadyFired: false })).toBe(
      "suppress_clear_hint",
    );
    expect(pilotResumePollAction({ userStopped: false, alreadyFired: false })).toBe(
      "fire_looking",
    );
    expect(pilotResumePollAction({ userStopped: false, alreadyFired: true })).toBe("queue");
    expect(clearSwarmAwaitWaitHint(PILOT_LOOKING_HINT)).toBeNull();
    expect(clearSwarmAwaitWaitHint(SWARM_AWAIT_HINT)).toBeNull();
    expect(clearSwarmAwaitWaitHint("Compacting…")).toBe("Compacting…");
  });

  it("clears await wait hints when swarm-results session state drains or Stop sticks", () => {
    expect(
      swarmResultsAwaitChromeClear({
        pendingSwarms: false,
        localPendingJobCount: 0,
        userStopped: false,
        cancelArmed: false,
      }),
    ).toEqual({ clearAwaitStatus: true, clearWaitHint: true });
    expect(
      swarmResultsAwaitChromeClear({
        pendingSwarms: true,
        localPendingJobCount: 1,
        userStopped: true,
        cancelArmed: false,
      }),
    ).toEqual({ clearAwaitStatus: true, clearWaitHint: true });
    expect(
      swarmResultsAwaitChromeClear({
        pendingSwarms: true,
        localPendingJobCount: 0,
        userStopped: false,
        cancelArmed: false,
      }),
    ).toEqual({ clearAwaitStatus: false, clearWaitHint: false });
    // Drained + cancelArmed must still clear — cancelArmed only queues resume.
    expect(
      swarmResultsAwaitChromeClear({
        pendingSwarms: false,
        localPendingJobCount: 0,
        userStopped: false,
        cancelArmed: true,
      }),
    ).toEqual({ clearAwaitStatus: true, clearWaitHint: true });
  });

  it("prunes terminal swarm/live job ids from pendingJobIds", () => {
    expect(
      terminalJobIdsFromSwarmLive([
        { job_id: "job_done", status: "completed", session_id: "sess-1" },
        { job_id: "job_complete", status: "complete", session_id: "sess-1" },
        { job_id: "job_alive", status: "running", session_id: "sess-1" },
        { id: "local-x", status: "failed", session_id: "sess-1" },
        { job_id: "job_cancel", status: "cancelled", session_id: "sess-1" },
        { job_id: "job_interrupted", status: "interrupted", session_id: "sess-1" },
        { job_id: "job_other", status: "completed", session_id: "sess-2" },
      ], "sess-1"),
    ).toEqual(["job_done", "job_complete", "local-x", "job_cancel", "job_interrupted"]);
    expect(
      pruneTerminalJobIds(
        ["job_done", "job_alive", "local-x"],
        ["job_done", "local-x"],
      ),
    ).toEqual(["job_alive"]);
    expect(pruneTerminalJobIds(["job_alive"], [])).toEqual(["job_alive"]);
    expect(pruneTerminalJobIds([], ["job_done"])).toEqual([]);
  });

  it("recovers a missed terminal result through the durable drain exactly once", () => {
    const pending = [{
      kind: "swarm_pending",
      job_ids: ["job_failed"],
      objective: "repair terminal continuation",
      status: "running",
      resolved: false,
    }] as Item[];

    expect(terminalJobIdsNeedingResultRecovery(
      ["job_failed"],
      ["job_failed", "job_other_session"],
      pending,
    )).toEqual(["job_failed"]);

    const delivered = [...pending, {
      kind: "swarm_result",
      job_id: "job_failed",
      objective: "repair terminal continuation",
      applied: false,
      files: [],
      summary: "Background work failed.",
      error: "worker died",
    }] as Item[];
    expect(terminalJobIdsNeedingResultRecovery(
      ["job_failed"],
      ["job_failed"],
      delivered,
    )).toEqual([]);
    expect(terminalJobIdsNeedingResultRecovery(
      ["job_failed"],
      ["job_other_session"],
      pending,
    )).toEqual([]);
  });

  it("drops a terminal id only after its bounded recovery drains ran empty so Still working can clear", () => {
    const delivered = new Set(["job_with_card"]);
    const terminalIds = ["job_with_card", "local-4953b070", "job_still_pending"];
    const drains = new Map<string, number>();
    // Delivered card confirms at once; result-less ids wait for the drains.
    expect(confirmedTerminalJobIds({ terminalIds, deliveredJobIds: delivered, emptyDrains: drains }))
      .toEqual(["job_with_card"]);
    // Late exact results still get every drain below the limit.
    for (let i = 0; i < RESULT_RECOVERY_DRAIN_LIMIT - 1; i++) {
      noteEmptyRecoveryDrain(drains, ["local-4953b070"]);
    }
    expect(confirmedTerminalJobIds({ terminalIds, deliveredJobIds: delivered, emptyDrains: drains }))
      .toEqual(["job_with_card"]);
    // The interrupted worker that never produces a card is confirmed terminal
    // at the limit; the id nobody drained still holds.
    noteEmptyRecoveryDrain(drains, ["local-4953b070"]);
    const confirmed = confirmedTerminalJobIds({ terminalIds, deliveredJobIds: delivered, emptyDrains: drains });
    expect(confirmed).toEqual(["job_with_card", "local-4953b070"]);
    expect(pruneTerminalJobIds(terminalIds, confirmed)).toEqual(["job_still_pending"]);
    // Once every id is drained out the latch empties and no background id is live.
    noteEmptyRecoveryDrain(drains, Array(RESULT_RECOVERY_DRAIN_LIMIT).fill("job_still_pending"));
    expect(hasLiveBackgroundJobIds(pruneTerminalJobIds(
      terminalIds,
      confirmedTerminalJobIds({ terminalIds, deliveredJobIds: delivered, emptyDrains: drains }),
    ))).toBe(false);
  });
});
