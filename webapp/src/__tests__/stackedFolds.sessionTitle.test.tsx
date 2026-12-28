import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TranscriptList,
  clearActivityFoldPrefs,
  type Item,
} from "../components/TranscriptList";
import { workFoldLabel, isWorkingEllipsisFallback } from "../lib/turnProgress";

afterEach(() => {
  cleanup();
  clearActivityFoldPrefs();
});

function sealedCommand(id: string, goal: string, durationMs = 2000): Extract<Item, { kind: "card" }> {
  return {
    kind: "card",
    card: {
      id,
      goal,
      cwd: null,
      kind: "run_command",
      running: false,
      open: false,
      result: { status: "ok", duration_ms: durationMs, command: goal },
    },
  };
}

function listProps(items: Item[]) {
  return {
    items,
    status: "idle" as const,
    compactingStatus: null as string | null,
    editingIndex: null as number | null,
    auto: false,
    plan: false,
    turnOpen: false,
    holdSwarmAwait: false,
    scrollContainerRef: { current: null },
    onEditMessage: vi.fn(),
    onExecuteSend: vi.fn(),
    onImageClick: vi.fn(),
    onSetCard: vi.fn(),
    onExecutePlan: vi.fn(),
    onCommandApproval: vi.fn(),
  };
}

describe("stacked fold labels", () => {

  it("work fold never falls through to spoken-prose Working...", () => {
    expect(isWorkingEllipsisFallback("Working...")).toBe(true);
    expect(isWorkingEllipsisFallback("Working..")).toBe(true);
    expect(workFoldLabel({ live: true })).toBe("Investigating…");
    expect(workFoldLabel({ live: true, headline: "Working..." })).toBe("Investigating…");
    expect(workFoldLabel({ live: true, headline: "Investigating · git status" })).toBe(
      "Investigating · git status",
    );
    expect(workFoldLabel({ live: true, pausePoint: true })).toBe("Still working…");
    expect(workFoldLabel({ live: false, durationMs: 12_000 })).toBe("Worked for 12s");
  });
});

describe("live fold (Exploring + live line + flat rows)", () => {
  it("shows Exploring, a live line for the running tool, and never Working...", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "debug the redirect" } },
      {
        kind: "thinking",
        text: "Working...", // spoken-prose fallback must not become Thought chrome
        id: "th-live",
        streaming: true,
      },
      {
        kind: "card",
        card: {
          id: "c-live-1",
          goal: "git status",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
        },
      },
      {
        kind: "card",
        card: {
          id: "c-live-2",
          goal: "rg ActionForm",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
        },
      },
    ];

    render(
      <TranscriptList
        {...listProps(items)}
        status="executing"
        turnOpen
      />,
    );

    const workChrome = screen.getByRole("button", { name: /Running 2 commands/i });
    expect(workChrome.textContent || "").not.toMatch(/Working\.\.\./i);
    expect(screen.queryByText("Working...")).toBeNull();
    expect(screen.getByTestId("live-activity-line").textContent).toBe("Running rg ActionForm");

    fireEvent.click(workChrome);

    // One flat row per step: no Ran N sub-fold.
    expect(screen.queryByTestId("ran-commands-fold")).toBeNull();
    const rows = screen.getByTestId("activity-rows");
    // Reasoning is its own row above the tool group, not a row inside it.
    expect(within(rows).queryByTestId("thought-fold")).toBeNull();
    expect(screen.getByTestId("thought-fold").textContent).toBe("Thought");
    // The live line already names rg ActionForm; its row waits for the next step.
    expect(within(rows).getAllByText("Running")).toHaveLength(1);
    expect(within(rows).getByText("git status")).toBeTruthy();
    expect(within(rows).queryByTitle("rg ActionForm")).toBeNull();
  });
});

describe("sealed turn (Thought rows and tool rows in stream order)", () => {
  it("shows each Thought and each tool as its own row, with the finale below", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "fix the redirect bug", model: "anthropic:claude-opus-5-5" } },
      {
        kind: "thinking",
        text: "looking at ActionForm",
        id: "th-outer",
        duration_ms: 8000,
      },
      sealedCommand("c1", "git status", 1500),
      {
        kind: "thinking",
        text: "checking status output",
        id: "th-nested",
        duration_ms: 2000,
      },
      sealedCommand("c2", "rg ActionForm", 1500),
      {
        kind: "msg",
        msg: {
          role: "assistant",
          text: "The redirect was missing a return. Regular weight finale.",
        },
      },
    ];

    render(<TranscriptList {...listProps(items)} />);

    expect(screen.queryByText(/Worked for/i)).toBeNull();
    expect(screen.queryByText(/Exploring/i)).toBeNull();

    const finale = screen.getByText(/The redirect was missing a return/i);
    expect(finale.closest(".transcript-msg-body")?.className).toMatch(/font-normal/);

    // Nothing to open: the rows read top to bottom as the pilot worked.
    const order = [
      screen.getByText("looking at ActionForm"),
      screen.getByText("git status"),
      screen.getByText("checking status output"),
      screen.getByText("rg ActionForm"),
      finale,
    ];
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.getAllByTestId("thought-fold")).toHaveLength(2);
    expect(screen.getAllByText("Ran")).toHaveLength(2);
    expect(screen.queryByTestId("activity-rows")).toBeNull();
  });
});

describe("stacked Swarm done fold", () => {
  it("collapses eight terminal swarm pills behind Swarm done · 8", () => {
    const pendings: Item[] = Array.from({ length: 8 }, (_, i) => ({
      kind: "swarm_pending" as const,
      job_ids: [`local-swarm-call_${i}`],
      objective: `Audit the freshly fetched repo ${i}`,
      status: "done" as const,
      resolved: true,
    }));
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "audit the agents" } },
      {
        kind: "card",
        card: {
          id: "c-swarm",
          goal: "run swarm",
          cwd: null,
          kind: "run_swarm",
          running: true,
          open: false,
        },
      },
      ...pendings,
    ];

    render(
      <TranscriptList
        {...listProps(items)}
        status="executing"
        turnOpen
      />,
    );

    // The fold counts each swarm once: the running card and the eight done pills.
    fireEvent.click(screen.getByRole("button", { name: /Running 9 swarms/i }));

    const fold = screen.getByTestId("swarm-done-fold");
    expect(fold.querySelector(".transcript-fold-chrome")?.textContent || "").toMatch(/Swarm done · 8/);
    expect(screen.queryAllByText(/swarm done:/i)).toHaveLength(0);

    fireEvent.click(within(fold).getByRole("button"));
    expect(screen.getAllByText(/swarm done:/i).length).toBe(8);
  });
});
