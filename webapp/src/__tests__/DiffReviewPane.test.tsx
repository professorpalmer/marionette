import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import DiffReviewPane from "../components/DiffReviewPane";
import type { PendingReview } from "../lib/api";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    applyReview: vi.fn(),
    dismissReview: vi.fn(),
  },
}));

afterEach(() => cleanup());

beforeEach(() => {
  vi.clearAllMocks();
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: true, // reduced motion — skip staggered animation timers
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

describe("DiffReviewPane apply decision seeding + namespace", () => {

  it("Apply posts a fully seeded payload (no missing keys for harness reject default)", async () => {
    vi.mocked(api.applyReview).mockResolvedValue({
      ok: true,
      message: "ok",
      applied_files: ["a.ts"],
      rejected_hunks: [],
      checkpoint_id: null,
    } as any);

    const reviews: PendingReview[] = [
      {
        id: "rev-seed",
        job_id: "job_seedseedseed",
        objective: "seed me",
        created_at: 1,
        files: [
          {
            path: "a.ts",
            hunks: [
              {
                id: "0:0",
                decision_id: "seed_one#0",
                header: "@@ -1 +1 @@",
                lines: ["+one"],
                status: "pending",
              },
              {
                id: "0:1",
                decision_id: "seed_two#0",
                header: "@@ -2 +2 @@",
                lines: ["+two"],
                status: "pending",
              },
            ],
          },
        ],
      },
    ];

    render(<DiffReviewPane reviews={reviews} onRefresh={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /Apply Selected/i }));

    await vi.waitFor(() => {
      expect(api.applyReview).toHaveBeenCalledWith("rev-seed", {
        "seed_one#0": "accept",
        "seed_two#0": "accept",
      });
    });
  });
});
