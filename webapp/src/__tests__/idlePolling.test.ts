import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { _resetActivityForTests, setActivity } from "../lib/appActivity";
import { usePolling } from "../lib/usePolling";

afterEach(() => { cleanup(); vi.useRealTimers(); _resetActivityForTests(); });

describe("idle-aware polling", () => {

  it("wakes at once when activity starts and keeps the fast interval while busy", async () => {
    vi.useFakeTimers();
    const poll = vi.fn(async () => {});
    renderHook(() => usePolling(poll, 1000, { idleIntervalMs: 10_000 }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(poll).toHaveBeenCalledTimes(1);
    await act(async () => { setActivity("turn", true); });
    expect(poll).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(3100));
    expect(poll).toHaveBeenCalledTimes(5);
    await act(async () => { setActivity("turn", false); });
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(poll.mock.calls.length).toBeLessThanOrEqual(6);
  });
});
