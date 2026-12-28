import { describe, expect, it } from "vitest";
import {
  reconstructStreamMarkdown,
  splitMarkdownBlocks,
  splitStreamingMarkdown,
} from "../lib/streamMarkdown";

function split(text: string) {
  const buf = splitStreamingMarkdown(text);
  expect(reconstructStreamMarkdown(buf)).toBe(text);
  return buf;
}

describe("splitStreamingMarkdown", () => {

  it("flushes complete lines inside an open fence and holds the partial line", () => {
    const buf = split("see\n```python\nprint(1)\nprint(");
    expect(buf.flushed).toBe("see\n");
    expect(buf.open?.lang).toBe("python");
    expect(buf.open?.body).toBe("print(1)\n");
    expect(buf.hold).toBe("print(");
  });

  it("supports tilde fences", () => {
    const open = split("~~~\nbody");
    expect(open.open?.ticks).toBe("~~~");
    expect(open.hold).toBe("body");
    const done = split("~~~\nbody\n~~~");
    expect(done.open).toBeNull();
    expect(done.flushed).toBe("~~~\nbody\n~~~");
  });
});

describe("splitMarkdownBlocks", () => {
  it("splits at blank lines between top-level blocks and round-trips", () => {
    const text = "# Title\n\nFirst para\nstill first.\n\n```ts\nconst a = 1;\n\nconst b = 2;\n```\n\nAfter code.";
    const blocks = splitMarkdownBlocks(text);
    expect(blocks.join("")).toBe(text);
    expect(blocks).toEqual([
      "# Title\n\n",
      "First para\nstill first.\n\n",
      "```ts\nconst a = 1;\n\nconst b = 2;\n```\n\n",
      "After code.",
    ]);
  });
});
