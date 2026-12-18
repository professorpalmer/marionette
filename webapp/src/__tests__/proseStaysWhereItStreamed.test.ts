import { describe, expect, it } from "vitest";
import {
  closeSealedTurns,
  groupAgentActivity,
  type GroupedItem,
  type Item,
} from "../components/TranscriptList";

// The transcript reads as the pilot worked: a message, the tools it then ran,
// the next message, more tools, the final answer. Each pilot message is a
// top-level row at the place where it streamed, while the turn runs and after
// it ends. No fold holds a whole turn.

const user: Item = { kind: "msg", msg: { role: "user", text: "fix the parser" } };
const card = (id: string): Item => ({
  kind: "card",
  card: { id, goal: `${id}.ts`, cwd: null, kind: "read_file", running: false, open: false, result: { status: "ok" } },
});
const said = (text: string, extra: Partial<Extract<Item, { kind: "msg" }>["msg"]> = {}): Item => ({
  kind: "msg",
  msg: { role: "assistant", text, ...extra },
});
const thought = (text: string): Item => ({ kind: "thinking", text });

function label(g: GroupedItem): string {
  if (g.kind === "activity_group") {
    return `tools[${g.items.map((it) => (it.kind === "card" ? it.card.id : it.kind)).join(",")}]`;
  }
  if (g.kind === "msg") return `${g.msg.role}:${g.msg.text}`;
  return g.kind;
}

function shape(items: Item[], loopOpen: boolean): string[] {
  return closeSealedTurns(groupAgentActivity(items), loopOpen).map(label);
}

describe("prose stays where it streamed", () => {
  it("keeps streamed narration top-level and opens a new tool group below it", () => {
    expect(shape([user, card("a"), said("Now let me check the lexer", { streaming: true })], true)).toEqual([
      "user:fix the parser", "tools[a]", "assistant:Now let me check the lexer",
    ]);
    expect(shape([user, card("a"), said("Now let me check the lexer"), card("b")], true)).toEqual([
      "user:fix the parser", "tools[a]", "assistant:Now let me check the lexer", "tools[b]",
    ]);
  });

  it("keeps the same rows in the same order when the turn ends", () => {
    const items = [user, said("Reading the parser."), card("a"), said("Checking the lexer"), card("b"), said("Fixed.")];
    const live = shape(items, true);
    expect(live).toEqual([
      "user:fix the parser",
      "assistant:Reading the parser.",
      "tools[a]",
      "assistant:Checking the lexer",
      "tools[b]",
      "assistant:Fixed.",
    ]);
    expect(shape(items, false)).toEqual(live);
  });

  it("keeps progress and plan messages top-level, above the tools of their step", () => {
    const items = [
      user,
      said("I read both files. Next I run the tests.", { channel: "progress" }),
      card("a"),
      said("Plan: fix the lexer first.", { isPlan: true }),
      card("b"),
      said("Done.", { channel: "answer" }),
    ];
    const rows = [
      "user:fix the parser",
      "assistant:I read both files. Next I run the tests.",
      "tools[a]",
      "assistant:Plan: fix the lexer first.",
      "tools[b]",
      "assistant:Done.",
    ];
    expect(shape(items, true)).toEqual(rows);
    expect(shape(items, false)).toEqual(rows);
  });

  it("gives reasoning its own row, apart from the tools on both sides", () => {
    const items = [user, card("a"), card("b"), thought("The lexer drops a token."), card("c"), said("Fixed.")];
    const rows = ["user:fix the parser", "tools[a,b]", "tools[thinking]", "tools[c]", "assistant:Fixed."];
    expect(shape(items, true)).toEqual(rows);
    expect(shape(items, false)).toEqual(rows);
  });

  it("shows only tool groups for a model that sends no text before its answer", () => {
    const items = [user, thought("Read first."), card("a"), card("b"), thought("Edit."), card("c"), said("Fixed.")];
    expect(shape(items, false)).toEqual([
      "user:fix the parser", "tools[thinking]", "tools[a,b]", "tools[thinking]", "tools[c]", "assistant:Fixed.",
    ]);
  });

  it("keeps a steer and a compaction notice at their place", () => {
    const steer: Item = { kind: "steer", text: "also the lexer" };
    const compaction: Item = { kind: "compaction", before_tokens: 9000, after_tokens: 3000 };
    const items = [user, card("a"), said("Checking"), card("b"), steer, card("c"), compaction, said("Done.")];
    const rows = [
      "user:fix the parser", "tools[a]", "assistant:Checking", "tools[b]", "steer", "tools[c]", "compaction",
      "assistant:Done.",
    ];
    expect(shape(items, true)).toEqual(rows);
    expect(shape(items, false)).toEqual(rows);
  });

  it("a new user turn starts new rows", () => {
    const next: Item = { kind: "msg", msg: { role: "user", text: "and the lexer" } };
    expect(shape([user, card("a"), said("Done."), next, card("b")], false)).toEqual([
      "user:fix the parser", "tools[a]", "assistant:Done.", "user:and the lexer", "tools[b]",
    ]);
  });

  it("keeps a worker's stream inside the tool group", () => {
    const worker = said("worker output", { workerStream: "job-1:explore" });
    expect(shape([user, card("a"), worker, card("b"), said("Done.")], false)).toEqual([
      "user:fix the parser", "tools[a,msg,b]", "assistant:Done.",
    ]);
  });
});

describe("a stopped turn keeps its prose", () => {
  const summary = said("Summary: all three fixes shipped.");
  const more = said("Let me also check the logs.");

  it.each([
    ["Stop", { cause: "cancelled", state: "interrupted", text: "Stopped." }],
    ["an interrupt", { cause: "interrupted", state: "interrupted", text: "Interrupted." }],
    ["a failure", { cause: "provider_error", state: "failed", text: "The provider failed." }],
  ])("keeps every prose line outside the tool groups after %s", (_name, terminal) => {
    const end: Item = { kind: "turn_terminal", id: "t1", ...terminal };
    expect(shape([user, card("a"), summary, more, card("b"), end], false)).toEqual([
      "user:fix the parser",
      "tools[a]",
      "assistant:Summary: all three fixes shipped.",
      "assistant:Let me also check the logs.",
      "tools[b]",
      "turn_terminal",
    ]);
  });
});
