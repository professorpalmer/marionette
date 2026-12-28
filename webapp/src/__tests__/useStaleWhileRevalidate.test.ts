import { renderHook, waitFor, act } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearSWRCache, useStaleWhileRevalidate, writeSWRCache } from "../lib/useStaleWhileRevalidate";

describe("useStaleWhileRevalidate", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    clearSWRCache();
    sessionStorage.clear();
  });

  it("ignores old-key responses even when the fetcher ignores abort", async () => {
    let finish: (value: string) => void = () => {};
    const pending = new Promise<string>((resolve) => { finish = resolve; });
    const fetcher = vi.fn().mockReturnValueOnce(pending).mockResolvedValueOnce("new");
    const { result, rerender } = renderHook(
      ({ key }) => useStaleWhileRevalidate(key, fetcher),
      { initialProps: { key: "old" } },
    );
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    rerender({ key: "new" });
    await waitFor(() => expect(result.current.data).toBe("new"));
    await act(async () => { finish("old"); await pending; });
    expect(result.current.data).toBe("new");
  });

  it("forces a post-mutation read without accepting an older response", async () => {
    let finish: (value: string) => void = () => {};
    const pending = new Promise<string>((resolve) => { finish = resolve; });
    const fetcher = vi.fn().mockReturnValueOnce(pending).mockResolvedValueOnce("cancelled");
    const { result } = renderHook(() => useStaleWhileRevalidate("mutation", fetcher));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    await act(async () => { await result.current.revalidate(true); });
    await act(async () => { finish("running"); await pending; });
    expect(result.current.data).toBe("cancelled");
  });

  it("rehydrates swarm keys from sessionStorage after cache clear", async () => {
    writeSWRCache("swarm:/tmp/proj", { session: { tokens_used: 1, est_cost_usd: 0 }, jobs: [] });
    clearSWRCache();
    // clearSWRCache wipes sessionStorage too -- seed persist directly.
    sessionStorage.setItem(
      "swr.persist.v1:swarm:/tmp/proj",
      JSON.stringify({ session: { tokens_used: 9, est_cost_usd: 0.1 }, jobs: [{ id: "j1" }] }),
    );

    const fetcher = vi.fn().mockImplementation(
      () => new Promise(() => {}), // never resolves -- stay on persisted seed
    );
    const { result } = renderHook(() =>
      useStaleWhileRevalidate("swarm:/tmp/proj", fetcher),
    );

    expect(result.current.data).toEqual({
      session: { tokens_used: 9, est_cost_usd: 0.1 },
      jobs: [{ id: "j1" }],
    });
  });
});
