import { describe, expect, it } from "vitest";
import { showReasoningEffort } from "../lib/reasoningSupport";

describe("showReasoningEffort", () => {

  it("honors an explicit false and does not fail open on a missing key", () => {
    const support = {
      "openai-codex:gpt-5.6-luna": true,
      "anthropic:claude-haiku-4-5": false,
      "opencode-go:ox-alpha-free": false,
      "openrouter:stealth/ox-alpha": true,
    };
    expect(showReasoningEffort(support, "openai-codex:gpt-5.6-luna")).toBe(true);
    expect(showReasoningEffort(support, "anthropic:claude-haiku-4-5")).toBe(false);
    expect(showReasoningEffort(support, "opencode-go:ox-alpha-free")).toBe(false);
    expect(showReasoningEffort(support, "openrouter:stealth/ox-alpha")).toBe(true);
    expect(showReasoningEffort(support, "opencode-go:muse-spark-1.2-contributor")).toBe(false);
  });
});
