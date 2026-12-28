import { describe, expect, it } from "vitest";
import { isWorkspaceOpenLeaseExhausted } from "../components/Conversation";
import { workspaceChipRecents } from "../components/conversation/WorkspaceChip";

/**
 * WorkspaceChip lease-exhausted detector — mirrors LeftRail.isLeaseExhaustedError
 * contracts without mounting the full Conversation UI.
 */
describe("WorkspaceChip Home pin + recents", () => {
  const home = "C:\\Users\\me\\.pmharness\\home";

  it("filters Home and the active repo out of Recents", () => {
    const recents = [
      home,
      "C:\\Projects\\alpha",
      "C:\\Projects\\beta",
      "c:/Users/me/.pmharness/home",
    ];
    expect(workspaceChipRecents(recents, "C:\\Projects\\beta", home)).toEqual([
      "C:\\Projects\\alpha",
    ]);
  });
});

describe("isWorkspaceOpenLeaseExhausted", () => {
  it("requires lease_exhausted code (not bare 409)", () => {
    expect(isWorkspaceOpenLeaseExhausted(new Error("/api/workspace/open -> 409"))).toBe(false);
    expect(isWorkspaceOpenLeaseExhausted(new Error("/api/sessions/switch -> 409"))).toBe(false);
    expect(isWorkspaceOpenLeaseExhausted(new Error("/api/sessions/create -> 409"))).toBe(false);
    expect(isWorkspaceOpenLeaseExhausted({ code: "lease_exhausted", error: "busy" })).toBe(true);
    expect(isWorkspaceOpenLeaseExhausted(new Error("lease_exhausted: all slots busy"))).toBe(true);
    expect(
      isWorkspaceOpenLeaseExhausted(new Error("session runner lease exhausted: all concurrent sessions are busy")),
    ).toBe(true);
    expect(isWorkspaceOpenLeaseExhausted(new Error("/api/workspace/open -> 500"))).toBe(false);
    expect(isWorkspaceOpenLeaseExhausted(new Error("/api/other -> 409"))).toBe(false);
  });
});
