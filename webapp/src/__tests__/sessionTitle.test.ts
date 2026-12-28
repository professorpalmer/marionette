import { describe, expect, it } from "vitest";
import { displaySessionListTitle } from "../lib/sessionTitle";

describe("displaySessionListTitle", () => {
  it("shows a title the user typed even when it reads like activity", () => {
    expect(displaySessionListTitle("Planning Q4 launch", true)).toBe("Planning Q4 launch");
    expect(displaySessionListTitle("Planning Q4 launch")).toBe("Untitled");
  });
});
