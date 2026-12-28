import { describe, expect, it } from "vitest";
import { recoveryActionFor, type TurnItemLike } from "../lib/turnTerminal";

const user = (text: string): TurnItemLike => ({ kind: "msg", msg: { role: "user", text } });
const assistant = (text: string): TurnItemLike => ({ kind: "msg", msg: { role: "assistant", text } });

describe("recoveryActionFor: one failure gives one recovery action", () => {
  it("offers Retry when the request failed before any work (the batch-variant 404)", () => {
    expect(recoveryActionFor([
      user("Find the bug"),
      assistant("[error] pilot: the selected model does not take chat requests."),
    ])).toBe("retry");
  });

  it("offers Continue when the turn left an answer or a tool run", () => {
    expect(recoveryActionFor([user("Fix it"), assistant("Reading calc.py first."), assistant("[error] stream ended")])).toBe("continue");
    expect(recoveryActionFor([user("Fix it"), { kind: "card", id: "c1" }, assistant("[error] stream ended")])).toBe("continue");
  });
});
