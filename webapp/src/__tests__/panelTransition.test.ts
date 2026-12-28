import { beforeEach, describe, expect, it, vi } from "vitest";

describe("project selection ownership", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.resetModules();
  });

  it("does not restore a stale project root from localStorage", async () => {
    localStorage.setItem(
      "pmharness.lastProjectRoot",
      "C:\\Users\\pwall\\.marionette\\marionette",
    );

    const { lastSelectedProjectRoot } = await import("../lib/panelTransition");

    expect(lastSelectedProjectRoot()).toBe("");
  });
});
