import { describe, expect, it } from "vitest";
import { anchorAt, spliceDictation, stripSendPhrase } from "../lib/dictationText";

describe("spliceDictation", () => {
  it("puts spoken text at the cursor with spaces on both sides", () => {
    const anchor = anchorAt("check and report", 5, 5);
    expect(spliceDictation(anchor, "the log")).toEqual({ value: "check the log and report", caret: "check the log".length });
  });
});

describe("stripSendPhrase", () => {

  it("leaves text that does not end with send", () => {
    expect(stripSendPhrase("send the report to the team")).toEqual({ text: "send the report to the team", send: false });
    expect(stripSendPhrase("check the resend")).toEqual({ text: "check the resend", send: false });
  });
});
