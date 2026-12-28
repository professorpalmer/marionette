import { afterEach, describe, expect, it, vi } from "vitest";
import { STREAM_PAINT_MS, cancelStreamPaint, resetStreamPaintBridge, scheduleStreamPaint, streamPaintHandleCount } from "../components/conversation/streamTypewriter";

function setVisibility(state: "hidden" | "visible"): void {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => state,
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

describe("streamTypewriter scheduler", () => {
  afterEach(() => {
    resetStreamPaintBridge();
    setVisibility("visible");
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("converts a pending rAF to a timeout when the tab hides", () => {
    vi.useFakeTimers();
    const rafIds: number[] = [];
    let nextRaf = 1;
    const rafCbs = new Map<number, FrameRequestCallback>();
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      const id = nextRaf++;
      rafIds.push(id);
      rafCbs.set(id, cb);
      return id;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => {
      rafCbs.delete(id);
    });

    setVisibility("visible");
    let fired = 0;
    const token = scheduleStreamPaint(() => {
      fired += 1;
    });
    expect(rafCbs.size).toBe(1);
    expect(streamPaintHandleCount()).toBe(1);

    setVisibility("hidden");
    expect(rafCbs.size).toBe(0);
    expect(streamPaintHandleCount()).toBe(1);

    vi.advanceTimersByTime(STREAM_PAINT_MS);
    expect(fired).toBe(1);
    expect(streamPaintHandleCount()).toBe(0);
    cancelStreamPaint(token);
  });

  it("converts a pending timeout back to rAF when the tab is shown", () => {
    vi.useFakeTimers();
    const rafCbs = new Map<number, FrameRequestCallback>();
    let nextRaf = 1;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      const id = nextRaf++;
      rafCbs.set(id, cb);
      return id;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => {
      rafCbs.delete(id);
    });

    setVisibility("hidden");
    let fired = 0;
    scheduleStreamPaint(() => {
      fired += 1;
    });
    expect(rafCbs.size).toBe(0);
    expect(streamPaintHandleCount()).toBe(1);

    setVisibility("visible");
    expect(rafCbs.size).toBe(1);
    expect(streamPaintHandleCount()).toBe(1);

    const cb = rafCbs.values().next().value;
    cb?.(0);
    expect(fired).toBe(1);
    expect(streamPaintHandleCount()).toBe(0);
  });
});
