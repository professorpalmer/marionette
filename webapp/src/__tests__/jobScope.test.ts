import { afterEach, describe, expect, it } from "vitest";
import { loadJobScope, saveJobScope } from "../lib/jobScope";

describe("session-bound scope choice", () => {
  afterEach(() => localStorage.clear());

  it("keeps an all pick only inside the session it was made in", () => {
    saveJobScope("all", "sess-1");
    expect(loadJobScope("sess-1")).toBe("all");
    expect(loadJobScope("sess-2")).toBe("session");
    // Switching back to the session where all was picked restores it.
    expect(loadJobScope("sess-1")).toBe("all");
  });
});
