import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SpillPreviewModal from "../components/conversation/SpillPreviewModal";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("overlay enter and leave contract", () => {

  it("unmounts on close with no exit animation", async () => {
    const onClose = vi.fn();
    const { rerender } = render(
      <SpillPreviewModal
        preview={{
          uri: "spill://stdout/xyz",
          content: "body",
          chars: 4,
          truncated: false,
        }}
        onClose={onClose}
      />,
    );

    expect(screen.getByTestId("spill-preview-modal")).toBeTruthy();

    await act(async () => {
      rerender(
        <SpillPreviewModal preview={null} onClose={onClose} />,
      );
    });

    await waitFor(() => {
      expect(screen.queryByTestId("spill-preview-modal")).toBeNull();
    });
    expect(document.body.querySelector("[data-ending-style]")).toBeNull();
  });
});
