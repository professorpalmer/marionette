import { describe, expect, it } from "vitest";
import { stableItemKey, type Item } from "../components/TranscriptList";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { optimisticUserEchoMsg, transcriptBlockRowId } from "../components/conversation/transcriptRowIdentity";

describe("transcriptRowIdentity", () => {
  it("uses input_id as the optimistic echo and persist id", () => {
    const inputId = "aabbccddeeff00112233445566778899";
    const echo = optimisticUserEchoMsg({ text: "hello", id: inputId });
    const live: Item[] = [{ kind: "msg", msg: echo }];
    const hydrated = transcriptResponseToItems({
      display: [{ type: "message", role: "user", text: "hello", input_id: inputId }],
      session_id: "sess-1",
    }, "sess-1");
    expect(hydrated[0]).toMatchObject({ kind: "msg", msg: { id: inputId, text: "hello" } });
    expect(stableItemKey(live[0]!, 0)).toBe(stableItemKey(hydrated[0]!, 0));
    expect(stableItemKey(live[0]!, 0)).toBe(transcriptBlockRowId(inputId, "body"));
  });
});
