import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import claude from "./fixtures/transcriptTurns/claude-mid-turn-text.json";
import gpt from "./fixtures/transcriptTurns/gpt-commentary.json";
import openModel from "./fixtures/transcriptTurns/open-model-no-mid-turn-text.json";
import { replayStream } from "./helpers/replayStream";
import { transcriptShape } from "./helpers/transcriptShape";
import { upsertToolPrep } from "../components/conversation/thinkingToolPrep";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
import {
  clearActivityFoldPrefs,
  closeSealedTurns,
  groupAgentActivity,
  TranscriptList,
  turnWorkId,
  type Item,
} from "../components/TranscriptList";

// Each fixture is one real turn, recorded on 2026-12-18 through OpenCode Go:
// the SSE frames of the live turn (`events`) and the rows the backend stored
// for it (`display`). Paths, ids and long outputs are shortened; the order
// and the fields of the frames are as the model sent them.
//
// The transcript must read as the pilot worked, for each model: a message,
// the tools it then ran, the next message, more tools, the final answer.

afterEach(() => {
  cleanup();
  clearActivityFoldPrefs();
});

const seed: Item[] = [{ kind: "msg", msg: { role: "user", text: "Work in steps and tell me what you do." } }];

const TURNS = [
  {
    name: "a Claude model (text before each step)",
    turn: claude,
    rows: [
      "user",
      "message",
      "group(read_file read_file)",
      "message",
      "group(run_command)",
      "message",
      "group(edit_file checkpoint edit_file checkpoint)",
      "message",
      "group(run_command)",
      "message",
      "group(run_command)",
      "message",
      "group(run_command)",
      "message",
      "turn_changes",
    ],
  },
  {
    name: "a GPT model (commentary on the progress channel, tool hints with a call id)",
    turn: gpt,
    rows: [
      "user",
      "group(read_file read_file)",
      "group(thinking)",
      "message",
      "group(run_command)",
      "group(thinking)",
      "message",
      "group(edit_file edit_file checkpoint checkpoint run_command run_command)",
      "message",
      "turn_changes",
    ],
  },
  {
    name: "an open model that sends no text before its answer",
    turn: openModel,
    rows: [
      "user",
      "group(read_file read_file)",
      "group(thinking)",
      "group(edit_file checkpoint edit_file checkpoint run_command)",
      "group(thinking)",
      "group(run_command)",
      "group(thinking)",
      "group(edit_file checkpoint run_command)",
      "message",
      "turn_changes",
    ],
  },
] as const;

/** Index of the last `message` frame of the Claude turn before frame `cut`. */
function lastMessageBefore(cut: number): number {
  for (let index = cut; index >= 0; index -= 1) {
    if (claude.events[index].kind === "message") return index;
  }
  return -1;
}

/** One word for each visible unit, top to bottom, with the groups opened up. */
function units(rows: string[]): string[] {
  return rows.flatMap((row) => {
    const members = /^group\((.*)\)$/.exec(row);
    return members ? members[1].split(" ") : [row];
  });
}

describe.each(TURNS)("stream order for $name", ({ turn, rows }) => {
  it("shows the rows in the order they streamed when the turn ends", () => {
    expect(transcriptShape(replayStream(turn.events, seed), false)).toEqual(rows);
  });

  it("shows the same rows after a reload of the session, with the duration line from the saved times", () => {
    const stored = transcriptShape(transcriptResponseToItems({ display: turn.display }), false);
    expect(stored).toEqual([...rows.slice(0, -1), "turn_duration", "turn_changes"]);
  });

  it("never moves a row that is on screen while the turn runs", () => {
    const final = units(rows.slice(0, -1));
    let checked = 0;
    turn.events.forEach((event, index) => {
      if (event.kind !== "action_result") return;
      const live = transcriptShape(replayStream(turn.events.slice(0, index + 1), seed), true);
      expect(live).not.toContain("turn_changes");
      expect(units(live)).toEqual(final.slice(0, units(live).length));
      checked += 1;
    });
    expect(checked).toBeGreaterThan(3);
  });

  it("has no fold that holds the whole turn", () => {
    const sealed = transcriptShape(replayStream(turn.events, seed), false);
    expect(sealed.filter((row) => row === "turn_work")).toEqual([]);
    expect(sealed.filter((row) => row.startsWith("group(")).length).toBeGreaterThan(1);
  });
});

describe("what each model sends", () => {
  it("keeps the GPT commentary above the tools of its step, live and stored", () => {
    const live = replayStream(gpt.events, seed);
    const progress = live.flatMap((item) => (item.kind === "msg" && item.msg.channel === "progress" ? [item.msg.text] : []));
    expect(progress).toHaveLength(2);
    const stored = gpt.display.filter((row) => row.type === "message" && row.channel === "progress");
    expect(stored.map((row) => row.text)).toEqual(progress);
    // The first commentary says the files are read and the tests come next:
    // the test run is the tool group directly below it.
    const rows = transcriptShape(live, false);
    expect(rows.slice(3, 5)).toEqual(["message", "group(run_command)"]);
  });

  it("adds no message row for a model that sends no text before its answer", () => {
    const rows = transcriptShape(replayStream(openModel.events, seed), false);
    expect(rows.filter((row) => row === "message")).toHaveLength(1);
    expect(rows.at(-2)).toBe("message");
  });

  it("gives reasoning its own row, never a place inside a tool group", () => {
    for (const turn of [gpt, openModel]) {
      const rows = transcriptShape(replayStream(turn.events, seed), false);
      expect(rows.filter((row) => row === "group(thinking)").length).toBeGreaterThan(0);
      expect(rows.filter((row) => /^group\(.*thinking.* .*\)$/.test(row))).toEqual([]);
    }
  });
});

describe("a turn that does not end by itself", () => {
  it.each(["interrupted", "error"])("moves no row when the stream ends with %s after a long message", (end) => {
    // The recorded messages are short. A long one reads like a final answer,
    // and the end-of-turn cleanup must still leave the tools below it.
    const long = "Both edits are the plan.\n\n- calc.py: the divide function\n- test_calc.py: the new case\n\nI apply them now.";
    let results = 0;
    const cut = claude.events.findIndex((event) => event.kind === "action_result" && ++results === 8);
    const before = claude.events.slice(0, cut + 1).map((event) => {
      const at = claude.events.indexOf(event);
      return at === lastMessageBefore(cut) ? { ...event, data: { ...event.data, text: long } } : event;
    });
    const live = transcriptShape(replayStream(before, seed), true);
    const ended = transcriptShape(replayStream([...before, { kind: end, data: { message: "The provider failed." } }], seed), false);
    expect(ended.slice(0, live.length)).toEqual(live);
    expect(ended).toContain("turn_terminal");
  });

  it.each([
    ["Stop", "cancelled", "interrupted"],
    ["an interrupt", "interrupted", "interrupted"],
    ["a failure", "provider_error", "failed"],
  ])("keeps each message at its place after %s", (_name, cause, state) => {
    // The Claude turn, cut after its third tool step (the todo call of each
    // step is not a row, so the eighth result ends the two edits).
    let results = 0;
    const cut = claude.events.findIndex((event) => event.kind === "action_result" && ++results === 8);
    const partial = replayStream(claude.events.slice(0, cut + 1), seed);
    const stopped: Item[] = [...partial, { kind: "turn_terminal", id: "t1", cause, state, text: "The turn ended." }];
    const rows = transcriptShape(stopped, false);
    expect(rows.slice(0, 7)).toEqual([
      "user",
      "message",
      "group(read_file read_file)",
      "message",
      "group(run_command)",
      "message",
      "group(edit_file checkpoint edit_file checkpoint)",
    ]);
    expect(rows).toContain("turn_terminal");
    expect(rows.indexOf("turn_terminal")).toBeGreaterThan(rows.lastIndexOf("message"));
  });
});

describe("tool hints", () => {
  const user: Item = { kind: "msg", msg: { role: "user", text: "go" } };
  // A sealed mid-turn message that reads like a final answer.
  const said: Item = {
    kind: "msg",
    msg: { role: "assistant", text: "I read both files.\n\n- The parser drops a token.\n- The test does not cover it.\n\nNext I run the tests." },
  };
  const kinds = (items: Item[]) => items
    .filter((item) => item.kind !== "tool_prep")
    .map((item) => (item.kind === "msg" ? item.msg.role : item.kind));

  it("puts a host tool hint below the message that announced it", () => {
    const next = upsertToolPrep([user, said], "run_command", { id: "call_1", goal: "pytest -q" });
    expect(kinds(next)).toEqual(["user", "assistant", "card"]);
  });

  it("still puts a late Cursor tool event above the final answer it follows", () => {
    const next = upsertToolPrep([user, said], "Read", { id: "call_1", goal: "parser.ts", status: "completed" });
    expect(kinds(next)).toEqual(["user", "card", "assistant"]);
  });
});

describe("the rendered transcript", () => {
  function renderStored(display: unknown[]) {
    const items = transcriptResponseToItems({ display: display as never[] }, "s1");
    return render(
      <TranscriptList items={items} status="done" compactingStatus={null} editingIndex={null} auto={false} plan={false}
        turnOpen={false} scrollContainerRef={{ current: null }} onEditMessage={vi.fn()} onExecuteSend={vi.fn()}
        onImageClick={vi.fn()} onSetCard={vi.fn()} onExecutePlan={vi.fn()} />,
    );
  }
  const follows = (first: Element, second: Element) =>
    Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);

  it("shows each Claude message with its tools below it and nothing to open", () => {
    renderStored(claude.display);
    const first = screen.getByText(/I'll start by setting up the plan/);
    const explored = screen.getByRole("button", { name: /Explored 2 files/ });
    const second = screen.getByText(/^What I see:/);
    // A group of one tool call is the row of that call.
    const ran = screen.getAllByTitle("python3 -m pytest -q")[0];
    const third = screen.getByText(/^The baseline run failed/);
    for (const [a, b] of [[first, explored], [explored, second], [second, ran], [ran, third]]) {
      expect(follows(a, b)).toBe(true);
    }
    expect(explored.getAttribute("aria-expanded")).toBe("false");
  });

  it("shows the GPT commentary as messages, with Thought rows of their own", () => {
    renderStored(gpt.display);
    const commentary = screen.getByText(/^I’ve read both files/);
    const thoughts = screen.getAllByTestId("thought-fold");
    expect(thoughts).toHaveLength(2);
    expect(follows(thoughts[0], commentary)).toBe(true);
    expect(follows(commentary, thoughts[1])).toBe(true);
    // Commentary is Markdown, as the answer is.
    expect(commentary.querySelector("code")?.textContent).toBe("calc.py");
  });

  it("shows only tool groups and Thought rows for the model with no mid-turn text", () => {
    renderStored(openModel.display);
    expect(screen.getAllByTestId("thought-fold")).toHaveLength(3);
    expect(document.querySelectorAll(".transcript-msg-body")).toHaveLength(2);
  });
});

describe("the duration line of a finished turn", () => {
  const sealed = (items: Item[], open = false, clock?: (turnId: string) => number | null) =>
    closeSealedTurns(groupAgentActivity(items), open, clock);
  const durations = (items: Item[], open = false, clock?: (turnId: string) => number | null) =>
    sealed(items, open, clock).filter((row) => row.kind === "turn_duration");

  it("is the time from the user message to the saved final answer", () => {
    // The Claude turn: user message at 1797572079177, final answer at 1797572102981.
    expect(durations(transcriptResponseToItems({ display: claude.display }))).toEqual([
      expect.objectContaining({ ms: 23_804 }),
    ]);
  });

  it("is one plain line below the final answer, not a fold", () => {
    const items = transcriptResponseToItems({ display: claude.display as never[] }, "s1");
    render(
      <TranscriptList items={items} status="done" compactingStatus={null} editingIndex={null} auto={false} plan={false}
        turnOpen={false} scrollContainerRef={{ current: null }} onEditMessage={vi.fn()} onExecuteSend={vi.fn()}
        onImageClick={vi.fn()} onSetCard={vi.fn()} onExecutePlan={vi.fn()} />,
    );
    const line = screen.getByTestId("turn-duration");
    expect(line.textContent).toBe("Worked for 23s");
    expect(line.closest("button")).toBeNull();
    expect(screen.queryByRole("button", { name: /Worked for/ })).toBeNull();
    const answers = document.querySelectorAll(".transcript-msg-body");
    const last = answers[answers.length - 1];
    expect(Boolean(last.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
    const footer = screen.getByTestId("turn-changes");
    expect(Boolean(line.compareDocumentPosition(footer) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
  });

  it("uses the busy clock of the live turn when the rows have no saved times", () => {
    const live = replayStream(claude.events, seed);
    expect(durations(live)).toEqual([]);
    const id = turnWorkId(groupAgentActivity(live));
    expect(id).toBeTruthy();
    expect(durations(live, false, (turnId) => (turnId === id ? 125_000 : null))).toEqual([
      { kind: "turn_duration", id, ms: 125_000 },
    ]);
  });

  it("shows the busy clock of a turn that ran in this window when the turn ends", () => {
    const live = replayStream(claude.events, seed);
    const list = (open: boolean, busyElapsedMs: number | null) => (
      <TranscriptList items={live} sessionId="s1" status={open ? "executing" : "done"} compactingStatus={null}
        editingIndex={null} auto={false} plan={false} turnOpen={open} busyElapsedMs={busyElapsedMs}
        scrollContainerRef={{ current: null }} onEditMessage={vi.fn()} onExecuteSend={vi.fn()}
        onImageClick={vi.fn()} onSetCard={vi.fn()} onExecutePlan={vi.fn()} />
    );
    const view = render(list(true, 125_000));
    expect(screen.queryByTestId("turn-duration")).toBeNull();
    view.rerender(list(false, null));
    expect(screen.getByTestId("turn-duration").textContent).toBe("Worked for 2m 5s");
  });

  it("is kept after a reload for a turn whose only work is a Thought row", () => {
    const stored = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "Explain the cache.", ts: 1_000 },
        { type: "thinking", text: "The cache keys on the prefix.", duration_ms: 4_000 },
        { type: "message", role: "assistant", text: "It keys on the prefix.", ts: 9_000 },
      ] as never[],
    });
    expect(durations(stored)).toEqual([expect.objectContaining({ ms: 8_000 })]);
  });

  it("does not split a running turn at a child report that joined it", () => {
    const display = [
      { type: "message", role: "user", text: "Start the child and keep going.", ts: 1_000 },
      { type: "card", id: "c1", kind: "read_file", goal: "a.py", ts: 2_000, turn_ts: 1_000, result: { ok: true } },
      { type: "session_note", child_id: "k1", name: "child", status: "done", report: "Done.", ts: 3_000, in_turn: true },
      { type: "card", id: "c2", kind: "read_file", goal: "b.py", ts: 4_000, turn_ts: 1_000, result: { ok: true } },
    ];
    const live = transcriptResponseToItems({ display: display as never[] });
    expect(durations(live, true)).toEqual([]);
    const done = transcriptResponseToItems({
      display: [...display, { type: "message", role: "assistant", text: "Both read.", ts: 6_000 }] as never[],
    });
    expect(durations(done)).toEqual([expect.objectContaining({ ms: 5_000 })]);
  });

  it("does not start the live turn at the older time of a report that waited", () => {
    const live = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "Go on." },
        { type: "session_note", child_id: "k1", name: "child", status: "done", report: "Done.", ts: 1_000 },
        // A live card has no saved times yet; the answer has a server time.
        { type: "card", id: "c1", kind: "read_file", goal: "a.py", result: { ok: true } },
        { type: "message", role: "assistant", text: "Read it.", ts: 7_210_000 },
      ] as never[],
    });
    expect(durations(live).map((row) => row.kind === "turn_duration" && row.ms)).not.toContain(7_209_000);
  });

  it("is not on a turn that still runs", () => {
    const cut = claude.events.findIndex((event) => event.kind === "action_result");
    const live = replayStream(claude.events.slice(0, cut + 1), seed);
    expect(durations(live, true, () => 9_000)).toEqual([]);
  });

  it("is not on a turn that only answered", () => {
    const stored = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "What is 2 + 2?", ts: 1_000 },
        { type: "message", role: "assistant", text: "The answer is 4.", ts: 3_000 },
      ] as never[],
    });
    expect(durations(stored, false, () => 9_000)).toEqual([]);
  });

  it("stays on an earlier turn while the next turn runs", () => {
    const first = transcriptResponseToItems({ display: claude.display });
    const next: Item[] = [...first, { kind: "msg", msg: { role: "user", text: "Now the next task." } }];
    const rows = sealed(next, true).map((row) => row.kind);
    expect(rows.slice(-3)).toEqual(["turn_duration", "turn_changes", "msg"]);
  });

  it("is on a stopped turn, below the Stopped row", () => {
    let results = 0;
    const cut = claude.events.findIndex((event) => event.kind === "action_result" && ++results === 8);
    const live: Item[] = [
      ...replayStream(claude.events.slice(0, cut + 1), seed),
      { kind: "turn_terminal", id: "t1", cause: "cancelled", state: "interrupted", text: "Stopped." },
    ];
    const rows = sealed(live, false, () => 40_000).map((row) => row.kind);
    expect(rows.indexOf("turn_duration")).toBeGreaterThan(rows.indexOf("turn_terminal"));
    expect(rows.filter((kind) => kind === "turn_duration")).toHaveLength(1);
  });
});
