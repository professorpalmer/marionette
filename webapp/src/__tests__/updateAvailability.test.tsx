import { describe, expect, it } from "vitest";
import {
  parseUpdateAvailability,
  updatePillLabel,
  updatePillTitle,
} from "../lib/updateAvailability";

describe("parseUpdateAvailability", () => {

  it("calls a source run behind its branch at the same version 'commits'", () => {
    // The v0.9.663 case: one commit behind main, the tip still says 0.9.663.
    const update = parseUpdateAvailability({
      available: true, downloaded: false, behind: 1, branch: "main", current: "0.9.663", latest: "0.9.663",
    });
    expect(update).toEqual({ kind: "commits", behind: 1, branch: "main", version: "0.9.663" });
    expect(updatePillLabel(update!)).toBe("1 new commit");
    expect(updatePillTitle(update!)).toBe("1 commit behind main. Version v0.9.663 does not change. Click to pull and relaunch.");
  });
});
