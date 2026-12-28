import { describe, expect, it } from "vitest";
import type { Config } from "../lib/api";
import { configForActiveSession } from "../lib/sessionConfig";

const cfg = (sessionId: string): Config => ({
  session_id: sessionId,
  driver: "openrouter:moonshotai/kimi-k3",
  reach: "cloud",
  budget: 1,
  models: ["openrouter:moonshotai/kimi-k3", "anthropic:claude-opus-4-8"],
  repo: "/Users/cary/Projects/demo",
  workers_ready: true,
  pilot_ready: true,
});

describe("configForActiveSession", () => {

  it("clears session-owned fields instead of relabeling the previous session's driver", () => {
    const received = { ...cfg("sess-running"), reasoning_effort: "high" as const };
    const visible = configForActiveSession(received, "sess-home-new");
    expect(visible?.driver).toBe("");
    expect(visible?.reasoning_effort).toBeUndefined();
    expect(visible?.session_id).not.toBe("sess-home-new");
    expect(visible?.session_id).not.toBe("sess-running");
  });
});
