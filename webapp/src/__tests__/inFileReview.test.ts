import { afterEach, describe, expect, it, vi } from "vitest";
import type { PendingReview } from "../lib/api";
import { api } from "../lib/api";
import { collectInFilePendingHunks } from "../lib/inFileReview";
import { forEachReviewHunkDecision } from "../lib/reviewDecisions";

vi.mock("../lib/api", () => ({
  api: {
    applyReview: vi.fn(),
    getReviews: vi.fn(),
  },
}));

afterEach(() => {
  vi.clearAllMocks();
});

function makeReview(overrides?: Partial<PendingReview>): PendingReview {
  return {
    id: "rev-a",
    job_id: "job_aaaaaaaaaaaa",
    objective: "patch it",
    created_at: 1,
    files: [
      {
        path: "src/a.ts",
        hunks: [
          {
            id: "0:0",
            decision_id: "aaa1111111111111#0",
            header: "@@ -2,3 +2,4 @@",
            lines: [" context", "-old", "+new", " more"],
            status: "pending",
          },
          {
            id: "0:1",
            decision_id: "bbb2222222222222#0",
            header: "@@ -20,1 +20,1 @@",
            lines: ["-bye", "+hi"],
            status: "pending",
          },
        ],
      },
      {
        path: "src/b.ts",
        hunks: [
          {
            id: "1:0",
            decision_id: "ccc3333333333333#0",
            header: "@@ -1,1 +1,2 @@",
            lines: [" keep", "+extra"],
            status: "pending",
          },
        ],
      },
    ],
    ...overrides,
  };
}

describe("review decision identity helpers (shared with DiffReviewPane)", () => {

  it("reordering unrelated hunks does not change existing decision keys", () => {
    const hunkA = {
      id: "0:0",
      header: "@@ -1 +1 @@",
      lines: ["+alpha"],
      status: "pending" as const,
    };
    const hunkB = {
      id: "0:1",
      header: "@@ -2 +2 @@",
      lines: ["+beta"],
      status: "pending" as const,
    };
    const hunkC = {
      id: "0:2",
      header: "@@ -3 +3 @@",
      lines: ["+gamma"],
      status: "pending" as const,
    };
    const order1 = makeReview({
      files: [{ path: "x.ts", hunks: [hunkA, hunkB, hunkC] }],
    });
    const order2 = makeReview({
      files: [{ path: "x.ts", hunks: [hunkC, hunkA, hunkB] }],
    });
    const keys1: string[] = [];
    const keys2: string[] = [];
    forEachReviewHunkDecision(order1, (_h, id) => keys1.push(id));
    forEachReviewHunkDecision(order2, (_h, id) => keys2.push(id));
    expect(new Set(keys1)).toEqual(new Set(keys2));
    expect(keys1[0]).toBe(keys2[1]); // A moves but keeps its key
    expect(keys1[1]).toBe(keys2[2]);
    expect(keys1[2]).toBe(keys2[0]);
  });
});

describe("collectInFilePendingHunks", () => {
  it("returns only hunks whose path matches the open editor", () => {
    const review = makeReview();
    const forA = collectInFilePendingHunks([review], "src/a.ts");
    expect(forA.map((h) => h.hunk.id)).toEqual(["0:0", "0:1"]);
    expect(forA.every((h) => h.decisionKey.startsWith("rev-a::"))).toBe(true);

    const forB = collectInFilePendingHunks([review], "/abs/repo/src/b.ts");
    expect(forB.map((h) => h.hunk.id)).toEqual(["1:0"]);
  });
});
