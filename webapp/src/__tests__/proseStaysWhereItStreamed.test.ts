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
