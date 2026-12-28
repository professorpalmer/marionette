import { describe, expect, it } from "vitest";
import { contextRingFacts } from "../components/conversation/ContextRing";
import type { ContextUsageResponse } from "../lib/api";

const usage = (over: Partial<ContextUsageResponse>): ContextUsageResponse => ({
  total: 6600,
  limit: 1_048_576,
  categories: [],
  ...over,
});

describe("contextRingFacts", () => {

  it("warns near the trigger and turns risk at or past it", () => {
    expect(contextRingFacts(usage({ total: 92_000, limit: 200_000, compaction_trigger_tokens: 100_000 }))!.tone).toBe("warn");
    expect(contextRingFacts(usage({ total: 100_000, limit: 200_000, compaction_trigger_tokens: 100_000 }))!.tone).toBe("risk");
    expect(contextRingFacts(usage({
      total: 10_000,
      limit: 200_000,
      compaction_advice: { level: "now", needs_intervention: true },
    }))!.tone).toBe("risk");
  });
});
