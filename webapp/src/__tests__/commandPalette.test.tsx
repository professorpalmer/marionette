import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import CommandPalette from "../components/CommandPalette";

function pressPaletteShortcut(target: Window | Document = window) {
  fireEvent.keyDown(target, { key: "k", metaKey: true });
}

describe("CommandPalette UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    // Close any leftover open palette from a prior assertion.
    const input = screen.queryByTestId("command-palette-input");
    if (input) fireEvent.keyDown(input, { key: "Escape" });
  });

  it("selecting Clear does not createSession", async () => {
    const createSession = vi.fn();
    const onNew = () => {
      createSession();
    };
    window.addEventListener("harness-new-session", onNew);
    const cleared: string[] = [];
    const onClear = () => cleared.push("clear");
    window.addEventListener("harness-clear-transcript", onClear);
    try {
      render(
        <CommandPalette onToggleLeft={() => {}} onToggleRight={() => {}} />,
      );
      pressPaletteShortcut();
      fireEvent.change(screen.getByTestId("command-palette-input"), {
        target: { value: "clear" },
      });
      fireEvent.click(screen.getByTestId("command-palette-item-clear-transcript"));
      expect(cleared).toEqual(["clear"]);
      expect(createSession).not.toHaveBeenCalled();
      await waitFor(() => {
        expect(screen.queryByTestId("command-palette")).toBeNull();
      });
    } finally {
      window.removeEventListener("harness-new-session", onNew);
      window.removeEventListener("harness-clear-transcript", onClear);
    }
  });
});
