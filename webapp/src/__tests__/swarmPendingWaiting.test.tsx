import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TranscriptList,
  clearActivityFoldPrefs,
  type Item,
  type SwarmPendingItem,
} from "../components/TranscriptList";
import { appendSwarmPending, finalizeOrphanSwarmPills } from "../components/conversation/streamApply";
import { classifySwarmPollEvent } from "../components/conversation/swarmPoll";

const RUN = "flow_aaaaaaaaaaaa";

afterEach(() => {
  cleanup();
  clearActivityFoldPrefs();
});

function pill(items: Item[]): SwarmPendingItem {
  const found = items.filter((it): it is SwarmPendingItem => it.kind === "swarm_pending");
  expect(found).toHaveLength(1);
  return found[0];
}

describe("flow waiting pill", () => {
  it("a turn closing does not seal a waiting pill as ended", () => {
    const items = appendSwarmPending([], [RUN], "Flow g: ship", "waiting");
    // No live ids: a running pill would be sealed; a waiting one must stay.
    expect(pill(finalizeOrphanSwarmPills(items, [])).status).toBe("waiting");
    const running = appendSwarmPending([], [RUN], "Flow g: ship", "running");
    expect(pill(finalizeOrphanSwarmPills(running, [])).status).toBe("ended");
  });

  it("an explicit status never reopens a terminal pill", () => {
    const done: Item[] = [{ kind: "swarm_pending", job_ids: [RUN], objective: "o", status: "done", resolved: true }];
    expect(pill(appendSwarmPending(done, [RUN], "o", "running")).status).toBe("done");
    expect(pill(appendSwarmPending(done, [RUN], "o", "waiting")).status).toBe("done");
  });

  it("the swarm-results poll classifies a waiting swarm_pending", () => {
    expect(classifySwarmPollEvent({
      kind: "swarm_pending",
      data: { job_ids: [RUN], objective: "o", status: "waiting" },
    })).toEqual({ kind: "swarm_pending", jobIds: [RUN], objective: "o", status: "waiting" });
    expect(classifySwarmPollEvent({
      kind: "swarm_pending",
      data: { job_ids: [RUN], objective: "o", status: "bogus" },
    })).toEqual({ kind: "swarm_pending", jobIds: [RUN], objective: "o", status: undefined });
  });

  it("renders a distinct waiting pill without a spinner", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "ship it" } },
      { kind: "swarm_pending", job_ids: [RUN], objective: "Flow g: ship", status: "waiting", resolved: false },
    ];
    render(
      <TranscriptList
        items={items}
        status="done"
        compactingStatus={null}
        editingIndex={null}
        auto={false}
        plan={false}
        turnOpen={false}
        scrollContainerRef={{ current: null }}
        onEditMessage={vi.fn()}
        onExecuteSend={vi.fn()}
        onImageClick={vi.fn()}
        onSetCard={vi.fn()}
        onExecutePlan={vi.fn()}
        onCommandApproval={vi.fn()}
      />,
    );
    const rendered = screen.getByTestId("swarm-pending-pill");
    expect(rendered.getAttribute("data-status")).toBe("waiting");
    expect(rendered.textContent).toContain("swarm waiting: Flow g: ship");
    expect(rendered.querySelector(".animate-spin")).toBeNull();
  });
});
