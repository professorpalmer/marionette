import { describe, expect, it } from "vitest";
import { transcriptResponseToItems } from "../components/Conversation";

describe("steer and message attachments", () => {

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
});

import { appendStreamingTextToItems } from "../components/conversation/streamBubbles";
import type { Item } from "../components/TranscriptList";

describe("a steer row mid-stream", () => {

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
