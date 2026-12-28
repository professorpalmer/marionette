import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import claude from "./fixtures/transcriptTurns/claude-mid-turn-text.json";
import gpt from "./fixtures/transcriptTurns/gpt-commentary.json";
import openModel from "./fixtures/transcriptTurns/open-model-no-mid-turn-text.json";
import { replayStream } from "./helpers/replayStream";
import { transcriptShape } from "./helpers/transcriptShape";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { clearActivityFoldPrefs, closeSealedTurns, groupAgentActivity, TranscriptList, type Item } from "../components/TranscriptList";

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
});

describe("the duration line of a finished turn", () => {
  const sealed = (items: Item[], open = false, clock?: (turnId: string) => number | null) =>
    closeSealedTurns(groupAgentActivity(items), open, clock);
  const durations = (items: Item[], open = false, clock?: (turnId: string) => number | null) =>
    sealed(items, open, clock).filter((row) => row.kind === "turn_duration");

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
});
