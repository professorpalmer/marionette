import { afterEach, describe, expect, it, vi } from "vitest";
import { USAGE_REFRESH_WINDOW_MS, cancelUsageRefresh, requestUsageRefresh } from "../lib/usageRefresh";

describe("usage refresh teardown", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    cancelUsageRefresh();
  });

  it("cancel drops a pending refresh so the next request is not swallowed", () => {
    vi.useFakeTimers();
    const seen = vi.fn();
    window.addEventListener("harness-usage-refresh", seen);
    requestUsageRefresh();
    cancelUsageRefresh();
    vi.advanceTimersByTime(USAGE_REFRESH_WINDOW_MS);
    expect(seen).not.toHaveBeenCalled();
    requestUsageRefresh();
    vi.advanceTimersByTime(USAGE_REFRESH_WINDOW_MS);
    expect(seen).toHaveBeenCalledTimes(1);
    window.removeEventListener("harness-usage-refresh", seen);
  });
});
