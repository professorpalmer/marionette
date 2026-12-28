import { describe, expect, it } from "vitest";
import { applyPairwiseColumnResize } from "../lib/boardColumnWidths";

describe("applyPairwiseColumnResize", () => {
  it("resizes a pair of columns without touching a third", () => {
    expect(applyPairwiseColumnResize([4, 4, 4], 1, 6)).toEqual([4, 6, 2]);
  });
});
