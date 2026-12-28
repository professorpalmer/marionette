import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SwarmWorkerRows } from "../components/conversation/SwarmWorkerRows";
import type { MetadataSelection } from "../lib/jobMetadata";
import { resolveSwarmSelection } from "../lib/swarmWorkers";
import { currentDetail, currentFacts } from "./expertCurrent.fixtures";
import { expertMetadataFixture, expertSummary } from "./metadataExpert.fixtures";

const REPO = "/workspace/swarm-rows";
const selection: MetadataSelection = {
  repo: REPO, session_id: "sess-rows", source: "harness",
  job_ref: { job_id: "job_abcdef012345", state_id: "state_fixture", version: 2, incarnation: "12345678-1234-4234-8234-123456789abc" },
};

let dispose: (() => void) | null = null;
afterEach(() => {
  cleanup();
  dispose?.();
  dispose = null;
});

async function fixture() {
  const metadata = await expertMetadataFixture([{ ...expertSummary(selection, "Audit calc"), lifecycle: "complete" }]);
  metadata.selected.mockImplementation(async () => ({
    ...currentDetail(currentFacts("deepseek/deepseek-v4.1-flash", "Found a gap"), selection),
    context: metadata.context(),
  }));
  dispose = () => metadata.dispose();
  return metadata;
}

/** Run the store's scheduler through its detail slot, as its ticks do in the app. */
async function schedule(metadata: Awaited<ReturnType<typeof fixture>>) {
  for (let i = 0; i < 16; i++) await act(async () => { await metadata.store.advance(); });
}

describe("inline swarm worker rows", () => {
  it("shows role, model, state, tokens, and last action from the job metadata store", async () => {
    const metadata = await fixture();
    render(<metadata.Provider><SwarmWorkerRows swarmKey={selection.job_ref.job_id} running={false} /></metadata.Provider>);
    await schedule(metadata);
    const [row] = await screen.findAllByTestId("swarm-worker-row");
    expect(row.textContent).toContain("Auditor");
    // The same name as the Swarm Tracker shows (rig N06 against R01).
    expect(row.textContent).toContain("deepseek/deepseek-v4.1-flash");
    expect(row.textContent).toContain("running");
    expect(row.textContent).toContain("120 tok");
    expect(row.textContent).toContain("Regression checks");
    // The detail read goes to the store cache; the Jobs pane keeps its selection.
    expect(metadata.store.getSnapshot().detail.kind).toBe("none");
  });

  it("opens the Swarm Tracker on the row's job", async () => {
    const metadata = await fixture();
    const spy = vi.spyOn(window, "dispatchEvent");
    render(<metadata.Provider><SwarmWorkerRows swarmKey={selection.job_ref.job_id} running={false} /></metadata.Provider>);
    await schedule(metadata);
    fireEvent.click((await screen.findAllByTestId("swarm-worker-row"))[0]);
    const open = spy.mock.calls.map((c) => c[0] as CustomEvent).find((e) => e.type === "harness-open-swarm-job");
    expect(open?.detail.jobId).toBe(selection.job_ref.job_id);
    spy.mockRestore();
  });
});

describe("resolveSwarmSelection", () => {
  const canonical = {
    source: "harness" as const, session_id: "sess-rows", dispatch_id: "call_d3de",
    job_ref: { job_id: "job_feed01234567", state_id: "st", version: 2 as const, incarnation: "12345678-1234-4234-8234-123456789abc" },
  };
  const state = {
    view: { kind: "view", target: { repo: REPO, session_id: "sess-rows" }, context: { repo: REPO, session_id: "sess-rows" } },
    observations: [],
    local: { observations: [{ row: { local_ref: { job_id: "local-swarm-call_d3de", incarnation: "x" }, canonical } }] },
  } as unknown as Parameters<typeof resolveSwarmSelection>[0];
  it.each(["local-swarm-call_d3de", "call_d3de", "job_feed01234567"])("maps %s to the canonical job", (key) => {
    expect(resolveSwarmSelection(state, key)?.job_ref.job_id).toBe("job_feed01234567");
  });
});
