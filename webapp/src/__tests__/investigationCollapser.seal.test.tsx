import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TranscriptList,
  clearActivityFoldPrefs,
  type Item,
} from "../components/TranscriptList";

afterEach(() => {
  cleanup();
  clearActivityFoldPrefs();
});

function sealedCard(id: string, goal: string): Extract<Item, { kind: "card" }> {
  return {
    kind: "card",
    card: {
      id,
      goal,
      cwd: null,
      kind: "read_file",
      running: false,
      open: false,
      result: { status: "ok" },
    },
  };
}

function listProps(
  items: Item[],
  opts: {
    turnOpen: boolean;
    status: "idle" | "thinking" | "executing" | "done" | "error" | "streaming" | "awaiting_swarm";
    holdSwarmAwait?: boolean;
    busyElapsedMs?: number | null;
  },
) {
  return {
    items,
    status: opts.status,
    compactingStatus: null as string | null,
    editingIndex: null as number | null,
    auto: false,
    plan: false,
    turnOpen: opts.turnOpen,
    holdSwarmAwait: opts.holdSwarmAwait ?? false,
    busyElapsedMs: opts.busyElapsedMs ?? null,
    scrollContainerRef: { current: null },
    onEditMessage: vi.fn(),
    onExecuteSend: vi.fn(),
    onImageClick: vi.fn(),
    onSetCard: vi.fn(),
    onExecutePlan: vi.fn(),
    onCommandApproval: vi.fn(),
  };
}

describe("holdSwarmAwait transcript latch + awaiting_swarm pause-point", () => {
  const pauseItems: Item[] = [
    { kind: "msg", msg: { role: "user", text: "dispatch workers" } },
    { kind: "thinking", text: "spawning swarm", id: "th-pause" },
    sealedCard("card-pause-a", "auth.ts"),
    sealedCard("card-pause-b", "billing.ts"),
    {
      kind: "msg",
      msg: { role: "assistant", text: "Workers flying — validating when they land." },
    },
    {
      kind: "swarm_pending",
      job_ids: ["job_abcdef012345"],
      objective: "audit auth",
      status: "running",
    },
  ];

  it("names the tools and the swarm of the group after a swarm hold ends", () => {
    const shortSlice: Item[] = [
      { kind: "msg", msg: { role: "user", text: "can u pick back up? use astra workers" } },
      {
        kind: "thinking",
        text: "resuming",
        id: "th-resume",
        duration_ms: 2_000,
      },
      {
        kind: "card",
        card: {
          id: "card-resume",
          goal: "continue export",
          cwd: null,
          kind: "run_command",
          running: false,
          open: false,
          result: { status: "ok", duration_ms: 5_000 },
        },
      },
      {
        kind: "swarm_result",
        job_id: "job_resume",
        applied: false,
        files: [],
        summary: "workers flying",
        error: null,
      },
    ];
    const { rerender } = render(
      <TranscriptList
        {...listProps(shortSlice, {
          turnOpen: false,
          status: "awaiting_swarm",
          holdSwarmAwait: true,
          busyElapsedMs: 11 * 60_000 + 22_000,
        })}
      />,
    );
    expect(screen.getByText(/Still working/i)).toBeTruthy();
    // The swarm lands and the turn ends: the rows keep their place.
    rerender(
      <TranscriptList
        {...listProps(shortSlice, {
          turnOpen: false,
          status: "idle",
          busyElapsedMs: null,
        })}
      />,
    );
    expect(screen.getByRole("button", { name: /^Thought for 2s$/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Ran 1 command, 1 swarm/i })).toBeTruthy();
    // The busy clock of the turn is its duration line, not a fold.
    expect(screen.getByTestId("turn-duration").textContent).toBe("Worked for 11m 22s");
    expect(screen.queryByRole("button", { name: /Worked for/i })).toBeNull();
  });
});

describe("prior fold does not stay Exploring after steer flush", () => {
  function runningCard(id: string, goal: string): Extract<Item, { kind: "card" }> {
    return {
      kind: "card",
      card: {
        id,
        goal,
        cwd: null,
        kind: "read_file",
        running: true,
        open: false,
      },
    };
  }

  it("stale running / swarm_pending in the prior fold stay sealed while the live fold investigates", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "do the work" } },
      runningCard("stale-card", "auth.ts"),
      {
        kind: "swarm_pending",
        job_ids: ["job_stale"],
        objective: "audit auth",
        status: "running",
      },
      { kind: "steer", text: "also check billing" },
      runningCard("live-card", "billing.ts"),
    ];

    render(
      <TranscriptList
        {...listProps(items, { turnOpen: true, status: "executing" })}
      />,
    );

    expect(screen.getAllByText(/Exploring/i)).toHaveLength(1);
    expect(screen.getAllByText(/Explored/i)).toHaveLength(1);
  });

  it("does not paint the same reasoning paragraph twice in one Thought fold", () => {
    const phrase =
      "The user is greeting me again. This is a simple greeting — no tool calls needed. I'll respond briefly and warmly.";
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "Hey, Bonsai!" } },
      { kind: "thinking", text: phrase, id: "th-live" },
      { kind: "msg", msg: { role: "assistant", text: "Hey! What's on your mind?" } },
      { kind: "thinking", text: phrase, id: "th-replay" },
    ];

    render(
      <TranscriptList {...listProps(items, { turnOpen: false, status: "idle" })} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Thought/i }));
    expect(screen.getAllByText(phrase)).toHaveLength(1);
  });
});
