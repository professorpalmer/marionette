import { describe, expect, it } from "vitest";
import { displayModelId, isEngineOnlyModelId } from "../lib/modelIdentity";

describe("modelIdentity display helpers", () => {

  it("never treats bare agentic/native as a display model", () => {
    expect(isEngineOnlyModelId("")).toBe(true);
    expect(isEngineOnlyModelId("agentic")).toBe(true);
    expect(isEngineOnlyModelId("native")).toBe(true);
    expect(isEngineOnlyModelId("agentic/z-ai/glm-5.2")).toBe(false);
    expect(displayModelId("agentic", { adapterFallback: "agentic" })).toBe("");
    expect(displayModelId("", { adapterFallback: "agentic" })).toBe("");
    expect(displayModelId("", { adapterFallback: "openrouter" })).toBe("openrouter");
  });
});
