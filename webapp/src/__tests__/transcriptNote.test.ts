import { expect, it } from "vitest";
import type { Item } from "../components/TranscriptList";
import { mergeJobActionsIntoItems } from "../components/conversation/streamApply";
import { mergeTranscriptItems, transcriptResponseToItems } from "../components/conversation/transcriptItems";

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

it("puts a missed card before the later ones", () => {
  const card = (id: string): Item => ({ kind: "card", card: { id, kind: "read_file", goal: `${id}.ts`, running: false, open: false, result: { status: "ok" } } });
  const user: Item = { kind: "msg", msg: { role: "user", text: "go" } };
  const extra = ["x", "y", "z"].map(card);
  const merged = mergeTranscriptItems([user, card("a"), card("c"), ...extra], [user, card("a"), card("b"), card("c")]);
  const ids = merged.flatMap((it) => (it.kind === "card" ? [it.card.id] : []));
  expect(ids.slice(0, 3)).toEqual(["a", "b", "c"]);
});
