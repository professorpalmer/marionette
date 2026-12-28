import { describe, expect, it } from "vitest";
import { fallbackPilot } from "../lib/pilotPickerModels";

describe("fallbackPilot", () => {

  it("swaps to the first live model when the current provider is gone", () => {
    expect(
      fallbackPilot(
        ["zai:glm-5.3", "zai:glm-5.2"],
        "openrouter:deepseek/deepseek-v4-flash",
      ),
    ).toBe("zai:glm-5.3");
  });

  it("keeps a bare id that still matches a live provider spec", () => {
    expect(
      fallbackPilot(["opencode-go:deepseek-v4-flash", "zai:glm-5.2"], "deepseek-v4-flash"),
    ).toBe("opencode-go:deepseek-v4-flash");
  });
});
