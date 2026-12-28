/**
 * Workspace mutation bus: path matching + dual-event fan-out for Files/SCM/editors.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HARNESS_FILE_EDITED, HARNESS_REPO_MUTATED, mutationEventPath, pathsReferToSameFile, subscribeWorkspaceMutations } from "../lib/workspaceMutationEvents";

describe("pathsReferToSameFile", () => {

  it("matches abs vs repo-relative forms", () => {
    expect(
      pathsReferToSameFile("/Users/me/proj/src/a.ts", "src/a.ts"),
    ).toBe(true);
    expect(
      pathsReferToSameFile("src/a.ts", "/Users/me/proj/src/a.ts"),
    ).toBe(true);
  });
});

describe("notifyWorkspaceMutated / subscribeWorkspaceMutations", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("debounced subscribe coalesces checkpoint + path-bearing file-edited", () => {
    const handler = vi.fn();
    const unsub = subscribeWorkspaceMutations(handler, { debounceMs: 180 });
    try {
      window.dispatchEvent(new Event(HARNESS_REPO_MUTATED));
      window.dispatchEvent(
        new CustomEvent(HARNESS_FILE_EDITED, { detail: { path: "a.py" } }),
      );
      expect(handler).not.toHaveBeenCalled();
      vi.advanceTimersByTime(180);
      expect(handler).toHaveBeenCalledTimes(1);
      expect(mutationEventPath(handler.mock.calls[0][0])).toBe("a.py");
    } finally {
      unsub();
    }
  });
});
