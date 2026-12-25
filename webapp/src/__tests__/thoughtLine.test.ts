import { describe, expect, it } from "vitest";
import { sendsThoughtSummary, thoughtLine } from "../lib/thoughtLine";

describe("thoughtLine", () => {
  it("is the first words of a thought, with no list marks", () => {
    expect(thoughtLine("Already seeing issues:\n\n- Sidebar has 14 items\n- Modal"))
      .toBe("Already seeing issues: Sidebar has 14 items Modal");
    expect(thoughtLine("\n  ")).toBe("");
    expect(Array.from(thoughtLine("\u{1f600}".repeat(600)))).toHaveLength(260);
  });

  it("has no code, quote, rule or table marks", () => {
    expect(thoughtLine("```python\nimport os\n```\nThen I run it")).toBe("import os Then I run it");
    expect(thoughtLine("> first line\n>\n> second line")).toBe("first line second line");
    expect(thoughtLine("| File | Change |\n| --- | --- |\n| a.ts | rename |")).toBe("File Change a.ts rename");
    expect(thoughtLine("---")).toBe("");
    expect(thoughtLine("Intro\n\u2022\nrest")).toBe("Intro rest");
    expect(thoughtLine("**Plan:** read `auth.ts`\n")).toBe("Plan: read auth.ts");
  });

  it("does not cut a character in half", () => {
    // The words before the character are hidden marks, so the cut shows.
    const line = thoughtLine(`${"\n> ".repeat(799)}\n> ${"\u{1f600}".repeat(20)}`);
    expect(line).toBe("");
  });
});

describe("sendsThoughtSummary", () => {
  it.each([
    "anthropic:claude-opus-5-5",
    "openrouter:anthropic/claude-sonnet-5-5",
    "cursor-cli:claude-fable-5-high",
    "bedrock:us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "openai-codex:gpt-6.1-sol",
    "openai:o3",
    "gemini:gemini-3.8-flash",
    "claude-opus-5-5",
  ])("%s sends a summary", (model) => expect(sendsThoughtSummary(model)).toBe(true));

  it.each([
    "opencode-go:deepseek-v4.1-flash",
    "opencode-go:kimi-k3.2-flash",
    "opencode-go:glm-5.3",
    "openrouter:openai/gpt-oss-120b",
    "bedrock:openai.gpt-oss-120b-1:0",
    "bedrock:deepseek.r1-v1:0",
    "openrouter:deepseek/deepseek-r2-distill-o3",
    "local:abliteration-glm",
    "",
    undefined,
  ])("%s sends raw notes", (model) => expect(sendsThoughtSummary(model)).toBe(false));
});
