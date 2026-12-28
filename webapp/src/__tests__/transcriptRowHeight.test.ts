import { describe, expect, it, vi, beforeEach } from "vitest";
import type { GroupedItem } from "../components/TranscriptList";
import { assistantTextForMeasure, createTranscriptRowHeightCache, rowMeasureSignal, rowNeedsDomMeasure, shouldAttachDomMeasure, shouldRemeasureImmediately, transcriptRowHeightMemoKey } from "../components/conversation/transcriptRowHeight";

vi.mock("@chenglou/pretext", () => ({
  prepare: vi.fn((text: string, _font: string, opts?: { whiteSpace?: string }) => ({
    text,
    whiteSpace: opts?.whiteSpace ?? "normal",
  })),
  layout: vi.fn((handle: { text: string }, maxWidth: number, lineHeight: number) => {
    const charsPerLine = Math.max(8, Math.floor(maxWidth / 7));
    const lineCount = Math.max(1, Math.ceil(handle.text.length / charsPerLine));
    return { height: lineCount * lineHeight, lineCount };
  }),
}));

import { layout } from "@chenglou/pretext";

function msg(
  role: "user" | "assistant",
  text: string,
  extra: Partial<{ images: { path: string; name: string; previewUrl: string }[]; workerStream: boolean }> = {},
): GroupedItem {
  return {
    kind: "msg",
    msg: { role, text, ...extra },
  };
}

describe("transcriptRowHeight", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("memos height by id, content length, and width", () => {
    expect(transcriptRowHeightMemoKey("u-1", 11, 510)).toBe(
      transcriptRowHeightMemoKey("u-1", 11, 510),
    );
    expect(transcriptRowHeightMemoKey("u-1", 11, 510)).not.toBe(
      transcriptRowHeightMemoKey("u-1", 12, 510),
    );
    expect(transcriptRowHeightMemoKey("u-1", 11, 510)).not.toBe(
      transcriptRowHeightMemoKey("u-1", 11, 400),
    );
    const cache = createTranscriptRowHeightCache();
    const first = msg("user", "hello world");
    const persistHandoff = msg("user", "hello world");
    cache.estimateRowHeight(first, "u-1", 600);
    cache.estimateRowHeight(persistHandoff, "u-1", 600);
    expect(layout).toHaveBeenCalledTimes(1);
    cache.estimateRowHeight(first, "u-1", 400);
    expect(layout).toHaveBeenCalledTimes(2);
    cache.estimateRowHeight(msg("user", "hello worlds"), "u-1", 600);
    expect(layout).toHaveBeenCalledTimes(3);
  });

  it("classifies rows for Pretext vs DOM settle", () => {
    expect(rowNeedsDomMeasure(msg("user", "short note"))).toBe(false);
    expect(rowNeedsDomMeasure(msg("user", "> a quote from a chip\n\nmy reply"))).toBe(true);
    expect(rowNeedsDomMeasure(msg("user", "text first\n> not a quote block"))).toBe(false);
    expect(rowNeedsDomMeasure({ kind: "steer", text: "plain steer", mode: "steer" })).toBe(false);
    expect(rowNeedsDomMeasure({ kind: "steer", text: "> a quote\n\nits reply", mode: "steer" })).toBe(true);
    expect(rowNeedsDomMeasure(msg("assistant", "```py\nprint(1)\n```"))).toBe(true);
    expect(
      rowNeedsDomMeasure(msg("assistant", "| A | B |\n|---|---|\n| 1 | 2 |")),
    ).toBe(true);
    expect(rowNeedsDomMeasure(msg("user", "pic", {
      images: [{ path: "/a.png", name: "a", previewUrl: "blob:x" }],
    }))).toBe(true);
    expect(rowNeedsDomMeasure({ kind: "activity_group", items: [] })).toBe(true);
    expect(rowNeedsDomMeasure({ kind: "turn_terminal", cause: "x", state: "y", text: "done" })).toBe(false);
  });

  it("cleans assistant traceback noise for measurement", () => {
    const raw = "Traceback (most recent call last):\n  File x\nValueError: bad\n\nActual answer.";
    expect(assistantTextForMeasure(raw)).toBe("Actual answer.");
  });

  it("gates DOM measureElement until feed settle for rich rows", () => {
    const rich = msg("assistant", "```js\n1\n```");
    expect(shouldAttachDomMeasure(rich, false)).toBe(false);
    expect(shouldAttachDomMeasure(rich, true)).toBe(true);
    expect(shouldAttachDomMeasure(msg("user", "plain"), true)).toBe(false);
    const fold: GroupedItem = { kind: "activity_group", items: [] };
    expect(shouldAttachDomMeasure(fold, false)).toBe(true);
    expect(shouldAttachDomMeasure(fold, true)).toBe(true);
    expect(shouldRemeasureImmediately(fold)).toBe(true);
    expect(shouldRemeasureImmediately(msg("user", "plain"))).toBe(false);
    const streaming: GroupedItem = {
      kind: "msg",
      msg: { role: "assistant", text: "Hel", streaming: true },
    };
    const grown: GroupedItem = {
      kind: "msg",
      msg: { role: "assistant", text: "Hello there", streaming: true },
    };
    expect(shouldRemeasureImmediately(streaming)).toBe(true);
    expect(shouldAttachDomMeasure(streaming, false)).toBe(true);
    expect(rowMeasureSignal(streaming)).not.toBe(rowMeasureSignal(grown));
  });
});
