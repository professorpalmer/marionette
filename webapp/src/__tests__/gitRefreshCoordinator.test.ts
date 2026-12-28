import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createGitRefreshCoordinator, type GitRefreshLane } from "../lib/gitRefreshCoordinator";
function deferred() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<void>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());
function setup() {
  const reads: { lane: GitRefreshLane; path: string; epoch: number; time: number; result: ReturnType<typeof deferred> }[] = [];
  const onError = vi.fn();
  const onBusy = vi.fn();
  const coordinator = createGitRefreshCoordinator({
    run: (lane, context) => {
      const result = deferred();
      reads.push({ lane, ...context, time: performance.now(), result });
      return result.promise;
    }, onError, onBusy,
  });
  const context = coordinator.activate("/a");
  return { coordinator, context, reads, onError, onBusy };
}
it("A-B-A invalidates queued work but holds the occupied lane until its request settles", async () => {
  const { coordinator: c, context: a, reads } = setup();
  const first = c.request(a, ["status"]);
  const stale = c.request(a, ["status"]);
  const b = c.activate("/b");
  const skippedB = c.request(b, ["status"]);
  const a2 = c.activate("/a");
  const latest = c.request(a2, ["status"]);
  expect(c.isCurrent(a)).toBe(false);
  await stale; await skippedB;
  expect(reads).toHaveLength(1);
  reads[0].result.resolve(); await first;
  expect(reads.map(r => r.epoch)).toEqual([a.epoch, a2.epoch]);
  reads[1].result.resolve(); await latest;
});
it("deactivation cancels timers and pending work, and stale rejection cannot report errors", async () => {
  const { coordinator: c, context, reads, onError } = setup();
  const first = c.request(context, ["status"], "automatic");
  reads[0].result.resolve(); await first;
  const scheduled = c.request(context, ["status"], "automatic");
  const branch = c.request(context, ["branches"]);
  c.deactivate();
  reads[1].result.reject(new Error("old"));
  await Promise.all([scheduled, branch]);
  await vi.advanceTimersByTimeAsync(1000);
  await c.request(context, ["status"]);
  expect(reads).toHaveLength(2);
  expect(onError).not.toHaveBeenCalled();
});
