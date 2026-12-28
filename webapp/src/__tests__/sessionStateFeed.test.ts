import { afterEach, describe, expect, it, vi } from "vitest";

const getSessionState = vi.fn();
vi.mock("../lib/api", () => ({ api: { getSessionState: (...a: unknown[]) => getSessionState(...a) } }));

import { SESSION_STATE_POLL_MS, setSessionStateFeedSession, subscribeSessionState } from "../lib/sessionStateFeed";

const reply = { state: "idle", pending_swarms: false, active_view_id: "a", runners: { a: "idle" } };

afterEach(() => {
  vi.useRealTimers();
  getSessionState.mockReset();
});

describe("session state feed", () => {
  it("serves every subscriber from one request per tick", async () => {
    vi.useFakeTimers();
    getSessionState.mockResolvedValue(reply);
    setSessionStateFeedSession("a");
    const footer = vi.fn();
    const rail = vi.fn();
    const offFooter = subscribeSessionState(footer);
    const offRail = subscribeSessionState(rail);
    await vi.advanceTimersByTimeAsync(SESSION_STATE_POLL_MS * 3 + 10);
    expect(getSessionState).toHaveBeenCalledTimes(4);
    expect(getSessionState).toHaveBeenCalledWith({ sessionId: "a" });
    expect(footer).toHaveBeenCalledTimes(4);
    expect(rail).toHaveBeenCalledTimes(4);
    offFooter();
    offRail();
    await vi.advanceTimersByTimeAsync(SESSION_STATE_POLL_MS * 3);
    expect(getSessionState).toHaveBeenCalledTimes(4);
  });
});
