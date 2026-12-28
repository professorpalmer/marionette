import { describe, expect, it } from "vitest";
import { stackSplitFromDrag, stackSplitFromKey } from "../lib/stackSplit";

describe("stackSplit", () => {

  it("maps pointer delta against stack height", () => {
    expect(
      stackSplitFromDrag({
        startSplit: 0.5,
        startClientY: 100,
        clientY: 80,
        stackHeight: 400,
      }),
    ).toBe(0.45);
    expect(
      stackSplitFromDrag({
        startSplit: 0.5,
        startClientY: 100,
        clientY: 100,
        stackHeight: 0,
      }),
    ).toBe(0.5);
  });

  it("nudges the split from arrow keys", () => {
    expect(stackSplitFromKey(0.5, "ArrowUp")).toBe(0.45);
    expect(stackSplitFromKey(0.5, "ArrowDown")).toBe(0.55);
    expect(stackSplitFromKey(0.5, "ArrowLeft")).toBe(0.5);
  });
});
