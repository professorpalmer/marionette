import { afterEach, describe, expect, it, vi } from "vitest";
import { copyText } from "../lib/copyText";

const original = navigator.clipboard;

function setClipboard(writeText: (text: string) => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
}

afterEach(() => {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: original });
});

describe("copyText", () => {
  it("reports success only after the clipboard has the text", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard(writeText);
    const onCopied = vi.fn();
    copyText("hello", onCopied);
    expect(onCopied).not.toHaveBeenCalled();
    await Promise.resolve();
    await Promise.resolve();
    expect(writeText).toHaveBeenCalledWith("hello");
    expect(onCopied).toHaveBeenCalledTimes(1);
  });

  it("shows a note and no success when the clipboard refuses", async () => {
    setClipboard(vi.fn().mockRejectedValue(new Error("Document is not focused")));
    const onCopied = vi.fn();
    const notes: unknown[] = [];
    const onToast = (e: Event) => notes.push((e as CustomEvent).detail);
    window.addEventListener("harness-toast", onToast);
    copyText("hello", onCopied);
    await Promise.resolve();
    await Promise.resolve();
    window.removeEventListener("harness-toast", onToast);
    expect(onCopied).not.toHaveBeenCalled();
    expect(notes).toEqual(["Could not copy. Click the window, then try again."]);
  });
});
