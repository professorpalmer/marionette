import { expect, it } from "vitest";
import { appendActionStartCard } from "../components/conversation/streamApply";
import { upsertToolPrep } from "../components/conversation/thinkingToolPrep";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";

const start = { id: "call_1", call_id: "call_1", kind: "run_command", goal: "npm test", note: "Run the tests" };

it("keeps the note on a new card and on a promoted hint", () => {
  const prep = upsertToolPrep([], "run_command", { id: "call_1" });
  for (const items of [[], prep]) {
    const cards = appendActionStartCard(items, start).filter((it) => it.kind === "card");
    expect(cards).toHaveLength(1);
    expect(cards[0].kind === "card" ? cards[0].card.note : null).toBe("Run the tests");
  }
});

it("keeps the note after a reload", () => {
  const [item] = transcriptResponseToItems({
    display: [{ type: "card", id: "call_1", kind: "run_command", goal: "npm test", note: "Run the tests", result: { status: "ok" } }],
  });
  expect(item.kind === "card" ? item.card.note : null).toBe("Run the tests");
});
