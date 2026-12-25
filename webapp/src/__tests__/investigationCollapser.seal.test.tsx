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

describe("prior investigation fold stays sealed on new prompt", () => {
  it("keeps a sealed prior fold collapsed and non-spinning until the new turn has tools", () => {
    const turn1: Item[] = [
      { kind: "msg", msg: { role: "user", text: "investigate auth", model: "anthropic:claude-opus-5-5" } },
      { kind: "thinking", text: "looking at auth handlers", id: "th-t1-seal" },
      sealedCard("card-t1-a", "auth.ts"),
      sealedCard("card-t1-b", "session.ts"),
      sealedCard("card-t1-c", "middleware.ts"),
      { kind: "msg", msg: { role: "assistant", text: "Auth looks fine." } },
    ];

    const { rerender } = render(
      <TranscriptList {...listProps(turn1, { turnOpen: false, status: "idle" })} />,
    );

    expect(screen.getByRole("button", { name: /Explored 3 files/i }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(/Investigating/i)).toBeNull();
    // The thought starts shut: its words are the one line of its row.
    expect(screen.getByRole("button", { name: /looking at auth handlers/i }).getAttribute("aria-expanded")).toBe("false");

    const afterNewPrompt: Item[] = [
      ...turn1,
      { kind: "msg", msg: { role: "user", text: "now check billing" } },
    ];
    rerender(
      <TranscriptList
        {...listProps(afterNewPrompt, { turnOpen: true, status: "thinking" })}
      />,
    );

    // The prior group stays Explored / collapsed while busy with no turn-2 tools.
    expect(screen.getByRole("button", { name: /Explored 3 files/i }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(/Investigating/i)).toBeNull();
    expect(screen.getByRole("button", { name: /looking at auth handlers/i }).getAttribute("aria-expanded")).toBe("false");

    const withTurn2Tool: Item[] = [
      ...afterNewPrompt,
      { kind: "thinking", text: "billing next", id: "th-t2-live" },
      {
        kind: "card",
        card: {
          id: "card-t2-a",
          goal: "billing.ts",
          cwd: null,
          kind: "read_file",
          running: true,
          open: false,
        },
      },
    ];
    rerender(
      <TranscriptList
        {...listProps(withTurn2Tool, { turnOpen: true, status: "executing" })}
      />,
    );

    expect(screen.getByText(/Exploring/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Explored 3 files/i }).getAttribute("aria-expanded")).toBe("false");
    // The prior thought is still shut; only the live fold is active.
    expect(screen.getByRole("button", { name: /looking at auth handlers/i }).getAttribute("aria-expanded")).toBe("false");
  });

  it("keeps the reasoning time on a prior Thought row when the next prompt starts", () => {
    const turn1: Item[] = [
      { kind: "msg", msg: { role: "user", text: "What is a hashmap?" } },
      { kind: "thinking", text: "hashmap plan", id: "th-bonsai-2", duration_ms: 1000 },
      { kind: "msg", msg: { role: "assistant", text: "A hashmap stores pairs." } },
    ];
    const wall = 6 * 60_000 + 22_000;

    const { rerender } = render(
      <TranscriptList
        {...listProps(turn1, {
          turnOpen: false,
          status: "idle",
          busyElapsedMs: wall,
        })}
      />,
    );
    // The row shows the time of the reasoning, not the busy clock of the turn.
    expect(screen.getByRole("button", { name: /^Thought for 1s$/ })).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();

    rerender(
      <TranscriptList
        {...listProps(
          [...turn1, { kind: "msg", msg: { role: "user", text: "how many R's?" } }],
          { turnOpen: true, status: "thinking", busyElapsedMs: 1000 },
        )}
      />,
    );
    expect(screen.getByRole("button", { name: /^Thought for 1s$/ })).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
  });
});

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

  it("holdSwarmAwait keeps absorption latch through idle/thinking status flaps", () => {
    const { rerender } = render(
      <TranscriptList
        {...listProps(pauseItems, {
          turnOpen: false,
          status: "awaiting_swarm",
          holdSwarmAwait: true,
        })}
      />,
    );

    // Pause-point: the tool group reads Explored and the footer owns Still
    // working.
    expect(screen.getByText(/Explored/i)).toBeTruthy();
    expect(screen.queryByText(/Exploring/i)).toBeNull();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
    expect(screen.getByText(/Still working/i)).toBeTruthy();

    // Idle flap: without hold, agentLoopOpen would drop; with hold, latch + footer stay.
    rerender(
      <TranscriptList
        {...listProps(pauseItems, {
          turnOpen: false,
          status: "idle",
          holdSwarmAwait: true,
        })}
      />,
    );
    expect(screen.getByText(/Explored/i)).toBeTruthy();
    expect(screen.queryByText(/Exploring/i)).toBeNull();
    expect(screen.getByText(/Still working/i)).toBeTruthy();

    // Pilot busy (thinking): holdSwarmAwait must not seal — the live swarm fold stays live.
    rerender(
      <TranscriptList
        {...listProps(pauseItems, {
          turnOpen: false,
          status: "thinking",
          holdSwarmAwait: true,
        })}
      />,
    );
    // Stream order: the Thought row, the tool group, the spoken prose, then
    // the live swarm fold below it. The live fold's own chrome is the busy cue.
    const folds = screen.getAllByTestId("activity-fold");
    expect(folds.map((fold) => fold.textContent)).toEqual([
      "Thought", expect.stringMatching(/Explored 2 files/), expect.stringMatching(/Running 1 swarm/),
    ]);
    const prose = screen.getByText(/Workers flying — validating when they land/i);
    expect(folds[1].compareDocumentPosition(prose) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(prose.compareDocumentPosition(folds[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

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

  it("holdSwarmAwait with active pilot turn keeps mid-turn Investigating, not a sealed group", () => {
    const midTurnItems: Item[] = [
      { kind: "msg", msg: { role: "user", text: "check auth while workers run" } },
      { kind: "thinking", text: "reading auth handlers", id: "th-mid" },
      sealedCard("card-mid-a", "auth.ts"),
      {
        kind: "card",
        card: {
          id: "card-mid-live",
          goal: "session.ts",
          cwd: null,
          kind: "read_file",
          running: true,
          open: false,
        },
      },
    ];

    const { rerender } = render(
      <TranscriptList
        {...listProps(midTurnItems, {
          turnOpen: true,
          status: "executing",
          holdSwarmAwait: true,
        })}
      />,
    );

    expect(screen.getByText(/Exploring/i)).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
    // The live line names the running tool.
    expect(screen.getByTestId("live-activity-line").textContent).toMatch(/Reading session\.ts/);

    rerender(
      <TranscriptList
        {...listProps(midTurnItems, {
          turnOpen: true,
          status: "thinking",
          holdSwarmAwait: true,
        })}
      />,
    );

    expect(screen.getByText(/Exploring/i)).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
    expect(screen.getByTestId("live-activity-line").textContent).toMatch(/Reading session\.ts/);

    // Settled tools but pilot still busy — must not seal via hold alone.
    const settledMidTurn: Item[] = [
      ...midTurnItems.slice(0, -1),
      sealedCard("card-mid-live", "session.ts"),
    ];
    rerender(
      <TranscriptList
        {...listProps(settledMidTurn, {
          turnOpen: true,
          status: "thinking",
          holdSwarmAwait: true,
        })}
      />,
    );
    expect(screen.getByText(/Exploring/i)).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
    // Finished cards, loop still open: the live line says what comes next.
    expect(screen.getByTestId("live-activity-line").textContent).toMatch(/Waiting on provider…/);
  });

  it("awaiting_swarm pause-point does not keep Investigating spinner over settled tools", () => {
    render(
      <TranscriptList
        {...listProps(pauseItems, {
          turnOpen: false,
          status: "awaiting_swarm",
          holdSwarmAwait: false,
        })}
      />,
    );

    expect(screen.getByText(/Explored/i)).toBeTruthy();
    expect(screen.queryByText(/Exploring/i)).toBeNull();
    // Busy footer owns Still working… (matches StatusPill), not sticky Exploring.
    expect(screen.getByText(/Still working/i)).toBeTruthy();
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

  it("sealed prior cards never spin even when a later fold is live", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "do the work" } },
      sealedCard("sealed-a", "auth.ts"),
      sealedCard("sealed-b", "session.ts"),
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

  it("prior-fold durable job shows quiet job still running, not a second Investigating", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "do the work" } },
      {
        kind: "card",
        card: {
          id: "durable-prior",
          goal: "pytest",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
          result: { job_id: "local-cmd-1", status: "pending" },
        },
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
    expect(screen.getByText(/job still running/i)).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
  });

  it("prior-fold swarm_pending shows its swarm state, not a second Investigating", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "do the work" } },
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
    expect(screen.getByRole("button", { name: /Running 1 swarm/i })).toBeTruthy();
    expect(screen.queryByText(/Worked for/i)).toBeNull();
  });

  it("holdSwarmAwait cannot keep a prior swarm_pending fold Investigating", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "do the work" } },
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
        {...listProps(items, {
          turnOpen: true,
          status: "awaiting_swarm",
          holdSwarmAwait: true,
        })}
      />,
    );

    expect(screen.getAllByText(/Exploring/i)).toHaveLength(1);
    expect(screen.getByRole("button", { name: /Running 1 swarm/i })).toBeTruthy();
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

describe("plan updates are not transcript rows", () => {
  it("leaves todo calls out of the fold count and the fold rows", () => {
    const planCall = (id: string, goal: string): Extract<Item, { kind: "card" }> => {
      const card = sealedCard(id, goal);
      return { ...card, card: { ...card.card, kind: "todo" } };
    };
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "fix the parser" } },
      planCall("p1", "init"),
      sealedCard("c1", "src/parser.ts"),
      planCall("p2", "advance"),
    ];
    render(<TranscriptList {...listProps(items, { turnOpen: true, status: "executing" })} />);

    const fold = screen.getByTestId("activity-fold");
    expect(fold.textContent).toMatch(/1 file/);
    expect(fold.textContent).not.toMatch(/step/);
    fireEvent.click(fold.querySelector("button")!);
    expect(screen.getByTestId("activity-rows").textContent).toMatch(/parser\.ts/);
    expect(screen.getByTestId("activity-rows").textContent).not.toMatch(/advance|init|todo/i);
  });

  it("makes no fold for a turn whose only tool calls are plan updates", () => {
    const card = sealedCard("p1", "init");
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "plan it" } },
      { ...card, card: { ...card.card, kind: "todo" } },
    ];
    render(<TranscriptList {...listProps(items, { turnOpen: false, status: "idle" })} />);
    expect(screen.queryByTestId("activity-fold")).toBeNull();
  });
});
