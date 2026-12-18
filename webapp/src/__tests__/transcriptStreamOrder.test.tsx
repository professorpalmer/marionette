import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import claude from "./fixtures/transcriptTurns/claude-mid-turn-text.json";
import gpt from "./fixtures/transcriptTurns/gpt-commentary.json";
import openModel from "./fixtures/transcriptTurns/open-model-no-mid-turn-text.json";
import { replayStream } from "./helpers/replayStream";
import { transcriptShape } from "./helpers/transcriptShape";
import { upsertToolPrep } from "../components/conversation/thinkingToolPrep";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { clearActivityFoldPrefs, TranscriptList, type Item } from "../components/TranscriptList";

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

  it("shows the same rows after a reload of the session", () => {
    expect(transcriptShape(transcriptResponseToItems({ display: turn.display }), false)).toEqual(rows);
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
    expect(screen.queryByText(/Worked for/)).toBeNull();
    const first = screen.getByText(/I'll start by setting up the plan/);
    const explored = screen.getByRole("button", { name: /Explored 2 files/ });
    const second = screen.getByText(/^What I see:/);
    // A group of one tool call is the row of that call.
    const ran = screen.getAllByText("python3 -m pytest -q")[0];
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
