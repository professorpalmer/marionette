import { describe, expect, it } from "vitest";
import { filterBranchWorkspaces, isStaleLocalReleaseBranch } from "../components/leftRailBranches";
import type { Workspace } from "../lib/api";

function row(
  name: string,
  opts?: Partial<Workspace>,
): Workspace {
  return {
    name,
    branch: name,
    active: false,
    ...opts,
  };
}

describe("leftRailBranches stale release filter", () => {

  it("hides inactive release leftovers when origin picture is empty (cache miss safety)", () => {
    expect(isStaleLocalReleaseBranch(row("release/v0.9.310"))).toBe(true);
    expect(isStaleLocalReleaseBranch(row("release/v0.9.310"), new Set())).toBe(true);
    expect(isStaleLocalReleaseBranch(row("main"))).toBe(false);
    expect(isStaleLocalReleaseBranch(row("dev"))).toBe(false);
  });

  it("hides dest and absorb leftovers not on origin; keeps unpushed features", () => {
    const rows = [
      row("main", { active: true }),
      row("dev"),
      row("dest"),
      row("absorb/marionette-223-scope-labels"),
      row("feat/keep-unpushed"),
    ];
    const origin = new Set(["main", "dev"]);
    const names = filterBranchWorkspaces(rows, origin).map((r) => r.name);
    expect(names).toEqual(["main", "dev", "feat/keep-unpushed"]);
  });
});
