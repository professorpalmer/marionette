import { describe, expect, it } from "vitest";
import { finalizePilotMessage } from "../components/conversation/streamApply";
import type { Item } from "../components/TranscriptList";

describe("final answer time on the live row", () => {
  // A reload first paints the cached live rows, and the server rows with the
  // same fingerprint do not replace them. So the live final answer carries
  // the time the server saved for it.
  const user: Item = { kind: "msg", msg: { role: "user", text: "go" } };
  it("seals a streamed bubble with the server time", () => {
    const items: Item[] = [user, { kind: "msg", msg: { role: "assistant", text: "Do", streaming: true } }];
    const out = finalizePilotMessage(items, "Done.", { streamed: true, ts: 9_600 });
    expect(out.at(-1)).toMatchObject({ kind: "msg", msg: { text: "Done.", ts: 9_600 } });
  });
  it("stamps a bubble that a done frame already sealed with the same text", () => {
    const items: Item[] = [user, { kind: "msg", msg: { role: "assistant", text: "Done." } }];
    const out = finalizePilotMessage(items, "Done.", { streamed: true, ts: 9_600 });
    expect(out.at(-1)).toMatchObject({ kind: "msg", msg: { text: "Done.", ts: 9_600 } });
  });
  it("stamps a new final answer", () => {
    const out = finalizePilotMessage([user], "Done.", { ts: 9_600 });
    expect(out.at(-1)).toMatchObject({ kind: "msg", msg: { text: "Done.", ts: 9_600 } });
  });
});
