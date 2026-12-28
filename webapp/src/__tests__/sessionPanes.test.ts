import { describe, expect, it } from "vitest";
import { retainSessionPanes } from "../components/conversation/sessionPanes";

describe("retainSessionPanes", () => {

  it("never evicts a busy mid-turn pane even when over the cap", () => {
    expect(retainSessionPanes({
      prev: ["busy-1", "busy-2", "busy-3"],
      activeId: "sess-now",
      busyIds: ["busy-1", "busy-2", "busy-3"],
      maxDormant: 1,
    })).toEqual(["sess-now", "busy-1", "busy-2", "busy-3"]);
  });
});
