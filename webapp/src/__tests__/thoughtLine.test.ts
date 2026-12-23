import { describe, expect, it } from "vitest";
import { thoughtLine, thoughtLineSource } from "../lib/thoughtLine";

describe("thoughtLine", () => {
  it("is the first words of a finished thought, with no list marks", () => {
    expect(thoughtLine("Already seeing issues:\n\n- Sidebar has 14 items\n- Modal", false))
      .toBe("Already seeing issues: Sidebar has 14 items Modal");
    expect(thoughtLine("\n  ", false)).toBe("");
    expect(Array.from(thoughtLine("\u{1f600}".repeat(600), false))).toHaveLength(260);
  });

  it("has no code, quote, rule or table marks", () => {
    expect(thoughtLine("```python\nimport os\n```\nThen I run it", false)).toBe("import os Then I run it");
    expect(thoughtLine("> first line\n>\n> second line", false)).toBe("first line second line");
    expect(thoughtLine("| File | Change |\n| --- | --- |\n| a.ts | rename |", false)).toBe("File Change a.ts rename");
    expect(thoughtLine("---", false)).toBe("");
    expect(thoughtLine("Intro\n\u2022\nrest", false)).toBe("Intro rest");
    expect(thoughtLine("**Plan:** read `auth.ts`\n", true)).toBe("Plan: read auth.ts");
  });

  it("takes no list number as the end of a sentence", () => {
    expect(thoughtLine("The plan has three steps.\n1. Open the settings file\n2. Change the t", true)).toBe("Open the settings file");
  });

  it("finds the end of a Chinese sentence", () => {
    expect(thoughtLine("\u6211\u9700\u8981\u68c0\u67e5\u6587\u4ef6\u3002\u7136\u540e\u6211\u4f1a\u4fee\u6539\u503c\u3002\u73b0\u5728", true)).toBe("\u7136\u540e\u6211\u4f1a\u4fee\u6539\u503c\u3002");
  });

  it("reads only a part of a long thought", () => {
    const long = "A long sentence about it. ".repeat(4000);
    expect(thoughtLineSource(long, true).length).toBeLessThan(3000);
    expect(thoughtLine(long, true)).toBe("A long sentence about it.");
    expect(thoughtLineSource(`\n\n${long}`, false).startsWith("A long")).toBe(true);
  });

  it("does not cut a character in half", () => {
    const text = "\u{1f600}".repeat(1500);
    expect(thoughtLineSource(`a${text}b`, true).charCodeAt(0)).toBe(0xd83d);
    expect(thoughtLineSource(`a${text}`, false).charCodeAt(2398)).toBe(0xde00);
  });

  it("is the newest finished sentence of a live thought", () => {
    expect(thoughtLine("I read the file first.\nNow I check the modal.\n", true)).toBe("Now I check the modal.");
    expect(thoughtLine("I read the file. Now I check the modal. Then the", true)).toBe("Now I check the modal.");
    expect(thoughtLine("I read a.ts and v1.2 first", true)).toBe("");
    expect(thoughtLine("Wait. I", true)).toBe("Wait.");
    expect(thoughtLine("\u6211\u9700\u8981\u68c0\u67e5\u6587\u4ef6\u3002 ", true)).toBe("\u6211\u9700\u8981\u68c0\u67e5\u6587\u4ef6\u3002");
    expect(thoughtLine("I read the whole file.  ", true)).toBe("I read the whole file.");
    expect(thoughtLine("**1. Analyze the request**", true)).toBe("");
    expect(thoughtLine("- 1. Open the", true)).toBe("");
    expect(thoughtLine("Look at every screen first.\n\nOk.\n", true)).toBe("Look at every screen first. Ok.");
  });
});
