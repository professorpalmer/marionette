import { describe, expect, it } from "vitest";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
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
});
