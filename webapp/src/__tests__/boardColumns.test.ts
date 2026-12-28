import { describe, expect, it } from "vitest";
import { flattenColumns, moveCardIntoColumn, reconcileColumns } from "../lib/boardColumns";

describe("boardColumns", () => {

  it("reconciles saved columns with the live open-card list", () => {
    expect(reconcileColumns(
      ["review", "swarm", "browser"],
      [["review", "gone"], ["browser"]],
    )).toEqual([["review", "swarm"], ["browser"]]);
  });

  it("inserts a card into another column and drops empty stacks", () => {
    const next = moveCardIntoColumn(
      [["review", "swarm"], ["browser"]],
      "browser",
      0,
      1,
    );
    expect(next).toEqual([["review", "browser", "swarm"]]);
    expect(flattenColumns(next)).toEqual(["review", "browser", "swarm"]);
  });
});
