import { afterEach, describe, expect, it } from "vitest";
import { clearSWRCache } from "../lib/useStaleWhileRevalidate";
import { clearTranscriptCache } from "../components/conversation/transcriptCache";
import { actionAfterSessionRemove, collectUnreadFinishedSessionIds, formatLeaseExhaustedMessage, isLeaseExhaustedError, pickFallbackProjectAfterForget, SESSION_LEASE_EXHAUSTED_MESSAGE, sessionSwitchSucceeded, shouldOfferBackgroundStop } from "../components/LeftRail";

/**
 * LeftRail session-list contracts that do not need a full React mount:
 * per-root cache reads, path-normalized matching, and stale-payload guards.
 */
describe("LeftRail session list contracts", () => {
  afterEach(() => {
    clearSWRCache();
    clearTranscriptCache();
  });

  it("blank New stand-in only after the last open session in that dir", () => {
    const sibling = { id: "sess-b", created: 2 };
    expect(actionAfterSessionRemove({
      removedId: "sess-a",
      activeId: "sess-a",
      remainingOpen: [],
    })).toEqual({ kind: "blank" });
    expect(actionAfterSessionRemove({
      removedId: "sess-a",
      activeId: "sess-a",
      remainingOpen: [sibling],
    })).toEqual({ kind: "switch", sessionId: "sess-b" });
    expect(actionAfterSessionRemove({
      removedId: "sess-a",
      activeId: "sess-b",
      remainingOpen: [sibling],
    })).toEqual({ kind: "noop" });
    expect(actionAfterSessionRemove({
      removedId: "sess-a",
      activeId: "",
      remainingOpen: [],
    })).toEqual({ kind: "noop" });
  });

  it("treats HTTP 200 {ok:false} as a failed session switch", () => {
    expect(sessionSwitchSucceeded({ ok: true, active: "b" })).toBe(true);
    expect(sessionSwitchSucceeded({ ok: false, error: "unknown session" })).toBe(false);
    expect(sessionSwitchSucceeded({ active: "b" })).toBe(true);
  });

  it("pickFallbackProjectAfterForget lands on Home or the first remaining recent", () => {
    const home = "C:\\Users\\me\\.pmharness\\home";
    const active = "C:\\Projects\\authority-spoof-lab";
    const other = "C:\\Projects\\marionette";
    const recents = [active, other];

    expect(pickFallbackProjectAfterForget(recents, active, home)).toBe(home);
    expect(pickFallbackProjectAfterForget(recents, other, home)).toBe(home);
    expect(pickFallbackProjectAfterForget([active], active, home)).toBe(home);
    expect(pickFallbackProjectAfterForget([active, other], active)).toBe(other);
    expect(pickFallbackProjectAfterForget([active], active)).toBe("");
  });

  it("isLeaseExhaustedError requires lease_exhausted code (not bare 409)", () => {
    expect(isLeaseExhaustedError(new Error("/api/sessions/switch -> 409"))).toBe(false);
    expect(isLeaseExhaustedError(new Error("/api/workspace/open -> 409"))).toBe(false);
    expect(isLeaseExhaustedError(new Error("/api/sessions/create -> 409"))).toBe(false);
    expect(isLeaseExhaustedError({ code: "lease_exhausted", error: "busy" })).toBe(true);
    expect(isLeaseExhaustedError(new Error("lease_exhausted: all slots busy"))).toBe(true);
    expect(
      isLeaseExhaustedError(new Error("session runner lease exhausted: all concurrent sessions are busy")),
    ).toBe(true);
    expect(isLeaseExhaustedError(new Error("/api/sessions/switch -> 500"))).toBe(false);
    expect(isLeaseExhaustedError(new Error("/api/other -> 409"))).toBe(false);
    expect(SESSION_LEASE_EXHAUSTED_MESSAGE).toMatch(/too many sessions are busy/i);
  });

  it("formatLeaseExhaustedMessage names busy sessions and capacity", () => {
    expect(
      formatLeaseExhaustedMessage({
        code: "lease_exhausted",
        max_concurrent: 2,
        active_count: 2,
        busy_session_titles: ["Alpha", "Beta"],
      }),
    ).toMatch(/2\/2/);
    expect(
      formatLeaseExhaustedMessage({
        code: "lease_exhausted",
        max_concurrent: 2,
        active_count: 2,
        busy_session_titles: ["Alpha", "Beta"],
      }),
    ).toMatch(/"Alpha"/);
    expect(
      formatLeaseExhaustedMessage({
        code: "lease_exhausted",
        max_concurrent: 2,
        active_count: 2,
        busy_session_titles: ["Alpha", "Beta"],
      }),
    ).toMatch(/"Beta"/);
    expect(formatLeaseExhaustedMessage({ code: "lease_exhausted" })).toBe(SESSION_LEASE_EXHAUSTED_MESSAGE);
  });

  it("shouldOfferBackgroundStop only for running non-active rows", () => {
    expect(shouldOfferBackgroundStop("running", false)).toBe(true);
    expect(shouldOfferBackgroundStop("running", true)).toBe(false);
    expect(shouldOfferBackgroundStop("idle", false)).toBe(false);
    expect(shouldOfferBackgroundStop("attaching", false)).toBe(false);
    expect(shouldOfferBackgroundStop(undefined, false)).toBe(false);
  });

  it("collectUnreadFinishedSessionIds marks background running→idle", () => {
    expect(
      collectUnreadFinishedSessionIds(
        { a: "running", b: "running", c: "idle" },
        { a: "idle", b: "idle", c: "idle" },
        "a",
      ),
    ).toEqual(["b"]);
    expect(
      collectUnreadFinishedSessionIds(
        { a: "attaching" },
        { a: "idle" },
        undefined,
      ),
    ).toEqual([]);
  });
});
