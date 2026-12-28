import { describe, expect, it } from "vitest";
import { transcriptResponseToItems } from "../components/Conversation";
import { documentChips } from "../components/conversation/composerSend";
import { appendSteer, steerRow } from "../components/conversation/transcriptItems";

describe("steer and message attachments", () => {
  it("live steer rows carry what was attached", () => {
    const row = steerRow({
      text: "look",
      input_id: "in-1",
      attachments: [{ kind: "image", name: "a.png", ref: "input:a" }, { kind: "document", name: "notes.txt", ref: "input:n" }],
    });
    expect(row).toEqual({
      kind: "steer",
      id: "in-1",
      text: "look",
      images: [{ path: "input:a", name: "a.png", previewUrl: "" }],
      documents: [{ name: "notes.txt" }],
    });
    // The same event of a stream that attached again.
    expect(appendSteer([row], { ...row })).toEqual([row]);
    expect(appendSteer([row], { ...row, id: "in-2" })).toHaveLength(2);
  });

  it("names document chips from the name, else the locator basename", () => {
    expect(documentChips([
      { path: "/tmp/uploads/report.pdf" },
      { ref: "input:9", name: "spec.md" },
      { path: "C:\\up\\win.txt" },
    ])).toEqual([{ name: "report.pdf" }, { name: "spec.md" }, { name: "win.txt" }]);
  });

  it("reload restores steer chrome and attachments from the display transcript", () => {
    const items = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "check these", input_id: "in-1",
          attachments: [{ kind: "image", name: "a.png", ref: "input:a" }, { kind: "document", name: "n.txt", ref: "input:n" }] },
        { type: "message", role: "assistant", text: "ok" },
        { type: "message", role: "user", text: "also this", input_id: "in-2", steer: true,
          attachments: [{ kind: "image", name: "b.png", ref: "input:b" }] },
      ],
    }, "S");
    expect(items[0]).toMatchObject({
      kind: "msg",
      msg: { role: "user", text: "check these",
        images: [{ path: "input:a", name: "a.png", previewUrl: "" }], documents: [{ name: "n.txt" }] },
    });
    expect(items[2]).toEqual({
      kind: "steer", id: "in-2", text: "also this", images: [{ path: "input:b", name: "b.png", previewUrl: "" }],
    });
  });

  it("ignores malformed attachment metadata", () => {
    const items = transcriptResponseToItems({
      display: [{ type: "message", role: "user", text: "hi", attachments: [null, { kind: "image" }, { kind: "document" }, "x"] }],
    }, "S");
    expect(items[0]).toMatchObject({ kind: "msg", msg: { role: "user", text: "hi" } });
    const msg = (items[0] as { msg: Record<string, unknown> }).msg;
    expect("images" in msg || "documents" in msg).toBe(false);
  });
});

import { appendStreamingTextToItems } from "../components/conversation/streamBubbles";
import type { Item } from "../components/TranscriptList";

describe("a steer row mid-stream", () => {
  it("takes the row of a call that was cut before it started away", () => {
    const card = (id: string, more = {}) => ({ kind: "card" as const, card: { id, kind: "run_parallel", goal: "", running: true, ...more } });
    const kept = [card("c1", { result: { num: 1 }, running: false }), card("tool-prep:x1", { running: false }), card("c2")];
    const items = [...kept, card("tool-prep:run_parallel"), { kind: "tool_prep" as const, name: "run_parallel" }];
    const row = { kind: "steer" as const, id: "s1", text: "wrong room" };
    expect(appendSteer(items as never, row)).toEqual([...kept, row]);
  });

  it("ends the bubble above it: the pilot answers under it", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "run the probes" } },
      { kind: "msg", msg: { role: "assistant", text: "The probes ran.", streaming: true } },
      { kind: "steer", text: "look at this too" },
    ];
    const next = appendStreamingTextToItems(items, "Looking at it.");
    expect(next.slice(1)).toMatchObject([
      { msg: { text: "The probes ran." } },
      { kind: "steer", text: "look at this too" },
      { msg: { text: "Looking at it." } },
    ]);
  });
});
