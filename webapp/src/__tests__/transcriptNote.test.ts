import { expect, it } from "vitest";
import type { Item } from "../components/TranscriptList";
import { appendActionStartCard, mergeJobActionsIntoItems } from "../components/conversation/streamApply";
import { upsertToolPrep } from "../components/conversation/thinkingToolPrep";
import { getSimilarity, mergeTranscriptItems, transcriptResponseToItems } from "../components/conversation/transcriptItems";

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

it("reloads a partly finished swarm as finished", () => {
  const [item] = transcriptResponseToItems({
    display: [{ type: "swarm_pending", job_ids: ["job_a", "job_b"], status: "partial" }],
  });
  expect(item).toMatchObject({ status: "partial", resolved: true });
});

it("ends a card with two jobs only when both ended", () => {
  const card = (running: boolean): Item => ({
    kind: "card",
    card: {
      id: "c", kind: "run_parallel", goal: "g", running, open: false, result: { job_id: "j1,j2" },
      actions: ["j1", "j2"].map((j) => ({ action_id: `${j}:a`, worker_id: j, kind: "run_command", goal: "ls", status: "running" as const })),
    },
  });
  const one = mergeJobActionsIntoItems([card(true)], [{ id: "j1", status: "timeout" }])[0];
  const rows = one.kind === "card" ? one.card.actions?.map((a) => a.status) : null;
  expect(one).toMatchObject({ card: { running: true } });
  expect(rows).toEqual(["failed", "running"]);
  const both = mergeJobActionsIntoItems([card(true)], [{ id: "j1", status: "timeout" }, { id: "j2", status: "done" }])[0];
  expect(both).toMatchObject({ card: { running: false } });
});

it("does not start a finished call again", () => {
  const done = upsertToolPrep([], "read_file", { id: "c1", goal: "a.ts", status: "completed" });
  const late = upsertToolPrep(done, "read_file", { id: "c1", status: "in_progress" });
  expect(late.some((it) => it.kind === "card" && it.card.running)).toBe(false);
});

it("compares messages in another script", () => {
  expect(getSimilarity("Я проверил файл и нашёл ошибку", "Я проверил файл и нашёл ошибки")).toBeGreaterThan(0.6);
  expect(getSimilarity("修正完了", "別の話です")).toBeLessThan(0.2);
});

it("puts a missed card before the later ones", () => {
  const card = (id: string): Item => ({ kind: "card", card: { id, kind: "read_file", goal: `${id}.ts`, running: false, open: false, result: { status: "ok" } } });
  const user: Item = { kind: "msg", msg: { role: "user", text: "go" } };
  const extra = ["x", "y", "z"].map(card);
  const merged = mergeTranscriptItems([user, card("a"), card("c"), ...extra], [user, card("a"), card("b"), card("c")]);
  const ids = merged.flatMap((it) => (it.kind === "card" ? [it.card.id] : []));
  expect(ids.slice(0, 3)).toEqual(["a", "b", "c"]);
});
