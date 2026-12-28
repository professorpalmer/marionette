import { describe, expect, it } from "vitest";
import {
  decodeTerminalStreamEvent,
  terminalBareOnDoneAction,
  terminalMissingSessionAction,
  terminalNotice,
  terminalStreamPath,
} from "../components/terminalStreamPolicy";

describe("terminalBareOnDoneAction", () => {
  const base = {
    disposed: false,
    sawExit: false,
    hasSession: true,
    sawOutput: true,
    autoRecovered: false,
  };

  it("marks exited after kind:exit settled", () => {
    expect(terminalBareOnDoneAction({ ...base, sawExit: true })).toBe("mark_exited");
  });

  it("decodes lifecycle frames and bounds backend notices", () => {
    expect(decodeTerminalStreamEvent({ kind: "process_exit", offset: 4, error: "done" })).toEqual({
      kind: "process_exit", offset: 4, error: "done",
    });
    expect(decodeTerminalStreamEvent({ kind: "exit" }).kind).toBe("legacy_exit");
    expect(terminalMissingSessionAction(false)).toBe("auto_recover");
    expect(terminalMissingSessionAction(true)).toBe("mark_exited");
    expect(terminalNotice("x".repeat(300))).toHaveLength(240);
    expect(terminalStreamPath("abc")).toBe("/api/terminal/stream?id=abc");
    expect(terminalStreamPath("abc", 12)).toBe("/api/terminal/stream?id=abc&offset=12");
    expect(terminalStreamPath("abc", -4)).toBe("/api/terminal/stream?id=abc");
  });
});
