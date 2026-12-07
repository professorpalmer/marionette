import { describe, expect, it } from "vitest";
import { steerTranscriptItem } from "../components/conversation/composerSend";
import { appendQueuedPromptUserBubble } from "../components/conversation/streamApply";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { optimisticUserEchoMsg } from "../components/conversation/transcriptRowIdentity";
import { composeQuotedLiteral, composeQuotedMessage, quoteSegments } from "../lib/quotedInput";

const sent = [
  { quote: "first quote", reply: ">>> x" },
  { quote: "second quote", reply: "reply two" },
];
const model = composeQuotedMessage({ items: sent, text: "general text" });
const literal = composeQuotedLiteral({ items: sent, text: "general text" });
const layout = [
  { kind: "quote", text: "first quote" },
  { kind: "reply", text: ">>> x" },
  { kind: "quote", text: "second quote" },
  { kind: "reply", text: "reply two" },
  { kind: "text", text: "general text" },
];

describe("the literal text on a transcript row", () => {
  it("stays on the row that a send shows at once", () => {
    const row = optimisticUserEchoMsg({ text: model, literal, id: "in-1" });
    expect(row.text).toBe(model);
    expect(quoteSegments(row.literal ?? row.text)).toEqual(layout);
  });

  it("stays on a steer row", () => {
    const row = steerTranscriptItem({ text: model, literal, chrome: "steer" });
    expect(row?.text).toBe(model);
    expect(quoteSegments(row?.literal ?? "")).toEqual(layout);
  });

  it("stays on the row of a queued prompt that starts", () => {
    const [row] = appendQueuedPromptUserBubble([], model, [], literal);
    expect(row.kind === "msg" && row.msg.text).toBe(model);
    expect(row.kind === "msg" && quoteSegments(row.msg.literal ?? "")).toEqual(layout);
  });

  it("comes back from the server with a message row and a steer row", () => {
    const items = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: model, literal, input_id: "in-1" },
        { type: "message", role: "assistant", text: "ok" },
        { type: "message", role: "user", text: model, literal, steer: true },
      ],
    });
    const user = items.find((item) => item.kind === "msg" && item.msg.role === "user");
    const steer = items.find((item) => item.kind === "steer");
    expect(user?.kind === "msg" && user.msg.text).toBe(model);
    expect(user?.kind === "msg" && quoteSegments(user.msg.literal ?? "")).toEqual(layout);
    expect(steer?.kind === "steer" && quoteSegments(steer.literal ?? "")).toEqual(layout);
  });

  it("is not kept when it has no layout mark, so a plain message has one text", () => {
    expect("literal" in optimisticUserEchoMsg({ text: "hello", literal: "hello", id: "in-2" })).toBe(false);
    expect("literal" in (steerTranscriptItem({ text: "nudge", literal: "nudge", chrome: "steer" }) ?? {})).toBe(false);
    const [queued] = appendQueuedPromptUserBubble([], "> typed", [], "> typed");
    expect(queued.kind === "msg" && "literal" in queued.msg).toBe(false);
    const [row] = transcriptResponseToItems({
      display: [{ type: "message", role: "user", text: "> a quote\n\nmy reply", literal: "> a quote\n\nmy reply" }],
    });
    expect(row.kind === "msg" && "literal" in row.msg).toBe(false);
  });

  it("is not read from an assistant row", () => {
    const [row] = transcriptResponseToItems({
      display: [{ type: "message", role: "assistant", text: "text", literal }],
    });
    expect(row.kind === "msg" && "literal" in row.msg).toBe(false);
  });
});
