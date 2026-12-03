import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TranscriptList, type Item } from "../components/TranscriptList";

const ITEMS: Item[] = [
  { kind: "msg", msg: { role: "user", text: "run the probes" } },
  { kind: "msg", msg: { role: "assistant", text: "Read [the docs](https://example.com/docs) first." } },
];

function Harness() {
  return (
    <TranscriptList
      items={ITEMS} status="done" compactingStatus={null} editingIndex={null} auto={false} plan={false}
      turnOpen={false} scrollContainerRef={{ current: null }}
      onEditMessage={vi.fn()} onExecuteSend={vi.fn()} onImageClick={vi.fn()} onSetCard={vi.fn()}
      onExecutePlan={vi.fn()} onCommandApproval={vi.fn()}
    />
  );
}

const original = navigator.clipboard;
afterEach(() => {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: original });
});

describe("message actions", () => {
  it("copies a user message from its own Copy button", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    render(<Harness />);
    const copies = screen.getAllByRole("button", { name: "Copy message" });
    expect(copies).toHaveLength(2);
    fireEvent.click(copies[0]!);
    expect(writeText).toHaveBeenCalledWith("run the probes");
  });

  it("shows the action buttons while one of them has keyboard focus", () => {
    render(<Harness />);
    for (const name of ["Copy message", "Edit message"]) {
      for (const button of screen.getAllByRole("button", { name })) {
        expect(button.parentElement).toHaveClass("focus-within:opacity-100");
      }
    }
  });

  it("shows where a link goes before the click", () => {
    render(<Harness />);
    expect(screen.getByRole("link", { name: "the docs" })).toHaveAttribute("title", "https://example.com/docs");
  });
});
