import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TranscriptList, type Item } from "../components/TranscriptList";

function renderItems(items: Item[]) {
  render(
    <TranscriptList
      items={items}
      status="done"
      compactingStatus={null}
      editingIndex={null}
      auto
      plan={false}
      turnOpen={false}
      scrollContainerRef={{ current: null }}
      onEditMessage={vi.fn()}
      onExecuteSend={vi.fn()}
      onImageClick={vi.fn()}
      onSetCard={vi.fn()}
      onExecutePlan={vi.fn()}
    />,
  );
}

describe("system event divider rows", () => {
  it("shows a compaction as one divider with token counts and a summary toggle", () => {
    renderItems([
      { kind: "msg", msg: { role: "user", text: "go" } },
      { kind: "msg", msg: { role: "assistant", text: "done" } },
      {
        kind: "compaction",
        before_tokens: 14259,
        after_tokens: 3721,
        mode: "extractive",
        kept: ["src/calc.py"],
        dropped: ["old.log"],
        handles: ["job_be98"],
      },
    ]);
    const row = screen.getByTestId("compaction-event");
    expect(row.textContent).toContain("Context compacted · 14.3k to 3.7k tokens");
    expect(screen.queryByTestId("compaction-summary")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "View summary" }));
    expect(screen.getByTestId("compaction-summary").textContent).toContain("kept 1 · dropped 1");
    expect(screen.getByTestId("compaction-summary").textContent).toContain("job_be98");
  });

  it("shows an aborted compaction without token counts or a toggle", () => {
    renderItems([
      { kind: "msg", msg: { role: "user", text: "go" } },
      { kind: "msg", msg: { role: "assistant", text: "done" } },
      { kind: "compaction", before_tokens: 0, after_tokens: 0, aborted: true, message: "Not enough history to compact yet" },
    ]);
    expect(screen.getByTestId("compaction-event").textContent).toContain("Not enough history to compact yet");
    expect(screen.getByTestId("compaction-event").textContent).not.toContain("tokens");
    expect(screen.queryByRole("button", { name: "View summary" })).toBeNull();
  });
});
